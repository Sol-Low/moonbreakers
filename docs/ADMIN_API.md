# Admin + monitoring API (s72)

One HTTP API for everything a host or tester does on a running server. There are three ways in: the
`mbadmin` command line, the Server Manager's **Players** and **Live match** tabs, or plain HTTP.

- **Monitoring and analytics** (open on the LAN, like `/launcher/info`): modes and phases, live match
  state, players, match history, leaderboards, economy, ledger.
- **Admin** (needs the admin token):
  - player data: rename, ban, currency, upgrades, stats, profile, sessions;
  - live match control: start or end a match, go back to the lobby, pick the next mode or level, set
    the clock or scores;
  - players and dummies: set a player's HP, K/D/A, kill or kick them; add or remove target dummies;
    chat broadcast;
  - live settings, and an in-place restart of one game server.

**Nothing here needs a server restart.** The exceptions are the few boot-only settings: they are kept
and applied by `restart <mode>`, which takes a couple of seconds, keeps the same process, and carries
your changed settings over.

## Quick start

```sh
./run_server.sh --bg                                  # or the Server Manager
python3 src/mbadmin.py status                         # modes, phases, who's on
python3 src/mbadmin.py state ca                       # live match: clock, scores, players by slot
python3 src/mbadmin.py players                        # everyone, balances, W/L, K/D, online
python3 src/mbadmin.py matches --mode ctf             # history: level, length, winner, how it ended
python3 src/mbadmin.py match 12                       # one match, every player's line + Cred paid

python3 src/mbadmin.py grant 3 CR 5000                # player data
python3 src/mbadmin.py give-item 3 LT_FTR_1_ENG_5     # upgrade + all lower levels
python3 src/mbadmin.py ban 7

python3 src/mbadmin.py match ca start                 # skip the lobby countdown
python3 src/mbadmin.py match ca end --team pirates    # results screen -> rematch lobby
python3 src/mbadmin.py match ca lobby --secs 20
python3 src/mbadmin.py match ca next --mode ctf --level broadsides
python3 src/mbadmin.py score ctf gov 9                # CTF: captures; CA: carrier health %
python3 src/mbadmin.py pstats sad 0 kills=69
python3 src/mbadmin.py hp ca 1 50 | kill ca 1 | kick ca 1 afk
python3 src/mbadmin.py dummies ca add 3 --pattern orbit --team gov
python3 src/mbadmin.py say ca "restarting in 1 minute"
python3 src/mbadmin.py config ca                      # every setting: value, default, live/restart
python3 src/mbadmin.py config ca set MATCH_SECS 120 CTF_CAPTURE_LIMIT 2
python3 src/mbadmin.py config ca reset                # back to the defaults
python3 src/mbadmin.py restart ca                     # after editing gs_stub.py
python3 src/mbadmin.py log ca -n 50
```

Add `--json` to any command for the raw response. From another machine, pass
`--server <host>[:port]` and `--token <token>`. MODE is `ca | sad | ctf`, TEAM is `gov | pirates` (or
`0 | 1`), and SLOT is the number in `state`'s first column.

## How it fits

```
mbadmin / Server Manager ──HTTP──▶ ubernet_stub :8080 /api/v1/*        (LAN; GETs open, writes = token)
                                      ├─ player DB reads/writes (own mbdata.Store connection)
                                      └─ /api/v1/modes/<ca|sad|ctf>/…  ── proxy, adds the token ──┐
                                                                                                   ▼
                              gs_stub control API  127.0.0.1:<GAMESERVER_PORT+1000>  (gs_admin.py)
                              found through "control_port" in <data>/status/gs_<port>.json
```

- **Gateway:** `src/admin_api.py` holds the handlers, pure over a Store plus the status files.
  `ubernet_stub.py` dispatches exact `/api/v1` paths before its substring-matched game routes.
- **Game servers:** `src/gs_admin.py` is the control API inside each gs_stub. Its handlers act on the
  live module; gs_stub runs as `__main__`, so it is passed in rather than imported.
- **Shared code:** `src/admin_http.py` has the router, token handling, JSON errors and proxy helper.
- **Clients:** `src/mblauncher/admin_client.py` (`AdminClient`) is used by `src/mbadmin.py` and the
  Server Manager.

## Auth and safety

- **Token source:** `MB_ADMIN_TOKEN`. When it isn't set, the first stub to start writes
  `<MB_DATA_DIR>/admin.token` (mode 0600) and the others read it. `mbadmin` and the Server Manager
  find that file on the server machine by themselves. The Server Manager's `admin_token` setting (in
  `server.json`) pins a fixed token for every stub.
