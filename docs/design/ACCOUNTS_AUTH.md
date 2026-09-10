# Accounts, persistence & authentication — design

Status: **proposal** (2026-09-10). Replaces the login-order account scheme and the
`ubernet_profile.json` store described in `docs/ARCHITECTURE.md` §1 / ROADMAP Track B.

## 0. TL;DR

- **One SQLite file** (`$MB_DATA_DIR/moonbreakers.db`, WAL mode) behind a small shared
  module `mbdata.py`, used directly by `ubernet_stub.py` **and** every `gs_stub.py`
  instance. Replaces `ubernet_profile.json`; no HTTP hop between stubs for rewards.
- **Identity ≠ account ≠ session.** The game client only ever proves a *Steam identity*
  (SteamID64 parsed from the Authenticate ticket). Username/password lives on the
  *account*; a Steam identity is *linked* to an account once. Social logins later = more
  identity rows; MFA later = one more step in the portal login, game path untouched.
- **Game login needs no typing.** Returning SteamIDs map straight to their account.
  First-time SteamIDs get an auto-created *guest* account (open mode, default) that can
  be claimed later from the account portal — nothing is lost.
- **Match identity via the matchmake ticket.** Matchmake mints a short-lived, single-use
  ticket bound to the account; the client already hands it to `gs_stub` verbatim as its
  first message, so `gs_stub` resolves player name / account id from the DB instead of
  the hardcoded `PLAYER_NAME`.
- **Portal** = a few plain-HTML routes on the existing `:8080` handler (`/account/…`):
  register, login, link, change password. Passwords hashed with stdlib `hashlib.scrypt`.

## 1. What the client gives us (constraints)

| Input | Where | Stable? | Evidence |
|---|---|---|---|
| Steam session ticket (hex, JSON `AuthData.SessionTicket`) | `POST /GC/Authenticate_v2` | **SteamID64 yes**, ticket bytes no | GC-token header: `[u32 len=20][u64 token][u64 steamid LE][u32 gen]` → offset 12. Both logged tickets from one box decode to `76561198080063520`; AppID 208030 appears in the ownership section. |
| `X-Authorization: <SessionTicket we returned>` | every later HTTP call | per login | already used by `_account_for()` |
| Matchmake `Ticket` string | first TCP message to `gs_stub` (`[u8 len][bytes]`) | per matchmake | `logs/gs_stub.log`: `login msg 13b: b'gameticket123'` |
| Source IP | TCP | per machine | — |
| Baked base URL | 32-byte NUL-padded slot in the exe | per build | too short to carry a token for 3-octet IPs |

**The client has no username/password UI and never simulates authority**, so every
credential decision is server-side. Two clients on one machine share a SteamID (dev
testing) — that case must keep working.

## 2. Model

```
identity (steam:7656…, discord:…, google:…)  ──N:1──▶  account (id = UberId,
                                                        username?, password_hash?,
session (token_hash, kind=web|game|match) ──N:1──▶       display_name, is_guest)
                                                          │
                                       ┌──────────────────┼──────────────────┐
                                  profile_kv           wallet+ledger        stats / match_player
                              (CustomizationData,   (CR, H3; append-only    (UserTitleData, K/D,
                               KeyBindings, items)   deltas w/ reason)        per-match rows)
```

- **account** — the persistent player. `id` is what the client sees as `UberId`.
  `username`/`password_hash` are NULL for guests. `display_name` is what the game shows.
- **identity** — `(provider, subject)` unique; `steam/76561198080063520` today,
  `discord/<id>` etc. later. Linking/unlinking is just inserting/deleting a row.
- **session** — one table, three kinds: `web` (portal cookie), `game` (the UberNet
  `SessionTicket` echoed as `X-Authorization`), `match` (matchmake ticket; single-use,
  5-min TTL; consumed by `gs_stub` on connect). Only the SHA-256 of the token is stored.
- **wallet + ledger** — balances are a cache of `SUM(ledger.delta)`; every earn/spend is
  a ledger row with a `reason` (`match_win`, `purchase:<item>`, `admin`, `migration`) and
  optional `match_id`, so rewards are auditable and can be re-derived.

## 3. Schema (SQLite, `mbdata.py` owns it, versioned with `PRAGMA user_version`)

