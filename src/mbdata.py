#!/usr/bin/env python3
"""mbdata.py — persistent player data for the Moon Breakers LAN revival.

The ONLY code that touches the database. Used by ubernet_stub.py (auth, profile,
currency) and every gs_stub.py instance (match results). Design + rationale:
docs/design/PLAYER_DATA.md.

    store = Store(os.path.join(MB_DATA_DIR, "moonbreakers.db"))   # migrates on open
    p = store.player_for_steam("76561198080063520", ip="192.168.1.20")
    tok = store.new_session(p.id, "game", ttl_s=86400, ip="192.168.1.20")
    store.session(tok, "game")                                   # -> Player
    store.grant(p.id, "CR", 500, "match_win", match_id=7)

Identity is the SteamID64 parsed from the client's Steam session ticket
(`parse_steam_ticket`). There are no passwords: sessions are server-minted routing
tokens the client echoes back (X-Authorization / matchmake ticket).

Storage: one SQLite file, WAL mode, multi-process safe (ubernet + one gs_stub per
mode). One connection per Store, serialised by a lock — throughput is irrelevant at
LAN scale, simplicity is not.

CLI:  python3 src/mbdata.py [--db PATH] players|rename|grant|claim|migrate-json|backup|export
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import sqlite3
import struct
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

# ── Constants ────────────────────────────────────────────────────────────────────
CUR_CRED = "CR"   # Cred (soft currency)
CUR_HE3 = "H3"    # He-3 (premium currency)
CURRENCIES = (CUR_CRED, CUR_HE3)
DEFAULT_STARTING = {CUR_CRED: 50000, CUR_HE3: 5000}

SESSION_KINDS = ("game", "match")
NAME_SOURCES = ("default", "steam", "manual")
BLOB_KEYS = ("KeyBindings", "ProfileItems")

DEFAULT_DB = os.path.join(
    os.environ.get("MB_DATA_DIR", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "moonbreakers.db")

# Fresh-profile defaults: every known first-time/help prompt already seen, so a
# brand-new player starts with tutorials OFF. Mirrors ubernet_stub._DEFAULT_HELP_SEEN.
DEFAULT_CUSTOMIZATION = {
    "HELPID_Main_Menu_First_Time": "1",
    "HELPID_First_Time_Instructions": "1",
    "HELPID_Hangar_First_Time": "1",
    "HELPID_Lobby_First_Time": "1",
    "HELPID_Options_First_Time": "1",
    "HELPID_Upgrades_First_Time": "1",
    "HELPID_Light_Fighter_Description": "1",
    "HELPID_Medium_Fighter_Description": "1",
    "HELPID_Heavy_Fighter_Description": "1",
    "HELPID_Bomber_Description": "1",
    "HELPID_Carrier_Assault_Description": "1",
}


# ── Errors ───────────────────────────────────────────────────────────────────────
class MbDataError(Exception):
    pass


class InsufficientFunds(MbDataError):
    pass


class NotFound(MbDataError):
    pass


# ── Steam ticket parsing ─────────────────────────────────────────────────────────
@dataclass(frozen=True)
class SteamTicket:
    steam_id: str          # SteamID64 as decimal text
    gen_time: int          # unix ts the GC token was generated
    app_id: Optional[int]  # from the ownership ticket, if present/parseable


def parse_steam_ticket(ticket_hex: str) -> Optional[SteamTicket]:
    """Parse a Steam auth session ticket (hex, as sent in AuthData.SessionTicket).

    Layout: [u32 gcTokenLen=20][u64 token][u64 steamid LE][u32 genTime]
            [u32 sessionHdrLen][sessionHdr]
            [u32 ownershipLen][u32 ticketLen][u32 version][u64 steamid][u32 appid]...[sig]
    The GC token's SteamID is authoritative here; the ownership section is only used
    for the AppID cross-check. The RSA signature is NOT verified (LAN trust model).
    Returns None on anything malformed.
    """
    try:
        b = bytes.fromhex(ticket_hex.strip())
    except (ValueError, AttributeError):
        return None
    if len(b) < 24:
        return None
    gc_len, = struct.unpack_from("<I", b, 0)
    if gc_len != 20:
        return None
    steam_id, gen = struct.unpack_from("<QI", b, 12)
    if steam_id >> 56 != 0x01:            # universe=1 (public) in the top byte
        return None
    app_id = None
    try:
        off = 4 + gc_len
        hdr_len, = struct.unpack_from("<I", b, off)
        off += 4 + hdr_len
        _own_len, = struct.unpack_from("<I", b, off)
        _tlen, _ver, own_sid, app = struct.unpack_from("<IIQI", b, off + 4)
        if own_sid == steam_id:
            app_id = app
    except struct.error:
        pass
    return SteamTicket(steam_id=str(steam_id), gen_time=gen, app_id=app_id)


# ── Match scoring (media/roids/specs/scoring/<mode>.json) ────────────────────────
# The original scoring spec is a table of per-event multipliers on `xpBase` (100).
# The community guide's bounty figures (250/500/1000 Cred at 500/800/1500 score) are
# exactly xpBounty/xpThreshold × xpBase, so Cred earned == match score in these units.
SCORING_EVENTS = {           # counter name -> spec key
    "kills":            "xpPerShipKill",
    "assists":          "xpPerShipKillAssist",
    "carrier_kills":    "xpPerCarrierKill",
    "turret_kills":     "xpPerTurretKill",
    "torpedo_kills":    "xpPerTorpedoKill",
    "torpedo_hits":     "xpPerTorpedoSuccess",
    "flag_pickups":     "xpPerFlagPickup",
    "flag_kills":       "xpPerFlagKill",
    "flag_retrievals":  "xpPerFlagRetrivial",   # sic (spec spelling)
    "flag_returns":     "xpPerFlagReturn",
    "flag_caps":        "xpPerFlagCapture",
}


BOUNTY_COUNTER = "bounty"   # Cred, not an event count (highValueTargetList)


def match_score(scoring: dict, counters: dict, won: bool, played: bool = True,
                minutes_remaining: float = 0.0) -> int:
    """Score (= Cred) for one player from a scoring spec dict and event counters.
    Unknown counters are ignored; missing spec keys count as 0. `bounty` is the Cred
    already won by killing high-value targets (match_stats.bounty), added as is."""
    base = float(scoring.get("xpBase", 100.0))
    total = 0.0
    for name, key in SCORING_EVENTS.items():
        n = counters.get(name, 0) or 0
        if n:
            total += float(scoring.get(key, 0.0)) * float(n)
    if played:
        total += float(scoring.get("xpBonusForPlaying", 0.0))
    if won:
        total += float(scoring.get("xpBonusForWinning", 0.0))
        total += float(scoring.get("xpBonusPerMinuteRemaining", 0.0)) * max(0.0, minutes_remaining)
    return int(round(base * total)) + int(counters.get(BOUNTY_COUNTER, 0) or 0)


# ── Rows ─────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Player:
    id: int
    steam_id: str
    display_name: str
    name_source: str
    created_at: int
    last_seen_at: Optional[int]
    is_admin: bool
    is_banned: bool

    @property
    def is_shadow(self) -> bool:
        return "#" in self.steam_id

    @property
    def base_steam_id(self) -> str:
        return self.steam_id.split("#", 1)[0]


@dataclass(frozen=True)
class Session:
    kind: str
    player_id: int
    ip: Optional[str]
    created_at: int
    expires_at: int


# ── Schema / migrations ──────────────────────────────────────────────────────────
# Append new versions; never edit an applied one.
MIGRATIONS = [
    # v1 — initial schema (docs/design/PLAYER_DATA.md §3)
    """
    CREATE TABLE player (
      id              INTEGER PRIMARY KEY,
      steam_id        TEXT    NOT NULL UNIQUE,
      display_name    TEXT    NOT NULL,
      name_source     TEXT    NOT NULL DEFAULT 'default'
                      CHECK (name_source IN ('default','steam','manual')),
      steam_persona   TEXT,
      steam_synced_at INTEGER,
      avatar_url      TEXT,
      created_at      INTEGER NOT NULL,
      last_seen_at    INTEGER,
      is_admin        INTEGER NOT NULL DEFAULT 0,
      is_banned       INTEGER NOT NULL DEFAULT 0,
      notes           TEXT
    );
    CREATE TABLE wallet (
      player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
      currency  TEXT    NOT NULL CHECK (currency IN ('CR','H3')),
      balance   INTEGER NOT NULL CHECK (balance >= 0),
      PRIMARY KEY (player_id, currency)
    );
    CREATE TABLE match (
      id          INTEGER PRIMARY KEY,
      mode        TEXT    NOT NULL,
      region      TEXT,
      started_at  INTEGER NOT NULL,
      ended_at    INTEGER,
      winner_team INTEGER
    );
    CREATE TABLE ledger (
      id        INTEGER PRIMARY KEY,
      player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
      currency  TEXT    NOT NULL,
      delta     INTEGER NOT NULL,
      reason    TEXT    NOT NULL,
      match_id  INTEGER REFERENCES match(id),
      ts        INTEGER NOT NULL
    );
    CREATE INDEX ledger_player_ts ON ledger(player_id, ts);
    CREATE TABLE stat (
      player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
      name      TEXT    NOT NULL,
      value     INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY (player_id, name)
    );
    CREATE TABLE match_player (
      match_id  INTEGER NOT NULL REFERENCES match(id) ON DELETE CASCADE,
      player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
      team      INTEGER NOT NULL,
      ship_id   TEXT,
      kills     INTEGER NOT NULL DEFAULT 0,
      deaths    INTEGER NOT NULL DEFAULT 0,
      assists   INTEGER NOT NULL DEFAULT 0,
      score     INTEGER NOT NULL DEFAULT 0,
      extra     TEXT,
      PRIMARY KEY (match_id, player_id)
    );
    CREATE TABLE profile_kv (
      player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
      name      TEXT    NOT NULL,
      value     TEXT    NOT NULL,
      PRIMARY KEY (player_id, name)
    );
    CREATE TABLE profile_blob (
      player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
      key       TEXT    NOT NULL CHECK (key IN ('KeyBindings','ProfileItems')),
      json      TEXT    NOT NULL,
      PRIMARY KEY (player_id, key)
    );
    CREATE TABLE ship_progress (
      player_id INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
      ship_id   TEXT    NOT NULL,
      unlocked  INTEGER NOT NULL DEFAULT 1,
      xp        INTEGER NOT NULL DEFAULT 0,
      upgrades  TEXT    NOT NULL DEFAULT '{}',
      PRIMARY KEY (player_id, ship_id)
    );
    CREATE TABLE session (
      token_hash TEXT    PRIMARY KEY,
      kind       TEXT    NOT NULL CHECK (kind IN ('game','match')),
      player_id  INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
      ip         TEXT,
      created_at INTEGER NOT NULL,
      expires_at INTEGER NOT NULL,
      last_seen  INTEGER
    );
    CREATE INDEX session_player ON session(player_id, kind);
    """,
    # v2 — owned store items (s70: a ship upgrade = ObjectName SHIPUPGRADE_n + Annotation
    # "<ship><suffix>_<n>", see upgrades.py)
    """
    CREATE TABLE item (
      player_id   INTEGER NOT NULL REFERENCES player(id) ON DELETE CASCADE,
      object_name TEXT    NOT NULL,
      annotation  TEXT    NOT NULL DEFAULT '',
      unit_id     TEXT    NOT NULL,
      acquired_at INTEGER NOT NULL,
      PRIMARY KEY (player_id, object_name, annotation)
    );
    """,
    # v3 — match records for analytics/admin (s72): the level played and why the match ended
    # (win|timeout|admin|abandoned). region = the hosting game server ("gs:<port>").
    """
    ALTER TABLE match ADD COLUMN level TEXT;
    ALTER TABLE match ADD COLUMN end_reason TEXT;
    CREATE INDEX match_mode ON match(mode, id);
    CREATE INDEX match_player_player ON match_player(player_id, match_id);
    CREATE INDEX ledger_reason ON ledger(reason, id);
    """,
]
SCHEMA_VERSION = len(MIGRATIONS)
# Headline lifetime stats shown in player lists (all derived from match_player rows).
SUMMARY_STATS = ("matches", "wins", "losses", "kills", "deaths", "assists", "score")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ── Store ────────────────────────────────────────────────────────────────────────
class Store:
    """All persistence. Thread-safe (one connection, one re-entrant lock).

    path:      sqlite file, or ":memory:" for tests.
    starting:  starting balances granted to a new player (ledger reason 'starting').
    dup_window_s: an Authenticate for a SteamID that already got a *game* session from
               the same IP within this many seconds is treated as a SECOND client on
               the same box (dev testing) and gets a shadow player "<sid>#2". Outside
               the window it's a relaunch: same player, older game sessions revoked.
    clock:     time source (injectable for tests).
    """

    def __init__(self, path: str = DEFAULT_DB, *, starting: Optional[dict] = None,
                 dup_window_s: int = 120, clock: Callable[[], float] = time.time):
        self.path = path
        self.starting = dict(DEFAULT_STARTING if starting is None else starting)
        self.dup_window_s = dup_window_s
        self.clock = clock
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None,
                                   timeout=5.0)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA busy_timeout=5000")
        # ubernet_stub and every gs_stub open a brand-new DB at the same moment. Switching it to WAL
        # and migrating need exclusive locks, and SQLite answers a lock-upgrade deadlock with an
        # immediate "database is locked" (no busy wait) — so retry the setup with jitter.
        for attempt in range(60):
            try:
                if path != ":memory:":
                    self._db.execute("PRAGMA journal_mode=WAL")
                    self._db.execute("PRAGMA synchronous=NORMAL")
                self._db.execute("PRAGMA foreign_keys=ON")
                self._migrate()
                break
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) or attempt == 59:
                    raise
                time.sleep(0.02 + secrets.randbelow(80) / 1000)

    # -- plumbing ------------------------------------------------------------------
    def close(self):
        with self._lock:
            self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def __del__(self):
        try:
            self._db.close()
        except Exception:
            pass

    def now(self) -> int:
        return int(self.clock())

    class _Tx:
        def __init__(self, store: "Store"):
            self.s = store

        def __enter__(self):
            self.s._lock.acquire()
            self.s._db.execute("BEGIN IMMEDIATE")
            return self.s._db

        def __exit__(self, et, ev, tb):
            try:
                if et is None:
                    self.s._db.execute("COMMIT")
                else:
                    self.s._db.execute("ROLLBACK")
            finally:
                self.s._lock.release()
            return False

    def _tx(self) -> "Store._Tx":
        return Store._Tx(self)

    def _q(self, sql: str, args: tuple = ()) -> list:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _one(self, sql: str, args: tuple = ()):
        rows = self._q(sql, args)
        return rows[0] if rows else None

    @staticmethod
    def _statements(script: str):
        buf = ""
        for line in script.splitlines(keepends=True):
            buf += line
            if sqlite3.complete_statement(buf):
                if buf.strip():
                    yield buf
                buf = ""
        if buf.strip():
            yield buf

    def _migrate(self):
        with self._lock:
            v = self._db.execute("PRAGMA user_version").fetchone()[0]
            if v > SCHEMA_VERSION:
                raise MbDataError(f"db schema v{v} is newer than this code (v{SCHEMA_VERSION})")
            if v == SCHEMA_VERSION:
                return
            # ubernet_stub and every gs_stub open the DB at once: BEGIN IMMEDIATE takes the
            # write lock first, and the version is re-read inside it, so a process that lost
            # the race skips what the winner already applied. Statements run one by one
            # (executescript would commit the open transaction).
            self._db.execute("BEGIN IMMEDIATE")
            try:
                v = self._db.execute("PRAGMA user_version").fetchone()[0]
                if v > SCHEMA_VERSION:
                    raise MbDataError(f"db schema v{v} is newer than this code (v{SCHEMA_VERSION})")
                for i in range(v, SCHEMA_VERSION):
                    for stmt in self._statements(MIGRATIONS[i]):
                        self._db.execute(stmt)
                    self._db.execute(f"PRAGMA user_version={i + 1}")
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    @property
    def schema_version(self) -> int:
        return self._one("PRAGMA user_version")[0]

    @staticmethod
    def _player(row) -> Player:
        return Player(id=row["id"], steam_id=row["steam_id"], display_name=row["display_name"],
                      name_source=row["name_source"], created_at=row["created_at"],
                      last_seen_at=row["last_seen_at"], is_admin=bool(row["is_admin"]),
                      is_banned=bool(row["is_banned"]))

    # -- players ---------------------------------------------------------------------
    def player(self, player_id: int) -> Player:
        row = self._one("SELECT * FROM player WHERE id=?", (player_id,))
        if row is None:
            raise NotFound(f"player {player_id}")
        return self._player(row)

    def player_by_steam(self, steam_id: str) -> Optional[Player]:
        row = self._one("SELECT * FROM player WHERE steam_id=?", (str(steam_id),))
        return self._player(row) if row else None

    def players(self) -> list[Player]:
        return [self._player(r) for r in self._q("SELECT * FROM player ORDER BY id")]

    def player_summaries(self) -> list[dict]:
        """Every player with balances and headline stats in one query (admin/analytics lists)."""
        bal = ", ".join(f"COALESCE((SELECT balance FROM wallet w WHERE w.player_id=p.id "
                        f"AND w.currency='{c}'), 0) AS bal_{c}" for c in CURRENCIES)
        st = ", ".join(f"COALESCE((SELECT value FROM stat s WHERE s.player_id=p.id "
                       f"AND s.name='{n}'), 0) AS st_{n}" for n in SUMMARY_STATS)
        out = []
        for r in self._q(f"SELECT p.id, p.steam_id, p.display_name, p.name_source, p.created_at, "
                         f"p.last_seen_at, p.is_admin, p.is_banned, {bal}, {st} "
                         f"FROM player p ORDER BY p.id"):
            d = {k: r[k] for k in ("id", "steam_id", "display_name", "name_source", "created_at",
                                   "last_seen_at")}
            d["is_admin"], d["is_banned"] = bool(r["is_admin"]), bool(r["is_banned"])
            d["balances"] = {c: r[f"bal_{c}"] for c in CURRENCIES}
            d["stats"] = {n: r[f"st_{n}"] for n in SUMMARY_STATS}
            out.append(d)
        return out

    def player_detail(self, player_id: int, recent: int = 10) -> dict:
        """Everything an admin page shows for one player (no session tokens)."""
        with self._lock:
            row = self._one("SELECT * FROM player WHERE id=?", (player_id,))
            if row is None:
                raise NotFound(f"player {player_id}")
            d = dict(row)
            d["is_admin"], d["is_banned"] = bool(d["is_admin"]), bool(d["is_banned"])
            d["balances"] = self.balances(player_id)
            d["stats"] = self.stats(player_id)
            d["items"] = self.items(player_id)
            d["sessions"] = {r["kind"]: {"active": r["n"], "last_seen": r["last"]} for r in self._q(
                "SELECT kind, COUNT(*) AS n, MAX(last_seen) AS last FROM session "
                "WHERE player_id=? AND expires_at>? GROUP BY kind", (player_id, self.now()))}
            d["recent_matches"] = self.matches(limit=recent, player_id=player_id)
        return d

    def _create_player(self, db, steam_id: str, display_name: Optional[str] = None,
                       starting: Optional[dict] = None) -> Player:
        now = self.now()
        cur = db.execute(
            "INSERT INTO player (steam_id, display_name, created_at, last_seen_at) "
            "VALUES (?, ?, ?, ?)", (steam_id, display_name or "", now, now))
        pid = cur.lastrowid
        if not display_name:
            db.execute("UPDATE player SET display_name=? WHERE id=?", (f"Player{pid}", pid))
        for cur_code in CURRENCIES:
            amt = int((self.starting if starting is None else starting).get(cur_code, 0))
            db.execute("INSERT INTO wallet (player_id, currency, balance) VALUES (?,?,?)",
                       (pid, cur_code, amt))
            if amt:
                db.execute("INSERT INTO ledger (player_id, currency, delta, reason, ts) "
                           "VALUES (?,?,?,?,?)", (pid, cur_code, amt, "starting", now))
        db.executemany("INSERT INTO profile_kv (player_id, name, value) VALUES (?,?,?)",
                       [(pid, k, v) for k, v in DEFAULT_CUSTOMIZATION.items()])
        return self._player(db.execute("SELECT * FROM player WHERE id=?", (pid,)).fetchone())

    def create_player(self, steam_id: str, display_name: Optional[str] = None) -> Player:
        """Explicit creation (admin/CLI). Raises on duplicate steam_id."""
        with self._tx() as db:
            if db.execute("SELECT 1 FROM player WHERE steam_id=?", (steam_id,)).fetchone():
                raise MbDataError(f"steam_id {steam_id} already exists")
            return self._create_player(db, steam_id, display_name)

    def player_for_steam(self, steam_id: str, ip: Optional[str] = None, *,
                         allow_dup: bool = True) -> Player:
        """Create-or-get for a game login (Authenticate_v2).

        Same-box duplicate rule (dev): if `allow_dup` and the base player already got a
        game session from this IP within `dup_window_s`, this login is a second client
        → return (create if needed) the next free shadow "<sid>#N" whose own last game
        session is outside the window. Otherwise it's the base player.
        Touches last_seen_at. Does NOT mint a session; call new_session() next.
        """
        steam_id = str(steam_id)
        now = self.now()
        with self._tx() as db:
            base = db.execute("SELECT * FROM player WHERE steam_id=?", (steam_id,)).fetchone()
            if base is None:
                return self._create_player(db, steam_id)
            chosen = base
            if allow_dup and ip is not None:
                n = 1
                while self._recent_game_session(db, chosen["id"], ip, now):
                    n += 1
                    sid = f"{steam_id}#{n}"
                    row = db.execute("SELECT * FROM player WHERE steam_id=?", (sid,)).fetchone()
                    if row is None:
                        chosen = db.execute(
                            "SELECT * FROM player WHERE id=?",
                            (self._create_player(db, sid).id,)).fetchone()
                        break
                    chosen = row
            db.execute("UPDATE player SET last_seen_at=? WHERE id=?", (now, chosen["id"]))
            return self._player(db.execute("SELECT * FROM player WHERE id=?",
                                           (chosen["id"],)).fetchone())

    def _recent_game_session(self, db, player_id: int, ip: str, now: int) -> bool:
        row = db.execute(
            "SELECT 1 FROM session WHERE player_id=? AND kind='game' AND ip=? "
            "AND created_at > ? AND expires_at > ? LIMIT 1",
            (player_id, ip, now - self.dup_window_s, now)).fetchone()
        return row is not None

    def set_display_name(self, player_id: int, name: str, source: str = "manual") -> Player:
        if source not in NAME_SOURCES:
            raise MbDataError(f"bad name_source {source!r}")
        name = name.strip()
        if not name or len(name) > 32:
            raise MbDataError("display name must be 1..32 chars")
        with self._tx() as db:
            if not db.execute("UPDATE player SET display_name=?, name_source=? WHERE id=?",
                              (name, source, player_id)).rowcount:
                raise NotFound(f"player {player_id}")
        return self.player(player_id)

    def set_flags(self, player_id: int, *, is_admin: Optional[bool] = None,
                  is_banned: Optional[bool] = None, notes: Optional[str] = None) -> Player:
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM player WHERE id=?", (player_id,)).fetchone():
                raise NotFound(f"player {player_id}")
            if is_admin is not None:
                db.execute("UPDATE player SET is_admin=? WHERE id=?", (int(is_admin), player_id))
            if is_banned is not None:
                db.execute("UPDATE player SET is_banned=? WHERE id=?", (int(is_banned), player_id))
            if notes is not None:
                db.execute("UPDATE player SET notes=? WHERE id=?", (notes, player_id))
        return self.player(player_id)

    def record_steam_persona(self, player_id: int, persona: str,
                             avatar_url: Optional[str] = None):
        """Store a persona fetched from the Steam Web API; adopts it as the display
        name unless the name was set manually."""
        with self._tx() as db:
            db.execute("UPDATE player SET steam_persona=?, avatar_url=?, steam_synced_at=? "
                       "WHERE id=?", (persona, avatar_url, self.now(), player_id))
            db.execute("UPDATE player SET display_name=?, name_source='steam' "
                       "WHERE id=? AND name_source != 'manual'", (persona, player_id))

    def claim(self, legacy_player_id: int, steam_id: str) -> Player:
        """Re-point an existing (e.g. migrated legacy) row to a SteamID. If a fresh row
        already holds that SteamID and has no match history, it is deleted."""
        steam_id = str(steam_id)
        with self._tx() as db:
            other = db.execute("SELECT id FROM player WHERE steam_id=?", (steam_id,)).fetchone()
            if other and other["id"] != legacy_player_id:
                played = db.execute("SELECT 1 FROM match_player WHERE player_id=? LIMIT 1",
                                    (other["id"],)).fetchone()
                if played:
                    raise MbDataError(f"steam_id {steam_id} belongs to player {other['id']} "
                                      "with match history; refuse to merge")
                db.execute("DELETE FROM player WHERE id=?", (other["id"],))
            if not db.execute("UPDATE player SET steam_id=? WHERE id=?",
                              (steam_id, legacy_player_id)).rowcount:
                raise NotFound(f"player {legacy_player_id}")
        return self.player(legacy_player_id)

    # -- sessions --------------------------------------------------------------------
    def new_session(self, player_id: int, kind: str, ttl_s: int,
                    ip: Optional[str] = None, *, revoke_same_kind: bool = False) -> str:
        """Mint a token; the raw token is returned exactly once (DB keeps its hash)."""
        if kind not in SESSION_KINDS:
            raise MbDataError(f"bad session kind {kind!r}")
        token = secrets.token_urlsafe(24)
        now = self.now()
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM player WHERE id=?", (player_id,)).fetchone():
                raise NotFound(f"player {player_id}")
            if revoke_same_kind:
                db.execute("DELETE FROM session WHERE player_id=? AND kind=?", (player_id, kind))
            db.execute("INSERT INTO session (token_hash, kind, player_id, ip, created_at, "
                       "expires_at, last_seen) VALUES (?,?,?,?,?,?,?)",
                       (_hash_token(token), kind, player_id, ip, now, now + int(ttl_s), now))
        return token

    def session(self, token: Optional[str], kind: str) -> Optional[Player]:
        """Resolve a live session to its player (touches last_seen). None if unknown,
        wrong kind, expired, or player banned."""
        if not token:
            return None
        now = self.now()
        with self._tx() as db:
            row = db.execute("SELECT s.player_id FROM session s JOIN player p ON p.id=s.player_id "
                             "WHERE s.token_hash=? AND s.kind=? AND s.expires_at>? AND p.is_banned=0",
                             (_hash_token(token), kind, now)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE session SET last_seen=? WHERE token_hash=?",
                       (now, _hash_token(token)))
            db.execute("UPDATE player SET last_seen_at=? WHERE id=?", (now, row["player_id"]))
            return self._player(db.execute("SELECT * FROM player WHERE id=?",
                                           (row["player_id"],)).fetchone())

    def consume_match_ticket(self, token: Optional[str]) -> Optional[Player]:
        """Single-use: resolve a 'match' ticket and delete it."""
        if not token:
            return None
        h = _hash_token(token)
        with self._tx() as db:
            row = db.execute("SELECT s.player_id FROM session s JOIN player p ON p.id=s.player_id "
                             "WHERE s.token_hash=? AND s.kind='match' AND s.expires_at>? "
                             "AND p.is_banned=0", (h, self.now())).fetchone()
            if row is None:
                return None
            db.execute("DELETE FROM session WHERE token_hash=?", (h,))
            return self._player(db.execute("SELECT * FROM player WHERE id=?",
                                           (row["player_id"],)).fetchone())

    def revoke(self, token: str) -> bool:
        with self._tx() as db:
            return db.execute("DELETE FROM session WHERE token_hash=?",
                              (_hash_token(token),)).rowcount > 0

    def revoke_all(self, player_id: int, kind: Optional[str] = None) -> int:
        with self._tx() as db:
            if kind:
                return db.execute("DELETE FROM session WHERE player_id=? AND kind=?",
                                  (player_id, kind)).rowcount
            return db.execute("DELETE FROM session WHERE player_id=?", (player_id,)).rowcount

    def purge_expired_sessions(self) -> int:
        with self._tx() as db:
            return db.execute("DELETE FROM session WHERE expires_at<=?", (self.now(),)).rowcount

    # -- profile ---------------------------------------------------------------------
    def profile(self, player_id: int) -> dict:
        """{"CustomizationData": {name: value}, "KeyBindings": [...], "ProfileItems": [...]}"""
        with self._lock:
            if not self._one("SELECT 1 FROM player WHERE id=?", (player_id,)):
                raise NotFound(f"player {player_id}")
            kv = {r["name"]: r["value"] for r in
                  self._q("SELECT name, value FROM profile_kv WHERE player_id=? ORDER BY name",
                          (player_id,))}
            blobs = {r["key"]: json.loads(r["json"]) for r in
                     self._q("SELECT key, json FROM profile_blob WHERE player_id=?", (player_id,))}
        return {"CustomizationData": kv,
                "KeyBindings": blobs.get("KeyBindings", []),
                "ProfileItems": blobs.get("ProfileItems", [])}

    def update_profile(self, player_id: int, *, custom: Optional[dict] = None,
                       keybindings: Optional[list] = None, items: Optional[list] = None):
        """custom: UPSERT by name (the game posts only changed entries).
        keybindings/items: replace whole when given (None = leave alone)."""
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM player WHERE id=?", (player_id,)).fetchone():
                raise NotFound(f"player {player_id}")
            if custom:
                db.executemany(
                    "INSERT INTO profile_kv (player_id, name, value) VALUES (?,?,?) "
                    "ON CONFLICT(player_id, name) DO UPDATE SET value=excluded.value",
                    [(player_id, str(k), "" if v is None else str(v)) for k, v in custom.items()])
            for key, val in (("KeyBindings", keybindings), ("ProfileItems", items)):
                if val is not None:
                    db.execute(
                        "INSERT INTO profile_blob (player_id, key, json) VALUES (?,?,?) "
                        "ON CONFLICT(player_id, key) DO UPDATE SET json=excluded.json",
                        (player_id, key, json.dumps(val, separators=(",", ":"))))

    def delete_profile_keys(self, player_id: int, names: Iterable[str]) -> int:
        """Remove CustomizationData entries (update_profile can only upsert). Returns rows deleted."""
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM player WHERE id=?", (player_id,)).fetchone():
                raise NotFound(f"player {player_id}")
            return sum(db.execute("DELETE FROM profile_kv WHERE player_id=? AND name=?",
                                  (player_id, str(n))).rowcount for n in names)

    # -- economy ---------------------------------------------------------------------
    def balances(self, player_id: int) -> dict:
        rows = self._q("SELECT currency, balance FROM wallet WHERE player_id=?", (player_id,))
        if not rows:
            raise NotFound(f"player {player_id}")
        return {r["currency"]: r["balance"] for r in rows}

    def grant(self, player_id: int, currency: str, delta: int, reason: str,
              match_id: Optional[int] = None) -> int:
        """Atomic earn (+) / spend (−). Raises InsufficientFunds rather than going
        negative. Returns the new balance."""
        if currency not in CURRENCIES:
            raise MbDataError(f"bad currency {currency!r}")
        delta = int(delta)
        with self._tx() as db:
            return self._grant(db, player_id, currency, delta, reason, match_id)

    def _grant(self, db, player_id, currency, delta, reason, match_id) -> int:
        row = db.execute("SELECT balance FROM wallet WHERE player_id=? AND currency=?",
                         (player_id, currency)).fetchone()
        if row is None:
            raise NotFound(f"player {player_id}")
        new = row["balance"] + delta
        if new < 0:
            raise InsufficientFunds(f"player {player_id}: {currency} {row['balance']} + {delta} < 0")
        db.execute("UPDATE wallet SET balance=? WHERE player_id=? AND currency=?",
                   (new, player_id, currency))
        db.execute("INSERT INTO ledger (player_id, currency, delta, reason, match_id, ts) "
                   "VALUES (?,?,?,?,?,?)", (player_id, currency, delta, reason, match_id, self.now()))
        return new

    def ledger(self, player_id: Optional[int] = None, limit: int = 50, *,
               before_id: Optional[int] = None, reason: Optional[str] = None) -> list[dict]:
        """Newest first. player_id None = every player. Page with before_id (the last id seen).
        reason "purchase:*" matches a prefix, anything else exactly."""
        where, args = [], []
        if player_id is not None:
            where.append("player_id=?"); args.append(int(player_id))
        if before_id is not None:
            where.append("id<?"); args.append(int(before_id))
        if reason:
            if reason.endswith("*"):
                esc = reason[:-1].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                where.append("reason LIKE ? ESCAPE '\\'"); args.append(esc + "%")
            else:
                where.append("reason=?"); args.append(reason)
        sql = "SELECT id, player_id, currency, delta, reason, match_id, ts FROM ledger"
        if where:
            sql += " WHERE " + " AND ".join(where)
        return [dict(r) for r in self._q(sql + " ORDER BY id DESC LIMIT ?", (*args, int(limit)))]

    def set_balance(self, player_id: int, currency: str, value: int, reason: str = "admin") -> int:
        """Set a balance outright; the difference goes in the ledger (no row if unchanged)."""
        if currency not in CURRENCIES:
            raise MbDataError(f"bad currency {currency!r}")
        value = int(value)
        if value < 0:
            raise MbDataError("balance can't be negative")
        with self._tx() as db:
            row = db.execute("SELECT balance FROM wallet WHERE player_id=? AND currency=?",
                             (player_id, currency)).fetchone()
            if row is None:
                raise NotFound(f"player {player_id}")
            if value != row["balance"]:
                self._grant(db, player_id, currency, value - row["balance"], reason, None)
        return value

    def economy(self, since: Optional[int] = None) -> dict:
        """Money supply and flows: wallet totals per currency, and ledger sums per currency and
        reason kind (the part before ':', so every 'purchase:<annotation>' counts as 'purchase')."""
        kind = ("CASE WHEN instr(reason, ':') > 0 THEN substr(reason, 1, instr(reason, ':') - 1) "
                "ELSE reason END")
        where, args = ("", ()) if since is None else (" WHERE ts>=?", (int(since),))
        with self._lock:
            wallets = {r["currency"]: {"total": r["total"], "players": r["n"], "max": r["mx"]}
                       for r in self._q("SELECT currency, SUM(balance) AS total, COUNT(*) AS n, "
                                        "MAX(balance) AS mx FROM wallet GROUP BY currency "
                                        "ORDER BY currency")}
            flows = [dict(r) for r in self._q(
                f"SELECT currency, {kind} AS kind, COUNT(*) AS entries, SUM(delta) AS net, "
                f"SUM(CASE WHEN delta>0 THEN delta ELSE 0 END) AS earned, "
                f"SUM(CASE WHEN delta<0 THEN -delta ELSE 0 END) AS spent "
                f"FROM ledger{where} GROUP BY currency, kind ORDER BY currency, kind", args)]
            players = self._one("SELECT COUNT(*) FROM player")[0]
        return {"players": players, "since": since, "wallets": wallets, "flows": flows}

    # -- matches / stats -------------------------------------------------------------
    def match_start(self, mode: str, region: Optional[str] = None,
                    level: Optional[str] = None) -> int:
        with self._tx() as db:
            return db.execute("INSERT INTO match (mode, region, level, started_at) VALUES (?,?,?,?)",
                              (mode, region, level, self.now())).lastrowid

    def abandon_open_matches(self, region: str) -> int:
        """Close the matches a crashed or restarted server (region) left open: no results,
        end_reason 'abandoned'. Returns how many were closed."""
        with self._tx() as db:
            return db.execute("UPDATE match SET ended_at=?, end_reason='abandoned' "
                              "WHERE region=? AND ended_at IS NULL", (self.now(), region)).rowcount

    def matches(self, limit: int = 50, *, before_id: Optional[int] = None,
                mode: Optional[str] = None, player_id: Optional[int] = None) -> list[dict]:
        """Newest first, with duration_s (None while open) and player count. With player_id: only
        that player's matches, plus their team/kills/deaths/assists/score and won (None = draw)."""
        join, where, args = "", [], []
        cols = ""
        if player_id is not None:
            join = " JOIN match_player me ON me.match_id=m.id AND me.player_id=?"
            args.append(int(player_id))
            cols = ", me.team, me.kills, me.deaths, me.assists, me.score"
        if before_id is not None:
            where.append("m.id<?"); args.append(int(before_id))
        if mode:
            where.append("m.mode=?"); args.append(mode)
        sql = ("SELECT m.*, CASE WHEN m.ended_at IS NULL THEN NULL ELSE m.ended_at-m.started_at END "
               "AS duration_s, (SELECT COUNT(*) FROM match_player mp WHERE mp.match_id=m.id) "
               f"AS players{cols} FROM match m{join}")
        if where:
            sql += " WHERE " + " AND ".join(where)
        out = []
        for r in self._q(sql + " ORDER BY m.id DESC LIMIT ?", (*args, int(limit))):
            d = dict(r)
            if player_id is not None:
                d["won"] = None if d["winner_team"] is None else d["team"] == d["winner_team"]
            out.append(d)
        return out

    def match_detail(self, match_id: int) -> dict:
        """One match: its row, every player's line (names, extra counters) and the rewards paid."""
        with self._lock:
            m = self._one("SELECT * FROM match WHERE id=?", (match_id,))
            if m is None:
                raise NotFound(f"match {match_id}")
            d = dict(m)
            d["duration_s"] = None if d["ended_at"] is None else d["ended_at"] - d["started_at"]
            d["players"] = []
            for r in self._q("SELECT mp.*, p.display_name FROM match_player mp "
                             "JOIN player p ON p.id=mp.player_id WHERE mp.match_id=? "
                             "ORDER BY mp.team, mp.score DESC, mp.player_id", (match_id,)):
                pr = dict(r)
                pr.pop("match_id")
                pr["extra"] = json.loads(pr["extra"]) if pr["extra"] else {}
                d["players"].append(pr)
            d["rewards"] = [dict(r) for r in self._q(
                "SELECT player_id, currency, delta, reason FROM ledger WHERE match_id=? ORDER BY id",
                (match_id,))]
        return d

    def match_end(self, match_id: int, winner_team: Optional[int],
                  players: Iterable[dict] = (), rewards: Iterable[dict] = (),
                  end_reason: Optional[str] = None) -> None:
        """Close a match in one transaction.

        players: [{"player_id", "team", "ship_id"?, "kills"?, "deaths"?, "assists"?,
                   "score"?, "extra"?: dict}]
        rewards: [{"player_id", "currency", "delta", "reason"}]  (reward rules live in
                 the caller; this just applies them atomically with the results)
        Rolls lifetime stats up as it goes.
        """
        now = self.now()
        with self._tx() as db:
            m = db.execute("SELECT id, ended_at FROM match WHERE id=?", (match_id,)).fetchone()
            if m is None:
                raise NotFound(f"match {match_id}")
            if m["ended_at"] is not None:
                raise MbDataError(f"match {match_id} already ended")
            db.execute("UPDATE match SET ended_at=?, winner_team=?, end_reason=? WHERE id=?",
                       (now, winner_team, end_reason, match_id))
            for p in players:
                pid = int(p["player_id"])
                team = int(p["team"])
                k, d, a, s = (int(p.get("kills", 0)), int(p.get("deaths", 0)),
                              int(p.get("assists", 0)), int(p.get("score", 0)))
                extra = p.get("extra")
                db.execute(
                    "INSERT INTO match_player (match_id, player_id, team, ship_id, kills, "
                    "deaths, assists, score, extra) VALUES (?,?,?,?,?,?,?,?,?)",
                    (match_id, pid, team, p.get("ship_id"), k, d, a, s,
                     json.dumps(extra) if extra is not None else None))
                self._rollup(db, pid, team, winner_team, k, d, a, s, extra)
            for r in rewards:
                self._grant(db, int(r["player_id"]), r["currency"], int(r["delta"]),
                            r.get("reason", "match"), match_id)

    def _rollup(self, db, player_id, team, winner_team, k, d, a, s, extra):
        """Add one match_player line to the lifetime stat cache. A player who left before the end
        (extra.left_early) gets no win or loss."""
        decided = winner_team is not None and not (isinstance(extra, dict) and extra.get("left_early"))
        self._stat_add(db, player_id, {
            "matches": 1,
            "wins": 1 if decided and team == winner_team else 0,
            "losses": 1 if decided and team != winner_team else 0,
            "kills": k, "deaths": d, "assists": a, "score": s,
        })
        if isinstance(extra, dict):
            self._stat_add(db, player_id, {kk: int(vv) for kk, vv in extra.items()
                                           if isinstance(vv, (int, float))})

    def reset_stats(self, player_id: int, *, rebuild: bool = False) -> dict:
        """Wipe a player's lifetime stats. rebuild=True recomputes all of them, extra counters
        included, from their match history instead of leaving them empty."""
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM player WHERE id=?", (player_id,)).fetchone():
                raise NotFound(f"player {player_id}")
            db.execute("DELETE FROM stat WHERE player_id=?", (player_id,))
            if rebuild:
                for r in db.execute(
                        "SELECT mp.team, mp.kills, mp.deaths, mp.assists, mp.score, mp.extra, "
                        "m.winner_team FROM match_player mp JOIN match m ON m.id=mp.match_id "
                        "WHERE mp.player_id=? AND m.ended_at IS NOT NULL", (player_id,)).fetchall():
                    self._rollup(db, player_id, r["team"], r["winner_team"], r["kills"], r["deaths"],
                                 r["assists"], r["score"],
                                 json.loads(r["extra"]) if r["extra"] else None)
        return self.stats(player_id)

    def _stat_add(self, db, player_id: int, deltas: dict):
        db.executemany(
            "INSERT INTO stat (player_id, name, value) VALUES (?,?,?) "
            "ON CONFLICT(player_id, name) DO UPDATE SET value=value+excluded.value",
            [(player_id, n, int(v)) for n, v in deltas.items() if int(v)])

    def stat_add(self, player_id: int, name: str, delta: int):
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM player WHERE id=?", (player_id,)).fetchone():
                raise NotFound(f"player {player_id}")
            self._stat_add(db, player_id, {name: delta})

    def stats(self, player_id: int) -> dict:
        return {r["name"]: r["value"] for r in
                self._q("SELECT name, value FROM stat WHERE player_id=? ORDER BY name", (player_id,))}

    def rebuild_stats(self, player_id: int) -> dict:
        """Recompute the match-derived counters from match_player (drops only those)."""
        with self._tx() as db:
            db.execute("DELETE FROM stat WHERE player_id=? AND name IN "
                       "('matches','wins','losses','kills','deaths','assists','score')",
                       (player_id,))
            rows = db.execute(
                "SELECT mp.team, mp.kills, mp.deaths, mp.assists, mp.score, m.winner_team "
                "FROM match_player mp JOIN match m ON m.id=mp.match_id "
                "WHERE mp.player_id=? AND m.ended_at IS NOT NULL", (player_id,)).fetchall()
            for r in rows:
                self._stat_add(db, player_id, {
                    "matches": 1,
                    "wins": 1 if r["winner_team"] is not None and r["team"] == r["winner_team"] else 0,
                    "losses": 1 if r["winner_team"] is not None and r["team"] != r["winner_team"] else 0,
                    "kills": r["kills"], "deaths": r["deaths"], "assists": r["assists"],
                    "score": r["score"]})
        return self.stats(player_id)

    def leaderboard(self, stat: str, n: int = 20) -> list[tuple[Player, int]]:
        rows = self._q("SELECT p.*, s.value AS v FROM stat s JOIN player p ON p.id=s.player_id "
                       "WHERE s.name=? ORDER BY s.value DESC, p.id LIMIT ?", (stat, n))
        return [(self._player(r), r["v"]) for r in rows]

    # -- owned store items (s70) ---------------------------------------------------------
    def items(self, player_id: int) -> list[dict]:
        """Owned catalog items as the client's inventory entries {ObjectName, Annotation, ItemUnitId}."""
        return [{"ObjectName": r["object_name"], "Annotation": r["annotation"],
                 "ItemUnitId": r["unit_id"]}
                for r in self._q("SELECT * FROM item WHERE player_id=? "
                                 "ORDER BY acquired_at, object_name, annotation", (player_id,))]

    def buy_item(self, player_id: int, object_name: str, annotation: str = "", *,
                 currency: str = CUR_CRED, price: int = 0, requires: Optional[tuple] = None,
                 reason: Optional[str] = None) -> dict:
        """Atomically charge `price` and grant one item. `requires` = (object_name, annotation) the
        player must already own. Raises NotFound, InsufficientFunds, or MbDataError (bad currency,
        already owned, missing prerequisite); nothing changes on failure. Returns the new inventory
        entry."""
        if currency not in CURRENCIES:
            raise MbDataError(f"bad currency {currency!r}")
        owned = "SELECT 1 FROM item WHERE player_id=? AND object_name=? AND annotation=?"
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM player WHERE id=?", (player_id,)).fetchone():
                raise NotFound(f"player {player_id}")
            if db.execute(owned, (player_id, object_name, annotation)).fetchone():
                raise MbDataError(f"already owned: {object_name} {annotation}")
            if requires and not db.execute(owned, (player_id, *requires)).fetchone():
                raise MbDataError(f"requires {requires[0]} {requires[1]}")
            if price:
                self._grant(db, player_id, currency, -int(price),
                            reason or f"purchase:{annotation or object_name}", None)
            # Next unit number = highest so far + 1 (a row count would reuse ids after revoke_item).
            prefix = f"item-{player_id}-"
            n = db.execute("SELECT MAX(CAST(substr(unit_id, ?) AS INTEGER)) FROM item "
                           "WHERE player_id=? AND unit_id LIKE ?",
                           (len(prefix) + 1, player_id, prefix + "%")).fetchone()[0] or 0
            unit = f"{prefix}{n + 1:05d}"
            db.execute("INSERT INTO item (player_id, object_name, annotation, unit_id, acquired_at) "
                       "VALUES (?,?,?,?,?)", (player_id, object_name, annotation, unit, self.now()))
        return {"ObjectName": object_name, "Annotation": annotation, "ItemUnitId": unit}

    def revoke_item(self, player_id: int, object_name: str, annotation: str = "") -> bool:
        """Take an owned item away (no refund). False if the player didn't own it."""
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM player WHERE id=?", (player_id,)).fetchone():
                raise NotFound(f"player {player_id}")
            return db.execute("DELETE FROM item WHERE player_id=? AND object_name=? AND annotation=?",
                              (player_id, object_name, annotation)).rowcount > 0

    # -- ship progression --------------------------------------------------------------
    def ship_progress(self, player_id: int) -> dict:
        return {r["ship_id"]: {"unlocked": bool(r["unlocked"]), "xp": r["xp"],
                               "upgrades": json.loads(r["upgrades"])}
                for r in self._q("SELECT * FROM ship_progress WHERE player_id=?", (player_id,))}

    def set_ship_progress(self, player_id: int, ship_id: str, *, unlocked: Optional[bool] = None,
                          xp_delta: int = 0, upgrades: Optional[dict] = None):
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM player WHERE id=?", (player_id,)).fetchone():
                raise NotFound(f"player {player_id}")
            db.execute("INSERT OR IGNORE INTO ship_progress (player_id, ship_id) VALUES (?,?)",
                       (player_id, ship_id))
            if unlocked is not None:
                db.execute("UPDATE ship_progress SET unlocked=? WHERE player_id=? AND ship_id=?",
                           (int(unlocked), player_id, ship_id))
            if xp_delta:
                db.execute("UPDATE ship_progress SET xp=xp+? WHERE player_id=? AND ship_id=?",
                           (int(xp_delta), player_id, ship_id))
            if upgrades is not None:
                db.execute("UPDATE ship_progress SET upgrades=? WHERE player_id=? AND ship_id=?",
                           (json.dumps(upgrades, separators=(",", ":")), player_id, ship_id))

    # -- migration / ops ---------------------------------------------------------------
    def migrate_json(self, path: str) -> list[Player]:
        """Import the legacy ubernet_profile.json ({uber_id: {CustomizationData,
        KeyBindings, ProfileItems, VirtualCurrency}}). Keeps the ids; steam_id becomes
        "legacy:<id>" until an admin `claim`s it. Skips ids that already exist."""
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        out = []
        with self._tx() as db:
            for uid, prof in sorted(data.items(), key=lambda kv: int(kv[0])):
                pid = int(uid)
                if db.execute("SELECT 1 FROM player WHERE id=?", (pid,)).fetchone():
                    continue
                now = self.now()
                cur = prof.get("VirtualCurrency") or {}
                db.execute("INSERT INTO player (id, steam_id, display_name, created_at) "
                           "VALUES (?,?,?,?)", (pid, f"legacy:{pid}", f"Player{pid}", now))
                for c in CURRENCIES:
                    amt = int(cur.get(c, 0))
                    db.execute("INSERT INTO wallet (player_id, currency, balance) VALUES (?,?,?)",
                               (pid, c, max(amt, 0)))
                    if amt:
                        db.execute("INSERT INTO ledger (player_id, currency, delta, reason, ts) "
                                   "VALUES (?,?,?,?,?)", (pid, c, amt, "migration", now))
                db.executemany("INSERT INTO profile_kv (player_id, name, value) VALUES (?,?,?)",
                               [(pid, str(k), "" if v is None else str(v))
                                for k, v in (prof.get("CustomizationData") or {}).items()])
                for key in BLOB_KEYS:
                    if prof.get(key):
                        db.execute("INSERT INTO profile_blob (player_id, key, json) VALUES (?,?,?)",
                                   (pid, key, json.dumps(prof[key], separators=(",", ":"))))
                out.append(self._player(db.execute("SELECT * FROM player WHERE id=?",
                                                   (pid,)).fetchone()))
        return out

    def export(self) -> dict:
        """Full JSON-able dump (backup / debugging)."""
        with self._lock:
            tables = ["player", "wallet", "ledger", "stat", "match", "match_player",
                      "profile_kv", "profile_blob", "ship_progress", "item"]
            return {"schema_version": self.schema_version,
                    **{t: [dict(r) for r in self._q(f"SELECT * FROM {t}")] for t in tables}}

    def backup(self, dest: str) -> str:
        with self._lock:
            out = sqlite3.connect(dest)
            try:
                self._db.backup(out)
            finally:
                out.close()
        return dest


