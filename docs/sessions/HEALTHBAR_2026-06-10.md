# HUD health bar — investigation (s46 → s58) — 2026-06-10 .. 2026-09-09

**Status: ★★★ CONFIRMED ON HARDWARE (s58, 2026-09-09) for PLAYER ships** — own dashboard
damage bar AND the enemy HealthBar under other ships both move with server HP, via the real
wire, no binary patch. User: "Holy moly its working for players". **Open: TURRET health bars
don't move** (notes at the end of this section). Everything below s58 is the history of
looking in the wrong place; keep it for the offset facts.

### s58 result + next steps (written at session end, uncommitted on master)
- Working: hits drop the victim's bar and the bar the shooter sees; regen behaviour not
  explicitly reported yet (watch: after `regenDelay` the bar should climb at `regenRate`; if
  the client's bar climbs but gs_stub's HP doesn't, `MB_HEALTH_REGEN` mirroring is off by
  timing — compare `[combat] hp=` log vs the bar).
- TODO commit: `gs_stub.py`, `run_game.sh`, `wdbg/patch_url_permanent.py`, docs, new
  `wdbg/cmds_hp3d8.txt`. Suggested msg: `feat(health): HUD health bars via Ship dirty 0x80`.
- **TURRETS (open):** turret HP is server-owned in `_turret_hp` and `_hit_turret` only sends
  op0 (FX) + op1 (death); nothing replicates the value. Static facts so far:
  - Server-side `Turret::takeDamage FUN_0056ade0`: `mHealth` = **turret+0xe0**
    (`local_14[0x38]`), `mHealth == mHealth` NaN assert turret.cpp:0x1e4.
  - `Turret::Deserialize FUN_0056a970` dirty bits: `&1` f32 → **turret+0xf8**, `&2` pos →
    +0x158, `&4` orient → +0x10c, `&8` byte → +0x170, `&0x10` target nid → +0x14c.
  - Turret ctor `FUN_0056a070` @line "…+0xf8 = *(turretSpec(+0x11c) + 4)" — +0xf8 is
    initialised from turret-spec field +4. If spec+4 is the turret's maxHealth, then
    **dirty 0x1 is the turret health wire** (same pattern as the ship: server mHealth at one
    offset, replicated copy at another that the HUD reads), and +0xe0 is the server-only
    accumulator.
  - Next steps, in order: (1) `ghidra decompile` the turret spec loader (find who stores
    turretSpec+4; string "maxHealth" refs are 0x4eac89 = ship loader and **0x4fc9fc /
    FUN_004fc9d0 → FUN_00505b50** — that second one is probably the turret/other spec
    loader, check it); (2) find the HUD reader: `ghidra find bytes f8000000` hits inside
    `FUN_0041dbc0` / the marker loop (0x41fd67, 0x420a75…) — see which one indexes a Turret
    (Targetable, not Collidable+0x80 like ships); (3) cheapest test: in `_hit_turret` send
    `vle(1)+vle(tnid)+bytes([0x01])+struct.pack("<f", hp)` to all (gate on a new
    `MB_TURRET_HEALTH_SYNC` flag) and watch the turret bar. Bars for `indestructible`
    turrets should stay full (don't send). Send only via `_broadcast_all` (turrets are
    shared objects; every synced client has the CREATE).

## s58 (2026-09-09) — the health field is `ship+0x3d8`, the wire is Ship dirty 0x80

The s46 "offset trap" was the trap: `ship+0x3d8` was labelled AFTERBURNER FUEL because gs_stub
sent `afterBurnerTankSize` (30) in config float `0x42c` and the ctor copies 0x42c into 0x3d8.
The regen block in the tick then looked like an AB refill. It was health all along, with a
30 HP max — which is why the s46 patch's single −22 "cratered the bar": that WAS the health
bar reading 8/30. Static proof chain (ghidra-cli on mb_debug.exe, all decompiles):

1. **Spec loader** `FUN_004e9f10`: shipConfig `+0x88 startingHealth · +0x8c maxHealth ·
   +0x90 regenRate · +0x94 regenDelay · +0x98 heatCapacity · +0x9c coolingFactor` (the string
   pushes at 0x4eac01/0x4eac88/0x4ead0f/... pair with `FSTP [spec+off]`).
