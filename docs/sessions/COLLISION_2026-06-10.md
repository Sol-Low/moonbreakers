# Projectile collision is invisible to the server (s45 finding) — 2026-06-10

**Status: OPEN / DEFERRED.** Root-cause established, fix deferred. This blocks three
related things, so it deserves a real design pass later, not a band-aid.

## The finding
The client **never tells the server when a projectile collides or detonates.** Verified
on hardware (gs_stub log, 2026-06-10):

- A server-spawned `NetPersistentShot` (torpedo pool 4/5, rocket 20/21, etc.) is, on each
  client, a **dumb dead-reckoned object**: the client renders it flying along the velocity
  we sent and runs its own local collision detection **for the explosion FX only**. It does
  **NOT** stop or remove the object on collision — the real server owned that and would have
  sent the destroy. Observed directly: an **armed** torpedo **visibly detonated on the
  carrier (nuke FX) and kept flying.** An **unarmed** one phased straight through.
- The ONLY shot-related client→server signal is replicator **type-4 `[4][shotNid]`**, and it
  arrives at the shot's **LIFETIME EXPIRY**, never at collision:
  - torpedo (`shotLifetime` 20) → `[4]` at ~21 s after spawn
  - rocket (`shotLifetime` 3.5) → `[4]` at ~4 s after spawn
  - confirmed: a torpedo that detonated early on the carrier STILL only sent `[4]` at 21 s.
- So `[4]` == "this shot's life timer ran out, please remove it" — useful as a despawn
  trigger but it is the SAME timing as a plain lifetime timer. It cannot give collision-time
  despawn. (Ships also send `[4][shipNid]`, nid < 1000 — do NOT relay those as destroys.)

Net: **the server cannot learn the collision moment from the network.** Our whole combat
layer (`Track A`) is *hitscan-at-fire*: at the instant of firing we ray-test the shot's
straight path against **enemy ship positions only** and apply damage immediately. There is
no projectile simulation and no model of the static geometry (carriers, asteroids).

## Why this matters beyond the lingering nuke
Same root gap is almost certainly behind two other wants:
1. **Collision damage** — the server can't detect torpedo↔carrier, torpedo↔asteroid, or
   even late (post-fire, moved-target) ship collisions, because it doesn't simulate flight
   or own the geometry. All "hits" are decided at fire time vs current enemy-ship spheres.
2. **Attacking the carriers** — there is no server-side carrier HP / carrier collision at
   all. A torpedo can't damage a carrier because the server never sees it arrive.

So "make torpedoes despawn at impact", "torpedoes damage the carrier", and "collision
damage in general" are **one problem**: the server needs a model of where things are and
when a projectile reaches them.

## Resolution options (pick later)
1. **Server-side collision geometry.** Server ray-casts each shot's straight path at fire
   time against KNOWN geometry: the 2 carriers (fixed `GOV_CARRIER_POS`/`PIRATE_CARRIER_POS`,
   large radius) + enemy ships (have this) + optionally the asteroid field (deterministic
   seed — would need to store the generated positions + per-spec radii). Despawn at the
   computed impact ETA (= dist/speed); apply carrier/ship damage there too. Contained and
   testable; carriers/ships are low-risk. The 200 small asteroids are the imperfect part
   (sphere approximation → occasional early/late despawn) → gate asteroids behind a toggle.
   This also delivers carrier damage for free.
2. **Patch the client** so a shot removes itself on its OWN collision (the detection that
   already plays the explosion). "Correct" fix — perfect timing + FX, handles everything.
   Needs RE of the `NetPersistentShot` collision/detonation handler + a binary patch
   (likely an isServer-gated removal path). Higher uncertainty.
3. **Shorten lifetime.** Just cap `shotLifetime` low so the husk cleans up soon after a
   typical detonation. Trivial; downside: a true miss vanishes in open space early.

Leaning option 1 (it solves despawn + carrier damage + collision damage together), starting
with carriers + ships and asteroids as a toggle.

## Where the current code stands (s45, uncommitted)
`gs_stub.py` now has, as a reasonable holding state (NOT the final fix):
- `_live_shots` / `_destroy_shot` + a `[4][shotNid]` handler → despawns shots on the client's
  lifetime-expiry report (== old lifetime timer, just cleaner) with a fallback `DESTROY_SHOTS_TTL`
  timer. Diagnostic log prints the `[4]` arrival delta (this is what revealed the finding).
- Arming-aware secondary DAMAGE: a torpedo that reaches the target inside `armingTime*speed`
  (unarmed) deals no damage (`_combat_nearest_hit`). Worth keeping regardless.
- The earlier s45 server-side impact-ETA despawn + the s41–s43 rocket-"tracer" stand-in were
  removed (dead ends).
