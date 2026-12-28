#!/usr/bin/env python3
r"""
Tactical AI: include enemy ranged threats in the ranged-obstacles danger check
(AoWTCPCK.dll, incremental update on top of patch_ai_ranged_obstacles_v1.py).

WHY:
  patch_ai_ranged_obstacles_v1.py's discount helper `disc` @0x439E40 decides
  whether a ranged shooter with an obstructed shot is in mortal danger before
  forfeiting this turn's shot to walk to a cleaner hex. Currently, `disc` only
  sums melee GetDamage (VMT+0x78) from enemies within melee reach
  (dist <= GetMoves/4 + 1). It ignores enemy archers, bolt casters, cannons,
  breath attacks, and custom ranged abilities completely.

  As a result, a ranged unit facing lethal enemy archer fire (e.g. a Dwarf
  Bombardier with an obstructed shot facing Goblin Archers) calculates danger = 0,
  walks instead of shooting, forfeits its turn's shot, and dies before firing.

PATCH (AoWTCPCK.dll; 100% PIC cave @0x455200; zero .reloc overlap):
  Detour `disc` entry @0x439E40 (6 B -> jmp 0x455200; nop) so both callers
  (H2 a-found @0x43A005 and H7 else-val @0x43A0BC) enter `disc_v2` without
  disturbing the existing caves in 0x439E00..0x43A0EF or ram_focus @0x43A100.

  For each living non-fled enemy `esi` in [cai+0x10]:
    1. Compute hex distance `dist = udist(esi, self)` (@0x439E00).
    2. Melee threat (in HP*100 units): if dist <= esi.GetMoves()/4 + 1,
       melee_threat = esi.GetDamage() * 100.
    3. Ranged threat (in HP*100 units): if esi is a TCombatUnit with [esi+0x4C],
       scan ability IDs 0..255 against AoWTCPCK's live AbilTypes table (@0x467248)
       and ranged switch table (@0x416DC2, case 2 = ranged attacks, covering all
       vanilla and AoWx custom ranged abilities). For each enabled ranged ability
       whose range (GetCombatMode VMT+0x84: 5->12, 4->8, else 4) >= dist, evaluate
       TAbility.tcGetDamageValue (VMT+0xF0, edx=enemy, ecx=self -> expected_dmg*100,
       already factoring in self's defence, immunities, resistances, and repeats).
    4. Enemy contributes max(melee_threat, best_ranged_threat) so no enemy is
       double-counted for both melee and ranged in a single turn.
  Compare self.GetHitPoints() * 100 against summed danger; if <= danger, apply
  the same LOWVAL_PCT / HOPELESS_PCT / DANGER_PCT reduction as `disc`.

Note: patch_ai_ranged_obstacles_v1.py's docstring lists CAVE_END = 0x43A400,
which predates ram_focus @0x43A100; placing disc_v2 at 0x455200 avoids 0x43A100.

Dry-run default; --apply writes (backup AoWTCPCK.dll.bak_rangeddanger in
<game>\backup\); --revert restores; --dis prints the assembled cave.
"""
import argparse, os, shutil, struct, sys
from keystone import Ks, KS_ARCH_X86, KS_MODE_32

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bakpath import game_file, bak_path

DEFAULT_DLL = game_file(r"AoWTCPCK.dll")
BAK = ".bak_rangeddanger"
BASE = 0x400000

# ---- tunables (identical defaults to patch_ai_ranged_obstacles_v1.py) --------
BASE_PCT = 65
HERO_PCT = 45
LEADER_PCT = 30
DANGER_PCT = 50
HOPELESS_PCT = 0
LOWVAL_PCT = 40
HEX_MP = 4