2. **Server ship init** `FUN_00532c60` (called from the Ship ctor under `isServer`) fills the
   10 config floats: `0x424 = ctrl+0x88 maxSpeed · 0x428 = ctrl+0x0c abMult · **0x42c =
   config+0x8c maxHealth** · 0x430 = ctrl+0x14 abTank · 0x434 = ctrl+0x18 abRecharge ·
   0x438 gun mult · **0x43c = config+0x90 regenRate** · 0x440/444/448 weapon mults`.
   The ctor (`FUN_0052f840` @0x52fb39) then does `ship+0x3d8 = ship+0x42c`, `ship+0x3dc = 0`.
3. **Server takeDamage** `FUN_00533fd0` = Damageable vtable (0x91e120) slot 2, asserts
   `replicator()->isServer()` ship.cpp:0x565. With `this` = Damageable = ship+0x18 it does
   `this+0x3c0 -= damage` (= **ship+0x3d8**), `this+0x3c4 = 0` (= ship+0x3dc timer), awards
   the attacker (`FUN_00478400`) and calls `FUN_00534230` (op1 death) when `< 0`. Same shape
   as the turret's `FUN_0056ade0` (`mHealth == mHealth` assert, turret+0xe0).
4. **Server dirty mask** (0x536cc5..0x536ce3): `FLD [snapshot+0x4c]; FLD [ship+0x3d8];
   FUCOMPP; ... OR dirty,0x80`. `Ship::Serialize FUN_005331f0` stores `snapshot+0x4c =
   ship+0x3d8`. So **dirty 0x80 == "health changed"** — the wire the 2013 server sent.
5. **Client Deserialize** `FUN_00533380`: `if (dirty & 0x80) ship+0x3d8 = readFloat()`,
   unconditional (not is-local gated), read after the 0x7e block and the 0x1 state byte.
   Health-only update = `[1][nid][80 01][f32]`.
6. **HUD readers**: `FUN_00426f60` = `[ship+0x3d8]`, `FUN_00426f40` = `[ship+0x42c]`,
   `FUN_00426ef0` = their quotient. Callers: the per-frame HUD update `FUN_0041dbc0`
   @0x41df90 (local ship → arg of `FUN_0044a290` → HumanUI+0xec → cockpit damage images)
   and @0x41e48e (remote-ship marker loop → `FUN_004230b0` → `ClientUI::roids::HealthBar`),
   plus the ship tick @0x53208b/0x5320b0/0x5320d2 (low-health smoke amount).
7. **Client regen** (tick `FUN_00531590` @0x5321d5, every flying ship, not server-gated):
   `0x3dc += dt; if (config+0x94 < 0x3dc) 0x3d8 = clamp(0x3d8 + dt*0x43c, 0, 0x42c)`. The
   op3 FX handler `FUN_00534ca0` resets 0x3dc, so the client's regen delay restarts on each
   hit exactly like the server's.

