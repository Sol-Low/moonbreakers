#!/usr/bin/env python3
"""PERMANENT static patches for the runnable mb_server.exe (rebuilt from .orig).

This is the single source of truth: it copies mb_debug.exe.orig -> mb_server.exe
and applies every permanent patch. Re-run it any time to regenerate.

Patch 1 (URL):  make standalone-build's UberNet URL = localhost (no winedbg).
Patch 2 (SYNC): normalize is_local_player (FUN_00411b00) so only +0x4a==1 counts
                as the local player. Replicator-created remote player objects skip
                the C++ ctor, leaving owner+0x4a = 0xCD (debug heap fill), which the
                original byte-return treated as "true" -> remote ships self-simulated
                (constant forward drift, faster than the owner, desync). Returning
                (byte==1) maps 0xCD->0 so remote ships stop self-propelling, while
                the real local player (set to 1 at 0x47a7d6) is unaffected.
Patch 3 (OVERLAY): suppress the stuck "Launching in 0..." HUD overlay.
Patch 4 (SEND RATE): raise the local-ship state-send frequency (_DAT_0091cd7c, the
                send PERIOD, stock 0.06667s/~15 Hz) via MB_SEND_HZ (default 30). This
                is the root latency/smoothness lever for remote-ship sync: a denser
                source stream lets the gs_stub upsampler interpolate over smaller gaps
                so INTERP_DELAY can drop. Pair a higher rate with a lower INTERP_DELAY.

--- Patch 1 (URL) details ---

The standalone service's base-URL std::string lives at service+0x14 (="standalone-build/",
set from the argv positional deep in init). We can't repoint it to a .data cave
(debug CRT _CrtIsValidHeapPointer assertion when freed). Instead we DETOUR the
auth-request builder FUN_004d44b0 at the point it grabs base=service+0x10, and
overwrite the EXISTING heap buffer in place (cap=31 >= 22) -> _Ptr stays a valid
heap pointer, no assertion. Auth is request #1, and service+0x14 is the persistent
service URL, so this one overwrite fixes every later request too.

s43: the URL is stored as a FIXED-WIDTH 32-byte NUL-padded slot at the end of the cave
and copied with REP MOVSD. Fixed width => the cave length (and the file offsets of the
URL bytes URLSLOT_FILEOFF + the size immediate URLSIZE_FILEOFF) are independent of the
URL, so a different server address can be swapped in by overwriting just those bytes
(no full re-patch). run_game.sh (Linux) and mb_setip.ps1 (Windows) both rely on this.

VA<->file (.text): file = VA - 0x400c00   (.text VA 0x401000 -> file 0x400)
Executable cave: end-of-.text zero padding, VA 0x8f27a1 (file 0x4f1ba1, ~94 bytes free).

Detour site 0x4d456f: 8b4dec 83c110 51  (MOV ECX,[EBP-0x14]; ADD ECX,0x10; PUSH ECX)
"""
import shutil, os, struct, sys

GD   = "/home/sol/.local/share/Steam/steamapps/common/Moon Breakers"
# Output exe + baked UberNet URL are overridable so we can build a LAN variant:
#   MB_PATCH_OUT=mb_lan.exe MB_PATCH_URL=http://192.168.86.25:8080/ python3 patch_url_permanent.py
# Defaults reproduce the same-machine mb_server.exe (localhost).
EXE  = os.path.join(GD, os.environ.get("MB_PATCH_OUT", "mb_server.exe"))
ORIG = os.path.join(GD, "mb_debug.exe.orig")
URL_STR = os.environ.get("MB_PATCH_URL", "http://localhost:8080/")

TXT_BASE = 0x400c00              # file = VA - TXT_BASE
def f(va): return va - TXT_BASE

SITE_VA = 0x4d456f               # detour origin
RET_VA  = 0x4d4576               # continue here after cave (after original PUSH ECX)
CAVE_VA = 0x8f27a1               # executable cave (end-of-.text padding)

# ---- URL storage: a FIXED-WIDTH 32-byte data slot in the cave ----
# The buffer at *(service+0x14) is a heap std::string with cap=31 (32-byte alloc). We
# store the baked URL as a fixed 32-byte, NUL-padded blob at the END of the cave and
# copy it with REP MOVSD (8 dwords) at runtime. Fixed width is deliberate: the cave code
# length is then INDEPENDENT of the URL, so the URL bytes and size immediate live at
# CONSTANT file offsets. That lets a different IP be swapped in by overwriting just those
# bytes — no re-running this whole patcher — which is how the Windows client (mb_setip,
# no Python) re-points itself. The exposed offsets are URLSLOT_FILEOFF / URLSIZE_FILEOFF.
URL_CAP  = 32                                    # fixed slot = 8 dwords (= the 32B alloc)
URL_SIZE = len(URL_STR)
assert URL_SIZE <= URL_CAP - 1, f"URL too long for cap-31 buffer: {URL_SIZE}"
url_slot = URL_STR.encode() + b"\x00" * (URL_CAP - URL_SIZE)   # 32B, NUL-padded

