# Community Fixes — Turn-End Cancel Sound, Tactical AI, Multi-Battle Log, and Wine Display (2026-12)

This note documents five issues investigated against live AoWx `1.37.520` binaries (`1.37.521` release notes did not touch these functions). Four ship as ready-to-apply Python patch scripts following `bakpath.py` conventions (dry-run default, `--apply`, `--revert`, `--dis`, `.reloc` scan, and PIC caves), while the fifth (`aowDPlay.dpl`) is a Delphi source fix.

## Shipped patch scripts

| Script | Target | Hook / Patch VA | Cave VA (size) | Notes |
| --- | --- | --- | --- | --- |
| `patch_cancel_endturn_sound_v1.py` | `AoWx.exe` | `0x4574F8` (13 B) | `.xtut` `0x639D00` (36 B) | Click sound on local turn-end cancel |
| `patch_ai_selfdestruct_v1.py` | `AoWTCPCK.dll` + `AoWEPACK.dll` | `0x416EC3` (14 B); `0x558BC4A0` in place | `0x455100` (43 B); `0x558BC4A0` (122/142 B) | Self-cost + HP guard for non-Bomber units |
| `patch_ai_ranged_danger_v1.py` | `AoWTCPCK.dll` | `0x439E40` (6 B) | `0x455200` (606 B) | Layers on `patch_ai_ranged_obstacles_v1.py` |
| `patch_dcpack_hide_ddraw_win_v1.py` | `Dcpack.dpl` | `0x55104744` (3 B) | none | Keeps `TDDrawFSWinControl` hidden at startup |

All four binaries (`AoWx.exe`, `AoWEPACK.dll`, `AoWTCPCK.dll`, `Dcpack.dpl`) are already included in AoWx release zips. When reverting multiple patches on `AoWTCPCK.dll`, revert `patch_ai_ranged_danger_v1.py` before `patch_ai_selfdestruct_v1.py` (see `full-file-backup-revert-gotcha.md`).

---

## 1. Sound effect when cancelling a turn-end

**Root cause:** `TTBWindow.TurnButtonChange` (`AoWx.exe` `0x4574AC`) handles both mouse clicks on `TurnButton` and the `Ctrl+E` / `Ctrl+Enter` hotkey (`AoWEPACK.dll` cave `0x55860000` from `build_endturn_hotkey_light.py`). Every other toolbar button handler in `TTBWindow` (`0x457318`, `0x457460`, `0x457470`, `0x457480`) calls `PlayBtnSound` (`0x455DFC`), while `TurnButtonChange` does not. Ending a turn still triggers audio through `TEndTurnTE` (`SFX\EVENTS\INFO1.WAV` in simultaneous turns) or turn-end transitions, whereas cancelling an ended turn (`0x4574EC` -> `TAoWHSMap.CancelEndTurn` `0x402594` -> `TEndTurnTE` `emCancelEndTurn` at `0x557474D0`) plays nothing.

**Fix (`patch_cancel_endturn_sound_v1.py`):** This script hooks `0x4574F8` (immediately after `call 0x402594`, with zero `.reloc` overlap; the only reloc in that branch is at `0x4574ED`) to `.xtut` cave `0x639D00` (inside the verified zero run `0x639C5B..0x63A000`). If `CancelEndTurn` returns `al != 0`, the cave calls `PlayBtnSound` (`0x455DFC`) with `dl = BTN_SOUND_ID` (default `0` for `Sfx\Int\Btn1.wav`; `1`/`2`/`3` select `Btn5`/`Btn6`/`Btn3`), then replays the original button-state update and returns. Because it hooks the local UI handler after `CancelEndTurn` succeeds, it covers both the hotkey and mouse clicks without playing sounds when remote players cancel in multiplayer.

---

## 2. Tactical AI Self Destruct scoring and HP guard

**Root cause:** Scanning all 187 unit records in `Release/Unitres.pfs` finds six units with `Self Destruct` (`0x41`):

| Unit | RID | Level | HP | Self Destruct tier | Has `Strike` (`0x15`) |
| --- | --- | --- | --- | --- | --- |
| Goblin Bomber | `0xBA` (186) | 1 | 4 | Base | No |
| Goblin Shaman | `0xB5` (181) | 3 | 4 | Base | Yes |
| Fire Elemental | `0xE2` (226) | 6 | 17 | Base | Yes |
| Fire Sprite | `0xE4` (228) | 5 | 3 | Base | Yes |
| Spirit Puppet | `0x82` (130) | 4 | 3 | Silver | Yes |
| Greater Spirit Puppet | `0xF1` (241) | 5 | 5 | Silver | Yes |

Goblin Bomber is the only unit with `Self Destruct` that lacks `Strike` (`0x15`). Two separate issues caused healthy multi-role units (observed in manual combat with independent Goblin Shamans blowing themselves up on turn 1 at full HP) to suicide instead of fighting or casting:

