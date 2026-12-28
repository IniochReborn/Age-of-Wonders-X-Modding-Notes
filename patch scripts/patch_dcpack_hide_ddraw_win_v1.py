#!/usr/bin/env python3
r"""
Keep the DirectDraw fullscreen helper window hidden at startup (Dcpack.dpl).

WHY:
  TCustomDisplay.Create (@0x55104DBD) unconditionally constructs a
  TDDrawFSWinControl helper window at startup, even when the game is running in
  Windowed mode (Display Mode = 0) or Borderless / Fullscreen (Optimized) mode
  (Display Mode = 2) and renders via GDI (TWindows16DC).

  TDDrawFSWinControl.CreateParams (@0x551048DC) gives that helper window
  Caption="", Style=WS_POPUP (0x80000000), ExStyle=WS_EX_TOPMOST (0x08), and
  Brush.Color=clBlack. TDDrawFSWinControl.Create (@0x5510473F..0x55104753) then
  immediately calls ShowWindow(Handle, System.CmdShow), showing the topmost black
  window at startup instead of keeping it hidden. Under Wine on Linux (and when a
  shortcut launches maximised with CmdShow=SW_SHOWMAXIMIZED), the window manager
  can map this topmost black window in front of the game window in windowed mode.

  When true exclusive fullscreen is actually activated, TDDrawFullScrDC.Show
  (@0x55107D94) already calls SetWindowPos(Handle, HWND_TOPMOST, 0, 0, W, H,
  SWP_SHOWWINDOW) explicitly, so showing the window in Create is unnecessary.

PATCH (Dcpack.dpl, 3 bytes, zero caves, zero .reloc overlap):
  At 0x55104744 inside DisplayC.TDDrawFSWinControl.Create:
    8B 00 50  (mov eax, [eax]; push eax  -> nCmdShow = System.CmdShow)
  becomes:
    6A 00 90  (push 0; nop               -> nCmdShow = SW_HIDE)

  Leaves the .reloc entry at 0x55104740 untouched, keeps GetHandle creation
  intact, and coexists cleanly with build_bfs_mouse_dcpack.py (0x551051DC /
  0x55103FC0 / 0x55108400). Dcpack.dpl is already shipped in AoWx release zips.

Dry-run default; --apply writes (backup Dcpack.dpl.bak_hideddraw in
<game>\backup\); --revert restores; --dis prints before/after disassembly.
"""
import argparse, os, shutil, struct, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bakpath import game_file, bak_path

DEFAULT_DLL = game_file(r"Dcpack.dpl")
BAK = ".bak_hideddraw"
BASE = 0x55100000

CTX_VA = 0x5510473F
CTX_OLD = bytes.fromhex("a1981211558b00508bc6e88ecfffff50e8e0ccffff")
PATCH_VA = 0x55104744
PATCH_OLD = bytes.fromhex("8b0050")   # mov eax, [eax]; push eax
PATCH_NEW = bytes.fromhex("6a0090")   # push 0 (SW_HIDE); nop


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dll", nargs="?", default=DEFAULT_DLL)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--revert", action="store_true")
    ap.add_argument("--dis", action="store_true")
    a = ap.parse_args()

    dll = a.dll
    bak = bak_path(dll, BAK, create=a.apply)

    if a.dis:
        from capstone import Cs, CS_ARCH_X86, CS_MODE_32
        md = Cs(CS_ARCH_X86, CS_MODE_32)
        ctx_new = CTX_OLD[:5] + PATCH_NEW + CTX_OLD[8:]
        print("; ---- before ----")
        for ins in md.disasm(CTX_OLD, CTX_VA):
            print(f"{ins.address:08X}  {ins.mnemonic:<7} {ins.op_str}")
        print("\n; ---- after ----")
        for ins in md.disasm(ctx_new, CTX_VA):
            print(f"{ins.address:08X}  {ins.mnemonic:<7} {ins.op_str}")

    if a.revert:
        if not os.path.exists(bak):
            sys.exit(f"no backup {bak}")
        shutil.copyfile(bak, dll)
        print(f"reverted {dll} from {bak}")
        return

    data = bytearray(open(dll, "rb").read())
    secs = parse_secs(data)
    ctx_off = va2off(secs, CTX_VA)
    pat_off = va2off(secs, PATCH_VA)

    ctx_new = CTX_OLD[:5] + PATCH_NEW + CTX_OLD[8:]
    got_ctx = bytes(data[ctx_off:ctx_off + len(CTX_OLD)])
    if got_ctx == ctx_new:
        print(f"already applied to {dll}")
        return
    assert got_ctx == CTX_OLD, f"context @{CTX_VA:#x} mismatch: {got_ctx.hex()}"
    check_relocs(data, secs, [(PATCH_VA, len(PATCH_OLD))])

    print(f"patch @{PATCH_VA:#x}: {PATCH_OLD.hex()} -> {PATCH_NEW.hex()} (SW_HIDE)")

    if not a.apply:
        print("dry run OK - rerun with --apply")
        return

    shutil.copyfile(dll, bak)
    print(f"backup -> {bak}")
    data[pat_off:pat_off + len(PATCH_NEW)] = PATCH_NEW
    open(dll, "wb").write(data)
    print(f"APPLIED to {dll}")


if __name__ == "__main__":
    main()
