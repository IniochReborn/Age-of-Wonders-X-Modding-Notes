#!/usr/bin/env python3
r"""
Tactical AI: fix Self Destruct scoring and HP guard for non-Bomber units
(AoWTCPCK.dll + AoWEPACK.dll).

WHY:
  Release/Unitres.pfs has six units with Self Destruct (ability 0x41):
    - Goblin Bomber          (rid 0xBA, L1,  4 HP) -- no Strike (pure suicide unit)
    - Goblin Shaman          (rid 0xB5, L3,  4 HP) -- has Strike + ranged + spells
    - Fire Elemental         (rid 0xE2, L6, 17 HP) -- has Strike + Fire Breath
    - Fire Sprite            (rid 0xE4, L5,  3 HP) -- has Strike + Fire Breath
    - Spirit Puppet          (rid 0x82, L4,  3 HP) -- Silver medal; has Strike
    - Greater Spirit Puppet  (rid 0xF1, L5,  5 HP) -- Silver medal; has Strike

  Two separate issues make healthy multi-role units (especially Goblin Shaman)
  blow themselves up on turn 1 instead of fighting or casting:
    1. AoWTCPCK.dll @0x416EC3 (TCAI.CheckUnit) unconditionally zeroes [ebp-0xA0]
       (theirDV / self-loss) whenever ability == 0x41, overriding the self-HP
       cost computed by TSelfDestructAbility.fcGetDamageValueEx @0x55768D8F.
       Every unit with Self Destruct therefore prices suicide as zero self-cost.
    2. AoWEPACK.dll cave @0x558BC4A0 (hooked from 0x55768D08) only applies its
       HP guard to rid == 0xE2 (Fire Elemental), leaving Goblin Shaman, Fire
       Sprite, Spirit Puppet, and Greater Spirit Puppet unguarded. In addition,
       its `curHP * 10 > maxHP * 3` (<= 30%) threshold would lock out 3-HP units
       (Fire Sprite, Spirit Puppet) even at 1 HP (33.3%).

PATCH (both caves 100% PIC, zero .reloc overlap):
  A. AoWTCPCK.dll hook @0x416EC3 (14 B -> cave @0x455100):
       Only zero [ebp-0xA0] when self does NOT have Strike (0x15) enabled via
       TCombatObject.GetAbilityEnabled (VMT+0xA8). Goblin Bomber (no Strike)
       keeps zero self-cost and remains aggressive; multi-role units keep their
       real self-HP cost in tcDVtoDEV.
  B. AoWEPACK.dll cave @0x558BC4A0 (updated in place inside 0x558BC4A0..0x558BC52E):
       Replace the hardcoded rid == 0xE2 check with caster.GetAbilityEnabled(0x15)
       (TCombatUnit VMT+0xA8) and use `curHP * MAX_HP_DEN > maxHP * MAX_HP_NUM`
       (default <= 1/3 HP: Fire Elemental 5/17 unchanged, Goblin Shaman 1/4,
       Greater Spirit Puppet 1/5, Fire Sprite & Spirit Puppet 1/3).
       Preserves the TWallUnit target exemption and Goblin Bomber (no Strike)
       exemption.

Dry-run default; --apply writes backups (.bak_aisd in <game>\backup\);
--revert restores; --dis prints assembled caves.
"""
import argparse, os, shutil, struct, sys
from keystone import Ks, KS_ARCH_X86, KS_MODE_32

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bakpath import game_file, bak_path

DEFAULT_TCPCK = game_file(r"AoWTCPCK.dll")
DEFAULT_EPACK = game_file(r"AoWEPACK.dll")
BAK = ".bak_aisd"