Why every earlier probe missed it: the s57b "50..20000 scan" saw 30.0 at +0x3d8 and skipped it
(gs_stub's own bad config made it look like a fuel tank), +0x70/+0x74 are the Shooter heat
meter, and Patch 6 subtracted op3 damage from +0x74 = heat CAPACITY (shrinking the heat gauge).

**Fix (gs_stub, no exe patch):**
- `_load_ship_cfg`: cfg[2] = `maxHealth`, cfg[6] = `regenRate` (from the ship json config);
  `SHIP_REGEN[id] = (regenRate, regenDelay)`. DEFAULT_CFG updated (500 / 50).
- `repl_update_ship_health(nid, hp)` = `[1][nid][vle 0x80][f32]`.
- `apply_damage` → `_send_health(victim)`: to the victim's own ship nid AND broadcast on
  `rship` to the others, right after the op3 FX (the enemy HealthBar and the dashboard use
  the same field).
- `_health_tick` in the 60 Hz emitter: mirrors the client regen (same rate/delay) and
  re-anchors at `MB_HEALTH_SYNC_HZ` (4) while HP is moving. Gated on `cl.ts0` so no UPDATE
  is sent for a ship a client hasn't been handed the CREATE for. Flags: `MB_HEALTH_SYNC`,
  `MB_HEALTH_REGEN`.
- Patch 6 OFF by default (`MB_HEALTH=0` in run_game.sh + patcher); the bake marker changes
  so the next `run_game.sh` re-bakes a clean exe.

**GUI test:** restart gs_stub, get shot → own dashboard damage bar drops on the hit; the
other player sees the bar under your ship drop; ~regenDelay later it climbs at regenRate.
If nothing moves, `./wdbg/run_wdbg.sh wdbg/cmds_hp3d8.txt` (MB_WAVE=0) reads 0x3d8/0x42c
live and tells whether the wire landed (0x3d8 dropped) or the HUD didn't redraw.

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

---
## s57 (2026-09-07) — THE HEALTH PAIR FOUND: ship+0x70 = current, ship+0x74 = MAX

Static only (objdump on `mb_debug.exe.orig`; `ghidra function disasm` truncates at 10
instructions — use objdump, slice at `VA-0x400c00` for .text).

**The ship owns a Meter sub-object at `ship+0x50`** with `cur` at meter+0x20 and `max` at
meter+0x24 — i.e. **`ship+0x70` = current health, `ship+0x74` = max health**:
- `FUN_00426d50` is the meter's fraction accessor, literally `FLD [this+0x20]; FDIV [this+0x24]`.
- Its ONLY caller is `FUN_0041dbc0` @`0x41dfab`: `ecx = ship+0x50; call FUN_00426d50`, feeding
  the result into the per-ship HUD marker/health widget. `[ebp-0x1c]` there is a Ship —
  confirmed by the ship.cpp call `FUN_00531050` at 0x41dfe7.
- The widget is `ClientUI::roids::HealthBar` (TD `.?AVHealthBar@ClientUI@roids@@` @0x9f76e0,
  COLs 0x9855dc/0x985610/0x985638, vtable **0x8f99e0**, ctor **FUN_004279d0**, created twice in
  `FUN_004214f0`). Note `ship+0x50` is used by exactly one call site in the whole binary — the
  HUD — which is why nothing else pointed at it.

**This explains the s47 null result.** Patch 6 was subtracting from `ship+0x74` = the
DENOMINATOR. `cur/max` with a shrinking max only grows, so the bar stayed pinned full — 28k
op3 via `MB_HB_TEST` moved nothing, exactly as observed. Three "eliminated" fields were really
two wrong ones plus the right pair read backwards: `+0x3d8` (AB fuel) and `+0x3c0` are still
out; `+0x74` is real health data, just the max.

**Patch 6 retargeted to `ship+0x70`** (`wdbg/patch_url_permanent.py`): same detour @0x533b6c,
same 20-byte cave, one displacement byte different — now
`FLD [EAX+0x70]; FSUB [EBP-0x3c]; FSTP [EAX+0x70]`. Cave bytes
`8b45f0 d94070 d86dc4 d95870 c745fc00000000 c3`. New env `MB_HEALTH_OFF` (default `0x70`) makes
the field switchable for A/B tests; `MB_HEALTH=0` still disables the patch.

`run_game.sh` now records the health flags in the bake marker
(`URL|SEND_HZ|COUNTDOWN|HEALTH|HEALTH_OFF`) and passes them to the patcher, so changing either
re-bakes automatically — previously a health change would NOT have triggered a re-bake.

Since gs_stub already sends the real per-hit damage in the DamageInfo (`apply_damage` →
`repl_damage`, both to the victim's own ship nid and to everyone else on the victim's remote
ship nid), this should move both the victim's own HUD and the enemy bar other players see.

NEEDS GUI TEST: shoot someone and watch (a) the victim's own dashboard damage bar, (b) the
health bar over the target ship on the shooter's screen. Caveats: no clamp (cur can go
negative on overkill — the server kills at 0 anyway) and any client-side regen writing the
meter drifts the bar back up between hits; if either bites, go absolute-set (gs_stub sends
remaining HP in a spare DamageInfo field, cave FSTPs it instead of FSUB).

