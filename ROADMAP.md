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
Turns the tech demo into an actual fight. Right now nothing deals damage.

- ⬜ **Server-side hit/damage adjudication.** *The big one.* `gs_stub` already tracks
  every ship's position (from the state relay) and every shot — add collision detection,
  a ship health field, and an authoritative damage submsg. Start at the damageable path
  (op3 / `FUN_0042fcd0`).
- ⬜ **Death + respawn.** Ship destroyed → killcam / return to hangar → relaunch.
  Needs the destroy/death wire (also unblocks disconnect cleanup, Track C).
- 🟡 **Primary-fire tracers (cosmetic, optional).** `[2][5][01]` is client-predicted
  hitscan — no projectile object. Could synthesize fast tracer shots; low value w/o damage.
- ⬜ **Win/score conditions.** MCO state carries `winner` + match-state enum; track score → end.

# Track B — Accounts, progression & economy (meta-game, mostly UberNet side)
Persistent player identity and the XP / credits / He3 / upgrade loop.

- ⬜ **Proper player accounts.** Today both clients auth as the same UberId "1" / "Player1".
  Give each its own account → distinct UberId → distinct profile, inventory, currency, stats.
  (Auth path in `ubernet_stub.py`; key everything by UberId, persist per account.)
- ⬜ **Economy: He3 + credits + XP.** `_VIRTUAL_CURRENCY` is static `{"UN": 999999}`.
  Model the real currencies (He3 = match resource, credits = soft currency) + an XP/level
  track; make balances per-account and persistent (extend the profile JSON store).
- ⬜ **Match results → rewards.** On match end, `gs_stub` reports outcome/stats → `ubernet_stub`
  awards XP / He3 / credits and persists them. (Bridge between the two stubs.)
- ⬜ **Upgrade system.** Ship/weapon upgrades purchased with currency, persisted per account,
  and applied to ship stats at spawn. Stats live in `SHIP_CFG` controlSpec / weapon mults
  (s10 noted no-upgrade weapon mults = 1.0 — upgrades raise these). Needs: upgrade catalog,
  owned-upgrade inventory, and gs_stub applying them to the spawned ship config.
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
- 🔜 **Launch-snap fix.** Warm the interp ring with a couple of transform samples at
  remote-ship create time so it doesn't snap right after the launch sequence.
- ⬜ **Position-offset tuning.** Tighten the interp lead / clock alignment between ships.
- ⬜ **"Launching in 0…" overlay** cleanup (pre-existing, cosmetic, also in single-player).

# Track E — Content & LAN deployment
- 🔜 **Player 2 on a laptop (real LAN).** *Not started.* `MB_SERVER_IP` override is in place;
  test over the network (vs same-machine). Open ports 8080, 9090, 9091 / firewall.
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