# ---- tunables ----------------------------------------------------------------
# Multi-role units (units that also have Strike, 0x15) may only Self Destruct
# when curHP / maxHP <= MAX_HP_NUM / MAX_HP_DEN (default 1/3: allows 5/17 on
# Fire Elemental, 1/4 on Goblin Shaman, 1/5 on Greater Spirit Puppet, and 1/3
# on 3-HP Fire Sprite / Spirit Puppet).
MAX_HP_NUM = 1
MAX_HP_DEN = 3
AB_STRIKE = 0x15
AB_SELFDESTRUCT = 0x41

# ---- AoWTCPCK.dll facts (verified on 1.37.520) -------------------------------
TC_BASE = 0x400000
TC_HOOK_VA = 0x416EC3
TC_RESUME_VA = 0x416ED1
TC_HOOK_OLD = bytes.fromhex("837da441750833c0898560ffffff")
TC_CAVE_VA = 0x455100            # CODE tail zeros after 0x455000 (stale-spell-id)
TC_CAVE_END = 0x455180

# ---- AoWEPACK.dll facts (verified on 1.37.520) -------------------------------
EP_BASE = 0x55700000
EP_HOOK_VA = 0x55768D08
EP_HOOK_EXPECTED = bytes.fromhex("e99337150090")   # jmp 0x558bc4a0; nop
EP_CAVE_VA = 0x558BC4A0
EP_CAVE_END = 0x558BC52E                           # 0x8E bytes (exact existing slot)
EP_ZERO_RET = 0x55768DB6
EP_CONT_RET = 0x55768D0E
EP_ISCLASS = 0x557010C0
EP_VMT_TWALL = 0x55715C40
EP_VMT_TCUNIT = 0x55715A94

# Existing Fire-Elemental-only cave bytes at 0x558BC4A0..0x558BC52E (142 B)
EP_CAVE_OLD = bytes.fromhex(
    "84c00f840ec9eaff"
    "e800000000595189f08d919397e5ffe8044ce4ff5984c07568"
    "8b45f88d91e795e5ffe8f14be4ff84c07456"
    "8b45f88b404c85c0744c89c78b474085c07443"
    "508b10ff52243d12020200587535e89788ecff3de20000007529"
    "89f8508b10ff92e00000000fbef8588b10ff92d00000000fbec0"
    "6bff0a6bc00339c77e05e98dc8eaffe9e0c7eaff"
)

ks = Ks(KS_ARCH_X86, KS_MODE_32)


def asm(src, addr):
    enc, _ = ks.asm(src, addr)
    return bytes(enc)


def build_tc_cave(va):
    return asm(f"""
        cmp dword ptr [ebp - 0x5c], {AB_SELFDESTRUCT:#x}
        jne done
        mov eax, dword ptr [ebp + 0x14]
        test eax, eax
        jz zero_cost
        mov edx, {AB_STRIKE:#x}
        mov ecx, dword ptr [eax]
        call dword ptr [ecx + 0xa8]
        test al, al
        jnz done
    zero_cost:
        xor eax, eax
        mov dword ptr [ebp - 0xa0], eax
    done:
        jmp {TC_RESUME_VA:#x}
    """, va)


