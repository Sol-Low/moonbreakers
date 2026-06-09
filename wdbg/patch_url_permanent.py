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

VA<->file (.text): file = VA - 0x400c00   (.text VA 0x401000 -> file 0x400)
Executable cave: end-of-.text zero padding, VA 0x8f27a1 (file 0x4f1ba1, ~95 bytes free).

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

# Bake URL_STR into the heap buffer (cap=31). Pad with NULs to a dword boundary
# (and ensure at least one trailing NUL terminator), then split into LE dwords.
URL_SIZE = len(URL_STR)
assert URL_SIZE <= 31, f"URL too long for cap-31 heap buffer: {URL_SIZE}"
URL = URL_STR.encode() + b"\x00"                 # NUL terminator
URL += b"\x00" * (-len(URL) % 4)                 # pad up to dword boundary
URL_DW = [struct.unpack_from("<I", URL, i)[0] for i in range(0, len(URL), 4)]

def movmem_eax(disp, imm):
    """MOV dword ptr [EAX+disp], imm32"""
    if disp == 0:
        return b"\xc7\x00" + struct.pack("<I", imm)
    return b"\xc7\x40" + bytes([disp]) + struct.pack("<I", imm)

# ---- build cave code ----
cave  = b"\x8b\x4d\xec"          # MOV ECX,[EBP-0x14]      ; service
cave += b"\x83\xc1\x10"          # ADD ECX,0x10            ; ECX = service+0x10
cave += b"\x50"                  # PUSH EAX
cave += b"\x8b\x41\x04"          # MOV EAX,[ECX+4]         ; EAX = *(service+0x14) = heap buf
for i, dw in enumerate(URL_DW):
    cave += movmem_eax(i*4, dw)  # MOV [EAX + i*4], dword_i
cave += b"\xc7\x41\x14" + struct.pack("<I", URL_SIZE)   # MOV [ECX+0x14],len  ; size = service+0x24
cave += b"\x58"                  # POP EAX
cave += b"\x51"                  # PUSH ECX                ; original combiner base arg
# JMP back to RET_VA
jmp_back_src = CAVE_VA + len(cave) + 5
rel_back = (RET_VA - jmp_back_src) & 0xFFFFFFFF
cave += b"\xe9" + struct.pack("<I", rel_back)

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

PATCHES = [
    (f(SITE_VA),       bytes.fromhex("8b4dec83c11051"), detour,       "detour @0x4d456f -> cave"),
    (f(CAVE_VA),       b"\x00" * len(cave),             cave,         f"cave @0x{CAVE_VA:x} ({len(cave)}B)"),
    (f(ISLOCAL_VA),    ISLOCAL_OLD,                     islocal_new,  "is_local_player @0x411b00 -> (==1)"),
    (f(OVERLAY_VA),    OVERLAY_OLD,                     overlay_new,  "suppress 'Launching in 0' overlay @0x44f732"),
    (fr(SENDRATE_VA),  SENDRATE_OLD,                    sendrate_new, f"state-send period @0x91cd7c -> {SEND_HZ:g} Hz"),
]

def main():
    shutil.copyfile(ORIG, EXE)
    print(f"reset {EXE} from clean .orig")
    print(f"cave len = {len(cave)} bytes @ file 0x{f(CAVE_VA):x}")
    with open(EXE, "r+b") as fh:
        for off, old, new, desc in PATCHES:
            fh.seek(off); cur = fh.read(len(old))
            if cur != old:
                print(f"  !! MISMATCH @0x{off:x}: exp {old.hex()} got {cur.hex()} -- ABORT")
                sys.exit(1)
            fh.seek(off); fh.write(new)
            print(f"  ok 0x{off:x}: {desc}\n     {old.hex()} -> {new.hex()}")
    print("done. mb_server.exe now self-fixes the UberNet URL (no winedbg).")

if __name__ == "__main__":
    main()