### s57b/c (2026-09-07) — MEASURED: the ship has exactly one health field, and it is +0x74

`ship+0x70` was WRONG (my s57 call). `wdbg/cmds_hpscan.txt` dumped a live flying ship
(base 0x41d5a30, `+0x00 = 0x0091e13c` = the Ship vtable, so genuinely a Ship):
```
ship+0x70 = 0x00000000 =   0.0     <- s57's "current health". A flying ship is not at 0.
ship+0x74 = 0x43fa0000 = 500.0     <- the ONLY health-shaped float in the object
ship+0x78 = 0x43480000 = 200.0
```
The object ends around `+0x460` (past it is freed-heap `0xdddddddd`), and a full scan of
`+0x000..+0x500` finds no other value in the 50..20000 range except `108.0` (maxSpeed) repeated.
So `FUN_00426d50`'s `cur/max` accessor is real but `[ebp-0x1c]` in `FUN_0041dbc0` is NOT a Ship —
the `ship+0x50` sub-object (own vtable @0x91e110) is some other meter whose numerator is 0.
Patch 6 default reverted to `MB_HEALTH_OFF=0x74`; writing into `+0x70` (a live 0.0) was worse
than useless.

**The untested assumption in both s47 and s57: does the detour even execute?** Both null
results came from driving the field *through* the op3 cave. A cave that never runs produces
exactly the same nothing, for any field. `wdbg/cmds_pin74.txt` settles it by writing
`ship+0x74 = 25.0` directly on the ship tick, no patch involved:
- bar drops  -> `+0x74` is the bound field and the DETOUR is what's broken (check the type-3
  branch is actually taken, and that the running exe is the baked one);
- bar stays  -> no Ship field drives the bar; the value is cached in the cockpit/HUD at spawn,
  and the write site to find is the marker path `FUN_0041dbc0` -> `FUN_0044a290`.
That run was started but stopped before reaching free flight — NO RESULT YET. Rerun:
`./wdbg/run_wdbg.sh wdbg/cmds_pin74.txt`, deploy, watch the dashboard.

### s57c RESULT (2026-09-08) — the ENTIRE Ship is eliminated for the dashboard bar

Valid run (`wdbg/cmds_pin74.txt` v2, with `MB_WAVE=0` so the s54 countdown doesn't eat the
frame budget — v1 was void: the pin window ran while the player was still docked):
```
ship+0xf8 = 1 (FLYING) at the dump and all 3 checkpoints
ship+0x74 = 0x41c80000 (25.0) held across all 400 frames — nothing overwrote it
```
`+0x74` pinned at 1/30th of full, on a flying ship, for ~7 s, written DIRECTLY (no patch in the
loop) → **the dashboard damage bar did not move** (user, on screen). With the s57b scan showing
the Ship holds no other health-shaped float and ends at ~+0x460, this rules out the whole
object: **no Ship field drives the dashboard bar.** Patch 6's approach — subtract into a ship
field on op3 — cannot work at ANY offset. That closes the line s46/s47/s57 were all digging in.
The dashboard value must be cached in the cockpit/HumanUI at spawn; the place to look is the
copy `FUN_0044aa40` makes (cockpit `+0x174[12]` → HumanUI `+0xa4[12]`, added as children), not
a ship offset.

### s57d — self-inflicted crash, and what it accidentally proved

`cmds_hudsrc.txt` v1 crashed the client mid-launch (`Debug Assertion Failed: vector erase
iterator outside range`, `vector` line 1200). Cause: the bp at `0x41dfab` fires BEFORE
`add ecx,0x50` executes, so `$ecx` is the OBJECT BASE, not `obj+0x50` — every offset in that
script was 0x50 low, and the pin wrote 0.1 into `ship+0x20` (a live pointer in the Damageable
subobject) 300 times.

