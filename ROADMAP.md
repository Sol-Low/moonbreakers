# Moon Breakers — LAN Revival Roadmap

Goal: a delisted game (Steam appid 208030) running playable LAN multiplayer **with
persistent accounts and progression** via local stubs (`ubernet_stub.py` :8080/:9091
auth+matchmake+profile+economy, `gs_stub.py` :9090 in-match) against the patched
`mb_server.exe` client. Launch with `./run_server.sh` then `./run_game.sh`.

Status legend: ✅ done · 🔜 next / quick win · ⬜ todo · 🟡 partial/approx · ❓ needs research

---

## ✅ Done
- Client boots to main menu (permanent URL patch in `mb_server.exe`).
- Auth + matchmake + basic profile persistence (settings + no repeating tutorials).
- Single-player flyable: ship spec loads, cockpit/HUD, launch from carrier tube.
- Environment: skybox (+ scene lighting), asteroid field, gov + pirate carriers.
- Evergreen launchers + local config (`run_game.sh`, `run_server.sh`, `moonbreakers.conf`).
- **MP: two clients in one shared match**, on the roster, see each other.
- **MP: remote-ship motion sync** (is_local binary patch + interp timestamp + computed velocity).
- **MP: opposite teams** (gov vs pirate by slot).
- **MP: torpedo replication** (fired torpedoes visible to the other player).

---

# Track A — In-match gameplay (combat)
Turns the tech demo into an actual fight. **v1 works** (s39–s41, 2026-06-08/09,
LAN-verified): damage, death and respawn function, but weapons are rough.
RE detail: `docs/sessions/COMBAT_2026-06-08.md` + `docs/ARCHITECTURE.md` §5.

- ✅ **Server-side hit/damage adjudication (v1).** gs_stub owns HP (from ship spec
  JSONs); damage wire = Ship op3 (DamageInfo), death = Ship op1. Primary fire is
  nid-based (client reports target `[2][rship][01]`); secondary = ray-sphere test
  on the spawned torpedo path. Balance is rough (`COMBAT_*` flags).
- 🟡 **Death + respawn.** Works for the dead player: op1 explosion → Player op3
  (close hangar → spectator) → Player op0 after 4 s (ship-select reopens). BUT the
  corpse lingers for the *other* player — RepObj destroy wire still unsolved
  (shared blocker with projectile despawn + Track C disconnect cleanup).
- 🟡 **Primary fire not replicated.** `[2][nid][01]` is client-predicted hitscan — no
  projectile object — so the other player doesn't see incoming gun fire. ⚠ Tracer
  attempt CRASHED clients: machine-gun pool 0 is a `Simulated` (client-only) shot type;
  server-spawning it trips `shot.cpp:565 isServer` assert. Only `networked` specs
  (rocket 20/21, torpedoes) are server-spawnable; rocket stand-in staged but untested
  (`TRACER_PRIMARY=False`).
- ⬜ **Secondary weapon types — all ships fire the same nuclear torpedo.** gs_stub spawns one
  fixed shot (`SHOT_SPEC_IDX=5`) for every secondary. Ships have distinct secondaries per their
  `weaponSpec` (dumbfire rockets, advanced torpedoes, lock-on missiles…). Map each ship's
  hardpoint/weaponSpec → correct projectile spec + behavior (homing vs dumbfire).
- ⬜ **Projectiles don't despawn on hit/detonate.** Spawned `NetPersistentShot`s are never
  destroyed (no destroy message sent), so torpedoes persist after detonating. Likely also the
  cause of the **torpedo arming sound spazzing out on a 2nd shot** (stale shots never cleaned
  up). Needs the RepObj destroy/teardown wire — shared with Track C disconnect cleanup + death.
- ⬜ **Win/score conditions.** MCO state carries `winner` + match-state enum; track score → end.

# Track B — Accounts, progression & economy (meta-game, mostly UberNet side)
Persistent player identity and the XP / credits / He3 / upgrade loop.

