# Moon Breakers — LAN Revival Roadmap

Goal: a delisted game (Steam appid 208030) running playable LAN multiplayer **with
persistent accounts and progression** via local stubs (`ubernet_stub.py` :8080/:9091
auth+matchmake+profile+economy, `gs_stub.py` :9090 in-match) against the patched
`mb_server.exe` client. Players run `./mb`, the host `./mb host`
(docs/PLAYING.md, docs/LAUNCHER.md); dev loop: `./mb host --bg` + `./mb play` (+ `--client 2`).

Status legend: ✅ done · 🔜 next / quick win · ⬜ todo · 🟡 partial/approx · ❓ needs research

---

## 🎯 Before inviting players (2026-09-12, audited 2026-11-12)
Agreed once the launcher (s71) worked end to end on one box. ✋ = needs people or hardware — those
are all that is left; everything a dev box can settle is done.

1. ✅ **Merge `launcher` into master** (c69341e). The admin API (s72), the s73 audit and the s74
   retail rules (branch `todo-cleanup`) merged 2026-11-29 after a two-client GUI test; results and
   what is still untested in docs/TEST_NOTES_s73_s74.md.
2. ✅ **Server log growth.** gs_stub logged every sent packet in hex — 0.7–1 GB per server in 18 min.
   Now opt-in (`MB_LOG_PACKETS=1`): an idle server wrote 8.7 KB in 15 s, vs 10 MB with it on.