The dump it captured first is still useful: `$ecx+0x18 = 0x0091e120` = the **Damageable
vtable**, and Damageable sits at `ship+0x18`, so `$ecx` IS a Ship base. So `FUN_0041dbc0`'s
fraction is `*(ship+0x70) / *(ship+0x74)` after all — but note WHICH ships it runs for: it is
the per-MARKER update (bars drawn over OTHER ships), not the local dashboard. Two separate
problems:
- **marker/enemy bars**: read `ship+0x70 / ship+0x74`; on our clients that is `0.0 / spec-max`,
  a permanently-zero fraction. Drivable — and gs_stub already broadcasts op3 on the victim's
  REMOTE ship to every other client, so the cave could ABSOLUTE-SET that ship's `+0x70` from
  the message (gs_stub sends remaining HP as the damage value; the cave FSTPs instead of FSUBs;
  `+0x74` is already the correct spec max, so the fraction comes out right).
- **own dashboard**: cached HUD value, per s57c. Different hunt.

`cmds_hudsrc.txt` v2 (offsets fixed, pins `ship+0x70 = 300.0`) is written and ready but NOT yet
run — it needs another ship in view (turret/carrier/second client) to watch a marker bar.

### s57e/f (2026-09-08) — ship+0x70/+0x74 are WEAPON HEAT, and the Ship has no health at all

`cmds_hudsrc.txt` v2 pinned `ship+0x70 = 300.0` each frame and read it back a frame later:
```
before:  +0x70 = 0.000   +0x74 = 1000.0   +0x78 = 225.0
ckpt100: +0x70 = 293.156     ckpt200: 292.387     end: 291.409
```
i.e. the client rewrites the field every frame, pulling it ~2.3%/frame toward 0 — so it is a
live client-maintained value, not a replicated one. A write watchpoint (`cmds_watch70.txt`,
read-only) then named the writer outright:
```
Stopped on watchpoint at 0x554d18 ... new value 0
  0 0x554d18  FUN_00554cd0   +0x20 = clamp(+0x20 + delta, 0, +0x24)
  1 0x554a14  FUN_005549e0
  2 0x5326b1  FUN_00531590   Ship_Tick
ECX 0x132295e8 - ship 0x13229598 = 0x50
```
The code is in `roids/shooter.cpp`, so **`ship+0x50` is Ship's `roids::Shooter` BASE subobject**
and `ship+0x70`/`+0x74` are its accumulator/capacity — weapon heat or charge (0 while idle,
capacity 500/750/1000 across three different ships, which is exactly why it looked like health).
`FUN_00426d50`'s cur/max fraction in `FUN_0041dbc0` therefore feeds the **heat gauge**, not any
health bar. (Note on method: RTTI is useless for telling base subobjects from the derived class
here — MSVC base-subobject COLs all name the complete type, `.?AVShip@@` for every one of
ship+0x00/0x14/0x18/0x50. The watchpoint + source-file label is what settled it.)

**Net state of the health hunt after tonight:**
- The Ship object contains NO health field. Scanned `+0x000..+0x500` (object ends ~`+0x460`);
  the only health-shaped floats were the Shooter's, now excluded. Fields ruled out to date:
  `+0x3d8` (AB fuel), `+0x3c0`, `+0x74` + `+0x70` (Shooter), and by extension the whole object.
- Direct pinning proves no ship field drives the dashboard bar (s57c).
- Patch 6 (op3 → subtract into a ship field) cannot work at any offset. It is left in the tree
  at its original `MB_HEALTH_OFF=0x74` default but is now known-inert; disable with `MB_HEALTH=0`.
- REMAINING SEARCH SPACE: health is either on a separate heap object the Ship points at, or the
  client keeps no health state at all and the HUD caches a value the real server used to push.
  Next probe should target the HUD side, not the Ship: watchpoint the 12-image damage array
  (cockpit `+0x174[12]` → HumanUI `+0xa4[12]`, `FUN_0044aa40`) or break `FUN_0044a290` and read
  the args it is handed each frame.

Tooling added tonight (all committed): `cmds_hpscan.txt` (struct map), `cmds_pin74.txt` (direct
field pin, `MB_WAVE=0` required), `cmds_hudsrc.txt` (HUD read bp + pin), `cmds_watch70.txt`
(write watchpoint + backtrace — the technique that actually worked). `gs_stub.py` gained
`MB_WAVE=0` (instant launch; the s54 countdown breaks frame-counted debug scripts) and
`MB_HB_BURST`; `run_game.sh` records `HEALTH|HEALTH_OFF` in the bake marker.