def build_ep_cave(va):
    # Pre-PIC prologue + `call next` so we know exact `next_va` for PIC deltas.
    p1 = asm(f"""
        test al, al
        je {EP_ZERO_RET:#x}
    """, va)
    call_at = va + len(p1)
    next_va = call_at + 5
    p1 += asm(f"call {next_va:#x}", call_at)
    assert len(p1) == next_va - va

    d_wall = EP_VMT_TWALL - next_va
    d_tcunit = EP_VMT_TCUNIT - next_va
    mul_num = f"imul eax, eax, {MAX_HP_NUM}" if MAX_HP_NUM != 1 else ""
    mul_den = f"imul edi, edi, {MAX_HP_DEN}" if MAX_HP_DEN != 1 else ""

    p2 = asm(f"""
        pop ecx
        push ecx
        mov eax, esi
        lea edx, [ecx + ({d_wall})]
        call {EP_ISCLASS:#x}
        pop ecx
        test al, al
        jne allow
        mov eax, dword ptr [ebp - 8]
        lea edx, [ecx + ({d_tcunit})]
        call {EP_ISCLASS:#x}
        test al, al
        je allow
        mov eax, dword ptr [ebp - 8]
        mov edx, {AB_STRIKE:#x}
        mov ecx, dword ptr [eax]
        call dword ptr [ecx + 0xa8]
        test al, al
        je allow
        mov eax, dword ptr [ebp - 8]
        mov eax, dword ptr [eax + 0x4c]
        test eax, eax
        je allow
        push eax
        mov edx, dword ptr [eax]
        call dword ptr [edx + 0xe0]
        movsx edi, al
        pop eax
        mov edx, dword ptr [eax]
        call dword ptr [edx + 0xd0]
        movsx eax, al
        {mul_den}
        {mul_num}
        cmp edi, eax
        jle allow
        jmp {EP_ZERO_RET:#x}
    allow:
        jmp {EP_CONT_RET:#x}
    """, next_va)
    blob = p1 + p2
    slot_len = EP_CAVE_END - EP_CAVE_VA
    assert len(blob) <= slot_len, f"AoWEPACK cave overflow: {len(blob)} > {slot_len}"
    return blob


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


def va2off(secs, base, va):
    rva = va - base
    for name, srva, vsz, raw, rsz in secs:
        if srva <= rva < srva + max(vsz, rsz):
            return raw + (rva - srva)
    raise ValueError(f"VA {va:#x} unmapped")


def check_relocs(pe_bytes, secs, base, spans):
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
            tva = base + page + (e & 0xFFF)
            for sva, ln in spans:
                if sva - 3 <= tva < sva + ln:
                    hits.append(hex(tva))
        p += bsz
    assert not hits, f".reloc overlap: {hits}"


