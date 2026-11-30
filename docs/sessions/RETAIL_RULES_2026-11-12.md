# Retail rules RE — trigger, shootable shots, turret targets, bounty, flag carrier, levels (s74)

Static RE of `mb_debug.exe` (ghidra-cli) for the roadmap items that were still guesses. Everything
here is implemented in gs_stub (flags in each section) and **needs a GUI test**; nothing was run
against a client.

## 1. Rocket remote detonation (`useTrigger`)
- Shot spec `useTrigger` → byte `shotSpec+0xa4` (parser `FUN_004e3b10`). Only the rockets set it.
- Client → server: **Player message type 7**, no payload: `[2][playerNid][07]`.
- Server: Player serverProcessMessage `0x479e90` case 7 → `FUN_0047ca90`: resolves `player+0xd8`
  (the player's newest shot — the shot factory stores it there) as a NetPersistentShot; if it is
  not dead and its spec has `useTrigger` → shot `FUN_00558e80`.
- `FUN_00558e80`: only when the shot has armed (`FUN_005596a0`: `shot+0xf0 <= 0`, the arming
  countdown the shot tick `FUN_00557a00` runs down). Server branch: blast `FUN_00556700` at the
  current position, op1 to clients (`FUN_00558d60`), destroy. Client branch: FX only.
- gs_stub: `_trigger_detonate` (`MB_TRIGGER_DETONATE`), `ClientState.last_shot_nid`; the blast is
  the normal `_secondary_resolve` with kind `"trigger"`.

## 2. What guns can shoot down
- Bullet collision `FUN_00556b10`: a bullet that meets a NetPersistentShot whose spec has
  `ignoreBullets` (`shotSpec+0x9b`) passes through. Only the **rockets** set it.
- Shot-vs-shot collision `FUN_00557710`: a shot with `ignoreMissiles` (`+0x9a`) ignores other
  persistent shots; the hit only counts once the shot has armed.
- Shot takeDamage `FUN_00558960` (server only): no health — **any** damage sends the op0 hit FX and
  destroys the shot. If `shotSpec+0x99` is set (spec key `awardsTorpedoKill`) and the instigator is not the owner → `FUN_00478b60`: `player+0x80`++ (torpedo
  kills) and the line `!LOC0106:%0% has taken out a torpedo!`.
- So: torpedoes and tracking missiles die to one bullet; rockets cannot be shot at all.
- gs_stub: `_hit_shot` ignores `ignore_bullets` shots, `MB_TORPEDO_HP` default 0 (one hit),
  torpedo-kill credit for torpedoes only. Still plays the op1 detonation FX rather than op0.

## 3. Turret AI (turret tick `FUN_005693c0`, server branch)
- Retarget when the timer `turret+0x174` passes 1.5 s; the timer restarts at `rand()/32767` s.
- Range = weapon `desiredSpeed × shotLifetime × weapon mult` (`FUN_005709d0`) → 2500 u for the MG
  turrets, 600 u for the hangar beams.
- Candidates = the world's Targetables (`FUN_00559df0`) whose team differs. Ships, turrets and
  NetPersistentShots all register as Targetables (unregister `FUN_00560a20` is called from the
  Ship, Turret and shot destructors). The **nearest** one inside the range wins, if a ray from the
  barrel reaches it first (`FUN_00470de0`). Aim leads by distance / shot speed.
- The barrel turns at the spec `rotationRate`; the fire flag `+0x170` is set once the barrel is
  within `DAT_00925f90` of the aim direction.
- There is no priority list. The guide's "rockets > players > torpedoes" is what "nearest" looks
  like in play: a rocket fired ahead is the closest target, and it is bullet-proof (§2), so it
  soaks up the fire while torpedoes behind it get through.
- gs_stub: turrets take the nearest of enemy ships and live secondaries (`MB_TURRET_TARGET_SHOTS`);
  their simulated rounds destroy torpedoes / missiles and pass through rockets.

## 4. Bounty
- `FUN_0052ac80(spec, lifeScore)`: highest `highValueTargetList` tier with `xpThreshold × xpBase
  <= lifeScore` → `xpBounty × xpBase` (= `match_stats.bounty`).
- `FUN_0047c620` (after every scoring event): life score = client Score (`FUN_0047b220`) −
  `player+0xa8` (score when the life began); result → `player+0xa4`. On a change with a bounty
  set: `!LOC0188:A %1%CR bounty has been placed on %0%!` (was 0) or `!LOC0189:%0%'s bounty has
  been raised to %1%CR!`.
- `FUN_00478600` (kill): kills++; if the victim carried a flag → `FUN_00478f20`; if the victim has
  a bounty → killer `+0xac` += it and `!LOC0228:%0% has collected %1%'s %2%CR bounty!`.
- Replication — Player dirty mask (server builder `FUN_0047ce50`, Deserialize `0x479c50`; the mask
  and the values are plain varints):

  | bit | field | meaning |
  |---|---|---|
  | 0x01 | +0x48 | bool |
  | 0x02 | +0x4c | carrier (team) index |
  | 0x04 | +0x70.. | stats block (12 varints) |
  | 0x08 | +0xb0 | varint |
  | 0x10 | +0x49 | bool (Ready) |
  | 0x20 | +0xb4 | varint |
  | 0x40 | +0x50 | f32 launch countdown |
  | 0x80 | +0xa4 | **bounty on this player** |
  | 0x100 | +0xac | **bounties collected** |
  | 0x200 | +0xd0 | **has the flag** (bool) |
- Event lines: server `FUN_0046e0a0` = MCO op1 with a localized format string and its arguments;
  the client (`FUN_00421370`) substitutes `%0% %1% …`. So the "scoreboard text" message decoded in
  s52 is the generic event feed — gs_stub can send any retail `!LOCnnnn:` line (`repl_mco_toast`).
- gs_stub: `_update_bounty` from `_broadcast_scoreboard`, `repl_player_bounty` /
  `repl_player_bounty_collected`, the three lines above.

## 5. Flag carrier
- `player+0xd0` (dirty 0x200) = carrying a flag. Ship max-speed getter `FUN_005364d0`: with the
  flag, `maxSpeed − (maxSpeed − 80) × 0.8` = `80 + 0.2 × (maxSpeed − 80)` (constants
  `DAT_0090db18` = 80.0, `DAT_008f9868` = 0.8). It feeds the ship tick and integrator
  (`FUN_00531590`, `FUN_00531350`), i.e. the client slows itself — the server only has to say who
  carries. The HUD (`FUN_0041dbc0`) reads the same bit.
- gs_stub: `_flag_tick` diffs the carriers each frame and sends `repl_player_has_flag`.

## 6. Level factories (`FUN_0045ccf0` picks by the level spec's `factory`)
Helpers:
- `FUN_00460b10(count, centre, halfExtents, yawQuat, spin, type)` — rock batch. Each rock: a
  random spec of that `type` (`FUN_00460d30`; rocks/*.json `type`: small 0, medium 1, large 2,
  particles 3), position centre + yaw × (rand ±hx, ±hy, ±hz), random orientation, spin = random
  axis × rand(0, π × spin). `FUN_00460e50` skips a rock that collides with an existing object.
- `FUN_00460660(centre, rIn, rOut, height, count, type, spin)` — ring: one rock every 2π/count at
  rIn + rand(0, rOut − rIn), z ± height/2.
- `FUN_00460290(pos, yawQuat, faction)` — carrier + its turrets. `FUN_0040b6d0(angle)` = quat
  about Z, radians (`DAT_00a039f4` = π/180, `DAT_00a039e8` = 2π).
- `FUN_004608f0(centre, halfExtents, yawQuat)` — removes the rocks inside a box.

| Level | Rocks | Carriers (pos, yaw) |
|---|---|---|
| rock-field `FUN_0045f6e0` | 75 large in ±(4000, 3000, 3000); 200 medium in ±(10000, 4500, 1500), yaw −75 **rad** (no degree conversion), spin 0.02 | (0, 4000, 0) 0°; (0, −4000, 0) 180° |
| broadsides `FUN_0045fb20` | at (±4500, ∓1000, 200): 8 large ±2000³ + 25 medium ±(3000, 3000, 2800); at (±3500, ±2500, −300): 3 large ±(2000, 2000, 3000) + 15 medium ±(3000, 3000, 2000); slab at (0, 0, −200): 200 small ±(8000, 3000, 100) + 200 medium ±(8000, 2500, 100) | (−1500, 2000, 0) 90°; (1500, −2000, 0) 270° |
| broken-moon `FUN_0045ce80` | the moon (default rock spec) at the origin; ring 2500–3000, height 250, 60 medium, spin 0.03; 30 medium ±(2000, 200, 2000) + 10 small ±(2000, 2000, 1000), yaw −55°; 14 clusters at radius ~3000 (list in `level_layout._moon_clusters`), each 1 large + 8 medium + 10 small, yaw −45° | (−2500, 2500, 0) 75°; (2500, −2500, 0) −165°, each after clearing a ±(2500, 3500, 2500) box |

gs_stub (`level_layout.RETAIL_RECIPES`, `MB_RETAIL_LEVELS`): the rock recipes are ported; the
carriers are **not** moved or turned — gs_stub keeps them at (∓2500, 0, 0) with no yaw, because
turret mounts, launch tubes, the hull mesh and the flags all assume that. Each recipe is rotated so
the retail carrier axis lies on X (Broadsides then matches exactly; Rock Field's carriers sit 1500 u
nearer the centre than retail). Broken Moon is stood on edge with the moon 3110 u below the
midpoint so both carriers keep ~4000 u from it.

Open question: the size of rocks in world units. Carriers and turrets render at 2× their .papa
(s60); `ROCK_RADIUS` assumes the same for rocks. But the Broken Moon recipe (a ~1570 u moon mesh,
a ring at 2500–3000, carriers at 3536) only makes sense if the moon is 1×. The port uses the 2×
radius for carrier clearance (safe either way) and 0.35× of it for rock-vs-rock overlap. One look
at Broken Moon in the client settles it.
Checked so far: a Rock's model instance gets the identity matrix (`FUN_0048a130` →
`FUN_004851a0(world, model, &DAT_009f7000, 0)`), the Carrier's gets quat + position
(`FUN_0040f1d0` → `FUN_007a5ec0`) and gs_stub sends a unit quat, and no .papa model matrix carries
a scale — so the 2× is not in either create path. The carrier, ships and turrets are boned models
and the 2× was measured from bone positions; rocks have no bones. That points to rocks at 1×.


## 2026-11-30 — retail carrier placement (`MB_RETAIL_CARRIERS`, off by default)
- `src/carrier_frame.py`: a carrier = position + yaw about Z. Everything carrier-local (turret
  bones + mount quats, launch tubes, Flag_Platform, hull mesh, hull box, launch corridor) goes
  through the frame in gs_stub / level_layout / collision_mesh. With the flag off the output is
  byte-identical to before (golden check of turrets, flags, meshes, all three rock layouts).
- `MB_RETAIL_CARRIERS=1 MB_LEVEL=<rock-field|broadsides|broken-moon>`: carriers placed + turned like
  the retail factory table above (first entry assumed gov), rocks in retail's own coordinates
  (`retail_rock_layout(native=True)`), and the LEVEL IS PINNED for the session (vote still picks
  the mode). Moving carriers on a level swap needs a carrier re-create — not done yet, but SAFE
  (see "level change, retail" below; the old "player+0x48 = carrier pointer" note was wrong).
- Checks: turret mounts sit ≤1.3 u off the turned hull (same fit as unturned); no rock but the
  moon inside a hull/corridor. Broken Moon keeps the moon at the origin, 3536 u from each carrier
  centre, NOT cleared: if it swallows the carriers in game, rocks render at 2×; if it fits between
  them, 1× (and ROCK_RADIUS halves).
- GUI test: does the client accept a turned carrier (create quat) and draw turrets/tubes on it;
  do launches leave along the turned tube; do torpedo hits and turret LOS still line up.

### Level change, retail (mb_debug.exe, verified 2026-11-30)
- Lobby entry FUN_00494710 (phase 2; phase 1 FUN_004946d0 too) calls FUN_004950c0 = server-only
  world clear (asserts isServer): drops the Level (scoped_ptr reset), then destroys every ship
  (FUN_00530f50), carrier (FUN_0040f4b0 → FUN_00410160) and turret (FUN_0056a540). Those go out as
  ordinary replicated destroys while players stay connected.
- Match start FUN_00494790: reset each player (FUN_0047a690), FUN_00495470 builds a NEW Level
  (FUN_0045ccf0 picks the factory by key → fresh carriers/turrets/rocks/skybox, fresh net ids),
  then phase 3.
- Client carrier destroy FUN_004100e0: if registered (carrier+0x90 = world) FUN_00410160 removes it
  from world->carriers and the other world lists (FUN_0042f750), frees its owned parts (+0xbc,
  +0xc4), then deletes. Nothing dangles.
- Player dirty 0x2 → player+0x4c = Team* from the world's team vector (FUN_00412320), which
  persists; player+0x48 is a bool. Players never hold a carrier pointer.
- `carriers.size() >= 2` (FUN_00493120) is the server winner check, skipped when empty.
→ gs_stub can do the same: ships gone (rematch reset already), destroy turrets + carriers, gap,
  create carriers + turrets at the new level's frames with NEW nids (s69/s72 lesson: never
  re-create a nid in the same burst).