---
## s59 (2026-09-10) — TURRET and CARRIER health wires (static RE; implemented, needs GUI test)

Same shape as the ship (server mHealth lives in the Damageable subobject at `+0x18`, the
HUD reads the object-relative copy, the object's first snapshot field replicates it):

| object  | health field | init                                   | dirty bit / encoding | HUD fraction |
|---------|--------------|----------------------------------------|----------------------|--------------|
| Ship    | `ship+0x3d8` | cfg float `0x42c` (= maxHealth)        | `0x80`, f32          | `FUN_00426ef0` = 0x3d8/0x42c |
| Turret  | `turret+0xf8`| `turretSpec+4` = json `startingHealth` (heavy 10000, hangar 20000; loader `FUN_004ede40`, also byte +8 = `indestructible`) | `0x01`, **f32** (`FUN_00411510`) | `FUN_00427140` = 0xf8 / spec+4 (marker loop, `hud_icon_turret_white.png`) |
| Carrier | `carrier+0xd4`| `carrierSpec+0xc4` = hardcoded const @`0x8f73b8` = **30,000,000** (json has no health) | `0x01`, **zigzag int** (`FUN_00411410`, stored as float(int)) | `FUN_004270c0` = 0xd4 / spec+0xc4 (marker loop, `hud_icon_carrier_white.png`) |

Proof points: `Turret::Serialize FUN_0056a8b0` = `snapshot+8 = [this+0xf8]` (first field);
`Turret::takeDamage FUN_0056ade0` `this`=Damageable(turret+0x18), `+0xe0 -= dmg` = turret+0xf8;
Damageable vtable store `MOV [EDX+0x18],0x925f50` @0x569085. Carrier: `Serialize FUN_0040fdd0`
= `snapshot+8 = [this+0xd4]`; dirty builder @0x40fda2 `FLD [this+0xd4]; call ftol` (integer on
the wire); `Deserialize FUN_0040fe10`: create block `[dirty][zz team][3f pos][4f orient]` then
`if (dirty&1) +0xd4 = (float)readSVLE()`; `takeDamage FUN_00410360` (carrier.cpp:0x17a)
`this`=carrier+0x18, `+0xbc -= dmg`, "!LOC0172:%0% carrier is under attack!" toast; ctor
`MOV [EDX+0x18],0x8f73c0` @0x40ed78; spec ctor `FLD [0x8f73b8]; FSTP [spec+0xc4]` @0x40eba5.
Carrier ops: `clientProcessMessage FUN_0040ffe0` op0 = DamageInfo FX (same wire as ship op3),
op1 = `FUN_00410890` explosion cue + FX.

**gs_stub (s59):**
- `repl_update_turret_health(nid, hp)` = `[1][nid][01][f32]`, sent from `_hit_turret` on the
  SPEC scale (`_turret_wire_hp`: hp/TURRET_HP × spec startingHealth, `TURRET_SPEC_HP` from
  the turret jsons) — gs_stub keeps its 1500 balance scale. Late joiners get damaged turrets'
  current health right after each create. Indestructible (hangar) turrets never send.
- `repl_update_carrier_health(nid, hp)` = `[1][nid][01][zigzag int]`; `CARRIER_MAX_HP` 30e6;
  `_carrier_hp` per carrier nid (`CARRIERS` table). `repl_carrier_damage` (op0 FX) and
  `repl_carrier_death` (op1).
- Carrier Assault damage model (`CARRIER_DAMAGE`, on only when `GAME_MODE==0`): in the
  secondary-fire handler, when no ship is in the ray, `_combat_hit_carrier` slab-tests the
  shot ray against the ENEMY carrier's axis-aligned hull box (half-extents 453/787/192 +
  120 pad) with the arming gate; hit → `_hit_carrier`: HP −= raw spec damage ×
  `CARRIER_DMG_SCALE` (torpedo 2,000,000 → 15 hits), op0 FX + health wire broadcast; at 0 →
  op1 explosion + `_declare_winner(attacker team)` (MCO state 4). Primary fire does not hurt
  carriers (matches the scoring spec: only "torpedo hits carrier").