# ---- engine facts (verified on AoWx 1.37.520) --------------------------------
FN_ISCLASS = 0x401058
FN_GETABIL = 0x402704            # TAbilityList.GetItem(eax=list, edx=id) -> TAbility*
FN_UDIST = 0x439E00              # udist(eax=unitA, edx=unitB) -> hex distance
IAT_TCUNIT = 0x46E904
IAT_TLEADER = 0x46E910
IAT_THERO = 0x46E914
IAT_GAME = 0x46E8D0              # -> -> Game; +0x80 = AbilityList
TBL_ABILTYPES = 0x467248         # byte[256]: ability id -> category (bound [0, 255])
TBL_SW_RANGED = 0x416DC2         # byte[38]: category -> switch case (2 = ranged handler)
ABIL_MAX = 256                   # exclusive upper bound (IDs 0..255)

HOOK_VA = 0x439E40               # patch_ai_ranged_obstacles_v1 `disc` entry
HOOK_OLD = bytes.fromhex("53565783ec14")
CAVE_VA = 0x455200               # CODE tail zeros (after 0x455100 selfdestruct)
CAVE_END = 0x455600

ks = Ks(KS_ARCH_X86, KS_MODE_32)


def asm(src, addr):
    enc, _ = ks.asm(src, addr)
    return bytes(enc)


def asm_pic(va, pre, body):
    p = asm(pre, va) if pre.strip() else b""
    call_at = va + len(p)
    next_va = call_at + 5
    p += asm(f"call {next_va:#x}", call_at)
    p += asm(f"pop ebx\nsub ebx, {next_va:#x}\n" + body, next_va)
    return p