- ✅ **Proper player accounts.** Each login is a distinct account by order (1st→Player1/UberId 1,
  2nd→Player2…), correlated via the SessionTicket echoed as `X-Authorization`. Profiles +
  currency persisted per UberId. *(Future: SteamID-keyed accounts for stable LAN identity.)*
- ✅ **Economy currencies.** Real codes RE'd: `CR` (Cred) + `H3` (He-3) — the old `UN` was never
  read. Per-account, persistent, starting CR 50000 / H3 5000, with `_grant_currency` (earn/spend).
- ⬜ **Match results → rewards.** On match end, `gs_stub` reports outcome/stats → `ubernet_stub`
  awards Cred/He-3/XP via `_grant_currency` and persists. Play/win bonuses are damage-independent;
  kill-based rewards need Track A. Scoring formula in `specs/scoring/*.json`.
- ❓ **Upgrade system — BLOCKED (lost data).** Ships reference upgrade *categories* (common,
  Magazine, missilefuel, Afterburner, FuelRegen, Laserbeam × 5 levels), but the **definitions**
  (effects + CR/H3 costs) were server-provided via TitleData `upgrades_json`, which is **lost**.
  Requires reconstruction: RE the `upgrades_json` parser schema → author definitions → wire
  purchase→ownership→apply-to-stats (`SHIP_CFG`). **Parked** until we choose to invest.
- ⬜ **Unlocks / store.** Ships + items gated by progression. `_CATALOG` / `_INVENTORY` exist as
  static lists; wire purchase (spend currency → grant item) + ownership checks.

# Track C — Match lifecycle & robustness
Make a session survive normal play.

- ⬜ **Disconnect cleanup.** Leaver's remote ship currently freezes in the arena; destroy it.
  ❓ replicator destroy wire format unknown — research the RepObj teardown path (shared with death).
- ⬜ **Match end → return to lobby → rematch** without restarting stubs.
- 🟡 **N-player (>2) support.** Stub mostly parameterized (slots, remote ids, teams);
  verify 3–4 players, tube assignment, team balance.
- ⬜ **Reconnect handling** (client drops and rejoins mid-match).

# Track D — Sync & feel polish
- ✅ **Remote-ship motion sync (position + rotation).** Server-side snapshot interpolation:
  gs_stub buffers the client's ~14Hz state and a 60Hz emitter broadcasts an interpolated
  transform (pos lerp + quat nlerp) rendered `INTERP_DELAY` in the past. Fixes the
  fling/jitter from the client extrapolating forward at spec speed between sparse samples.
  Hardware-verified accurate. Details: `docs/sessions/SYNC_2026-06-06.md`.
- ✅ **Remote-ship freeze SOLVED (s38, winedbg-on-client, LAN-verified).** The recurring
  intermittent "rotation frozen / extremely delayed / drift+snap" (open since s33) was a
  CLOCK-DOMAIN bug: the create packet's movement-block interp scalar `0.0` seeded the remote
  playback clock `ship+0x294` into the wrong domain (0.0 + client wall-clock) → it free-ran
  ~0.47s AHEAD of the sample stream → no future sample → forward dead-reckon. FIX (gs_stub,
  no patch): create interp scalar `0.0`→`-1.0` so the first real update re-seeds the clock
  in-domain; spawn pos/orient still apply. + `MP_INTERP_BUFFER=0.12` (first-emit-only
  sample_t offset) to trail the frontier and absorb TCP-burst jitter. Both ships see each
  other's rotation in near-realtime on hardware. winedbg method/addrs: `wdbg/cmds_clockwatch.txt`
  + `wdbg/cmds_bindwatch.txt`, project memory s38.