1. `AoWTCPCK.dll` `0x416EC3` (`TCAI.CheckUnit`) unconditionally zeroes `[ebp-0xA0]` (`theirDV`) whenever ability `0x41` is evaluated, discarding the `self.HP * 100` self-loss written by `TSelfDestructAbility.fcGetDamageValueEx` (`0x55768D8F`).
2. `AoWEPACK.dll` cave `0x558BC4A0` (hooked from `0x55768D08`) hardcodes `rid == 0xE2` (Fire Elemental only) for its HP guard, leaving the other four multi-role units unguarded. Its `curHP * 10 > maxHP * 3` (`<= 30%`) threshold would also block 3-HP units (Fire Sprite and Spirit Puppet) even at 1 HP (`33.3%`).

**Fix (`patch_ai_selfdestruct_v1.py`):**

- In `AoWTCPCK.dll`, the script hooks `0x416EC3` (14 B, zero `.reloc`) to PIC cave `0x455100` (43 B, right after `0x455000` `stale-spell-id-ranged-te`). It calls `self.GetAbilityEnabled(0x15)` (VMT+`0xA8`) and only zeroes `[ebp-0xA0]` when the unit lacks `Strike`. Goblin Bombers stay aggressive with zero self-cost, while multi-role units pay their remaining HP in `tcDVtoDEV`.
- In `AoWEPACK.dll`, the script replaces cave `0x558BC4A0` in place (122 B inside the existing 142 B slot `0x558BC4A0..0x558BC52E`, PIC, zero `.reloc`). It keeps the `TWallUnit` target exemption, replaces `rid == 0xE2` with `caster.GetAbilityEnabled(0x15)` (`TCombatUnit` VMT+`0xA8`), and gates multi-role units at `curHP * 3 > maxHP` (`<= 1/3 HP`). That keeps Fire Elemental at the same `5/17` cutoff, limits Goblin Shaman to `1/4` and Greater Spirit Puppet to `1/5`, and lets 3-HP Fire Sprites and Spirit Puppets use Self Destruct at `1/3` HP.

---

## 3. Tactical AI ranged-obstacles danger check ignoring enemy ranged units

**Root cause:** `patch_ai_ranged_obstacles_v1.py`'s helper `disc` (`AoWTCPCK.dll` `0x439E40`) checks whether an obstructed ranged unit is in mortal danger before forfeiting this turn's shot to walk to a cleaner hex. However, `disc` only sums melee `GetDamage` (VMT+`0x78`) from living enemies within melee reach (`dist <= GetMoves/4 + 1`). Enemy archers, bolt casters, cannons, breath attacks, and custom ranged abilities contribute zero danger, so a ranged unit facing lethal enemy archer fire (observed with an independent Dwarf Bombardier facing Goblin Archers) evaluates `danger = 0`, walks instead of firing, and dies before taking a shot.

Note that `patch_ai_ranged_obstacles_v1.py`'s docstring still lists `CAVE_END = 0x43A400`, which predates `ram_focus` at `0x43A100`. Because `patch_ai_ranged_obstacles_v1.py` is already applied at `0x439E00..0x43A0EF` in live `1.37.520`, updating `disc` in place would overflow into `0x43A100`.

**Fix (`patch_ai_ranged_danger_v1.py`):** This script layers on top of `patch_ai_ranged_obstacles_v1.py`. It detours `disc` at `0x439E40` (6 B, zero `.reloc`) to PIC cave `disc_v2` at `0x455200` (606 B, zone `0x455200..0x455600`), so both callers (`H2 a-found` at `0x43A005` and `H7 else-val` at `0x43A0BC`) pick it up automatically.

For each living non-fled enemy `esi` in `[cai+0x10]`, `disc_v2` runs four steps:

1. It computes `dist = udist(esi, self)` (`0x439E00`).
2. It computes melee threat in `HP * 100` units as `esi.GetDamage() * 100` when `dist <= esi.GetMoves() / 4 + 1`.
3. When `esi` is a `TCombatUnit` with `[esi+0x4C] != 0`, it scans ability IDs `0..255` against `AbilTypes` (`0x467248`, verified bound `[0, 255]`) and `CheckUnit`'s ranged switch table (`0x416DC2`, case 2 = ranged handler, covering vanilla ranged attacks and AoWx custom abilities such as `0xCC` Hurl Skull and `0xCD` Seeker Bolts). For each enabled ranged ability whose range (`GetCombatMode` VMT+`0x84`: `5 -> 12`, `4 -> 8`, else `4`) is `>= dist`, it calls `TAbility.tcGetDamageValue` (VMT+`0xF0`, `edx = enemy`, `ecx = self`), which returns `expected_damage * 100` with `self`'s defence, resistance, immunities, and repeat shots factored in.
4. It adds `max(melee_threat, best_ranged_threat)` to total danger so no enemy is double-counted, and compares `self.GetHitPoints() * 100` against total danger before running the existing `LOWVAL_PCT` / `HOPELESS_PCT` / `DANGER_PCT` logic.

---

