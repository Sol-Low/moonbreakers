# Player data — storage assessment & schema (Steam-only auth)

Status: **proposal** (2026-09-10). Supersedes the earlier username/password proposal:
auth is the Steam session ticket only, so there are no passwords, no web login, no
link codes. What remains is (a) which store, (b) the player record.

## 0. Decision in one paragraph

Use **SQLite** (stdlib `sqlite3`, one file on the existing `MB_DATA_DIR` /
`moonbreakers-state` volume, WAL mode) with a relational core and JSON columns for the
blobs the client round-trips opaquely. MongoDB is a fine fit for the *shape* of the
data but buys nothing at this scale and costs a second service, a dependency, and its
own backup tooling. Hide the store behind one module (`mbdata.py`) so the choice can be
revisited without touching the stubs; the Mongo document layout is given in §5 for that
case.

## 1. Facts that drive the design

- **Identity = SteamID64**, parsed from `AuthData.SessionTicket` in
  `POST /GC/Authenticate_v2` (byte 12, little-endian u64 in the GC-token header).
  Verified on two logged tickets → `76561198012345678`; AppID 208030 appears further in.
- **The ticket carries no persona name.** "Display name derived from Steam" is only
  possible with the Steam Web API (`ISteamUser/GetPlayerSummaries`, free key, needs
  internet from the server box). On an offline LAN the server cannot know the name, so
  the record keeps a name plus where it came from, defaulting to `Player<N>` and
  settable by an admin CLI; a background sync fills it from Steam when a key is
  configured and the box is online.
- **Writers:** `ubernet_stub.py` (profile, currency) and **one `gs_stub.py` per
  mode/region** (the server manager starts several) for match results. Multi-process access
  is a hard requirement. Readers/writers total: a handful of threads.
- **Scale:** a LAN of friends. Tens of players, kilobytes each, a few thousand ledger
  rows a year. Nothing here is a database-performance problem.
- **Client-owned blobs:** `CustomizationData` (flat string→string, posted as partial
  upserts), `KeyBindings` (list), `ProfileItems` (list). The server never interprets
  them; it must store and return them verbatim.
- **Server-owned numbers:** currencies `CR`/`H3`, lifetime stats, per-match results,
  and later per-ship progression (Track B upgrades, once the definitions are rebuilt).
- **Dev case:** two clients on one box share a SteamID. Must keep working.
- **Sessions still exist** even without passwords: the client echoes our
  `SessionTicket` as `X-Authorization`, and hands the matchmake `Ticket` verbatim to
  `gs_stub` as its first message. Both are short-lived server-minted tokens that map to
  a player; they are the only "auth state" the server keeps.

## 2. SQLite vs MongoDB

| Criterion | SQLite | MongoDB | Weight here |
|---|---|---|---|
| Deployment | stdlib; one file; nothing to run | second container/service, `pymongo`, ~600 MB image, own volume | **high** — the project's whole pitch is "python3 + two scripts" |
| Multi-process writers (ubernet + N gs_stub) | WAL + `busy_timeout`; fine for a few writers | native | medium — both pass |
| Atomic earn/spend | transaction; `UPDATE … WHERE balance >= ?` | single-doc `$inc` with `balance: {$gte}` filter | medium — both pass |
| Data shape (nested maps, opaque client blobs) | JSON columns (`json_extract`, `->>`), or kv tables | native documents | medium — Mongo is more natural, SQLite is adequate |
| Ad-hoc queries (leaderboards, "who has CR>x") | plain SQL, `sqlite3` CLI | aggregation pipeline, Compass GUI | low |
| Schema evolution | `PRAGMA user_version` + migrations | schemaless; still need code migrations | low |
| Backups / portability | copy one file, `Connection.backup()`, `.dump` → text | `mongodump`/`mongorestore` | **high** — one file, git-diffable dump |
| Integrity (FKs, uniqueness, `CHECK`) | yes | unique indexes only; validation schema optional | medium |
| Precision of SteamID64 (> 2^53) | INTEGER is 64-bit; store TEXT anyway for wire safety | BSON int64 ok; JS/JSON clients lose precision → store string | same either way |
| Fits future hosted multi-server backend | would migrate to Postgres, not Mongo | yes, out of the box | low — not the goal |
| Testability | in-memory `:memory:` DB in unit tests | needs `mongomock` or a running server | medium |

