#!/usr/bin/env python3
"""PERMANENT static patches for the runnable mb_server.exe (rebuilt from .orig).

This is the single source of truth: it copies mb_debug.exe.orig -> mb_server.exe
and applies every permanent patch. Re-run it any time to regenerate.

Library use (s71, the player launcher): `bake(orig, out, url, send_hz=..., ...)` applies the
same patches to any source/output path and raises PatchError instead of exiting; the CLI
below is a thin env-var wrapper around it and produces identical bytes.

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
Patch 6 (HEALTH): ★OBSOLETE / OFF by default since s58 (2026-09-09). The real health field
                is ship+0x3d8 and the real server drove it with Ship dirty bit 0x80, which
                gs_stub now sends (repl_update_ship_health). This detour subtracted op3 damage
                from ship+0x74 = the Shooter's heat capacity, i.e. it shrank the heat gauge on
                every hit. Kept only for archaeology; MB_HEALTH=1 re-enables it.
                See docs/sessions/HEALTHBAR_2026-06-10.md §s58.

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
(no full re-patch). The old run_game.sh / mb_setip.ps1 relied on this (removed 2026-11-30; the launcher re-bakes).

VA<->file (.text): file = VA - 0x400c00   (.text VA 0x401000 -> file 0x400)
Executable cave: end-of-.text zero padding, VA 0x8f27a1 (file 0x4f1ba1, ~94 bytes free).

Detour site 0x4d456f: 8b4dec 83c110 51  (MOV ECX,[EBP-0x14]; ADD ECX,0x10; PUSH ECX)
"""
import os, struct, sys, tempfile

# Game dir for the CLI (set MB_GAMEDIR; the launcher calls bake() directly).
GD   = os.environ.get("MB_GAMEDIR", "/home/sol/.local/share/Steam/steamapps/common/Moon Breakers")
DEFAULT_URL = "http://localhost:8080/"


class PatchError(Exception):
    """The source exe doesn't carry the expected original bytes (not a pristine mb_debug.exe)."""


TXT_BASE = 0x400c00              # file = VA - TXT_BASE
def f(va): return va - TXT_BASE
# VA<->file (.rdata): file = VA - 0x401400   (.rdata RVA 0x4f3000 -> raw 0x4f1c00).
RDATA_BASE   = 0x401400
def fr(va): return va - RDATA_BASE

SITE_VA = 0x4d456f               # detour origin
RET_VA  = 0x4d4576               # continue here after cave (after original PUSH ECX)
CAVE_VA = 0x8f27a1               # executable cave (end-of-.text padding)
CAVE_PAD = 94                    # usable bytes of end-of-.text padding at CAVE_VA
SITE_OLD = bytes.fromhex("8b4dec83c11051")

# ---- URL storage: a FIXED-WIDTH 32-byte data slot in the cave ----
# The buffer at *(service+0x14) is a heap std::string with cap=31 (32-byte alloc). We
# store the baked URL as a fixed 32-byte, NUL-padded blob at the END of the cave and
# copy it with REP MOVSD (8 dwords) at runtime. Fixed width is deliberate: the cave code
# length is then INDEPENDENT of the URL, so the URL bytes and size immediate live at
# CONSTANT file offsets. That lets a different IP be swapped in by overwriting just those
# bytes — no re-running this whole patcher — which is how the Windows client (mb_setip,
# no Python) re-points itself. The exposed offsets are URLSLOT_FILEOFF / URLSIZE_FILEOFF.
URL_CAP  = 32                                    # fixed slot = 8 dwords (= the 32B alloc)