```sql
CREATE TABLE account (
  id            INTEGER PRIMARY KEY,               -- == UberId
  username      TEXT UNIQUE COLLATE NOCASE,        -- NULL for guests
  password_hash TEXT,                              -- "scrypt$n$r$p$salt$hash", NULL for guests
  display_name  TEXT NOT NULL,
  is_guest      INTEGER NOT NULL DEFAULT 1,
  is_admin      INTEGER NOT NULL DEFAULT 0,
  created_at    INTEGER NOT NULL, last_login_at INTEGER
);
CREATE TABLE identity (
  provider   TEXT NOT NULL, subject TEXT NOT NULL,  -- ('steam','76561198080063520')
  account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
  linked_at  INTEGER NOT NULL,
  PRIMARY KEY (provider, subject)
);
CREATE TABLE session (
  token_hash TEXT PRIMARY KEY,                     -- sha256(token)
  kind       TEXT NOT NULL CHECK (kind IN ('web','game','match')),
  account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, last_seen INTEGER,
  meta       TEXT                                  -- json: {"ip":..,"region":..,"csrf":..}
);
CREATE TABLE link_code (                           -- portal → game one-time pairing
  code TEXT PRIMARY KEY, account_id INTEGER NOT NULL, ip TEXT, expires_at INTEGER NOT NULL
);
CREATE TABLE profile_kv (                          -- CustomizationData
  account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
  name TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (account_id, name)
);
CREATE TABLE profile_json (                        -- KeyBindings, ProfileItems, future blobs
  account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
  key TEXT NOT NULL, json TEXT NOT NULL, PRIMARY KEY (account_id, key)
);
CREATE TABLE wallet (
  account_id INTEGER NOT NULL REFERENCES account(id) ON DELETE CASCADE,
  currency TEXT NOT NULL, balance INTEGER NOT NULL, PRIMARY KEY (account_id, currency)
);
CREATE TABLE ledger (
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, currency TEXT NOT NULL,
  delta INTEGER NOT NULL, reason TEXT NOT NULL, match_id INTEGER, ts INTEGER NOT NULL
);
CREATE TABLE match (
  id INTEGER PRIMARY KEY, mode TEXT, region TEXT, started_at INTEGER, ended_at INTEGER,
  winner_team INTEGER
);
CREATE TABLE match_player (
  match_id INTEGER NOT NULL, account_id INTEGER NOT NULL, team INTEGER,
  kills INTEGER DEFAULT 0, deaths INTEGER DEFAULT 0, score INTEGER DEFAULT 0,
  PRIMARY KEY (match_id, account_id)
);
CREATE TABLE stat (                                -- UserTitleData / lifetime counters
  account_id INTEGER NOT NULL, name TEXT NOT NULL, value INTEGER NOT NULL,
  PRIMARY KEY (account_id, name)
);
```

Why SQLite and not the JSON file: several processes write it (ubernet + one gs_stub per
mode/region), we want atomic earn/spend, and it is stdlib. Why not Postgres: nothing
here needs it; a LAN box with one file to back up is the whole point. `PRAGMA
journal_mode=WAL; busy_timeout=5000; foreign_keys=ON`. Each process opens its own
connection per thread (`threading.local`), `check_same_thread=False` not needed.

## 4. `mbdata.py` — the only code that touches the DB

```python
store = mbdata.Store(path=os.path.join(MB_DATA_DIR, "moonbreakers.db"))   # migrates on open

# identity / accounts
store.account_for_steam(steamid64, ip, *, mode)      -> Account   # §5.1 rules
store.register(username, password, display_name)     -> Account
store.verify_password(username, password)             -> Account | None
store.set_password(account_id, new_password)
store.link_identity(account_id, provider, subject)    # merges guest if needed (§5.3)
store.unlink_identity(account_id, provider, subject)
# sessions
store.new_session(account_id, kind, ttl_s, meta={})  -> token         # returns raw token once
store.session(token, kind)                           -> Session | None  # touches last_seen
store.consume(token, kind="match")                   -> Session | None  # single-use
store.revoke(token) / store.revoke_all(account_id, kind=None)
# link codes
store.new_link_code(account_id, ip, ttl_s=600)       -> "ABCD-1234"
store.claim_link_code(code, steamid64)               -> Account | None
# profile
store.get_profile(account_id) -> {"CustomizationData":{}, "KeyBindings":[], "ProfileItems":[]}
store.update_profile(account_id, custom=None, keybindings=None, items=None)
# economy
store.balances(account_id)                           -> {"CR": int, "H3": int}
store.grant(account_id, currency, delta, reason, match_id=None) -> int  # atomic, clamps ≥0
# matches / stats
store.match_start(mode, region) -> match_id ; store.match_end(match_id, winner_team)
store.match_player(match_id, account_id, team, **counters)
store.stat_add(account_id, name, delta)
```