3. ✅ **Real-game defaults.** CTF ends at 10 captures (`MB_CTF_CAPTURE_LIMIT`); the Server Manager
   starts with target dummies off; turrets engage at their MG round's reach from the weapon spec
   (500 u/s × 5 s = 2500 u, `MB_TURRET_RANGE` — the retail AI's own range rule, s74).
4. ✅ **Player names.** Before launching, the launcher sends the Steam persona (`config/loginusers.vdf`,
   or its Settings override) via `POST /launcher/name`; a name the host set by hand wins.
5. ✋ **Second machine via the launcher** — a Windows PC (native launch and Steam registry detection are
   untested) and another Linux box.
6. ✋ **3–4 player rehearsal.** More than 2 players was never verified (slots, teams, tubes). Play a full
   match → rematch → level rotation (the s69 skybox fix and item 13 need this too).
7. ✋ **Strict login.** With `MB_STRICT_AUTH=0` (default) an unknown session falls back to the last player
   who logged in, so real players could land on each other's accounts. Test `MB_STRICT_AUTH=1` (the
   client's reaction to a 401 is unknown); if it's fine, make it the default.
8. ✅ **Network safety note** — never port-forward; VPN for internet friends (docs/PLAYING.md).
9. ✅ **Player DB backup** on every Server Manager start (`<data>/backups/`, newest 10 kept).
10. 🟡 **Distribution.** ✋ Decide how friends get the code (public repo, or a zip of the launcher files).
    ✅ Servers advertise a minimum launcher version; older launchers warn before playing.
11. ✅ **Player guide** — docs/PLAYING.md.
12. ✅ **Docs cleanup.** README, ROADMAP audit (s73). Docker image builds and runs (2026-11-12: `/ping`
    answers, gs_stub loads the mounted specs; the entrypoint now creates `MB_DATA_DIR` and exits
    non-zero when a stub dies).
13. 🟡 **Found in the s72 GUI test** (not admin-API bugs). All four are fixed and need a GUI re-test:
    - **Asteroids missing after a level swap** (b7f9467). The swap destroyed the old rocks and
      re-created the same nids (200+) in one burst, the s69 black-skybox failure. Rebuilds now
      alternate rock nid bands (200.. / 6000..) and the creates go out `SKYBOX_GAP` after the
      destroys. Repro: `./mb admin match ca next --level broken-moon` then `match ca lobby`.
    - **Asteroids clipping the carrier / launch path** (b7f9467, `level_layout.py`). Every rock now
      keeps its collision radius + 400 u off the carrier hull box and out of the launch corridors
      along the carrier's long axis. Moons that don't fit move outward instead of landing on a
      carrier.
    - **No lobby countdown** (ffedbfb). The panel shows `clock − W+0x138` only when positive, so a
      positive timer hid it. Lobby(2) now carries −(whole seconds left), re-sent every second
      (`lobby_vote.wire_timer`).
    - **Chat notices on one line** (ffedbfb). The lobby chat panel appends into one text buffer, so
      lobby-screen lines are newline-terminated.
    - ✅ Player ↔ player chat works with two clients (2026-11-29). In-match chat is team-only in the
      client; gs_stub relays it to both teams (`MB_CHAT_TEAM_ONLY=1` = retail).
    - ⬜ Level swap (asteroids present, none clipping) and the lobby countdown still need a re-test.
14. ⬜ **Original map layouts, part 2: move the carriers on a level change** (branch `retail-carriers`).
    Part 1 is built but not GUI-tested. `MB_RETAIL_CARRIERS=1` + `MB_LEVEL=<key>` places and turns
    the carriers like the original game (`carrier_frame.py`), but the level stays fixed for the session.
    Retail rebuilds the whole level every match while players stay connected (verified 2026-11-30,
    docs/sessions/RETAIL_RULES_2026-11-12.md "Level change, retail"); players hold their Team, not a
    carrier, so this is safe. Plan:
    - Make the carrier-derived state rebuildable: `GOV_FRAME`/`PIRATE_FRAME`, `CARRIERS`,
      `_carrier_meshes`, `_carrier_hp`, `TURRETS` (+ health, AI state), `FLAGS` are built once at
      import today. One `_build_carrier_world(frames, nid_band)` that returns all of them, swapped
      under `_world_lock`.
    - Carrier + turret nids alternate between two bands (like rocks, `level_layout.other_band`), so a
      new carrier never reuses a nid in the same burst (s69/s72 lesson).
    - In `_world_diff_msgs`, when the level changes: destroy turrets, then carriers (retail order is
      ships → carriers → turrets; ships are already gone after the rematch reset), `SKYBOX_GAP`, then
      create carriers (with `orient=frame.quat`), turrets, flags, rocks (`native=True`).
    - Everything that names `NID_CARRIER`/`NID_CARRIER2` or turret nids directly (join catch-up,
      damage, health sync, win check, admin state) has to read the current band instead.
    - Then drop the level pin in `_apply_vote_to_world` (`and not RETAIL_CARRIERS`).
    - GUI test: Rock Field → Broadsides → Broken Moon rotation with two clients; check turret health
      bars, carrier HP bar, CTF flags and launches after each swap, and a late joiner.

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
- **Launcher + Server Manager** (s71): players run `launcher.py`, the host `server_manager.py`.
- **Admin + monitoring API** (s72, docs/ADMIN_API.md):
  - `/api/v1` analytics: players, match history with real length / level / end reason, leaderboard,
    economy.
  - Admin edits: player data, currency, upgrades, bans.
  - Live match control without restarts: start / end / lobby / next, clock, scores, HP / kill / kick,
    dummies, chat, whitelisted config, in-place restart.
  - Front ends: `mbadmin` CLI and the Server Manager Live match tab.
  - GUI-tested with one client (2026-09-13), all passing:
    - live config change, runtime dummies add / remove all, server chat broadcast;
    - set HP, kill → respawn;
    - CA carrier score, admin match end → results → rematch lobby, match records (admin /
      abandoned / left_early);
    - kick (the reason shows for 2 s), in-place restart (same pid, changed settings kept).
  - ⬜ Server Manager Live match / Live settings tabs with a client in game; two-client checks.

---

# Guide-derived gaps (community player guide, reviewed 2026-06-21, audited 2026-11-12)
A community "how to play" guide for the original game supplies constants and mechanics. Nearly all of
them turned out to be in the game's own spec JSONs (`media/roids/specs/`), which gs_stub now reads —
so the specs, not the guide, are the source of truth.

| Guide figure | Where it comes from | Status |
|---|---|---|
| Turret range ~3 km | MG round reach 500 u/s × 5 s = 2500 u (turret weapon spec) | ✅ `TURRET_RANGE` = spec reach (s73) |
| CTF: first to 10 captures | — | ✅ `MB_CTF_CAPTURE_LIMIT` (s71) |
| Respawn in ~15 s waves | — | ✅ `MB_WAVE` (s54) |
| MG 800–900 m, cannon ~1500 m, beam ~2 km | shot speed × lifetime = 900 / 1608 / 1750 u | ✅ client-side: guns are `Simulated` shots the client flies itself and reports hits for |
| Beam 3.5 km/s, 400 dmg | `beam_cannon_*.json` | ✅ `POOL_DMG` |
| Rocket flies 1.2–1.4 km | 400 u/s × 3.5 s | ✅ `SHIP_WEAPONS` + `secondary_sim.py` (s62) |
| Torpedo fireball | spec `explosionRadius`, (R−d)/R falloff | 🟡 s62, NEEDS GUI TEST |
| Carrier dies to 15 torpedoes | 30,000,000 HP / 2,000,000 per armed torpedo | ✅ s59 |
| CA / CTF / S&D score per event | `scoring/<mode>.json` × `xpBase` 100 | ✅ `mbdata.match_score` (s63) |
| Bounty 500→250, 800→500, 1500→1000 | scoring spec `highValueTargetList` | 🟡 s73/s74, replicated like retail, NEEDS GUI TEST |

### Combat mechanics (Track A)
- 🟡 **Per-weapon-class damage** (s73). Retail takeDamage = max(damage, target health ×
  `bonusDamagePercent`): machine guns have none (flat), cannons 0.35, beams and rockets / missiles
  scale with the target. Secondaries did this since s62; guns now do too (`weapon_damage.py`,
  `MB_PRIMARY_BONUS_DMG`, on top of `COMBAT_PRIMARY_SCALE`). NEEDS GUI TEST (cannon time-to-kill).
- 🟡 **Kill credit / assist.** s63 `match_stats.DamageLog`: last enemy player to damage within 30 s =
  kill, the one before = assist, friendly damage never credits. NEEDS GUI TEST.
- 🟡 **Bounty** (s73/s74). A player who scored 500 / 800 / 1500 in one life carries 250 / 500 /
  1000 Cred for their killer (`MB_BOUNTIES`). s74: decoded and replicated like retail — the bounty
  rides Player dirty 0x80 (HUD marker), collected bounties 0x100, and the placed / raised /
  collected lines go out as retail event text. NEEDS GUI TEST.
- 🟡 **Rocket remote detonation** (s74): Player message type 7 detonates the firer's newest armed
  `useTrigger` shot where it is (`MB_TRIGGER_DETONATE`). NEEDS GUI TEST. ⚠ Guide IDs this as the
  "pure virtual method" crash vector: short-lived spawnable + 2 players + latency.
- 🟡 **Projectiles shootable** (s59/s74). Retail rule decoded: any hit destroys a torpedo or
  tracking missile, bullets pass through rockets (`ignoreBullets`). `MB_TORPEDO_HP` now defaults
  to 0 = one hit (was 150 gun damage). NEEDS GUI TEST.
- ✅ **Torpedo rules** (s59/s62): arming fuse from the spec, the only weapon that damages carriers,
  advanced torpedoes from their own spec.
- ❓ **Weapon heat** (overheat locks primary fire; per-ship capacity/dissipation). Likely client-side —
  **verify it's not server-gated** before assuming free.
- ✅ **Afterburner speed boost** (s48: config slot `0x428` = the real `afterBurnerMultiplier`; s53
  tube timing follows it).

### Scoring + game modes
- ✅ **Per-event scoring** (s63): `ClientState.stats` counters fill the Tab table (Player stats block,
  dirty 0x04) and, weighted by the mode's scoring spec, the match record and Cred (`_record_match`).
  s73: the winner's `xpBonusPerMinuteRemaining` (Carrier Assault: 100 per minute left on the clock)
  is paid. Open: a drawn clock picks a random winner like retail.
- ✅ **Search & Destroy** (s69), ✅ **Carrier Assault scoring + carrier HP** (s59/s63), ✅ **CTF
  scoring** (s63; a dropped flag is returned or re-grabbed on touch, else it goes home after
  `FLAG_RETURN_SECS`).
- 🟡 **CTF flag carrier** (s74): the client slows a carrier's ship itself (top speed 80 + 20 % of
  the rest) once the server says who has the flag — Player dirty 0x200, now sent. NEEDS GUI TEST.

