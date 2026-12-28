#!/usr/bin/env python3
r"""
Play a UI click sound when cancelling an ended turn (AoWx.exe).

WHY:
  TTBWindow.TurnButtonChange @0x4574AC handles both clicking the End Turn button
  and pressing Ctrl+E / Ctrl+Enter (via AoWEPACK.dll cave 0x55860000 from
  build_endturn_hotkey_light.py). Every other toolbar button handler in TTBWindow
  (0x457318, 0x457460, 0x457470, 0x457480) calls PlayBtnSound @0x455DFC, whereas
  TurnButtonChange does not. Ending a turn still gives audio feedback via
  TEndTurnTE / turn transition, but cancelling an ended turn (branch @0x4574EC ->
  TAoWHSMap.CancelEndTurn @0x402594 -> TEndTurnTE emCancelEndTurn @0x557474D0) is
  completely silent.

PATCH (AoWx.exe; .xtut cave @0x639D00; zero .reloc overlap):
  Hook 0x4574F8 (13 B, immediately after `call 0x402594` TAoWHSMap.CancelEndTurn):
    if al != 0 (cancel succeeded for the local player):
      call PlayBtnSound @0x455DFC with dl = BTN_SOUND_ID (default 0 = Sfx\Int\Btn1.wav)
    replay: xor al, 1; mov edx, [ebx+0x5c]; mov [edx+0x13c], al; pop ebx; ret

  Fires only for the local player when CancelEndTurn succeeds, covers both the
  Ctrl+E / Ctrl+Enter hotkey and mouse clicks on TurnButton, and never fires on
  remote players' cancellations in multiplayer.

Dry-run default; --apply writes (backup AoWx.exe.bak_cancelsnd in <game>\backup\);
--revert restores; --dis prints the assembled cave.
"""
import argparse, os, shutil, struct, sys
from keystone import Ks, KS_ARCH_X86, KS_MODE_32

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bakpath import game_file, bak_path

DEFAULT_EXE = game_file(r"AoWx.exe")
BAK = ".bak_cancelsnd"
BASE = 0x400000

# ---- tunables ----------------------------------------------------------------
# PlayBtnSound @0x455DFC sound selector (dl):
#   0 = Sfx\Int\Btn1.wav (standard toolbar click, used by 234 call sites)
#   1 = Sfx\Int\Btn5.wav
#   2 = Sfx\Int\Btn6.wav
#   3 = Sfx\Int\Btn3.wav
BTN_SOUND_ID = 0

# ---- engine facts (verified on AoWx 1.37.520) --------------------------------
G_GENERAL_PP = 0x45A420          # -> -> TGeneral (passed in eax to PlayBtnSound)
FN_PLAYBTNSND = 0x455DFC         # PlayBtnSound(eax=General, dl=sound_id)
HOOK_VA = 0x4574F8               # TTBWindow.TurnButtonChange cancel tail (after call 0x402594)
HOOK_OLD = bytes.fromhex("34018b535c88823c0100005bc3")
CAVE_VA = 0x639D00               # .xtut section (RWX, verified zero run 0x639C5B..0x63A000)
CAVE_END = 0x639D40

ks = Ks(KS_ARCH_X86, KS_MODE_32)


def asm(src, addr):
    enc, _ = ks.asm(src, addr)
    return bytes(enc)


def build_cave(va):
    return asm(f"""
        test al, al
        jz skip_snd
        push eax
        mov eax, dword ptr [{G_GENERAL_PP:#x}]
        mov eax, dword ptr [eax]
        mov edx, {BTN_SOUND_ID}
        call {FN_PLAYBTNSND:#x}
        pop eax
    skip_snd:
        xor al, 1
        mov edx, dword ptr [ebx + 0x5c]
        mov byte ptr [edx + 0x13c], al
        pop ebx
        ret
    """, va)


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
    ap.add_argument("exe", nargs="?", default=DEFAULT_EXE)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--revert", action="store_true")
    ap.add_argument("--dis", action="store_true")
    a = ap.parse_args()

    exe = a.exe
    bak = bak_path(exe, BAK, create=a.apply)
    cave = build_cave(CAVE_VA)
    assert len(cave) <= CAVE_END - CAVE_VA, f"cave overflow: {len(cave):#x}"

    if a.dis:
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        md = Cs(CS_ARCH_X86, CS_MODE_32)
        print(f"; ---- cancel_endturn_sound @{CAVE_VA:#x} ({len(cave)} B) ----")
        for ins in md.disasm(cave, CAVE_VA):
            print(f"{ins.address:08X}  {ins.mnemonic:<7} {ins.op_str}")

    if a.revert:
        if not os.path.exists(bak):
            sys.exit(f"no backup {bak}")
        shutil.copyfile(bak, exe)
        print(f"reverted {exe} from {bak}")
        return

    data = bytearray(open(exe, "rb").read())
    secs = parse_secs(data)
    hook_off = va2off(secs, HOOK_VA)
    cave_off = va2off(secs, CAVE_VA)

    got = bytes(data[hook_off:hook_off + len(HOOK_OLD)])
    patch = jmp_bytes(HOOK_VA, CAVE_VA, len(HOOK_OLD))
    if got == patch:
        print(f"already applied to {exe}")
        return
    assert got == HOOK_OLD, f"hook @{HOOK_VA:#x}: expected {HOOK_OLD.hex()}, got {got.hex()}"
    assert not any(data[cave_off:cave_off + (CAVE_END - CAVE_VA)]), f"cave @{CAVE_VA:#x} not empty"
    check_relocs(data, secs, [(HOOK_VA, len(HOOK_OLD)), (CAVE_VA, CAVE_END - CAVE_VA)])

    print(f"hook @{HOOK_VA:#x}: {HOOK_OLD.hex()} -> {patch.hex()}")
    print(f"cave @{CAVE_VA:#x}: {len(cave)} B (BTN_SOUND_ID={BTN_SOUND_ID})")

    if not a.apply:
        print("dry run OK - rerun with --apply")
        return

    shutil.copyfile(exe, bak)
    print(f"backup -> {bak}")
    data[cave_off:cave_off + len(cave)] = cave
    data[hook_off:hook_off + len(patch)] = patch
    open(exe, "wb").write(data)
    print(f"APPLIED to {exe}")


if __name__ == "__main__":
    main()
