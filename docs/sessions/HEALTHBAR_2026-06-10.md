# HUD health bar — investigation (s46, WIP) — 2026-06-10

**Status: PATCH STAGED (2026-06-14, s47) — awaiting hardware confirmation.** The first attempt
(s46, below) hit the wrong field and was reverted. The redo is now implemented as **Patch 6**
in `wdbg/patch_url_permanent.py` and deploys on next `run_game.sh` (bake marker invalidated).

## s47 implementation (2026-06-14)
- **Where:** detour the NETWORK-ONLY op3 path — `Ship::clientProcessMessage` `FUN_00533ab0`,
  message type 3, at `0x533b6c` (the `MOV [EBP-4],0` after `FUN_0042f330` parses DamageInfo).
  This is the right site per the s46 notes: the FX handler `FUN_00534ca0` is the SHARED vtable
  slot (fires for client-local collisions too) — routing through `clientProcessMessage` means
  only gs_stub's op3 moves the bar.
- **What:** 20-byte cave (tail of the `.text` padding @ `0x8f27eb`, the 21 B left after the URL
  cave) does `FLD [this+0x74]; FSUB [DamageInfo+0]; FSTP [this+0x74]` then the displaced
  `MOV [EBP-4],0; RET`. `this`(Ship)=`[EBP-0x10]`, DamageInfo=`[EBP-0x3c]`, damage f32 at +0.
  So: `ship->health(+0x74) -= per-hit damage`, network-driven only.
- **Confirmed statically:** patch_url_permanent.py dry-run matched the pristine `.orig` detour
  bytes (`c745fc00000000`) and the cave region was all-zero; CALL target resolves to `0x8f27eb`;
  FPU + ESP balanced (FLD/FSTP pair, CALL/RET pair). Live binary == `mb_debug.exe` layout
  (mb_server.exe is rebuilt from `mb_debug.exe.orig`), so these debug-binary addresses are live.
- **Bonus (enemy bar):** gs_stub broadcasts op3 on the victim's REMOTE ship to other clients, so
  the same detour decrements that ship's +0x74 on their screens → the `ClientUI::roids::HealthBar`
  enemy indicator should follow with no extra work.
- **Open risk (still needs the user on hardware):**
  1. Does the dashboard actually render from `+0x74`? Run **`wdbg/cmds_dashtest.txt`** — it pins
     `+0x74`=100.0 in flight for ~90 frames; if the bar drops to ~1/5 and holds, confirmed.
  2. **Regen drift** — client regen also writes +0x74, so the bar climbs back between hits
     (gs_stub doesn't model regen). If that masks the effect, go to absolute-set: gs_stub sends
     remaining HP in a spare DamageInfo field and the patch does `FSTP` of that instead of FSUB.
  Disable the patch any time with `MB_HEALTH=0` (env read in patch_url_permanent.py).

## s47 HARDWARE RESULT (2026-06-14) — `ship+0x74` is NOT the dashboard field
Tested live with two clients + a gs_stub diagnostic (`MB_HB_TEST=1`, `HEALTHBAR_TEST` in
gs_stub.py): on every hit, gs_stub fires a 40×30 op3 burst at the victim's OWN ship (no HP
change, victim invincible) → the client patch should subtract ~1200 from `ship+0x74`, far
beating any regen. **Result: the dashboard bar did NOT move** (gs_stub.log shows 705 bursts,
~28k op3, zero send errors). So:
- **Mechanism PROVEN end-to-end:** op3 → `FUN_00533ab0` type-3 → the cave detour runs on the
  victim's own ship (death via op1 in the same switch already worked, so clientProcessMessage
  fires for the owned ship). DamageInfo.damage offset CONFIRMED `+0` by disasm of the ctor
  `FUN_0042f2d0` (`FLD [EBP+0x18]; FSTP [this+0]` — only the damage arg is a float). The patch
  reads the right value and writes a real health field.
- **`ship+0x74` ELIMINATED as the dashboard's bound field.** It IS a damage-responsive health
  (moved under local collision in winedbg, =maxHealth at spawn), but the cockpit
  `hud_dashboard_damage_%0%.png` bar does NOT render from it. Now three fields ruled out:
  `+0x3d8` (AB fuel), `+0x3c0` (old mHealth guess), `+0x74` (logic health).