- Match empty → `_reset_carriers()` (carriers + turrets full, win latch cleared).

**GUI test:** (1) shoot a heavy (hull) turret — the bar under it should drop in 1500-HP
proportion; hangar turrets stay full. (2) In CA, torpedo the enemy carrier from outside the
arming range — the carrier bar should drop ~1/15 per torpedo, "carrier is under attack" may
toast, gs_stub logs `[carrier] ... hit carrier`. 15 torpedoes → explosion + match end.
If the turret bar doesn't move: winedbg-read `turret+0xf8` after a hit (turret nids 700+).

### s59b/c/d (2026-09-10, same session) — carrier damage timing, torpedo despawn, shoot-down
- GUI: turret bars CONFIRMED working. Carrier bar moved, but (a) the Mamba could hurt it and
  (b) damage landed at fire time. Fixes: carrier damage only for weapon specs named
  `torpedo*` (2,000,000 raw; rockets 225 / missiles 325 are excluded outright), and the
  damage is applied on a **server-side ETA timer** (dist to hull box / torpedo speed).
- ★ RE-VERIFIED: the client's `[4][shotNid]` is a LIFETIME-expiry signal only. Three
  torpedoes with ETAs 19.6 / 15.0 / 7.7 s all produced `[4]` exactly 21 s (life+1) after
  launch. A "damage on detonation report" attempt therefore never fired — do not retry it.
- Client gun-hit reports on non-ship objects use the SAME burst wire on the object's nid:
  Carrier `[2][carrierNid][00][burst]` (`Carrier::serverProcessMessage FUN_0040ff50` op0 →
  `FUN_0042fbb0`; seen 35× in the log while strafing the hull — ignored for damage by
  design), NetPersistentShot `[2][shotNid][00][burst]` (`FUN_005587d0` op0 → same handler).
  Shot client ops (`FUN_00558860`): op0 = DamageInfo FX, op1 = `FUN_00558e80` destruction FX.
- gs_stub s59d: `_hit_shot` — shot HP `TORPEDO_HP` (150) drained by reported gun bursts →
  op1 FX broadcast + `[3][nid]` destroy + queued carrier damage cancelled. Torpedoes despawn
  at predicted impact (`SHOT_DESPAWN_AT_ETA`): carrier hits in `_carrier_torpedo_arrives`,
  armed ship hits via a `hitdist/speed` timer. Flags: `MB_SHOT_DESPAWN_AT_ETA`,
  `MB_TORPEDO_SHOOTDOWN`, `MB_TORPEDO_HP`, `MB_CARRIER_HIT_AT_ETA`.
- Not done: torpedo vs ASTEROID despawn (rock field is generated inline per client from a
  seeded RNG with no server-side table of positions/radii — would need the rock list kept +
  radii from the rock specs).
- s59e: despawn-at-ETA gave only a "little poof" — `[3][nid]` alone. Shot op1 =
  `FUN_00558e80` → `FUN_00556170` plays **shotSpec+0x134 = `impactParticleSpec`**
  (nuke_explosion; loader `FUN_004e4fc4` maps it, +0x138 = destructionParticleSpec) + the
  impact sound at shot+0x8c. `_detonate_shot` now sends op1 then destroys 0.5 s later, for
  hull arrivals, armed ship arrivals and shoot-downs alike. GUI: 4 torpedoes hit + despawned
  (28M→22M); 2 "phased through" were fired 303u/429u from the hull box (< 500u arming) —
  the client also treats those as unarmed, consistent with the s45 observation.
- s59f (user feedback): arming is now judged the way the client does it — armed iff
  time-to-hull (distance to the UN-padded hull box / speed) ≥ spec `armingTime`; the 120u pad
  is only detection slop. The old check measured to the padded face, so a launch 300–450u
  from the envelope read "unarmed" while the true impact point was farther. Unarmed
  arrivals now poof + despawn at ETA (`_destroy_shot`) instead of flying on; armed arrivals
  damage + op1 nuke. Limitation stays: no client collision report exists, so the ETA timer
  is the collision stand-in.