def _url_cave(url):
    """(cave bytes, URL-slot file offset, size-immediate file offset) for a baked URL."""
    url_size = len(url)
    if url_size > URL_CAP - 1:
        raise ValueError(f"URL too long for cap-31 buffer: {url_size} ({url})")
    url_slot = url.encode("ascii") + b"\x00" * (URL_CAP - url_size)   # 32B, NUL-padded

    # ---- build cave code (fixed length; data blob appended after) ----
    # Preserves EAX/ESI/EDI (downstream of the detour site relies on them); leaves ECX =
    # service+0x10 and re-pushes it = the original `PUSH ECX` the detour replaced.
    code  = b"\x8b\x4d\xec"          # MOV ECX,[EBP-0x14]      ; ECX = service
    code += b"\x56\x57\x50"          # PUSH ESI; PUSH EDI; PUSH EAX
    code += b"\x8b\x79\x14"          # MOV EDI,[ECX+0x14]      ; EDI = *(service+0x14) = dst heap buf
    esi_imm_off = len(code) + 1      # offset of the imm32 inside "MOV ESI,imm32"
    code += b"\xbe" + b"\x00\x00\x00\x00"                   # MOV ESI, <data_va>  (patched below)
    urlsize_code_off = len(code) + 3 # offset of the imm32 inside "MOV [ECX+0x24],imm32"
    code += b"\xc7\x41\x24" + struct.pack("<I", url_size)  # MOV [ECX+0x24], size
    code += b"\x51"                  # PUSH ECX                ; save service base (REP clobbers ECX)
    code += b"\xb9" + struct.pack("<I", URL_CAP // 4)       # MOV ECX, 8
    code += b"\xf3\xa5"              # REP MOVSD               ; copy 8 dwords data_va -> heap buf
    code += b"\x59"                  # POP ECX                 ; ECX = service base
    code += b"\x58\x5f\x5e"          # POP EAX; POP EDI; POP ESI
    code += b"\x83\xc1\x10"          # ADD ECX,0x10            ; ECX = service+0x10 (original arg)
    code += b"\x51"                  # PUSH ECX                ; the original combiner base arg
    jmp_back_src = CAVE_VA + len(code) + 5
    code += b"\xe9" + struct.pack("<I", (RET_VA - jmp_back_src) & 0xFFFFFFFF)  # JMP back to RET_VA

    data_va = CAVE_VA + len(code)                    # URL blob sits right after the code
    code = code[:esi_imm_off] + struct.pack("<I", data_va) + code[esi_imm_off + 4:]
    return code + url_slot, f(data_va), f(CAVE_VA) + urlsize_code_off


# Constant file offsets of the swappable fields (once used by build_lan_client.sh / mb_setip, removed 2026-11-30) — the same
# for every URL because the slot is fixed-width.
_, URLSLOT_FILEOFF, URLSIZE_FILEOFF = _url_cave(DEFAULT_URL)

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
# ★s54: now CONDITIONAL. The overlay was only "broken/stuck" because gs_stub never set the
# player launch-time (player+0x50, Player wire dirty 0x40). With the wave-countdown driver in
# gs_stub (player+0x50 = clock + secs-to-wave), the overlay shows a REAL "Launching in N".
# So default = countdown ON = DON'T suppress. Set MB_LAUNCH_COUNTDOWN=0 to restore the suppress
# (e.g. if gs_stub isn't driving the countdown -> avoids a stuck "Launching in 0").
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
SENDRATE_VA  = 0x91cd7c
SENDRATE_OLD = bytes.fromhex("8988883d")             # 0.06667s (~15 Hz), stock value

# ---- Patch 7 (LAUNCH THROW) — shorten the hangar-launch fling distance/time ----
# The per-ship tick FUN_00531590 sets the launch-end time at 0x5316b6:
#   ship+0xfc = 550.0 / (setSpeed(0x424) * mult(0x428) * 0.5) + gametime
# During the LAUNCHING state the ship moves at tube velocity = setSpeed*0x428 (FUN_00531350
# state 3), so launch DURATION = 1100/(setSpeed*0x428) and DISTANCE = velocity*duration =
# 1100 units — i.e. 2x this 550.0 constant, INDEPENDENT of speed or multiplier. Raising the
# afterburner multiplier (0x428 1.0->2.5, the afterburner fix) made the launch cover that same
# 1100 units in 1/2.5 the time -> a hard, far fling ("thrown WAY too far"). Scaling 550 down
# shortens both the throw distance and the launch time proportionally.
# The 0x0091e164 float has a SINGLE code xref (the FLD at 0x5316b6) -> safe to retune in place.
# Default scale 0.5 (throw 1100->550 units); set MB_LAUNCH_SCALE to taste (lower = shorter).
# VA<->file (.rdata): file = VA - 0x401400 (fr()).
LAUNCH_VA    = 0x91e164
LAUNCH_OLD   = struct.pack("<f", 550.0)

# ---- Patch 6 (HEALTH BAR) — drive the HUD health from server HP ----
# ★s57 (2026-09-07): RETARGETED to ship+0x70 after finding the real health pair statically.
# The ship owns a Meter sub-object at **ship+0x50** whose fields are `cur` @meter+0x20 and
# `max` @meter+0x24 — i.e. **ship+0x70 = CURRENT health, ship+0x74 = MAX health**. Proof:
# FUN_00426d50 (the meter's fraction accessor) is literally `FLD [this+0x20]; FDIV [this+0x24]`,
# and its only caller is the per-ship HUD update FUN_0041dbc0 @0x41dfab, which does
# `ecx = ship+0x50; call FUN_00426d50` and feeds the result straight into the marker/health
# widget (`ClientUI::roids::HealthBar`, vtable 0x8f99e0, ctor FUN_004279d0 built in
# FUN_004214f0). `[ebp-0x1c]` there is a Ship — confirmed by the ship.cpp call FUN_00531050
# at 0x41dfe7.
# ⇒ the s47 version of this patch subtracted from the DENOMINATOR (max). That makes cur/max
# grow, so the bar sat pinned at full — which is exactly the s47 hardware result (28k op3 via
# MB_HB_TEST moved nothing). Same detour, same cave, one displacement byte different.
#
# On a pure client nothing writes the meter after spawn (op3's FX handler FUN_00534ca0 is
# FX-only: hit sparks + floating numbers), so the bar is frozen full. We detour the
# NETWORK-ONLY op3 path in Ship::clientProcessMessage (FUN_00533ab0, message type 3): right
# after FUN_0042f330 parses the DamageInfo into [EBP-0x3c] (damage f32 at +0), with `this`
# (Ship) at [EBP-0x10], do  ship->health(+0x70) -= dmg.
# Network-only is deliberate — the FX vtable slot also fires for client-LOCAL collisions the
# server never adjudicates; routing the subtract through clientProcessMessage means only
# gs_stub's op3 moves the bar. BONUS: gs_stub also broadcasts op3 on the victim's REMOTE ship
# to every other client, so the same detour decrements that ship's health on their screens ->
# the enemy-ship health bar follows for free.
#
# Detour mechanics: overwrite the 7-byte `MOV [EBP-4],0` @0x533b6c with `CALL health_cave`
# (5B) + 2 NOP. The cave does the FLD/FSUB/FSTP, re-runs the displaced MOV [EBP-4],0, then
# RET -> 0x533b71 (the two NOPs slide to 0x533b73). FPU stack is balanced (FLD pushes, FSTP
# pops) and no live x87 value crosses the parse-call boundary; the CALL's pushed return addr
# is popped by RET so ESP stays balanced. Cave is the 20B tail of the .text padding, right
# after the URL cave (URL code 42B + 32B slot = 74B; .text padding is 95B -> 21B free).
#
# Caveats (v1, subtract not absolute-set): no clamp — sustained overkill can drive cur below 0
# (server kills the ship at 0 anyway), and any client-side regen writing the meter drifts the
# bar back up between hits. If either bites, switch to absolute-set (gs_stub sends remaining HP
# in a spare DamageInfo field and the cave FSTPs that instead of FSUB).
# MB_HEALTH=0 disables; MB_HEALTH_OFF=0x74 goes back to the old (wrong) field for A/B testing.
HEALTH_DET_VA  = 0x533b6c
HEALTH_DET_OLD = bytes.fromhex("c745fc00000000")          # MOV [EBP-4],0  (7B, displaced)

# ---- Patch 7 (S&D KILL TARGET) — s69 ----
# FUN_00493510 is `MOV EAX,1000; RET`, the Search and Destroy kill target. The HUD team meter
# (FUN_004959e0) divides a team's kills by it, so in this debug build the bar barely moves (5 kills
# = 0.5%). The shipped game used 70 kills (community guide). Its other caller, the win check
# FUN_00493120, only runs on a server — gs_stub's MB_SAD_KILL_LIMIT; keep the two equal.
SAD_KILLS_VA  = 0x493513
SAD_KILLS_OLD = bytes.fromhex("b8e8030000")               # MOV EAX,0x3e8

# ---- Patch 8 (VIEW DISTANCE) — 2026-11-30 ----
# Both 3D cameras are built by the Camera ctor FUN_0040a640(rect, fov, near, far) (far -> cam+0x118,
# used by the projection FUN_0040ace0 -> FUN_007a6fd0): the HUD/game view FUN_0041b0d0 (fov 105) and
# FUN_0052b310 (fov 100), both near 5 and far = the 8000.0 at .rdata 0x8f9730. That constant is
# SHARED with the Broadsides factory (rock placement), so don't edit it: repoint the two camera FLDs
# at another existing read-only constant instead — 15000.0 @0x91c79c / 20000.0 @0x91c798 (both only
# read by the no-camera fallback view FUN_0052c800). Depth step at max range with a 24-bit buffer:
# ~0.8 u at 8 km, ~5 u at 20 km — fine for ships/rocks/carriers.
VIEW_FAR_SITES = (0x41b1b7, 0x52b40d)                   # FLD dword [0x8f9730]
VIEW_FAR_OLD   = bytes.fromhex("d90530978f00")
VIEW_FAR_CONST = {8000: 0x8f9730, 15000: 0x91c79c, 20000: 0x91c798}

# ---- Patch 9 (UI KEEPS FOCUS) — 2026-11-30, GUI-confirmed 2026-12-01 ----
# An unfocused client stops showing HUD event lines / chat. The window's activation event (type 8,
# FUN_004c7830 = its active bool) goes to RoidsGame (FUN_004c67e0: input capture/polling only) and
# to ui::Root (FUN_00577220), which stores it at +0x74 and forwards the event to every widget
# (FUN_00576b60). This keeps the UI tree from ever hearing "deactivated": at 0x577254, if the event
# says inactive, return before storing / logging / forwarding; "activated" runs as before. RoidsGame
# still sees both, so keyboard/mouse/pad capture is released on focus loss as usual. In place:
#   TEST AL,AL ; JZ 0x5772b9 (the epilogue; nothing pushed) ; MOV ECX,[EBP-4] ; MOV [ECX+0x74],AL ; 7x NOP
UI_FOCUS_VA  = 0x577254
UI_FOCUS_OLD = bytes.fromhex("8b4dfc8841748b55fc0fb6427485c07409")
UI_FOCUS_NEW = bytes.fromhex("84c074618b4dfc884174") + b"\x90" * 7

# ---- Patch 10 (CHAT WHILE TYPING / IN MENU) — 2026-12-01, rides the patch-9 option; GUI-confirmed (Esc menu) ----
# Incoming HUD messages (FUN_00421200: chat 0x47a9a7, + 0x46e740 / 0x47ae32) are DROPPED, not
# queued, when the gate HumanUI vtable+0x58 fails: FUN_0044f890 = Esc menu open (+0x234) -> no,
# else base FUN_00421d10 = own chat box open (+0x17c) / ui::Root inactive (+0x74) / local player
# has no ship (+0x94) / a popup showing (+0xd8 list). GUI-confirmed: lines sent while the
# receiver had chat or the Esc menu open never appeared. In place (34 B @0x42123b), call the
# base check directly (skips the menu test) with +0x17c zeroed around it (skips the chat-box
# test); the root / ship / popup tests stay. ESI + EDI are saved by FUN_00421200's prologue.
#   MOV ESI,[EBP-0x10] ; XOR EDI,EDI ; XCHG EDI,[ESI+0x17c] ; MOV ECX,ESI ; CALL 0x421d10
#   MOV [ESI+0x17c],EDI ; TEST AL,AL ; JZ 0x42134d ; NOP NOP           -> falls into 0x42125d
CHAT_GATE_VA  = 0x42123b
CHAT_GATE_OLD = bytes.fromhex("8b45f08b108bf48b4df08b4258ffd03bf4e85fcf45000fb6c885c97505e9f0000000")
CHAT_GATE_NEW = (bytes.fromhex("8b75f0" "31ff" "87be7c010000" "8bce")
                 + b"\xe8" + struct.pack("<i", 0x421d10 - (CHAT_GATE_VA + 18))
                 + bytes.fromhex("89be7c010000" "84c0")
                 + b"\x0f\x84" + struct.pack("<i", 0x42134d - (CHAT_GATE_VA + 32)) + b"\x90\x90")


def build_patches(url=DEFAULT_URL, send_hz=30.0, launch_countdown=True, launch_scale=0.5,
                  health=False, health_off=0x74, sad_kills=70, view_far=20000, ui_keep_focus=True):
    """[(file offset, original bytes, new bytes, description)] for one client build."""
    cave, _, _ = _url_cave(url)
    assert len(cave) <= CAVE_PAD, f"cave {len(cave)}B exceeds the ~{CAVE_PAD}B end-of-.text pad"
    send_hz = float(send_hz)
    if not send_hz > 0:
        raise ValueError(f"send rate must be positive, got {send_hz}")
    sendrate_new = struct.pack("<f", 1.0 / send_hz)
    launch_scale = float(launch_scale)
    launch_new = struct.pack("<f", 550.0 * launch_scale)
    sad_kills = int(sad_kills)
    if not 0 < sad_kills < 2**31:
        raise ValueError("S&D kill target must be a positive int32")
    sad_kills_new = b"\xb8" + struct.pack("<i", sad_kills)   # MOV EAX,SAD_KILLS

    patches = [
        (f(SITE_VA),       SITE_OLD,                        detour,       "detour @0x4d456f -> cave"),
        (f(CAVE_VA),       b"\x00" * len(cave),             cave,         f"cave @0x{CAVE_VA:x} ({len(cave)}B)"),
        (f(ISLOCAL_VA),    ISLOCAL_OLD,                     islocal_new,  "is_local_player @0x411b00 -> (==1)"),
        (fr(SENDRATE_VA),  SENDRATE_OLD,                    sendrate_new, f"state-send period @0x91cd7c -> {send_hz:g} Hz"),
        (fr(LAUNCH_VA),    LAUNCH_OLD,                      launch_new,   f"launch throw const @0x91e164 550 -> {550.0*launch_scale:g} (scale {launch_scale:g})"),
        (f(SAD_KILLS_VA),  SAD_KILLS_OLD,                   sad_kills_new, f"S&D kill target @0x{SAD_KILLS_VA:x} 1000 -> {sad_kills}"),
    ]
    view_far = int(view_far)
    if view_far not in VIEW_FAR_CONST:
        raise ValueError(f"view distance must be one of {sorted(VIEW_FAR_CONST)}, got {view_far}")
    if view_far != 8000:
        far_new = b"\xd9\x05" + struct.pack("<I", VIEW_FAR_CONST[view_far])
        patches += [(f(va), VIEW_FAR_OLD, far_new, f"camera far plane @0x{va:x} 8000 -> {view_far}")
                    for va in VIEW_FAR_SITES]
    if ui_keep_focus:
        assert len(UI_FOCUS_NEW) == len(UI_FOCUS_OLD)
        patches.append((f(UI_FOCUS_VA), UI_FOCUS_OLD, UI_FOCUS_NEW,
                        "ui::Root ignores 'deactivated' (HUD keeps running unfocused)"))
        assert len(CHAT_GATE_NEW) == len(CHAT_GATE_OLD) == 34
        patches.append((f(CHAT_GATE_VA), CHAT_GATE_OLD, CHAT_GATE_NEW,
                        "HUD messages show with the chat box / Esc menu open"))
    if not launch_countdown:
        # Suppress the overlay (old behavior) only when the countdown is explicitly disabled.
        patches.append(
            (f(OVERLAY_VA), OVERLAY_OLD, overlay_new, "suppress 'Launching in 0' overlay @0x44f732"))
    if health:
        health_off = int(health_off)
        if not 0 <= health_off <= 0x7f:
            raise ValueError("health offset must fit a disp8")
        off = bytes([health_off])
        health_cave_va = CAVE_VA + len(cave)                      # 20B tail, right after URL code+slot
        health_cave = (b"\x8b\x45\xf0"                      # MOV EAX,[EBP-0x10]     ; this (Ship)
                       + b"\xd9\x40" + off                  # FLD  dword [EAX+off]   ; meter cur health
                       + b"\xd8\x6d\xc4"                    # FSUB dword [EBP-0x3c]  ; - DamageInfo.damage
                       + b"\xd9\x58" + off                  # FSTP dword [EAX+off]   ; store back
                       + b"\xc7\x45\xfc\x00\x00\x00\x00"    # MOV [EBP-4],0          ; displaced original
                       + b"\xc3")                           # RET -> 0x533b71 (NOP NOP -> 0x533b73)
        health_detour = b"\xe8" + struct.pack("<i", health_cave_va - (HEALTH_DET_VA + 5)) + b"\x90\x90"
        assert len(health_detour) == len(HEALTH_DET_OLD), len(health_detour)
        assert health_cave_va + len(health_cave) <= 0x8f2800, "health cave overflows .text padding"
        patches += [
            (f(health_cave_va), b"\x00" * len(health_cave), health_cave,
             f"health cave @0x{health_cave_va:x} ({len(health_cave)}B)"),
            (f(HEALTH_DET_VA),  HEALTH_DET_OLD,             health_detour,
             f"health: op3 -=dmg into ship+0x{health_off:x} (meter cur -> HUD bars)"),
        ]
    return patches


def bake(orig, out, url=DEFAULT_URL, log=None, **options):
    """Write `out` = `orig` + every patch (options: see build_patches). Verifies each site's
    original bytes first and raises PatchError on a mismatch, leaving `out` untouched; the
    output is written to a temp file and moved into place."""
    patches = build_patches(url, **options)
    with open(orig, "rb") as fh:
        data = bytearray(fh.read())
    for off, old, new, desc in patches:
        cur = bytes(data[off:off + len(old)])
        if cur != old:
            raise PatchError(f"MISMATCH @0x{off:x}: exp {old.hex()} got {cur.hex()}")
        data[off:off + len(new)] = new
        if log:
            log(f"  ok 0x{off:x}: {desc}\n     {old.hex()} -> {new.hex()}")
    fd, tmp = tempfile.mkstemp(prefix=".bake-", suffix=".exe",
                               dir=os.path.dirname(os.path.abspath(out)))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o755)
        os.replace(tmp, out)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return out


