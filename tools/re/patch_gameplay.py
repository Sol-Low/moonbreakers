#!/usr/bin/env python3
"""Cumulative gameplay patches for mb_server.exe (standalone-build client).

Builds on the permanent URL fix (patch_url_permanent.py) and adds crash-skips
discovered while driving the gs_stub match-entry (the "black screen" whack-a-mole).
Each launch: read the game's own crash handler line in logs/game_perm.log
("uncaught SEH exception at 0xADDR") to find the next domino.

Resets from clean .orig, then applies all patches. VA<->file(.text)=VA-0x400c00.
"""
import shutil, os, sys

GD   = os.environ.get("MB_GAMEDIR") or os.path.expanduser("~/.local/share/Steam/steamapps/common/Moon Breakers")
EXE  = os.path.join(GD, "mb_server.exe")
ORIG = os.path.join(GD, "mb_debug.exe.orig")

# Permanent URL fix (from patch_url_permanent.py — detour + end-of-.text cave).
URL_DETOUR = (0xd396f, bytes.fromhex("8b4dec83c11051"),
              bytes.fromhex("e92de241009090"), "URL detour @0x4d456f")
URL_CAVE = (0x4f1ba1, b"\x00"*65,
            bytes.fromhex("8b4dec83c110508b4104c70068747470c740043a2f2f6c"
                          "c740086f63616cc7400c686f7374c740103a383038c74014"
                          "302f0000c74114160000005851e9941dbeff"),
            "URL cave @0x8f27a1")

# --- gameplay crash skips ---
# (1) "starting ambient sound" FUN_004770b0 derefs *(this+0x4c), null on our
#     replicated objects -> crash @0x4770f1. It has MULTIPLE callers (0x477071
#     skybox path, 0x420435 player/carrier path), so NOP'ing one call isn't enough.
#     It's __thiscall (this in ECX, no stack args) -> make the whole fn a no-op RET.
#     Ambient audio only; visual/state unaffected.
AMBIENT_SKIP = (0x764b0, bytes.fromhex("55"),
                bytes.fromhex("c3"), "FUN_004770b0 ambient-sound -> RET (no-op)")

# (2) HUD/UI draw FUN_0041f3c0 (CMFCRibbonComboBox/CArray) crashes @0x41f941:
#     FUN_00410e10() returns null -> CMP [EAX],0. The HUD needs a collection the
#     stub world/player lacks. __thiscall(this, param2, param3) = 2 stack args
#     (callee-cleaned) -> RET 8 to neuter (skips HUD draw; lets HumanUI transition
#     finish so the match camera can engage).
HUD_SKIP = (0x1e7c0, bytes.fromhex("558bec"),
            bytes.fromhex("c20800"), "FUN_0041f3c0 HUD-draw -> RET 8 (no-op)")

# HUD_SKIP now DISABLED (2026-05-30): the +0x4c collection it crashed on is
# populated once the carrier+player are set up (scoreboard no longer crashes),
# so un-neutering FUN_0041f3c0 should let the ship-select / hangar UI draw.

# (3) FLIGHT-HUD skip — TRIED AND REVERTED (2026-05-30): neutering FUN_0052f840
#     (file 0x12ec40, 558bec->c21000 RET 0x10) does NOT help. That function
#     INITIALIZES the flight screen object at humanui+0x118; skipping it just moves
#     the crash to FUN_00422f90 @0x422fa7 (a +0x118-null accessor). The actual
#     blocker is upstream: the minimal dirty=0 Ship lacks its cockpit sub-object
#     (*(ship+0x5c)) that FUN_0052f840 dereferences. Fix = send a COMPLETE Ship
#     (the dirty-gated Deserialize fields create the sub-objects), not neuter the HUD.
PATCHES = [URL_DETOUR, URL_CAVE, AMBIENT_SKIP]

def main():
    shutil.copyfile(ORIG, EXE)
    print(f"reset {EXE} from clean .orig")
    with open(EXE, "r+b") as fh:
        for off, old, new, desc in PATCHES:
            fh.seek(off); cur = fh.read(len(old))
            if cur != old:
                print(f"  !! MISMATCH @0x{off:x}: exp {old.hex()} got {cur.hex()} -- ABORT"); sys.exit(1)
            fh.seek(off); fh.write(new)
            print(f"  ok 0x{off:x}: {desc}")
    print("done.")

if __name__ == "__main__":
    main()