- **Sending it:** as `Authorization: Bearer <token>`. It is compared in constant time and never
  logged. `/api/v1` requests are left out of ubernet_stub's header dump; admin writes get one audit
  line (`[admin] <ip> POST /api/v1/… ['field', …]`).
- **Open reads:** GETs are open to anyone who can reach the port, which shows player names, SteamIDs,
  balances and match history. Two GETs need the token: `/export` and `/modes/<key>/log`.
- **Control ports:** each gs_stub's control port binds to 127.0.0.1 and wants the token on every
  call. `MB_CONTROL_HOST` changes the bind; `MB_CONTROL_PORT=0` turns it off.
- **Exposure:** same rule as the game ports. Plain HTTP, LAN or VPN only; never port-forward.

## CLI reference (`python3 src/mbadmin.py …`)

| Command | What |
|---|---|
| `status` | server name, each mode: online, phase, playing, level, players, control port |
| `state MODE` | live match: phase, clock, lobby timer, next mode/level, scores, carriers, turrets, flags; players table |
| `players` · `player ID` | player list · one player (flags, notes, balances, sessions, stats, items, recent matches) |
| `matches [--mode M] [--player ID] [--limit N] [--before ID]` · `match ID` | history · one match |
| `leaderboard [STAT] [-n N]` · `economy [--days D]` · `ledger [--player ID] [--reason R\|prefix*]` | analytics |
| `rename ID NAME` · `ban ID` · `unban ID` · `set-admin ID on\|off` · `note ID TEXT` | player row (rename/ban also reach live game servers) |
| `grant ID CR\|H3 DELTA` · `set-balance ID CR\|H3 VALUE` | currency (ledger reason `admin` unless `--reason`) |
| `give-item ID ANNOTATION` · `take-item ID ANNOTATION` [`--no-chain`] [`--object-name N`] | upgrades: give fills lower levels, take removes higher ones |
| `reset-stats ID [--rebuild]` · `revoke-sessions ID [--kind game\|match]` · `export` · `backup` | maintenance |
| `match MODE start\|end [--team T]\|lobby [--secs S] [--rotate]\|next [--mode M] [--level L]\|clock SECONDS_LEFT` | match flow |
| `score MODE TEAM VALUE` · `pstats MODE SLOT kills=N deaths=N …` | scores |
| `hp MODE SLOT HP` · `kill MODE SLOT` · `kick MODE SLOT [reason]` | players (kick on a dummy removes it) |
| `dummies MODE add [N] [--team T] [--pattern parked\|strafe\|orbit]` · `dummies MODE remove SLOT` · `dummies MODE clear` | target dummies |
| `say MODE TEXT [--team T]` | chat line (`[server] …`) to every player |
| `config MODE [get [NAME…]]` · `config MODE set NAME VALUE …` · `config MODE reset [NAME]` | live settings |
| `restart MODE` · `log MODE [-n N]` | restart one game server in place · tail its log |

Exit codes: `0` ok, `1` the API refused (the message says why), `2` server unreachable.

## HTTP reference

Everything is JSON. Errors come back as `{"error": "…"}` with 400 (bad input), 401 (token), 404,
405, 409 (wrong phase, e.g. "no match is running"), 501 or 502 (game server offline or unreachable).

### Gateway: `http://<host>:8080/api/v1`