## 4. Multi-battle death-buffer overwrite in `aowDPlay.dpl` (source-level fix)

**Observed symptom:** In simultaneous multiplayer (`X/AoWxNet.log`, Day 5), a manual battle against an 8-unit independent army (`Army#257`) only logged 6 dead units in its final `died:` summary.

**Root cause:** `aowDPlay.dpl` hooks `AoWE.TCombat.ObjectDestroyed` (`0x46ACD0 -> 0x469CF0`) and `AoWE.TCombat.Finalize` (`0x46ACE0 -> 0x46A34C`) to track unit deaths and combat stats, but stores them in a single global struct:

- `ds:0x545324`: single active `TCombat*` pointer
- `ds:0x545328`: single flat dead-unit buffer
- `ds:0x545FA8`: dead-unit count

At `0x469D39`–`0x469D4C` inside `0x469CF0`, whenever `ObjectDestroyed` receives a `TCombat*` different from `ds:0x545324`, it switches `ds:0x545324` to the new combat and calls `0x4693BC`, which zeroes `ds:0x545FA8` and clears the previous combat's accumulated deaths. `Finalize` calls `0x4693BC` again at `0x46ABB3`. During simultaneous multiplayer, another player's concurrent quiet battle firing `ObjectDestroyed` on the same machine therefore wipes the local battle's death buffer mid-fight.

**Suggested Delphi fix:** Key the combat tracker and dead-unit buffer by `TCombat*` (or by multi-battle slot index) instead of a single global record, or skip `ObjectDestroyed` / `Finalize` bookkeeping for quiet battles where the local player is not participating.

---

## 5. Linux / Wine black panel in windowed mode and HiDPI scaling

**Root cause of the black panel:** `Dcpack.dpl` `TCustomDisplay.Create` (`0x55104DBD`) constructs `TDDrawFSWinControl` unconditionally at startup, even when the game is configured for Windowed mode (`Display Mode = 0`) or Borderless / Fullscreen (Optimized) mode (`Display Mode = 2`) and renders through GDI (`TWindows16DC`).

`TDDrawFSWinControl.CreateParams` (`0x551048DC`) creates this helper window with `Caption = ""`, `Style = WS_POPUP` (`0x80000000`), `ExStyle = WS_EX_TOPMOST` (`0x08`), and a black brush. `TDDrawFSWinControl.Create` (`0x5510473F..0x55104753`) immediately calls `ShowWindow(Handle, System.CmdShow)`, mapping the topmost black window at startup instead of keeping it hidden. Under Wine on Linux (and when a Windows shortcut launches maximised with `CmdShow = SW_SHOWMAXIMIZED`), the window manager can display that topmost black panel over the game window until focus changes.

`TDDrawFullScrDC.Show` (`0x55107D94`) already calls `SetWindowPos(Handle, HWND_TOPMOST, 0, 0, Width, Height, SWP_SHOWWINDOW)` whenever true exclusive fullscreen is activated, so showing the window during `Create` is not needed.

**Fix (`patch_dcpack_hide_ddraw_win_v1.py`):** This script patches 3 bytes in `Dcpack.dpl` at `0x55104744` (`8B 00 50` -> `6A 00 90`, replacing `mov eax, [eax]; push eax` with `push 0; nop`) so `ShowWindow` receives `SW_HIDE` (`0`) instead of `System.CmdShow`. The `.reloc` entry at `0x55104740` is untouched, `GetHandle` still runs, and the patch coexists cleanly with `build_bfs_mouse_dcpack.py`.

**Additional Linux / Wine notes:**

- **Exclusive fullscreen (`Display Mode = 1`):** `TDDrawFullScrDC` hides application forms (`HideApplicationForms`), which breaks display under Wine. Because Wine's DirectDraw still enumerates 16bpp modes (`640x480x16`, `800x600x16`, `1024x768x16`), a Wine prefix set to Windows 7 (`6.1`) will not trigger `build_setup_fullscreen_optimized.py`'s Windows 8+ (`>= 6.2`) auto-conversion at `0x633980`. Linux/Wine players should use Windowed (`Display Mode = 0`, maximised) or Borderless (`Display Mode = 2`), or a Windows 10 Wine version.
- **DirectDraw override fallback:** If a Wine/compositor setup still interferes via DirectDraw initialisation (`Gfxepack.dpl` `ListDisplayModes`), setting a Wine DLL override `ddraw=""` for `AoWx.exe` keeps GDI Windowed and Borderless modes running without DirectDraw.
- **4K / HiDPI displays:** `AoWx.exe` has no DPI-awareness manifest or built-in integer zoom, so on a 4K display under Wine it opens small in the top-left corner unless Wine scales it. Setting the prefix to 192 DPI (`HKCU\Control Panel\Desktop\LogPixels = 192`) and adding `~ DPIUNAWARE` under `HKCU\Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers` for `AoWx.exe` (plus `AoWSetup.exe` and `AoWDevX.exe`) gives clean 2x scaling.