Passwords: `hashlib.scrypt(pw, salt=16 random bytes, n=2**15, r=8, p=1)`; stored as
`scrypt$32768$8$1$<b64 salt>$<b64 hash>` so parameters can be raised (or swapped for
argon2 if a dep is ever acceptable) without a migration; compare with
`hmac.compare_digest`. Tokens: `secrets.token_urlsafe(32)`; DB keeps only the hash.

## 5. Flows

### 5.1 Game login (`POST /GC/Authenticate_v2`) — no user interaction

1. Parse `AuthData.SessionTicket` hex → SteamID64 at byte 12 (LE u64). Malformed ticket
   → fall back to synthetic subject `anon:<ip>` so a broken Steam client still plays.
2. `identity(steam, sid)` exists → that account.
   Else, by **`MB_AUTH_MODE`**:
   - `open` (default, LAN party): create guest account `display_name="Player<N>"`, link
     the identity, continue.
   - `strict`: same, but the guest is flagged and cannot persist economy beyond the
     session (wallet writes rejected) until claimed via the portal. Still lets them into
     the match, because `Registered:false` would trigger the browser flow that dies under
     Wine.
3. **Same-machine duplicate** (dev): if that SteamID already holds a *live* `game`
   session from the same IP within the last N minutes, and `MB_ALLOW_DUP_STEAM=1`
   (default on, it is how we test), allocate/reuse a shadow guest `Player2…` for this
   login instead of sharing the account. Off = second login simply reuses the account.
4. Mint a `game` session (TTL 24 h, meta ip) → returned as `SessionTicket`; `UberId` =
   account id; `DisplayName` = account display name; currency from `store.balances`.
5. Every later HTTP call resolves `X-Authorization` via `store.session(tok, "game")`.
   Unknown/expired token → HTTP 401 instead of today's silent "account 1" fallback.

### 5.2 Portal (username/password) — `/account/*` on the same `:8080` handler

Plain HTML forms, cookie `mb_session` (HttpOnly, SameSite=Lax, `web` session 30 d),
hidden CSRF field = per-session random stored in `session.meta`. Login attempts limited
per IP (in-memory token bucket, 5/min).

| Route | Does |
|---|---|
| `GET /account/` | login / register form; or "me" page when logged in |
| `POST /account/register` | `store.register`; first account ever becomes admin |
| `POST /account/login`, `/logout` | `verify_password` → `web` session cookie |
| `GET /account/me` | display name, linked identities, balances, recent ledger, **link code** button |
| `POST /account/link-code` | `new_link_code` → shows `ABCD-1234` valid 10 min |
| `POST /account/unlink` | remove an identity row |
| `POST /account/password` | change password (requires current) |
| `GET /admin/…` (is_admin) | list accounts, grant currency, reset password, export JSON |

LAN is plain HTTP; passwords cross the wire in clear. Fine for a trusted LAN, documented;
put a TLS reverse proxy in front if the portal is ever exposed further.

### 5.3 Linking the game client to a password account (one-time)

The game cannot type a code, so pairing goes through the **launcher**, which already
prompts for the server IP (`mb_lan.bat` / `run_game.sh`):

1. Player registers or logs in on the portal from any browser, clicks *Link this game
   client*, gets `ABCD-1234`.
2. Launcher prompt: `Link code (blank to skip):`. If given, the launcher does
   `POST /account/claim {"code":"ABCD-1234"}` (curl / PowerShell `Invoke-WebRequest`) and
   the server records `link_code.ip = <client ip>`, then starts the game as usual.
3. On the next `Authenticate_v2` from that IP within 10 min, `claim_link_code(code, sid)`
   binds the identity:
   - identity unbound → insert row for the account.
   - identity bound to a **guest** → **merge** guest into the account (move `profile_*`,
     `ledger`, `match_player`, `stat` rows; wallet = sum; delete guest), so progress made
     before registering carries over.
   - identity bound to another **real** account → refuse; portal shows "unlink there first".