def build_disc_v2(va):
    # Stack layout (28 bytes):
    #   [esp+0]  total_danger (HP * 100)
    #   [esp+4]  list index
    #   [esp+8]  enemy_threat (during enemy loop) / max_own_val (during own loop)
    #   [esp+12] check_danger flag (ecx arg: 1 = include danger, 0 = target class only)
    #   [esp+16] discount_pct result
    #   [esp+20] ability id counter (0..255)
    #   [esp+24] cached hex distance enemy -> self
    pre = """
        push ebx
        push esi
        push edi
        sub esp, 28
        mov [esp+12], ecx
    """
    body = f"""
        mov dword ptr [esp+16], {BASE_PCT}
        mov eax, [ebp+0x10]
        mov edx, [ebx+{IAT_TCUNIT:#x}]
        call {FN_ISCLASS:#x}
        test al, al
        jz d_cls_done
        mov eax, [ebp+0x10]
        mov eax, [eax+0x4C]
        test eax, eax
        jz d_cls_done
        mov esi, eax
        mov edx, [ebx+{IAT_TLEADER:#x}]
        call {FN_ISCLASS:#x}
        test al, al
        jz d_not_leader
        mov dword ptr [esp+16], {LEADER_PCT}
        jmp d_cls_done
    d_not_leader:
        mov eax, esi
        mov edx, [ebx+{IAT_THERO:#x}]
        call {FN_ISCLASS:#x}
        test al, al
        jz d_cls_done
        mov dword ptr [esp+16], {HERO_PCT}
    d_cls_done:
        cmp dword ptr [esp+12], 0
        je d_ret
        xor eax, eax
        mov [esp], eax
        mov [esp+4], eax
    d_en_loop:
        mov eax, [ebp-4]
        mov eax, [eax+0x10]
        mov ecx, [esp+4]
        cmp ecx, [eax+8]
        jge d_en_end
        mov eax, [eax+4]
        mov esi, [eax+ecx*4]
        inc dword ptr [esp+4]
        test esi, esi
        jz d_en_loop
        test byte ptr [esi+0x47], 9
        jnz d_en_loop

        mov eax, esi
        mov edx, [ebp+0x14]
        call {FN_UDIST:#x}
        mov [esp+24], eax
        mov dword ptr [esp+8], 0

        mov eax, esi
        mov edx, [esi]
        call [edx+0x94]
        cdq
        mov ecx, {HEX_MP}
        idiv ecx
        inc eax
        cmp [esp+24], eax
        jg d_chk_ranged
        mov eax, esi
        mov edx, [esi]
        call [edx+0x78]
        movsx eax, al
        imul eax, eax, 100
        mov [esp+8], eax

    d_chk_ranged:
        mov eax, esi
        mov edx, [ebx+{IAT_TCUNIT:#x}]
        call {FN_ISCLASS:#x}
        test al, al
        jz d_en_add
        cmp dword ptr [esi+0x4C], 0
        je d_en_add
        mov dword ptr [esp+20], 0

    d_ab_loop:
        mov ecx, [esp+20]
        cmp ecx, {ABIL_MAX}
        jge d_en_add
        movzx eax, byte ptr [ebx+ecx+{TBL_ABILTYPES:#x}]
        test eax, eax
        jz d_ab_next
        cmp eax, 0x25
        ja d_ab_next
        cmp byte ptr [ebx+eax+{TBL_SW_RANGED:#x}], 2
        jne d_ab_next

        mov eax, esi
        mov edx, ecx
        mov ecx, [eax]
        call [ecx+0xA8]
        test al, al
        jz d_ab_next

        mov eax, [ebx+{IAT_GAME:#x}]
        mov eax, [eax]
        mov eax, [eax+0x80]
        mov edx, [esp+20]
        call {FN_GETABIL:#x}
        test eax, eax
        jz d_ab_next
        mov edi, eax

        mov edx, [esi+0x4C]
        mov ecx, [edi]
        call [ecx+0x84]
        mov ecx, 4
        cmp al, 5
        jne d_not_r12
        mov ecx, 12
        jmp d_cmp_rng
    d_not_r12:
        cmp al, 4
        jne d_cmp_rng
        mov ecx, 8
    d_cmp_rng:
        cmp [esp+24], ecx
        jg d_ab_next

        mov eax, edi
        mov edx, esi
        mov ecx, [ebp+0x14]
        mov edi, [eax]
        call [edi+0xF0]
        cmp eax, [esp+8]
        jle d_ab_next
        mov [esp+8], eax

    d_ab_next:
        inc dword ptr [esp+20]
        jmp d_ab_loop

    d_en_add:
        mov eax, [esp+8]
        add [esp], eax
        jmp d_en_loop

    d_en_end:
        cmp dword ptr [esp], 0
        jle d_ret
        mov eax, [ebp+0x14]
        mov edx, [eax]
        call [edx+0x88]
        movsx eax, al
        imul eax, eax, 100
        cmp eax, [esp]
        jg d_ret

        xor eax, eax
        mov [esp+4], eax
        mov [esp+8], eax
    d_own_loop:
        mov eax, [ebp-4]
        mov eax, [eax+8]
        mov ecx, [esp+4]
        cmp ecx, [eax+8]
        jge d_own_end
        mov eax, [eax+4]
        mov esi, [eax+ecx*4]
        inc dword ptr [esp+4]
        test esi, esi
        jz d_own_loop
        test byte ptr [esi+0x47], 9
        jnz d_own_loop
        mov eax, esi
        mov edx, [esi]
        call [edx+0x5C]
        cmp eax, [esp+8]
        jle d_own_loop
        mov [esp+8], eax
        jmp d_own_loop

    d_own_end:
        mov eax, [ebp+0x14]
        mov edx, [eax]
        call [edx+0x5C]
        imul eax, eax, 100
        mov ecx, [esp+8]
        imul ecx, ecx, {LOWVAL_PCT}
        cmp eax, ecx
        jge d_danger
        mov dword ptr [esp+16], {HOPELESS_PCT}
        jmp d_ret

    d_danger:
        mov eax, [esp+16]
        imul eax, eax, {DANGER_PCT}
        cdq
        mov ecx, 100
        idiv ecx
        mov [esp+16], eax

    d_ret:
        mov eax, [esp+16]
        add esp, 28
        pop edi
        pop esi
        pop ebx
        ret
    """
    return asm_pic(va, pre, body)


def parse_secs(pe_bytes):
    pe = struct.unpack_from("<I", pe_bytes, 0x3C)[0]
    assert pe_bytes[pe:pe + 4] == b"PE\0\0"
    nsec = struct.unpack_from("<H", pe_bytes, pe + 6)[0]
    optsz = struct.unpack_from("<H", pe_bytes, pe + 20)[0]
    sec0 = pe + 24 + optsz
    secs = []
    for i in range(nsec):
        o = sec0 + i * 40
        name = pe_bytes[o:o + 8].rstrip(b"\0")
        vsz, rva, rsz, raw = struct.unpack_from("<IIII", pe_bytes, o + 8)
        secs.append((name, rva, vsz, raw, rsz))
    return secs