# ── CLI ──────────────────────────────────────────────────────────────────────────
def _cli(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Moon Breakers player database")
    ap.add_argument("--db", default=DEFAULT_DB)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("players", help="list players")
    p = sub.add_parser("rename", help="set display name"); p.add_argument("id", type=int); p.add_argument("name")
    p = sub.add_parser("grant", help="earn/spend currency")
    p.add_argument("id", type=int); p.add_argument("currency", choices=CURRENCIES)
    p.add_argument("delta", type=int); p.add_argument("reason", nargs="?", default="admin")
    p = sub.add_parser("claim", help="re-point a legacy row to a SteamID"); p.add_argument("id", type=int); p.add_argument("steam_id")
    p = sub.add_parser("migrate-json", help="import ubernet_profile.json"); p.add_argument("path")
    p = sub.add_parser("backup"); p.add_argument("dest", nargs="?")
    sub.add_parser("export", help="dump everything as JSON to stdout")
    p = sub.add_parser("stats"); p.add_argument("id", type=int)
    a = ap.parse_args(argv)

    s = Store(a.db)
    try:
        if a.cmd == "players":
            for pl in s.players():
                bal = s.balances(pl.id)
                print(f"{pl.id:4d}  {pl.steam_id:<24} {pl.display_name:<20} "
                      f"CR={bal.get('CR', 0):<7d} H3={bal.get('H3', 0):<6d} "
                      f"{'admin ' if pl.is_admin else ''}{'BANNED' if pl.is_banned else ''}")
        elif a.cmd == "rename":
            print(s.set_display_name(a.id, a.name))
        elif a.cmd == "grant":
            print(s.grant(a.id, a.currency, a.delta, a.reason))
        elif a.cmd == "claim":
            print(s.claim(a.id, a.steam_id))
        elif a.cmd == "migrate-json":
            for pl in s.migrate_json(a.path):
                print("imported", pl)
        elif a.cmd == "backup":
            dest = a.dest or (a.db + "." + time.strftime("%Y%m%d-%H%M%S") + ".bak")
            print(s.backup(dest))
        elif a.cmd == "export":
            json.dump(s.export(), sys.stdout, indent=2)
            print()
        elif a.cmd == "stats":
            print(json.dumps(s.stats(a.id), indent=2))
    finally:
        s.close()
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