**Verdict:** SQLite. Choose MongoDB only if the plan becomes a hosted service with
several game servers on different machines writing concurrently, or if browsing/editing
documents in Compass is something you'd actually use. Neither is on the roadmap.

Practical settings: `PRAGMA journal_mode=WAL; synchronous=NORMAL; foreign_keys=ON;
busy_timeout=5000`. One connection per thread (`threading.local`). Migrations as a
numbered list of SQL strings applied when `user_version` is behind.

## 3. Player record (SQLite)

```sql
-- The player. id is the UberId the client sees; never reuse.
CREATE TABLE player (
  id             INTEGER PRIMARY KEY,
  steam_id       TEXT    NOT NULL UNIQUE,      -- SteamID64 as text ("76561198012345678")
  display_name   TEXT    NOT NULL,             -- what the game shows (UberName/DisplayName)
  name_source    TEXT    NOT NULL DEFAULT 'default'
                 CHECK (name_source IN ('default','steam','manual')),
  steam_persona  TEXT,                         -- last value fetched from Steam Web API, if any
  steam_synced_at INTEGER,                     -- unix ts of that fetch
  avatar_url     TEXT,                         -- from the same fetch; unused by the game today
  created_at     INTEGER NOT NULL,
  last_seen_at   INTEGER,
  is_admin       INTEGER NOT NULL DEFAULT 0,
  is_banned      INTEGER NOT NULL DEFAULT 0,
  notes          TEXT                          -- admin free text
);

-- Currency balances (cache) + append-only ledger (truth). CR = Cred, H3 = He-3.
CREATE TABLE wallet (
  player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
  currency  TEXT    NOT NULL CHECK (currency IN ('CR','H3')),
  balance   INTEGER NOT NULL CHECK (balance >= 0),
  PRIMARY KEY (player_id, currency)
);
CREATE TABLE ledger (
  id        INTEGER PRIMARY KEY,
  player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
  currency  TEXT    NOT NULL,
  delta     INTEGER NOT NULL,                  -- +earn / −spend
  reason    TEXT    NOT NULL,                  -- 'starting','match_play','match_win','kill',
                                               -- 'purchase:<item>','admin','migration'
  match_id  INTEGER REFERENCES match(id),
  ts        INTEGER NOT NULL
);
CREATE INDEX ledger_player_ts ON ledger(player_id, ts);

-- Lifetime counters (rollup of match_player; rebuildable). Names are open-ended.
CREATE TABLE stat (
  player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
  name      TEXT    NOT NULL,                  -- matches, wins, losses, kills, deaths, assists,
                                               -- turret_kills, flag_caps, flag_returns,
                                               -- damage_dealt, time_played_s, xp
  value     INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (player_id, name)
);

-- Per-match record: the source of truth for stats and rewards.
CREATE TABLE match (
  id          INTEGER PRIMARY KEY,
  mode        TEXT    NOT NULL,                -- 'CA','CTF','SND'
  region      TEXT,
  started_at  INTEGER NOT NULL,
  ended_at    INTEGER,
  winner_team INTEGER                          -- NULL = draw / aborted
);
CREATE TABLE match_player (
  match_id   INTEGER NOT NULL REFERENCES match(id) ON DELETE CASCADE,
  player_id  INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
  team       INTEGER NOT NULL,
  ship_id    TEXT,                             -- last spec key flown, e.g. 'LT_FTR_1_GOV'
  kills      INTEGER NOT NULL DEFAULT 0,
  deaths     INTEGER NOT NULL DEFAULT 0,
  assists    INTEGER NOT NULL DEFAULT 0,
  score      INTEGER NOT NULL DEFAULT 0,
  extra      TEXT,                             -- JSON for mode-specific counters (flag caps…)
  PRIMARY KEY (match_id, player_id)
);

-- Client-owned profile data, stored verbatim.
CREATE TABLE profile_kv (                      -- CustomizationData: partial upserts by Name
  player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
  name      TEXT    NOT NULL,
  value     TEXT    NOT NULL,
  PRIMARY KEY (player_id, name)
);
CREATE TABLE profile_blob (                    -- KeyBindings, ProfileItems: replaced whole
  player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
  key       TEXT    NOT NULL CHECK (key IN ('KeyBindings','ProfileItems')),
  json      TEXT    NOT NULL,
  PRIMARY KEY (player_id, key)
);

-- Per-ship progression (Track B; empty until the upgrade definitions are rebuilt).
CREATE TABLE ship_progress (
  player_id  INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
  ship_id    TEXT    NOT NULL,                 -- spec key
  unlocked   INTEGER NOT NULL DEFAULT 1,       -- everything is free today
  xp         INTEGER NOT NULL DEFAULT 0,
  upgrades   TEXT    NOT NULL DEFAULT '{}',    -- JSON {"Magazine":2,"Afterburner":1,…}
  PRIMARY KEY (player_id, ship_id)
);

-- Server-minted tokens the client echoes back. Not "auth" — Steam is — just routing.
CREATE TABLE session (
  token_hash TEXT    PRIMARY KEY,              -- sha256 of the random token
  kind       TEXT    NOT NULL CHECK (kind IN ('game','match')),
  player_id  INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
  ip         TEXT,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,                 -- game: 24 h; match: 5 min, single-use
  last_seen  INTEGER
);
CREATE INDEX session_player ON session(player_id, kind);
```