def va2off(secs, va):
    rva = va - BASE
    for name, srva, vsz, raw, rsz in secs:
        if srva <= rva < srva + max(vsz, rsz):
            return raw + (rva - srva)
    raise ValueError(f"VA {va:#x} unmapped")


def check_relocs(pe_bytes, secs, spans):
    rel = next((s for s in secs if s[0] == b".reloc"), None)
    if not rel:
        return
    off, size = rel[3], rel[2]
    hits, p = [], off
    while p < off + size:
        page, bsz = struct.unpack_from("<II", pe_bytes, p)
        if bsz < 8:
            break
        for q in range(p + 8, p + bsz, 2):
            e = struct.unpack_from("<H", pe_bytes, q)[0]
            if e >> 12 != 3:
                continue
            tva = BASE + page + (e & 0xFFF)
            for sva, ln in spans:
                if sva - 3 <= tva < sva + ln:
                    hits.append(hex(tva))
        p += bsz
    assert not hits, f".reloc overlap: {hits}"


def jmp_bytes(src, dst, ln):
    return b"\xe9" + struct.pack("<i", dst - (src + 5)) + b"\x90" * (ln - 5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dll", nargs="?", default=DEFAULT_DLL)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--revert", action="store_true")
    ap.add_argument("--dis", action="store_true")
    a = ap.parse_args()

    dll = a.dll
    bak = bak_path(dll, BAK, create=a.apply)
    cave = build_disc_v2(CAVE_VA)
    assert len(cave) <= CAVE_END - CAVE_VA, f"cave overflow: {len(cave):#x}"

    if a.dis:
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        md = Cs(CS_ARCH_X86, CS_MODE_32)
        print(f"; ---- disc_v2 @{CAVE_VA:#x} ({len(cave)} B) ----")
        for ins in md.disasm(cave, CAVE_VA):
            print(f"{ins.address:08X}  {ins.mnemonic:<7} {ins.op_str}")

    if a.revert:
        if not os.path.exists(bak):
            sys.exit(f"no backup {bak}")
        shutil.copyfile(bak, dll)
        print(f"reverted {dll} from {bak}")
        return

    data = bytearray(open(dll, "rb").read())
    secs = parse_secs(data)
    hoff = va2off(secs, HOOK_VA)
    coff = va2off(secs, CAVE_VA)
    patch = jmp_bytes(HOOK_VA, CAVE_VA, len(HOOK_OLD))
    got = bytes(data[hoff:hoff + len(HOOK_OLD)])

    if got == patch and bytes(data[coff:coff + len(cave)]) == cave:
        print(f"already applied to {dll}")
        return

    assert got == HOOK_OLD, (
        f"disc entry @{HOOK_VA:#x}: expected {HOOK_OLD.hex()}, got {got.hex()} "
        "(requires patch_ai_ranged_obstacles_v1.py applied)")
    assert not any(data[coff:coff + (CAVE_END - CAVE_VA)]), f"cave @{CAVE_VA:#x} not empty"
    check_relocs(data, secs, [(HOOK_VA, len(HOOK_OLD)), (CAVE_VA, CAVE_END - CAVE_VA)])

    print(f"hook @{HOOK_VA:#x}: {HOOK_OLD.hex()} -> {patch.hex()}")
    print(f"cave @{CAVE_VA:#x}: {len(cave)} B (zone {CAVE_VA:#x}..{CAVE_END:#x})")

    if not a.apply:
        print("dry run OK - rerun with --apply")
        return

    shutil.copyfile(dll, bak)
    print(f"backup -> {bak}")
    data[coff:coff + len(cave)] = cave
    data[hoff:hoff + len(patch)] = patch
    open(dll, "wb").write(data)
    print(f"APPLIED to {dll}")


if __name__ == "__main__":
    main()