- **Conclusion:** the dashboard reads a SEPARATE value (likely a HUD/cockpit-cached health or a
  normalized fraction) that, on a pure client, is written once at spawn (full) and never
  updated — so it's frozen. The op3-subtract approach is sound; it just needs to target THAT
  field. NEXT: find the dashboard's bound field — trace the cockpit databinding from
  `FUN_004ec060` (loads the 12 textures) / the cockpit build, or the enemy `HealthBar`
  (`ClientUI::roids::HealthBar`) Update which reads the same canonical health, OR winedbg-break
  in the dashboard draw and read its source. The `MB_HB_TEST` burst harness is the one-shot
  confirm once a candidate offset is in the patch (retarget `health_cave`'s `+0x74`).

## s48 DASHBOARD STRUCTURE MAPPED (2026-06-15, via GhydraMCP / Ghidra 11.4.2 Moonbreakers_1142)
Traced the cockpit/dashboard build to understand why `MB_HB_TEST` (28k op3) didn't move the bar:
- The damage bar is **NOT a `%0%` data-bound element** — it's **12 separate image widgets** pre-loaded
  into a 12-slot array at **`cockpit+0x174 + i*4`** (i=0..11). `%0%` only builds the 12 filenames
  `hud_dashboard_damage_1..12.png` in the build loop. Showing a level = explicit code picking which of
  the 12 widgets is visible.
- **Cockpit object = passive 0x1cc-byte struct, NO vtable.** Factory component keyed by `ShipSpec`
  (registered `FUN_0050b310`→`FUN_005dfef0`): create `FUN_00511660` (`operator_new(0x1cc)`→ctor
  `FUN_0052ef10`), build `FUN_00511760`→**`FUN_004ec060`** (loads HUD textures: dashboard base `+0x164`,
  speed needle `+0x168`, AB needle `+0x16c`, heat `+0x170`, **damage[12] `+0x174`**, missile `+0x1a8`,
  reticle `+0x1c4`), destroy `FUN_00511700`. ctor builds only CComPtr slots — no update method.
- **op3 FX handler `FUN_00534ca0` does NOT touch the damage array** — sets `ship+0x460` (setter
  `FUN_00537180`) + floating numbers (`FUN_004200a0`) + resets `ship+0x3dc`. CONFIRMS the bar is NOT
  op3-driven → why the burst didn't move it. It's selected by **per-frame external code** reading
  health → frame index → show `cockpit+0x174+idx*4`; on a pure client that source is set once at spawn
  (full) and never updated → frozen.
- **STILL OPEN — the selector + its field.** Find it via: (a) where the cockpit ptr is stored on the
  ship + the HUD render that indexes `+0x174`; (b) lead #2 `HealthBar::Update` (RTTI `.?AVHealthBar`
  td@`0x9f76e0`, refs @`0x9855dc/0x985610/0x985638`) — reads target health, may or may not be the same
  field; (c) winedbg HW-bp on a `cockpit+0x174` widget access. `ship+0x460` is a new candidate (op3
  writes it) but burst set it 28k× w/ no bar move → probably not the source.

---
## s46 original investigation (2026-06-10) — kept for the offset facts

**Status: OPEN.** Tried a binary patch, hit the wrong field, reverted. This file has the
hard-won facts so the next attempt doesn't repeat the offset mistakes.

## Goal
The victim's HUD "health bar" never moves when they take damage. Make it reflect the
server-authoritative HP (gs_stub owns HP).