def jmp_bytes(src, dst, ln):
    return b"\xe9" + struct.pack("<i", dst - (src + 5)) + b"\x90" * (ln - 5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tcpck", default=DEFAULT_TCPCK)
    ap.add_argument("--epack", default=DEFAULT_EPACK)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--revert", action="store_true")
    ap.add_argument("--dis", action="store_true")
    a = ap.parse_args()

    tc_bak = bak_path(a.tcpck, BAK, create=a.apply)
    ep_bak = bak_path(a.epack, BAK, create=a.apply)

    tc_cave = build_tc_cave(TC_CAVE_VA)
    assert len(tc_cave) <= TC_CAVE_END - TC_CAVE_VA
    ep_cave = build_ep_cave(EP_CAVE_VA)
    ep_slot_len = EP_CAVE_END - EP_CAVE_VA
    ep_padded = ep_cave + b"\x00" * (ep_slot_len - len(ep_cave))

    if a.dis:
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        md = Cs(CS_ARCH_X86, CS_MODE_32)
        print(f"; ---- AoWTCPCK selfdestruct_cost @{TC_CAVE_VA:#x} ({len(tc_cave)} B) ----")
        for ins in md.disasm(tc_cave, TC_CAVE_VA):
            print(f"{ins.address:08X}  {ins.mnemonic:<7} {ins.op_str}")
        print(f"\n; ---- AoWEPACK selfdestruct_guard @{EP_CAVE_VA:#x} ({len(ep_cave)}/{ep_slot_len} B) ----")
        for ins in md.disasm(ep_cave, EP_CAVE_VA):
            print(f"{ins.address:08X}  {ins.mnemonic:<7} {ins.op_str}")

    if a.revert:
        for path, bk in ((a.tcpck, tc_bak), (a.epack, ep_bak)):
            if not os.path.exists(bk):
                sys.exit(f"no backup {bk}")
            shutil.copyfile(bk, path)
            print(f"reverted {path} from {bk}")
        return

    # Validate AoWTCPCK.dll
    tc_data = bytearray(open(a.tcpck, "rb").read())
    tc_secs = parse_secs(tc_data)
    tc_hoff = va2off(tc_secs, TC_BASE, TC_HOOK_VA)
    tc_coff = va2off(tc_secs, TC_BASE, TC_CAVE_VA)
    tc_patch = jmp_bytes(TC_HOOK_VA, TC_CAVE_VA, len(TC_HOOK_OLD))
    tc_got = bytes(tc_data[tc_hoff:tc_hoff + len(TC_HOOK_OLD)])
    tc_already = (tc_got == tc_patch and bytes(tc_data[tc_coff:tc_coff + len(tc_cave)]) == tc_cave)
    if not tc_already:
        assert tc_got == TC_HOOK_OLD, (
            f"AoWTCPCK hook @{TC_HOOK_VA:#x}: expected {TC_HOOK_OLD.hex()}, got {tc_got.hex()}")
        assert not any(tc_data[tc_coff:tc_coff + (TC_CAVE_END - TC_CAVE_VA)]), (
            f"AoWTCPCK cave @{TC_CAVE_VA:#x} not empty")
    check_relocs(tc_data, tc_secs, TC_BASE, [
        (TC_HOOK_VA, len(TC_HOOK_OLD)), (TC_CAVE_VA, TC_CAVE_END - TC_CAVE_VA)])

    # Validate AoWEPACK.dll
    ep_data = bytearray(open(a.epack, "rb").read())
    ep_secs = parse_secs(ep_data)
    ep_hoff = va2off(ep_secs, EP_BASE, EP_HOOK_VA)
    ep_coff = va2off(ep_secs, EP_BASE, EP_CAVE_VA)
    ep_hgot = bytes(ep_data[ep_hoff:ep_hoff + len(EP_HOOK_EXPECTED)])
    assert ep_hgot == EP_HOOK_EXPECTED, (
        f"AoWEPACK hook @{EP_HOOK_VA:#x}: expected {EP_HOOK_EXPECTED.hex()}, got {ep_hgot.hex()}")
    ep_cgot = bytes(ep_data[ep_coff:ep_coff + ep_slot_len])
    ep_already = (ep_cgot == ep_padded)
    if not ep_already:
        assert ep_cgot == EP_CAVE_OLD, (
            f"AoWEPACK cave @{EP_CAVE_VA:#x} bytes do not match expected 1.37.520 Fire Elemental guard")
    check_relocs(ep_data, ep_secs, EP_BASE, [(EP_CAVE_VA, ep_slot_len)])

    if tc_already and ep_already:
        print("already applied to both AoWTCPCK.dll and AoWEPACK.dll")
        return

    print(f"AoWTCPCK hook @{TC_HOOK_VA:#x}: {TC_HOOK_OLD.hex()} -> {tc_patch.hex()}")
    print(f"AoWTCPCK cave @{TC_CAVE_VA:#x}: {len(tc_cave)} B")
    print(f"AoWEPACK cave @{EP_CAVE_VA:#x}: {len(ep_cave)} B (in-place replacement, slot {ep_slot_len} B, <= {MAX_HP_NUM}/{MAX_HP_DEN} HP)")

    if not a.apply:
        print("dry run OK - rerun with --apply")
        return

    if not tc_already:
        shutil.copyfile(a.tcpck, tc_bak)
        print(f"backup -> {tc_bak}")
        tc_data[tc_coff:tc_coff + len(tc_cave)] = tc_cave
        tc_data[tc_hoff:tc_hoff + len(tc_patch)] = tc_patch
        open(a.tcpck, "wb").write(tc_data)
        print(f"APPLIED to {a.tcpck}")

    if not ep_already:
        shutil.copyfile(a.epack, ep_bak)
        print(f"backup -> {ep_bak}")
        ep_data[ep_coff:ep_coff + ep_slot_len] = ep_padded
        open(a.epack, "wb").write(ep_data)
        print(f"APPLIED to {a.epack}")


if __name__ == "__main__":
    main()