# ---- build cave code (fixed length; data blob appended after) ----
# Preserves EAX/ESI/EDI (downstream of the detour site relies on them); leaves ECX =
# service+0x10 and re-pushes it = the original `PUSH ECX` the detour replaced.
code  = b"\x8b\x4d\xec"          # MOV ECX,[EBP-0x14]      ; ECX = service
code += b"\x56\x57\x50"          # PUSH ESI; PUSH EDI; PUSH EAX
code += b"\x8b\x79\x14"          # MOV EDI,[ECX+0x14]      ; EDI = *(service+0x14) = dst heap buf
ESI_IMM_OFF = len(code) + 1      # offset of the imm32 inside "MOV ESI,imm32"
code += b"\xbe" + b"\x00\x00\x00\x00"                   # MOV ESI, <data_va>  (patched below)
URLSIZE_CODE_OFF = len(code) + 3 # offset of the imm32 inside "MOV [ECX+0x24],imm32"
code += b"\xc7\x41\x24" + struct.pack("<I", URL_SIZE)  # MOV [ECX+0x24], size
code += b"\x51"                  # PUSH ECX                ; save service base (REP clobbers ECX)
code += b"\xb9" + struct.pack("<I", URL_CAP // 4)       # MOV ECX, 8
code += b"\xf3\xa5"              # REP MOVSD               ; copy 8 dwords data_va -> heap buf
code += b"\x59"                  # POP ECX                 ; ECX = service base
code += b"\x58\x5f\x5e"          # POP EAX; POP EDI; POP ESI
code += b"\x83\xc1\x10"          # ADD ECX,0x10            ; ECX = service+0x10 (original arg)
code += b"\x51"                  # PUSH ECX                ; the original combiner base arg
jmp_back_src = CAVE_VA + len(code) + 5
code += b"\xe9" + struct.pack("<I", (RET_VA - jmp_back_src) & 0xFFFFFFFF)  # JMP back to RET_VA

DATA_VA = CAVE_VA + len(code)                    # URL blob sits right after the code
code = code[:ESI_IMM_OFF] + struct.pack("<I", DATA_VA) + code[ESI_IMM_OFF + 4:]
cave = code + url_slot

# Constant file offsets of the swappable fields (for build_lan_client.sh / mb_setip):
URLSLOT_FILEOFF = f(DATA_VA)                     # 32-byte NUL-padded URL string
URLSIZE_FILEOFF = f(CAVE_VA) + URLSIZE_CODE_OFF  # 4-byte LE size immediate

# ---- detour at SITE_VA: JMP CAVE_VA + 2 NOP (overwrites 7 bytes) ----
rel_to_cave = (CAVE_VA - (SITE_VA + 5)) & 0xFFFFFFFF
detour = b"\xe9" + struct.pack("<I", rel_to_cave) + b"\x90\x90"
assert len(detour) == 7, len(detour)

# ---- detour at SITE_VA: JMP CAVE_VA + 2 NOP (overwrites 7 bytes) ----
rel_to_cave = (CAVE_VA - (SITE_VA + 5)) & 0xFFFFFFFF
detour = b"\xe9" + struct.pack("<I", rel_to_cave) + b"\x90\x90"
assert len(detour) == 7, len(detour)

# ---- Patch 2 (SYNC): rewrite is_local_player FUN_00411b00 -> return (this->+0x4a == 1) ----
# thiscall, this in ECX, leaf. Original 24-byte body returned the raw byte in AL.
ISLOCAL_VA  = 0x411b00
ISLOCAL_OLD = bytes.fromhex("558bec51c745fccccccccc894dfc8b45fc8a404a8be55dc3")  # 24B
islocal_new = (b"\x8a\x41\x4a"      # MOV AL, [ECX+0x4a]
               b"\x3c\x01"          # CMP AL, 1
               b"\x0f\x94\xc0"      # SETE AL          ; 0xCD -> 0, 1 -> 1
               b"\xc3")             # RET
islocal_new += b"\xcc" * (len(ISLOCAL_OLD) - len(islocal_new))  # pad (never executed)
assert len(islocal_new) == len(ISLOCAL_OLD), len(islocal_new)

# ---- Patch 3 (OVERLAY): suppress the stuck "Launching in 0..." HUD overlay ----
# FUN_0044f5b0 draws "LOC0173:Launching in %0%..." when (FUN_00454220()!=0 && local_1d!=0).
# The launch countdown reaches 0 but the overlay never hides (the proper clear is the op3
# close-hangar transition, which also tears down the whole HUD + snaps the camera, so it's
# unusable). Both guard tests already jump to 0x44f84c (past the block) to skip drawing, so
# we turn the first JZ into an unconditional JMP -> the overlay is never drawn.
# Trade-off: no launch countdown text at all (it was broken/stuck anyway).
OVERLAY_VA  = 0x44f732
OVERLAY_OLD = bytes.fromhex("0f8414010000")          # JZ 0x44f84c
# JMP rel32 to same target: 0x44f84c - (0x44f732+5) = 0x115, pad to 6 bytes with NOP
overlay_new = b"\xe9" + struct.pack("<i", 0x44f84c - (OVERLAY_VA + 5)) + b"\x90"
assert len(overlay_new) == len(OVERLAY_OLD), len(overlay_new)

# ---- Patch 4 (SEND RATE): raise the local-ship state-send frequency ----
# In the per-ship tick FUN_00531590, the LOCAL player serializes+sends its own state only
# when worldtime >= ship+0x168, then re-arms: ship+0x168 = worldtime + _DAT_0091cd7c.
# So _DAT_0091cd7c (.rdata @0x91cd7c) IS the state-send PERIOD. Stock = 0.06667s (~15 Hz),
# which is the *source* cadence that floors remote-ship latency/smoothness: between sends the
# receiver only has the forward dead-reckon (FUN_00531350, no rotation) until the next sample,
# and our gs_stub upsampler can only interpolate between these sparse samples. Lowering the
# period -> denser source samples -> the upsampler interpolates over smaller gaps -> INTERP_DELAY
# can drop -> lower perceived latency AND more accurate rotation during turns.
# Single READ xref (the send gate); nothing else depends on it -> safe to retune.
# Bandwidth is trivial on LAN (~50 B/sample * Hz * players). Default 30 Hz (conservative 2x);
# set MB_SEND_HZ=60 to match the stub's 60 Hz emitter exactly.
# VA<->file (.rdata): file = VA - 0x401400   (.rdata RVA 0x4f3000 -> raw 0x4f1c00).
RDATA_BASE   = 0x401400
def fr(va): return va - RDATA_BASE
SEND_HZ      = float(os.environ.get("MB_SEND_HZ", "30"))
SENDRATE_VA  = 0x91cd7c
SENDRATE_OLD = bytes.fromhex("8988883d")             # 0.06667s (~15 Hz), stock value
sendrate_new = struct.pack("<f", 1.0 / SEND_HZ)
assert len(sendrate_new) == len(SENDRATE_OLD)

# ---- Patch 5 (HEALTH BAR) — REVERTED, WIP. See docs/sessions/HEALTHBAR_2026-06-10.md.
# Attempt: overwrite the op3 local-ship damage-INDICATOR call in FUN_00534ca0 with
# `mHealth -= dmg` so the HUD dashboard-damage image (12 "hud_dashboard_damage_%0%.png"
# levels) tracks server HP. PULLED because the offsets here are treacherous and the attempt
# hit the WRONG field: FUN_00534ca0's `this` is the Damageable subobject (ship+0x18), so
# `this+0x3c0` = ship+0x3d8 = AFTERBURNER FUEL (cmds_fuel.txt), not health. A prior winedbg
# session found the damage-responsive health at ship+0x74 (cmds_healthwatch3.txt, =500). Also
# FUN_00534ca0 is the shared damage-FX vtable slot (called for client-LOCAL collision damage
# too, which the server never adjudicates), so any subtract there desyncs the bar from the
# authoritative HP. Re-do needs a winedbg watchpoint to pin the exact field the dashboard
# reads + its scale, then drive it server-authoritatively (network-op3 path only).

PATCHES = [
    (f(SITE_VA),       bytes.fromhex("8b4dec83c11051"), detour,       "detour @0x4d456f -> cave"),
    (f(CAVE_VA),       b"\x00" * len(cave),             cave,         f"cave @0x{CAVE_VA:x} ({len(cave)}B)"),
    (f(ISLOCAL_VA),    ISLOCAL_OLD,                     islocal_new,  "is_local_player @0x411b00 -> (==1)"),
    (f(OVERLAY_VA),    OVERLAY_OLD,                     overlay_new,  "suppress 'Launching in 0' overlay @0x44f732"),
    (fr(SENDRATE_VA),  SENDRATE_OLD,                    sendrate_new, f"state-send period @0x91cd7c -> {SEND_HZ:g} Hz"),
]

def main():
    assert len(cave) <= 94, f"cave {len(cave)}B exceeds the ~94B end-of-.text pad"
    shutil.copyfile(ORIG, EXE)
    print(f"reset {EXE} from clean .orig")
    print(f"cave len = {len(cave)} bytes @ file 0x{f(CAVE_VA):x}")
    print(f"url slot @ file 0x{URLSLOT_FILEOFF:x} ({URL_CAP}B), size imm @ file 0x{URLSIZE_FILEOFF:x}")
    with open(EXE, "r+b") as fh:
        for off, old, new, desc in PATCHES:
            fh.seek(off); cur = fh.read(len(old))
            if cur != old:
                print(f"  !! MISMATCH @0x{off:x}: exp {old.hex()} got {cur.hex()} -- ABORT")
                sys.exit(1)
            fh.seek(off); fh.write(new)
            print(f"  ok 0x{off:x}: {desc}\n     {old.hex()} -> {new.hex()}")
    print(f"done -> {os.path.basename(EXE)} @ {URL_STR}")

if __name__ == "__main__":
    main()