- 🔜 **Latency/stutter reduction — LEVER FOUND + PARTLY VALIDATED (s36).** The client's
  state-send PERIOD is `_DAT_0091cd7c` (.rdata @0x91cd7c, stock 0.06667s/15 Hz, single xref in
  `FUN_00531590`'s local-send gate); `patch_url_permanent.py` Patch 4 (`MB_SEND_HZ`) rewrites
  it. HARDWARE RESULT: `MB_SEND_HZ=30` (~24 Hz actual) + s35 gs_stub config tracks pos+rotation
  near AND far (s35 was close-range only), slightly stuttery. The 60 Hz server upsampler is
  REQUIRED (client dead-reckons forward along a frozen facing between ring consumes, so it needs
  a sample every frame). NEXT, one change at a time: `MB_SEND_HZ=60` (denser/more-even source →
  less stutter), then `INTERP_DELAY` 0.15→0.10 for latency. Known-good baseline + disproven
  theories (TCP-bloat, timestamp-crawl, "upsampler optional" — all WRONG): `docs/sessions/SYNC_2026-06-06.md`
  (s36 hardware results).
- 🔜 **Launch-snap fix.** Warm the interp ring with a couple of transform samples at
  remote-ship create time so it doesn't snap right after the launch sequence.
- 🟡 **"Launching in 0…" overlay** — suppressed via binary patch (overlay no longer draws).
  Cleaner fix TBD: let the launch state machine complete naturally (likely create at state 2
  and let the client run 2→3→1 itself, setting ship+0xfc, instead of forcing states) so the
  overlay hides on its own AND the launch sequence feels right. Suspected the forced-state
  sequence in `send_launch_sequence` skips the client's natural launch-completion.

# Track E — Content & LAN deployment
- ✅ **Player 2 on a laptop (real LAN).** Validated on hardware: two machines, both
  joined, behavior matches same-machine play. `./run_server.sh --lan` (auto-detects +
  advertises LAN IP via `MB_SERVER_IP`); `./build_lan_client.sh [ip]` bakes the server
  IP into `mb_lan.exe` + `mb_lan.bat` (URL is a hardcoded literal, not argv). Stubs bind
  `0.0.0.0`; all client DLLs incl. debug CRT ship in the depot. **Must open ufw ports
  8080 (login) AND 9090/9091 (match) for the LAN subnet.** See README "LAN play".
- ⬜ **Carrier turrets missing.** Carriers should have defensive turrets. The carrier spec has
  `turret` bones (and Beacon/hangar bones), s17. Spawn turret objects on each carrier (and later
  wire them into combat). *(Issue: "missing turrets on the carriers".)*
- ⬜ **Target dummies** for solo combat testing (paused — needs mouse, not RDP).
- ⬜ **Maps / game modes.** Currently fixed. Real maps are procedural server recipes
  (`FUN_0045ccf0`: broken-moon / rock-field / broadsides); reproduce in the stub.
- ⬜ **Ship variety pass.** Confirm all 18 ships load + per-ship stats (mostly done s10).

---

## Known technical anchors
- Patches in `wdbg/patch_url_permanent.py` (rebuilds `mb_server.exe` from `.orig`: URL +
  is_local normalize). VA→file `.text`: `file = VA - 0x400c00`.
- Ship submsg dispatcher `FUN_005339f0`: sub0 state (`FUN_00533c10`), sub1 primary
  (`FUN_0042fbb0`), sub2 shot-event (`FUN_00535a90`).
- Per-ship tick `FUN_00531590` → `FUN_00531350` integrator; remote/local gate = `ship+0x110`
  (= owner `+0x4a`); motion via interp ring + `0x294` dead-reckon buffer.
- Teams: `carrier_idx → world+0xf8[idx]`. Net ids: self 1/5, remote players 2000+slot,
  remote ships 2100+slot, shots 1000+slot*100.
- Economy/account hooks (`ubernet_stub.py`): `_VIRTUAL_CURRENCY`, `_INVENTORY`, `_CATALOG`,
  Profile `CustomizationData` JSON store (`ubernet_profile.json`), `UserTitleData` (stats, empty).
- Detailed session history in project memory (`project_moonbreakers.md`, s1–s26).