| Method + path | Token | Body / query | Returns |
|---|---|---|---|
| `GET /` | | | route list |
| `GET /server` | | | `/launcher/info` + `api_version`, `admin_enabled` |
| `GET /modes` | | | `[{key, name, mode, port, online, control_port, status}]` |
| `GET /modes/{key}/state` · `GET /modes/{key}/config` | | | proxied control API reads |
| `GET /modes/{key}/log?lines=N` | ✓ | | proxied |
| `POST\|PUT\|DELETE /modes/{key}/{path}` | ✓ | as the control API | proxied (see below) |
| `GET /players` | | | `{players: [{id, steam_id, display_name, balances, stats, online, …}]}` |
| `GET /players/{id}` | | `?recent=N` | player row + balances, stats, items, sessions (counts only), recent_matches, online |
| `GET /players/{id}/ledger` · `/profile` | | `?limit&before&reason` | entries · CustomizationData / KeyBindings / ProfileItems |
| `GET /matches` | | `?mode=ca\|sad\|ctf&player&limit&before` | `{matches: [{id, mode, region, level, started_at, ended_at, duration_s, winner_team, end_reason, players}]}` |
| `GET /matches/{id}` | | | match + `players` (per-player line, `extra` counters) + `rewards` |
| `GET /leaderboard` | | `?stat=kills&n=20` | `{stat, rows: [{rank, player_id, name, value}]}` |
| `GET /economy` | | `?since=<unix ts>` | `{players, wallets: {CR: {total, players, max}}, flows: [{currency, kind, entries, earned, spent, net}]}` |
| `GET /ledger` | | `?player&reason=purchase:*&limit&before` | `{entries}` (newest first; page with `before` = last id) |
| `GET /export` | ✓ | | full DB dump |
| `POST /players/{id}` | ✓ | `{display_name?, is_admin?, is_banned?, notes?}` | `{player, sessions_revoked, live}`. A ban revokes sessions; a rename or ban refreshes live game servers (live name, kick) |
| `POST /players/{id}/currency` | ✓ | `{currency, delta \| set, reason?}` | `{balances}` |
| `POST\|DELETE /players/{id}/items` | ✓ | `{annotation, object_name?, chain?=true}` | `{granted \| removed, items}` |
| `POST /players/{id}/stats/reset` | ✓ | `{rebuild?}` | `{stats}` |
| `POST /players/{id}/profile` | ✓ | `{custom?: {k: v}, delete?: [k], keybindings?: [], items?: []}` | `{profile, deleted}` |
| `POST /players/{id}/sessions/revoke` | ✓ | `{kind?}` | `{revoked}` |
| `POST /backup` | ✓ | | `{path}` (`<data>/backups/…-api.db`) |

### Game server control: `/api/v1/modes/{key}/…` (all need the token)