### Turret behavior (Track E)
- 🟡 **Target choice** (s74). Retail has no priority list: a turret takes the nearest enemy
  Targetable it can see — ships, rockets, missiles, torpedoes. Rockets are bullet-proof, so one
  fired ahead soaks up the fire (the guide's "rockets > players > torpedoes"). Implemented
  (`MB_TURRET_TARGET_SHOTS`): turret rounds now also destroy torpedoes and missiles. ⚠ Changes
  Carrier Assault: a torpedo run against live turrets needs a rocket screen or dead turrets.
  NEEDS GUI TEST.
- 🟡 **Lead only on linear motion** (non-linear flight = ~95% safe — the core dodge mechanic).
  s61: turret rounds are server-simulated projectiles (`turret_ballistics.py`) aimed with a
  one-step linear lead; damage only on a real hit. GUI-tested with the merge (a17df7b); balance via
  `TURRET_DPS`/`MB_TURRET_ROUND_HIT_PAD`.
- ✅ Layout: 16 MG turrets + 4 interior beam turrets per carrier, typed per mount; hangar turrets are
  indestructible (spec); destroyed turrets stay dead until the next match.

---

# Track A — In-match gameplay (combat)
Turns the tech demo into an actual fight. **v1 works** (s39–s41, 2026-06-08/09,
LAN-verified): damage, death and respawn function, but weapons are rough.
RE detail: `docs/sessions/COMBAT_2026-06-08.md` + `docs/ARCHITECTURE.md` §5.

- ✅ **Server-side hit/damage adjudication (v1).** gs_stub owns HP (from ship spec
  JSONs); damage wire = Ship op3 (DamageInfo), death = Ship op1. Primary fire is
  nid-based (client reports target `[2][rship][01]`); secondary = ray-sphere test
  on the spawned torpedo path. Balance is rough (`COMBAT_*` flags).
- ✅ **Death + respawn (s42, hardware-validated).** op1 explosion → Player op3
  (close hangar) → destroy corpse on others + own ship (`[3][nid]`) → op0+op1 after
  4 s reopens ship-select → re-deploy. Full kill/respawn/re-engage loop works.
- ✅ **Replicator DESTROY wire decoded + validated (s42): `[3][net_id]`** (dispatcher
  `FUN_00734400` case 3). Used for spent shots (TTL), corpses, and leaver cleanup
  (disconnect removes rship+rplayer on others — Track C item done too).
- ✅ **Primary fire visible to other players** (user-confirmed 2026-09-12; the s42 "not replicated"
  note was stale). ⚠ Still true: never server-spawn machine-gun pool 0 (`Simulated`, asserts shot.cpp:565).
- ✅ **Player health bars (own dashboard + enemy HealthBar) — WORKING on hw (s58).**
  Health = `ship+0x3d8`, replicated by Ship UPDATE dirty `0x80` (the real server's wire).
  gs_stub sends `repl_update_ship_health` on every hit + while regenerating, and the
  create's config floats carry real maxHealth/regenRate (were AB values → 30 HP ships).
  Patch 6 is OFF. Probe: `tools/re/cmds_hp3d8.txt`.
- ✅ **Turret + carrier health bars (s59/s60, GUI-confirmed, 4859963).** Turret:
  UPDATE dirty `0x01` f32 → `turret+0xf8` (sent on the spec scale: 10000 heavy / 20000
  hangar). Carrier: UPDATE dirty `0x01` zigzag-int → `carrier+0xd4`, max hardcoded
  30,000,000. Carrier Assault now has a carrier damage model: armed secondaries (torpedo
  2,000,000 raw) that fly into the enemy hull box hurt it; death = op1 explosion +
  `_declare_winner`. Turret bars CONFIRMED on hw; carrier bar moves. Torpedo-only, damage on
  a server ETA timer (client `[4]` = lifetime only, re-verified). Torpedoes now despawn at
  predicted impact and can be shot down (`[2][shotNid][00][burst]` report → op1 FX + destroy).
  Flags `MB_TURRET_HEALTH_SYNC`, `MB_CARRIER_HEALTH_SYNC`, `MB_CARRIER_DAMAGE`,
  `MB_CARRIER_DMG_SCALE`, `MB_SHOT_DESPAWN_AT_ETA`, `MB_TORPEDO_SHOOTDOWN`, `MB_TORPEDO_HP`.
  s60: carrier hull is now the REAL collision mesh (`collision_mesh.py` parses the .papa,
  world scale 2.0) for torpedo impact + turret line-of-sight. Open: asteroid meshes (rock
  field needs a server-side table), ship hulls still spheres. Facts: HEALTHBAR doc §s59/§s60.
- 🟡 **Primary damage tuning.** Real per-bullet dmg = `POOL_DMG[widx]` from the burst's
  weaponSpecIdx × `COMBAT_PRIMARY_SCALE=0.5` (wire's own f32 dmg is always 1.0), plus the spec's
  health-scaling bonus for cannons / beams (s73, `_primary_damage`). TTK mamba ≈ 2 s sustained —
  hot; tune the scale in play.
- ✅ **Per-ship secondary weapons (s42).** Weapon spec jsons carry explicit `shot.poolID`;
  `SHIP_WEAPONS` maps each ship → its real secondary (pool/speed/lifetime/damage). Mamba
  fires rockets, bombers nukes, heavies tracking missiles. 🟡 remaining: cobra beam secondary
  is `Simulated` → damage-only. s62: secondaries are simulated projectiles
  (`secondary_sim.py`) with retail rules — torpedoes detonate on what they reach (direct hit
  = full spec damage), honour arming, blast with (R−d)/R falloff + hull line-of-sight; lock-on
  missiles home server-side with course UPDATEs. NEEDS GUI TEST (esp. missile turn rate
  `MB_MISSILE_TURN_HZ`, and whether clients glitch on shot UPDATEs).
- ✅ **Projectile despawn.** Spent shots are destroyed via `[3][nid]` after the weapon's
  `shotLifetime` (s42); a torpedo that hits is detonated and removed at the impact (s59e
  `_detonate_shot`), so the nuke no longer lingers.
- ✅ **Win/score conditions** (s52/s69): CA carrier kill, CTF 10 captures, S&D 70 kills, otherwise the
  leader when the 15-minute clock runs out.

# Track B — Accounts, progression & economy (meta-game, mostly UberNet side)
Persistent player identity and the XP / credits / He3 / upgrade loop.

- ✅ **Proper player accounts (SteamID-keyed, SQLite).** Identity = SteamID64 parsed from the
  Steam ticket; one `player` row per SteamID persists across restarts/launch order. Store =
  `mbdata.py` → `moonbreakers.db`, shared by ubernet_stub + every gs_stub. Session tokens
  (`X-Authorization`) + single-use matchmake tickets carry identity into the match. Same-box
  dup clients → shadow player. Design: `docs/design/PLAYER_DATA.md`. *(GUI test pending.)*
- ✅ **Economy currencies.** Real codes RE'd: `CR` (Cred) + `H3` (He-3) — the old `UN` was never
  read. Per-player, persistent, starting CR 50000 / H3 5000, atomic `STORE.grant` + ledger.
- 🟡 **Match results → stats/rewards.** `gs_stub._record_match` (on `_declare_winner`) writes
  match + per-player rows and rolls up matches/wins/losses (+CTF `flag_caps`) into lifetime
  stats, surfaced as `UserTitleData`. ✅ Rewards: Cred = match score from the mode's scoring spec
  (s63), incl. bounties and the minutes-remaining win bonus (s73). NEEDS GUI TEST with real players.
- 🟡 **Ship upgrades (s70).** Not lost after all: the definitions are compiled into the client
  (`FUN_008e1260`: Engine, Boost, Fuel Tank, Fuel Pump, Shielding, Shield Regen, Magazine, Missile
  Fuel, Torpedo Fuel, Beam Range; every owned level adds 1/2/2/3/4 % to its stat, `FUN_00532a30`).
  Ownership = inventory item `SHIPUPGRADE_n` with Annotation `<ship><suffix>_<n>`; the upgrades
  panel buys via CreateCart_V2 → InitiatePurchase (provider `Title`) → CompletePurchase.
  Implemented: `upgrades.py` rules, `mbdata` item table + atomic `buy_item`, ubernet_stub catalog /
  inventory / purchase flow (`MB_UPGRADE_PRICES`, default 1000/2500/5000/10000/15000 Cred — only
  level 5 = 15000 is known, from a 2012 screenshot), gs_stub applies the owner's levels to every Ship
  CREATE plus server HP/regen (`MB_SHIP_UPGRADES`). NEEDS GUI TEST (panel prices + owned levels,
  a purchase goes through, stats turn green, the ship is faster). Open: whether the missile /
  torpedo / beam mults change range or reload (server secondary sim unchanged); He-3 Cred boosts
  not built.
- 🟡 **Unlocks / store.** ✅ The purchase flow exists (s70: cart → `buy_item`, used by ship
  upgrades). ⬜ Ships gated by progression: every ship is free to fly; which ships retail locked,
  and at what price, is unknown.

# Track C — Match lifecycle & robustness
Make a session survive normal play.

- ✅ **Disconnect cleanup** (s42): a leaver's remote ship + player are destroyed on the others (`[3][nid]`).
- 🟡 **Match end → return to lobby → rematch** without restarting stubs. s64: after the win
  gs_stub runs Post-match(4) 8 s → Match over(5) 1 s → in-place world reset (ships destroyed,
  HP/stats/flags/turrets/carrier health reset, destroyed turrets re-created) → shared Lobby(2)
  (s68: vetoes + Ready, `MB_REMATCH_LOBBY_SECS`, default 120) → Match(3) + op0/op1 ship select.
  NEEDS GUI TEST (esp. whether a destroyed carrier looks alive again — carriers are not re-created).
- ✅ **Map & mode voting (lobby veto).** s68: the retail lobby veto panels work — Veto = Player
  msg type 1, next mode/level + veto counts ride the MCO state, a choice rerolls at ⌈n/2⌉ vetoes,
  the shared lobby starts on >59% Ready or `MB_LOBBY_SECS` (120), the voted CA↔CTF + level is
  applied at match start, and each match end rolls a new mode + level like retail (`MB_ROTATE`,
  `MB_VOTE_MODES`, `MB_LEVEL`). GUI-tested: veto system works (2026-09-12).
- 🟡 **Skyboxes after a level change (s68 report, s69 fix).** Black sky on every client that went
  through a level swap; a client that (re)joined afterwards was fine (s69 GUI test: one of two
  clients black after the rotation to Broadsides). Cause: gs_stub destroyed Skybox nid 2 and
  re-created nid 2 in the same burst. Retail gives each level's Skybox a fresh net_id
  (`FUN_0045ccf0` → `FUN_0055b140`, id −1) and kills the old level at lobby start. Fix: the rebuilt
  Skybox gets nid 900, 901, … and is created `MB_SKYBOX_GAP` (1 s) after the destroy. NEEDS GUI
  TEST (play past a level rotation with two clients).
- 🟡 **Retail level layouts** (s74). The three level factories are decoded and their rock recipes
  ported (`level_layout.RETAIL_RECIPES`, `MB_RETAIL_LEVELS`): Rock Field 275 rocks, Broadsides 502,
  Broken Moon a moon + ring + 14 debris clusters. ⬜ Carriers stay at gs_stub's (∓2500, 0, 0) with
  no yaw; retail puts and turns them per level (table in docs/sessions/RETAIL_RULES_2026-11-12.md),
  which needs carrier re-creates plus turret / tube / hull-mesh / flag transforms. ⬜ Rock size in
  world units (1× or 2× the .papa) is unconfirmed — look at Broken Moon in the client. NEEDS GUI
  TEST.
- 🟡 **Search and Destroy mode (1).** s69, retail win check `FUN_00493120`: a team's score is its
  players' kills; the match ends when the 15-min clock runs out (most kills wins, a tie picks a
  random team) or a team reaches 70 kills (`MB_SAD_KILL_LIMIT`, the shipped game's target per the
  community guide). No flags, no carrier damage, `scoring/default.json`. In the vote pool
  (`MB_VOTE_MODES=0,1,2`) and its own region + server (:9093, `gs_stub_sad.log`). GUI-tested
  2026-09-12: the mode plays and the Tab table counts kills, but the HUD kill meter didn't move —
  the debug client hardcodes a 1000-kill target (`FUN_00493510`), now baked to 70 by
  `patch_url_permanent.py` (`MB_SAD_KILLS`). NEEDS GUI RE-TEST after a re-bake (meter, clock,
  results screen). Also s69, every mode: the retail match clock — Match(3) sends the elapsed time
  (the HUD should start at 15:00; the old +300 computes to 20:00) and CA/CTF matches now end at
  0:00 with the leader winning (`MB_MATCH_SECS`, 0 = off).
- 🟡 **N-player (>2) support.** Stub mostly parameterized (slots, remote ids, teams);
  verify 3–4 players, tube assignment, team balance.
- 🟡 **Reconnect handling.** A dropped client is cleaned up on the others (s42) and can log in and
  join the running match again as a new connection; the match record adds their earlier counters
  back (s72 `_match_leavers`). ⬜ Untested on hardware; the live Tab counters restart at 0.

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
  other's rotation in near-realtime on hardware. winedbg method/addrs: `tools/re/cmds_clockwatch.txt`
  + `tools/re/cmds_bindwatch.txt`, project memory s38.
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
- ✅ **Carrier turrets** — spawn, aim, MG/laser types, real fire, line of sight, server-simulated
  rounds (s47–s61, merged a17df7b, GUI-tested). History:
  - s47 (2026-06-15, GhydraMCP): **Turret replication wire fully decoded.** obj_type **6**,
    factory case 6 = `FUN_00568fb0` (base RepObj ctor), `roids::Turret::vftable` @0x925f6c,
    Deserialize = vtable[5] = `FUN_0056a970`, which calls turret ctor `FUN_0056a070`. Wire:
    `[dirty][orient 4×f32][type 1B][faction 1B]` (create block) then dirty-gated
    `&1 f32→+0xf8 · &2 pos 3×f32→+0x158 · &4 orient 4×f32→+0x10c · &8 1B→+0x170 ·
    &0x10 varint target→+0x14c`. **Position is NOT in the create block** (ctor gets (0,0,0));
    must arrive via dirty&0x02. Implemented as `repl_create_turret()` + `SPAWN_TURRETS`
    (gs_stub, 3 turrets/carrier at carrier-relative offsets). **Needs live test** (first
    spawn of obj_type 6: crash gates = `world+0x10c[faction]` populated &
    `speclib->turrets[faction]` non-empty / `type < size`).
  - s47b (2026-06-16): **turrets RENDER** (dirty&0x02 +0x158 applied on create; first test
    floated 2/carrier above the hulls). **Real bone offsets EXTRACTED** via winedbg
    (`tools/re/cmds_turrets.txt`, bp 0x4e814e in `FUN_004e7ca0`: name~"turret" → pos from
    `FUN_004269f0` → turret list `spec+0x84`). 20 mounts/carrier, carrier-local (X ±453,
    Y ±787, Z ±192); gov/pir share 16, differ on 4 hangar turrets' X. Baked into gs_stub
    as `CARRIER_TURRETS_GOV/_PIR` (net-ids 700..739). Awaiting visual confirm on the hull.
- 🟡 **Target dummies** (s66): bot players (`TARGET_DUMMIES`, `target_dummies.py`) — per carrier
  a parked Mamba, strafing Stingray and orbiting Rhino on the other team, 1200 u out; render,
  move, take all weapons (homing locks too), respawn after 6 s; turrets ignore them; no kill
  credit unless `MB_DUMMY_CREDIT=1`. `MB_DUMMIES=0` disables. NEEDS GUI TEST.
- 🟡 **Maps / game modes** — 3 modes × 3 levels with lobby veto + rotation (s68/s69); retail level
  layouts are still provisional (Track C).
- ⬜ **Ship variety pass.** Confirm all 18 ships load + per-ship stats (mostly done s10).

---

## Known technical anchors
- Patches in `src/patch_url_permanent.py` (rebuilds `mb_server.exe` from `.orig`; the full patch
  list is in docs/ARCHITECTURE.md). VA→file `.text`: `file = VA - 0x400c00`.
- Ship submsg dispatcher `FUN_005339f0`: sub0 state (`FUN_00533c10`), sub1 primary
  (`FUN_0042fbb0`), sub2 shot-event (`FUN_00535a90`).
- Per-ship tick `FUN_00531590` → `FUN_00531350` integrator; remote/local gate = `ship+0x110`
  (= owner `+0x4a`); motion via interp ring + `0x294` dead-reckon buffer.
- Teams: `carrier_idx → Team list world+0x10c[idx]` (→ `player+0x4c`). Net ids: self 1/5, remote players 2000+slot,
  remote ships 2100+slot, shots 1000+slot*100.
- Accounts / economy: `src/mbdata.py` (SQLite `moonbreakers.db`, shared by ubernet_stub and every
  gs_stub; design in `docs/design/PLAYER_DATA.md`).
- Discovery logs per topic: `docs/sessions/` (index in its README).