def main():
    exe = os.path.join(GD, os.environ.get("MB_PATCH_OUT", "mb_server.exe"))
    orig = os.path.join(GD, "mb_debug.exe.orig")
    url = os.environ.get("MB_PATCH_URL", DEFAULT_URL)
    options = dict(
        send_hz=float(os.environ.get("MB_SEND_HZ", "30")),
        launch_countdown=os.environ.get("MB_LAUNCH_COUNTDOWN", "1") != "0",
        launch_scale=float(os.environ.get("MB_LAUNCH_SCALE", "0.5")),
        health=os.environ.get("MB_HEALTH", "0") != "0",   # s58: OFF (see header)
        health_off=int(os.environ.get("MB_HEALTH_OFF", "0x74"), 0),   # s57c: back to +0x74
        sad_kills=int(os.environ.get("MB_SAD_KILLS", "70")),
        view_far=int(os.environ.get("MB_VIEW_FAR", "20000")),
        ui_keep_focus=os.environ.get("MB_UI_KEEP_FOCUS", "1") != "0",
    )
    if options["launch_countdown"]:
        print("  (MB_LAUNCH_COUNTDOWN on -> overlay NOT suppressed; gs_stub drives player+0x50)")
    cave, _, _ = _url_cave(url)
    print(f"building {exe} from clean .orig")
    print(f"cave len = {len(cave)} bytes @ file 0x{f(CAVE_VA):x}")
    print(f"url slot @ file 0x{URLSLOT_FILEOFF:x} ({URL_CAP}B), size imm @ file 0x{URLSIZE_FILEOFF:x}")
    try:
        bake(orig, exe, url, log=print, **options)
    except PatchError as e:
        print(f"  !! {e} -- ABORT")
        sys.exit(1)
    print(f"done -> {os.path.basename(exe)} @ {url}")

if __name__ == "__main__":
    main()