| Method + path | Body | Notes |
|---|---|---|
| `GET /state` | | phase, match_over, mode/level, match_id, clock `{elapsed, remaining, limit}`, lobby_remaining, next `{mode, level, vetoes}`, scores, carriers, turrets, flags, players `[{slot, player_id, name, team, dummy, deployed, in_match, hp, max_hp, ship, stats, …}]`, overrides |
| `POST /match/start` | | lobby only; starts at once (409 if nobody is in the lobby) |
| `POST /match/end` | `{team?}` | declares the winner (default: whoever leads) → results → rematch lobby. Recorded with end_reason `admin` |
| `POST /match/lobby` | `{secs?, rotate?}` | abandons the running match (recorded, no Cred), resets the world, fresh lobby |
| `POST /match/next` | `{mode?, level?}` | mode `ca/sad/ctf/0-2/name`, level key/name/index; in the lobby it shows at once |
| `POST /match/clock` | `{remaining, sync_hud?}` | moves the server clock (the client HUD clock doesn't follow; `sync_hud` re-sends Match(3), untested) |
| `POST /scores` | `{team, value \| percent, check_win?=true}` | CA: carrier health %; 0 destroys it and the other team wins. CTF: captures, win at the limit. S&D: use player stats |
| `POST /players/{slot}/stats` | `{kills?, deaths?, assists?, flag_caps?, …, check_win?}` | S&D checks the kill limit |
| `POST /players/{slot}/hp` · `/kill` · `/kick` | `{hp}` · — · `{reason?}` | `hp` ≤ 0 kills; kick shows the reason in chat, then disconnects |
| `POST /players/by-id/{player_id}/refresh` | | re-read name and ban from the DB (the gateway calls this) |
| `POST /dummies` · `DELETE /dummies/{slot}` · `DELETE /dummies` | `{count?, team?, pattern?}` | runtime dummies; extras stack upward |
| `POST /broadcast` | `{text, team?, prefix?}` | chat line |
| `GET /config` · `PUT /config` · `DELETE /config/{name}` · `DELETE /config` | `PUT {NAME: value, …}` | whitelisted settings: the PUT is validated as a whole, then applied |
| `POST /restart` | | POSIX only: re-exec in place (same pid), overrides via `MB_CONFIG_OVERRIDES`, log appended |
| `GET /log?lines=N` | | log tail |

### Live settings

`config MODE` lists them all with help text. The **live** ones take effect immediately:

- **Match flow:** `MATCH_SECS`, `LOBBY_SECS`, `REMATCH`, `REMATCH_POSTMATCH_SECS`,
  `REMATCH_MATCHOVER_SECS`, `REMATCH_LOBBY_SECS`, `ROTATE_ON_REMATCH`, `LOBBY_VOTE`, `LEVEL_SWAP`,
  `SKYBOX_GAP`.
- **Win limits:** `SAD_KILL_LIMIT`, `CTF_CAPTURE_LIMIT`.
- **Spawning:** `WAVE_SPAWN`, `WAVE_INTERVAL`, `WAVE_MIN`, `RESPAWN_DELAY`.
- **Carriers and torpedoes:** `CARRIER_DAMAGE`, `CARRIER_DMG_SCALE`, `TORPEDO_SHOOTDOWN`,
  `TORPEDO_HP`.
- **Health:** `HEALTH_REGEN`, `HEALTH_SYNC_HZ`.
- **Turrets and weapons:** `DUMMY_CREDIT`, `TURRET_LEAD`, `TURRET_LOS_MESH`, `TURRET_ROUND_HIT_PAD`,
  `SECONDARY_HIT_PAD`, `MISSILE_TURN_HZ`, `SECONDARY_DIRECT_CAP`.
- **Misc:** `CHAT_RELAY`, `SHIP_UPGRADES`, `LOG_PACKETS`.

**On restart** (kept as pending, applied by `restart MODE`): `TARGET_DUMMIES`, `DUMMY_DISTANCE`,
`TURRET_PROJECTILES`, `SECONDARY_SIM`.

Adding a setting means one `_s(...)` line in `gs_admin.CONFIG`. It is only "live" if gs_stub reads the
global inside a function at use time; values copied at import (e.g. into `TURRETS`) are restart-only.
Changed settings last until they are reset or the process is stopped. `restart` keeps them; a full
server stop/start goes back to the env / Server Manager settings.

## Match records (schema v3)

gs_stub opens the `match` row when the match starts and closes it when it ends. A row carries:

- `mode`, `level` (key) and `region` (`gs:<port>`, the hosting server);
- `started_at` and `ended_at`, so `duration_s` is real;
- `winner_team`;
- `end_reason`, one of `win`, `timeout`, `admin` or `abandoned`.

How matches are recorded:

- **Leavers:** players who leave mid-match are still recorded, with `extra.left_early = 1`, their
  counters so far, no Cred and no win or loss. A player who returns has both parts summed.
- **Abandoned:** a match is recorded as `abandoned`, with no winner and no Cred, when the server
  empties, an admin sends everyone to the lobby, or the server restarts. A server that crashed closes
  its own leftover rows at the next boot.
- **Double wins:** two win triggers in the same instant (e.g. a capture at the timeout) record one
  match.

## Server Manager

- **Players tab:** Rename, Give Cred, Set balance, Give/Take upgrade, Ban/unban, Notes, Reset stats.
  While the server runs these go through the API, so game servers pick up renames and kick bans; when
  it's stopped they edit the database file directly.
- **Live match tab:**
  - Pick a game server. A summary shows phase, clock, score and next match, and the player/dummy
    table refreshes every second.
  - **Match:** start now, government / pirates / leader wins, back to lobby, next mode/level, clock,
    score.
  - **Selected player:** kill, health, K/D/A, kick, say.
  - **Dummies:** add N (pattern, team), remove selected, remove all.
- **Live settings tab:** the same game-server picker and every whitelisted setting, showing value,
  default and when a change applies. Double-click to edit, revert one or all, or restart this game
  server.
- **Headless:** `server_manager.py --headless` prints the API address and where the token is.

## Known limits

- **Renames:** the new name shows in the Tab scoreboard, the status files and new joiners. Players
  already on the server keep seeing the old name label until the renamed player reconnects;
  re-creating a live player object isn't safe.
- **Bans:** they kick and revoke sessions, but login-time enforcement needs `MB_STRICT_AUTH=1`
  (ROADMAP "Before inviting players" item 7). Non-strict auth falls back to the last player.
- **Clock and limits:** the HUD match clock and the S&D / CTF HUD meters are client-side, so server
  changes to `MATCH_SECS`, the clock, `SAD_KILL_LIMIT` or `CTF_CAPTURE_LIMIT` aren't reflected on the
  HUD.
- **Upgrades:** they apply from a player's next ship pick.
- **Restart:** `restart` isn't available on Windows (no POSIX exec); use the Server Manager's
  Restart there.

## Tests

`python3 -m unittest discover -s tests -t .`:

- `test_admin_http`: router, token, server;
- `test_gs_admin`: config registry, argument parsing;
- `test_admin_api`: gateway handlers with a fake control port, plus a real ubernet_stub for dispatch,
  auth and logging;
- `test_mbadmin`: the CLI end to end in-process;
- `test_mbdata`: schema v3 and the new Store API.

The live gs_stub handlers need the game specs, so they were exercised against a running server and
GUI-tested with one client (2026-09-13). Everything passed:

- config, dummies, chat;
- HP, kill → respawn;
- carrier score;
- admin end → results → rematch lobby, and the match records;
- kick with the reason shown;
- in-place restart.

The Server Manager tabs with a client in game, and two-client checks, are still open.