Notes:
- `steam_id` is TEXT so the same value survives JSON, logs, and any future JS/Mongo
  tooling without 2^53 precision loss. SQLite's INTEGER would also hold it.
- **Two clients on one box** (same SteamID): with `MB_ALLOW_DUP_STEAM=1` (default) a
  second concurrent Authenticate from the same SteamID + IP gets a *shadow* player whose
  `steam_id` is `"<sid>#2"`. It is a real row, so its profile/currency persist too, and
  the `#n` suffix keeps the `UNIQUE` constraint honest.
- `stat` is a cache: `rebuild_stats(player_id)` recomputes it from `match_player`.
  Reward rules can change later and the ledger/matches remain authoritative.
- Everything the client sends back to us is stored verbatim (`profile_kv`,
  `profile_blob`); everything the server decides is typed. That split is the whole
  schema philosophy.

### What the client sees (unchanged wire)

| Endpoint field | Source |
|---|---|
| `UberId` | `player.id` |
| `UberName` / `DisplayName` | `player.display_name` |
| `VirtualCurrency` | `wallet` rows → `{"CR":…, "H3":…}` |
| `UserTitleData` | `stat` rows (currently `{}`; the client reads it as a string map) |
| `Profile.CustomizationData` | `profile_kv` → `[{"Name","Value"}…]` |
| `Profile.KeyBindings` / `ProfileItems` | `profile_blob` |
| `SessionTicket` | new `session` row, kind `game` |
| Matchmake `Ticket` | new `session` row, kind `match` (consumed by `gs_stub`) |

## 4. Store API (`mbdata.py`, the only code touching the DB)