## What the bar actually is
- 12 discrete images selected by a health fraction. Format string (constructed at runtime,
  reached via the manifest/registry — no direct pointer xref):
  **`"hud_dashboard_damage_%0%.png"`** @ VA 0x9153db (`%0%` = the engine's index placeholder).
  Confirmed in the asset manifest: `hud_dashboard_damage_1.png … _12.png`.
- So it's a **data-bound** element, not a code-drawn meter — the engine fills `%0%` from a
  bound value that comes from ship health.

## Why it's stuck (root cause)
Health is **never replicated to the client as a number**. The authoritative HP lives only
in gs_stub (Python). The op3 damage message client handler `FUN_00534ca0` is **FX-only**
(hit sparks + floating damage-number markers via `FUN_004200a0`); it does **not** write any
health field. No Ship::Deserialize dirty bit carries health, and it's not in the state
stream. So on a pure client the health field is set once at spawn and never changes → bar
frozen full. This is the same class of gap as the projectile-collision finding
(COLLISION_2026-06-10.md): the real server wrote these fields in-process; there's no wire.

## THE OFFSET TRAP (this burned two build attempts — read carefully)
Multiple ship objects + multiple base pointers make `+0xNNN` ambiguous:
- **`ship_base + 0x3d8` = AFTERBURNER FUEL** (winedbg `cmds_fuel.txt`; also Ship::Deserialize
  dirty 0x80). NOT health.
- **`ship_base + 0x74` = the damage-responsive HEALTH** (winedbg `cmds_healthwatch3.txt`,
  observed = 500.0 = `0x43fa0000`, watched changing while ramming an asteroid + firing a
  torpedo). This is the strongest empirical lead for "health that responds to damage".
- `ship_base + 0x3c0` was an earlier guess for `mHealth` (COMBAT_2026-06-08.md) — writing it
  did NOT move the bar, so the dashboard does NOT read it.
- In `FUN_00534ca0`, `this` (= `[EBP-0x10]`) is the **Damageable subobject = ship+0x18** (the
  `SUB ECX,0x18` before the is-local call recovers the ship base; the call site in
  `FUN_00533ab0` sets ECX = `[EBP-0x10]+0x18` before invoking the vtable+0xc handler). So a
  naive `[this+0x3c0]` write = `ship+0x18+0x3c0` = **ship+0x3d8 = afterburner fuel**. That is
  exactly what the reverted patch did → one −22 hit "cratered the bar" because it was
  draining the small afterburner tank, and the visible "bar" was the AB gauge, not health.

## Second problem even with the right field
`FUN_00534ca0` is the **shared** Damageable-FX vtable slot (single DATA xref = the ship
vtable @0x91e12c; all calls indirect). It fires for client-LOCAL damage (e.g. collisions)
too, which the server never adjudicates. So ANY `mHealth -= dmg` there desyncs the bar from
the authoritative HP (observed: server HP 3955/4000 while the AB "bar" read ~2/12). The bar
must be driven from the **network-only** path so only gs_stub op3 moves it.

## DamageInfo layout (confirmed, for whatever patch comes next)
Built by `FUN_0042f2d0`; parsed by `FUN_0042f330` (op3 wire = repl_damage):
`DamageInfo+0` = **damage** (f32), `+8` = impact vec3, others = ids. So the per-hit damage is
`*(float*)DamageInfo`.

## Plan for next attempt
1. **winedbg watchpoint** to pin the exact field the dashboard `%0%` index reads AND its
   scale/max (is it `ship+0x74`? a 0–1 fraction? 0–500?). Don't patch until this is certain.
2. Drive it **server-authoritatively**: patch the **network op3 path** (`FUN_00533ab0`
   clientProcessMessage type-3 branch), not the shared FX handler, so local collisions don't
   touch it. Bonus: gs_stub broadcasts op3 to other clients on the victim's *remote* ship, so
   subtracting there also updates the **enemy-ship health indicator** (a separate ask).
3. Prefer **absolute set** over subtract if the field is a fraction (immune to drift /
   double-calls / the client's local regen, which was observed refilling the value).
4. Cave budget: the only safe .text cave is the URL-cave leftover (~21 B); the two 26 B
   zero-runs at 0x85250c/0x85252c are a DATA table (00/01 bytes), NOT padding — do not use.
   A network-path subtract needs ~23 B → either tighten the URL cave by a couple bytes or add
   a PE section. Also: client-local **health regen** runs and refills the field, so a pure
   subtract drifts from server HP over time → another reason to prefer absolute set.

## Smoke VFX
Low-health smoke is **client-side only** (doesn't replicate to the other player). Replicating
it will need the same remote-state approach as the gun-fire relay (s44) — deferred.

---
## Side note: LAN/VPN play (this session)
Remote client logged in (UberNet :8080) but couldn't join the game server. Cause: the
matchmake response advertised `ServerHostname` = **127.0.0.1** (the default when
`MB_SERVER_IP` is unset), so the remote client dialed *itself* on :9090. Fix: start the
backend with **`./run_server.sh --lan`** (sets `MB_SERVER_IP` to this box's IP, advertised in
the matchmake response). Worked over a VPN that bridges the local subnet (friend reached the
host at its LAN IP 192.168.86.25, same IP they used to log in). Cross-internet (non-bridged)
play is untested — would also need :9090 + :9091 reachable (firewall) and the advertised IP
to be the one the remote actually routes to. `ip route get 1.1.1.1` auto-detect returns the
internet-facing source IP, which is NOT necessarily the VPN IP — set `MB_SERVER_IP` explicitly
for non-bridged VPNs.