4. From then on the SteamID resolves directly (§5.1 step 2); no more codes.

Fallback for people who only ever play from one machine and never open the portal:
nothing to do — the guest account persists across sessions by SteamID.

### 5.4 Match identity (`POST /GameAcquisition/Matchmake` → `gs_stub`)

- Matchmake: `store.new_session(account_id, "match", ttl_s=300, meta={"region":…})`
  returned as `Ticket` (replaces the constant `gameticket123`).
- `gs_stub` connect: `store.consume(login_msg, "match")` → `account_id`, `display_name`.
  Missing/expired → close the socket (or, `MB_AUTH_MODE=open`, admit as `Player<slot>`
  guest so a stale client still plays). `cl.name` comes from the DB; the `PLAYER_NAME`
  sync-by-hand comment goes away.
- Match end (`_declare_winner`): `match_end`, one `match_player` row per client,
  `store.grant(acct, "CR", …, reason="match_win"/"match_play", match_id=…)`. No HTTP call
  to `ubernet_stub` is needed; both processes share the DB file.

## 6. Migration from `ubernet_profile.json`

`python3 mbdata.py migrate ubernet_profile.json`: each top-level `UberId` → guest account
with the same `id` and `display_name="Player<id>"`, its `CustomizationData`,
`KeyBindings`, `ProfileItems`, and a `migration` ledger row per currency. The next login
from a SteamID creates a *new* guest; the old `Player1` progress can be claimed by an
admin re-pointing an identity (`/admin`), or just ignored — the current data is
starting balances plus "tutorial seen" flags.

Ops: `python3 mbdata.py backup` (uses `Connection.backup()` → `moonbreakers.db.bak`),
`export` (JSON dump), `user add|passwd|list|link|unlink`. Docker: the DB lives on the
existing `moonbreakers-state` volume, nothing new to mount.

## 7. Later: social login and MFA

- **Social** (Discord/Google OAuth): portal-only. Callback → `link_identity(account,
  "discord", id)` or create account; game path never changes.
- **MFA** (TOTP): `mfa` table `(account_id, secret, recovery_codes)`; portal login gets a
  second step; `web` sessions carry `meta.mfa=true`. Again game path unchanged, because
  the game authenticates with the Steam identity, not the password.
- **Steam ticket signature check**: the ownership section is RSA-signed by Steam with a
  public key that ships in steamclient; verifying it would stop a forged SteamID on a
  hostile LAN. Not worth it for friends-only play; slot is in `parse_steam_ticket()`.

## 8. Implementation order (each a small PR, all testable without the GUI except the last)

1. `mbdata.py` + schema + `migrate`/`user` CLI + unit tests (`tests/test_mbdata.py`,
   in-memory DB). No stub changes yet.
2. `ubernet_stub.py`: swap `_PROFILES`/`_accounts_by_ticket`/`_VIRTUAL_CURRENCY` for the
   store; SteamID parse; `MB_AUTH_MODE`; 401 on unknown tickets. Behaviour for an existing
   one-box setup is unchanged except stable identity across restarts.
3. Matchmake ticket + `gs_stub` consume → names from DB; rewards at `_declare_winner`.
4. Portal routes + launcher link-code prompt (`mb_lan.bat`, `mb_setip.ps1`, `run_game.sh`,
   `build_lan_client.sh` regenerates the bat).
5. GUI test: two machines, register on portal, link, play, check ledger; then one-box
   two-client dup-Steam regression.

## 9. Rejected alternatives

- **Keep login-order accounts** — wrong player gets someone else's progress whenever
  join order changes; no way to log in "as" anyone.
- **Token in the baked URL** (`http://ip:8080/<tok>/`) — 32-byte slot leaves ≤3 chars
  for 3-octet IPs; would also need the cave enlarged.
- **`Registered:false` to force the original UberNet web-register flow** — ShellExecuteA
  path dies under Wine (AUTH_2026-05).
- **gs_stub → ubernet HTTP for rewards** — extra failure mode and a second copy of the
  account model; a shared SQLite file is simpler and already process-safe.
- **JSON file with a lock** — fine for one writer, not for N processes; no atomic
  earn/spend; grows unbounded with ledger rows.