- s59g (hangar-bay shots): torpedoes launched INSIDE the hull box (x≈2075 vs hull from
  2047) got t=0 → the ETA timer fired before `_live_shots` registration → "gone before
  reaching" → torpedo flew on. Fixes: (1) live-shot registration moved BEFORE adjudication;
  (2) `_ray_aabb_span` (entry, exit); interior launches detonate when they arm if still
  inside the envelope (`t = max(armDist, 1u)`), else miss. Known limitation: the hull is a
  box (turret envelope 453/787/192), not the collision mesh — bay interiors, side gaps and
  the interior-turret LOS ("shooting through walls") all share that root. Proper fix =
  parse `ship_carrier_collision.papa` (Uber .papa format, PA-community parsers exist) and
  ray-cast the mesh server-side.

---
## s60 (2026-09-10) — REAL carrier collision mesh (.papa) replaces the hull box

- `collision_mesh.py` (new, numpy): parses Uber `.papa` v0.1 collision files and ray-casts
  them. Header: `'apaP'`, u16 minor/major (0,1), u16 counts @0x08 (strings, textures, VBs,
  IBs, materials, meshes, models), i64 offsets @0x18. VB header `i32 fmt, i32 n, i64 size,
  i64 off` (fmt 6 = P3 N3 T3 B3 UV2, 56 B stride, position first); IB `i32 fmt(0=u16), i32 n,
  i64 size, i64 off`; Mesh `i16 vb, i16 ib, i16 ngroups, pad, i64 groupsOff`; group
  `i16 name, i16 mat, i32 first, i32 nprims, u8 type(2=tris)`. Model/binding matrices are
  identity in the collision files. `ship_carrier_collision.papa` = 10476 verts / 8022 tris,
  papa bounds X[-241,227] Y[-533,479] Z[-96,273].
- **World scale = 2.0 exactly.** Fit of the 20 winedbg-measured turret mounts against the
  scaled surface (exact point-triangle distance): mean 0.3u / max 1.3u at 2.00, 6u at 1.95,
  4.4u at 2.05 (and 11–20 mounts end up inside the solid off 2.0). The carrier json has no
  scale key and the carrier spec loader `FUN_004e7ca0` reads none — the 2x is baked in
  client-side. Same factor presumably applies to every model (Mamba collision is ±3×±5 papa
  units).
- Geometry sanity: launch tubes sit in a bay 9u above the floor / 107u below the ceiling,
  open along ±Y; the "hangar" torpedo (world 2081,-234,-34 heading +Y) now meets the bay wall
  at 605u → arms at 5 s → detonates at 6.0 s, exactly what the client showed.
- gs_stub: `_carrier_meshes[nid]` built at import (`CARRIER_MESH_SCALE=2.0`, path from
  `SPECS_DIR/../../ship_carrier_collision.papa`); `_combat_hit_carrier` uses
  `mesh.raycast` (first hull/bay-wall crossing) with the AABB kept as fallback if numpy is
  missing; turret AI adds `mesh.segment_blocked(mount, player, skip_near=40)` after the cone
  gate (`TURRET_LOS_MESH`) so interior/side turrets can't fire through walls. Cost ≈0.4 ms
  per ray (vectorised Möller–Trumbore over 8k tris).
- Not yet: asteroid meshes (`Asteroid01_collision.papa` exists; the rock field needs a
  server-side table first), ship hulls (still a 400u sphere), the other carrier occluding.
- s60b (GUI: "much better on all fronts"): hull turrets widened from an 80° to a 110° (s60c; 90° still missed grazing shots near the hull top/sides)
  half-angle (full hemisphere over the mount) now that the mesh LOS blocks through-hull
  shots; `SHOT_REMOVE_DELAY` 0.5 → 0.1 s (the op1 detonation FX is its own particle system,
  the model can go right away). Hangar turrets keep their 110° cone.
- 2026-09-10 GUI: torpedo SHOOT-DOWN confirmed working by the user (2-player test).