```python
store = Store(os.path.join(MB_DATA_DIR, "moonbreakers.db"))       # migrates on open

store.player_for_steam(steam_id, ip, allow_dup=True) -> Player   # create-or-get (+ shadow rule)
store.set_display_name(player_id, name, source='manual')
store.sync_steam_persona(player_id)                              # no-op without STEAM_API_KEY
store.new_session(player_id, kind, ttl_s, ip) -> token           # raw token returned once
store.session(token, kind) -> Player | None                      # touches last_seen
store.consume_match_ticket(token) -> Player | None                # single-use
store.profile(player_id) -> {"CustomizationData": {...}, "KeyBindings": [...], "ProfileItems": [...]}
store.update_profile(player_id, custom=None, keybindings=None, items=None)  # upsert / replace
store.balances(player_id) -> {"CR": int, "H3": int}
store.grant(player_id, currency, delta, reason, match_id=None) -> int   # atomic, refuses < 0
store.match_start(mode, region) -> match_id
store.match_end(match_id, winner_team, players=[{player_id, team, ship_id, kills, …}])
                                                                   # writes match_player, rolls up stat, grants rewards
store.stats(player_id) -> {name: value}
store.leaderboard(stat, n=20)
```

CLI (`python3 src/mbdata.py …`): `migrate-json ubernet_profile.json`, `players`,
`rename <id> <name>`, `grant <id> CR 500 admin`, `sync-steam`, `backup`, `export`.

## 5. The same record as a MongoDB document (if the choice is ever revisited)

```js
// players — one document per player, _id = UberId (int)
{ _id: 1, steamId: "76561198012345678", displayName: "Player1", nameSource: "default",
  steamPersona: null, steamSyncedAt: null, createdAt: ISODate(), lastSeenAt: ISODate(),
  isAdmin: false, isBanned: false,
  wallet: { CR: 50000, H3: 5000 },
  stats:  { matches: 0, wins: 0, kills: 0, deaths: 0, xp: 0 },
  profile: { customization: { "HELPID_Main_Menu_First_Time": "1", … },
             keyBindings: [], items: [] },
  ships:  { "LT_FTR_1_GOV": { unlocked: true, xp: 0, upgrades: {} } } }
// indexes: { steamId: 1 } unique
// ledger  — { playerId, currency, delta, reason, matchId, ts }   index { playerId: 1, ts: -1 }
// matches — { _id, mode, region, startedAt, endedAt, winnerTeam, players: [ {playerId, team, ship, kills, …} ] }
// sessions— { _id: tokenHash, kind, playerId, ip, expiresAt }    TTL index on expiresAt
```

Spend is `updateOne({_id, "wallet.CR": {$gte: cost}}, {$inc: {"wallet.CR": -cost}})`
plus a ledger insert; earn is a plain `$inc`. Profile upsert is `$set` on dotted keys.
Everything in §3/§4 maps 1:1, which is why the `Store` boundary is worth keeping.

## 6. Migration from `ubernet_profile.json`

Each top-level `UberId` becomes a `player` row with the same `id`, `steam_id =
"legacy:<id>"`, `display_name = "Player<id>"`, its `CustomizationData` →
`profile_kv`, `KeyBindings`/`ProfileItems` → `profile_blob`, and one `migration`
ledger row per currency. The first real Steam login is a *new* player; an admin can
re-point a legacy row with `mbdata.py claim <legacy-id> <steam_id>` (moves the
`steam_id` onto the old row and deletes the fresh one) if the old progress matters.

## 7. Implementation order

1. `mbdata.py` + schema + migrations + `tests/test_mbdata.py` (in-memory DB). No stub
   changes.
2. `ubernet_stub.py`: parse SteamID; replace `_PROFILES`, `_accounts_by_ticket`,
   `_VIRTUAL_CURRENCY`, `_grant_currency` with the store; unknown `X-Authorization`
   → 401 instead of the silent "account 1" fallback.
3. Matchmake mints a `match` ticket; `gs_stub` consumes it on connect (name from DB,
   drops the hand-synced `PLAYER_NAME`); `_declare_winner` → `store.match_end(...)`.
4. Optional: `STEAM_API_KEY` env + `sync_steam_persona` on login when online.
5. GUI test: two boxes, both get their own persistent row across restarts; one-box
   two-client shadow case.
