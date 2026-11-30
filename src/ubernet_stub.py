#!/usr/bin/env python3
"""
Moon Breakers UberNet stub v6.
Changes over v5:
  - Full diagnostic logging: all headers, complete bodies, responses sent,
    thread IDs, millisecond timestamps, sequence numbers.
  - Logs to stdout AND ./ubernet_stub.log (always, no flag needed).
  - WebSocket frames fully decoded (opcode, mask, payload text).
  - Unhandled routes log full detail before responding.
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
import json, time, hashlib, base64, threading, socket as _socket, sys, os, struct

# Host advertised to clients for the game server + ping. Default 127.0.0.1 works for
# same-machine play AND for LAN clients that tunnel/forward localhost ports to this
# server (SSH -L or socat). For DIRECT LAN connect (remote client dials this box),
# set MB_SERVER_IP=<this machine's LAN IP> so clients don't dial themselves.
SERVER_HOST = os.environ.get("MB_SERVER_IP", "127.0.0.1")
UBERNET_PORT = int(os.environ.get("UBERNET_PORT", "8080"))
WEBSOCKET_PORT = int(os.environ.get("WEBSOCKET_PORT", "9091"))
GAMESERVER_PORT = int(os.environ.get("GAMESERVER_PORT", "9090"))
# Game servers for the other modes: a gs_stub with MB_GAME_MODE=2 (CTF) and one with
# MB_GAME_MODE=1 (Search and Destroy); CA stays on GAMESERVER_PORT with MB_GAME_MODE=0.
GAMESERVER_PORT_CTF = int(os.environ.get("GAMESERVER_PORT_CTF", "9092"))
GAMESERVER_PORT_SAD = int(os.environ.get("GAMESERVER_PORT_SAD", "9093"))
# Player DB, logs and status/ default to the repo root (this file lives in src/).
import mbpaths
_DATA_DIR = mbpaths.resolve_data_dir()   # MB_DATA_DIR, else the per-user folder (mbpaths.py)

# ── Game-mode-as-region routing ──────────────────────────────────────────────
# The game has no client-side mode picker we can drive, but the matchmaker DOES
# send the player's selected region name back in the Matchmake request body
# ("Region", decoded from client FUN_00788070). So we surface each game mode as
# its own "region": the player picks a region → Matchmake returns that mode's
# game-server port → a gs_stub running that GAME_MODE. Run one gs_stub per port
# (see mblauncher/server.py build_specs): CA on GAMESERVER_PORT (mode 0), Search and Destroy on
# GAMESERVER_PORT_SAD (mode 1), CTF on GAMESERVER_PORT_CTF (mode 2). Region NAME is matched
# case-insensitively; unknown/empty → first (CA). Every server rotates modes through the lobby
# vote (s68), so the region only picks the first match's mode.
_ALL_REGIONS = [
    {"name": "Carrier Assault",    "mode": 0, "port": GAMESERVER_PORT},
    {"name": "Search and Destroy", "mode": 1, "port": GAMESERVER_PORT_SAD},
    {"name": "Capture the Flag",   "mode": 2, "port": GAMESERVER_PORT_CTF},
]
# s71: MB_ENABLED_MODES = comma list of the mode ids this host runs a gs_stub for
# (server_manager.py sets it); "" = all three.
_ENABLED_MODES = {int(m) for m in os.environ.get("MB_ENABLED_MODES", "").split(",") if m.strip().isdigit()}
GAME_REGIONS = [r for r in _ALL_REGIONS if not _ENABLED_MODES or r["mode"] in _ENABLED_MODES] or _ALL_REGIONS

# ── Launcher server list (s71) ───────────────────────────────────────────────
# GET /launcher/info = what a player launcher shows for this server: name, MOTD, and per mode
# whether its gs_stub is up plus who's in it (from the status file each gs_stub rewrites every
# 2 s in $MB_DATA_DIR/status/). "client" = values the launcher bakes into the player's exe.
SERVER_NAME = os.environ.get("MB_SERVER_NAME", "Moon Breakers server")
SERVER_MOTD = os.environ.get("MB_SERVER_MOTD", "")
SAD_KILL_LIMIT = int(os.environ.get("MB_SAD_KILL_LIMIT", "70"))   # = gs_stub (match_stats); HUD meter, patch 7
MIN_LAUNCHER_VERSION = os.environ.get("MB_MIN_LAUNCHER_VERSION", "")   # older launchers warn; "" = no check
STATUS_FRESH_S = 10.0

def _launcher_info():
    now = time.time()
    modes = []
    for r in GAME_REGIONS:
        try:
            with open(os.path.join(_DATA_DIR, "status", f"gs_{r['port']}.json"), encoding="utf-8") as fh:
                st = json.load(fh)
            up = isinstance(st, dict) and now - float(st.get("updated", 0)) <= STATUS_FRESH_S
        except (OSError, ValueError, TypeError):
            st, up = {}, False
        modes.append({"name": r["name"], "mode": r["mode"], "port": r["port"], "online": up,
                      "players": list(st.get("players") or []) if up else [],
                      "phase": st.get("phase") if up else None,
                      "now_playing": st.get("mode_name") if up else None,
                      "level": st.get("level") if up else None})
    return {"result": "Success", "api": 1, "name": SERVER_NAME, "motd": SERVER_MOTD,
            "players_online": sum(len(m["players"]) for m in modes), "modes": modes,
            "features": ["names"], "launcher": {"min_version": MIN_LAUNCHER_VERSION or None},
            "client": {"sad_kills": SAD_KILL_LIMIT}}

def _port_for_region(region_name):
    """Map a client-sent Region name to its mode game-server port (default = CA)."""
    rn = (region_name or "").strip().lower()
    for r in GAME_REGIONS:
        if r["name"].lower() == rn:
            return r["port"]
    return GAME_REGIONS[0]["port"]

def _regions_response():
    """GetGameServerRegions payload — one selectable region per game mode."""
    return {
        "result": "Success",
        "Regions": [
            {"Name": r["name"], "Available": True,
             "PingUrl": f"http://{SERVER_HOST}:{UBERNET_PORT}/ping",
             "GameCount": 1, "GamePlayersCount": 1}
            for r in GAME_REGIONS
        ],
    }

# ── Logging ────────────────────────────────────────────────────────────────────

LOG_FILE = os.path.join(_DATA_DIR, "ubernet_stub.log")
_log_lock = threading.Lock()
_req_counter = 0

# Set to N seconds to pause UserInfo response (attach winedbg during the hold).
# Set to 0 for normal operation.
DEBUG_HOLD = 0

def _log(msg: str):
    line = msg + "\n"
    with _log_lock:
        try:
            sys.stdout.write(line)
            sys.stdout.flush()
        except Exception:
            pass  # stdout pipe may be closed — keep going to file
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass

def _ts() -> str:
    return time.strftime("%H:%M:%S") + f".{int(time.time()*1000)%1000:03d}"

def _tid() -> str:
    return f"T{threading.current_thread().ident & 0xFFFF:04x}"

# ── WebSocket server ────────────────────────────────────────────────────────────

def _decode_ws_frame(data: bytes):
    """Return (opcode, payload_bytes) or None on incomplete frame."""
    if len(data) < 2:
        return None
    b0, b1 = data[0], data[1]
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    plen = b1 & 0x7F
    offset = 2
    if plen == 126:
        if len(data) < 4: return None
        plen = struct.unpack_from(">H", data, 2)[0]; offset = 4
    elif plen == 127:
        if len(data) < 10: return None
        plen = struct.unpack_from(">Q", data, 2)[0]; offset = 10
    if masked:
        if len(data) < offset + 4 + plen: return None
        mask = data[offset:offset+4]; offset += 4
        payload = bytes(data[offset+i] ^ mask[i%4] for i in range(plen))
    else:
        if len(data) < offset + plen: return None
        payload = data[offset:offset+plen]
    return opcode, payload

_OPCODES = {0:"continuation", 1:"text", 2:"binary", 8:"close", 9:"ping", 10:"pong"}

def _ws_server():
    s = _socket.socket()
    s.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", WEBSOCKET_PORT))
    s.listen(5)
    _log(f"[WS] Listening on :{WEBSOCKET_PORT}")
    while True:
        conn, addr = s.accept()
        _log(f"[WS] Connection from {addr}")
        try:
            raw = conn.recv(4096).decode("utf-8", errors="replace")
            hdrs = {l.split(": ")[0]: l.split(": ")[1].strip()
                    for l in raw.split("\r\n")[1:] if ": " in l}
            key = hdrs.get("Sec-WebSocket-Key", "")
            if key:
                accept = base64.b64encode(
                    hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
                ).decode()
                conn.send(
                    f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                    f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode()
                )
                _log(f"[WS] Handshake OK — headers: {hdrs}")
                buf = b""
                while True:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    result = _decode_ws_frame(buf)
                    if result:
                        opcode, payload = result
                        name = _OPCODES.get(opcode, str(opcode))
                        try:
                            text = payload.decode("utf-8")
                        except Exception:
                            text = payload.hex()
                        _log(f"[WS] Frame op={name} len={len(payload)}: {text[:200]}")
                        buf = b""
        except Exception as e:
            _log(f"[WS] Error: {e}")
        finally:
            conn.close()
            _log(f"[WS] Connection closed {addr}")

threading.Thread(target=_ws_server, daemon=True).start()

# ── HTTP server ─────────────────────────────────────────────────────────────────

class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True

def _hex_dump(b: bytes, prefix: str = "    ") -> str:
    """Hex+ASCII dump (16 bytes per line)."""
    lines = []
    for i in range(0, len(b), 16):
        chunk = b[i:i+16]
        hex_part = " ".join(f"{c:02x}" for c in chunk).ljust(48)
        ascii_part = "".join(chr(c) if 32 <= c < 127 else "." for c in chunk)
        lines.append(f"{prefix}{i:04x}  {hex_part}  {ascii_part}")
    return "\n".join(lines)

# ── Static inventory / catalog ─────────────────────────────────────────────────

# Derived from media/roids/specs/ships/*.json config.ID + name fields.
# Online catalog uses IDs without faction suffix; ClassName = ship model.
_SHIPS = [
    ("LT_FTR_1",  "mamba",      "F-3 Mamba"),
    ("LT_FTR_2",  "sidewinder", "F-3X Sidewinder"),
    ("LT_FTR_3",  "cobra",      "M3 Cobra"),
    ("LT_FTR_4",  "krait",      "M10 Krait"),
    ("LT_FTR_5",  "viper",      "V-66 Viper"),
    ("MED_FTR_1", "nighthawk",  "FM-25 Nighthawk"),
    ("MED_FTR_2", "kingfisher", "G5 Kingfisher"),
    ("MED_FTR_3", "merlin",     "X99 Merlin"),
    ("HVY_FTR_1", "stingray",   "FH-90 Stingray"),
    ("HVY_FTR_2", "hammerhead", "FH-100 Hammerhead"),
    ("HVY_FTR_3", "piranha",    "FH-200 Piranha"),
    ("HVY_FTR_4", "barracuda",  "A80 Barracuda"),
    ("HVY_FTR_5", "swordfish",  "FH-250 Swordfish"),
    ("BMR_1",     "rhino",      "B-7 Rhino"),
    ("BMR_2",     "timberwolf", "B-10T Timberwolf"),
    ("BMR_3",     "grizzly",    "B-10G Grizzly"),
    ("BMR_4",     "bison",      "H4B Bison"),
    ("BMR_5",     "panther",    "B-10X Panther"),
]
_SHIP_IDS = [s[0] for s in _SHIPS]

_INVENTORY = [
    {"ObjectName": sid, "ItemUnitId": f"unit-{i+1:03d}", "Annotation": ""}
    for i, (sid, _, _) in enumerate(_SHIPS)
]

_CATALOG = [
    {
        "ObjectName": sid,
        "DisplayName": dname,
        "ClassName": cls,
        "Description": "",
        "VCAmount": None,
        "IsFree": True,
        "CatalogVersion": "2",
    }
    for sid, cls, dname in _SHIPS
]

# ── s70: ship upgrades in the store (upgrades.py) ─────────────────────────────────
# The client owns level n of an upgrade when its inventory has ObjectName "SHIPUPGRADE_n" with
# Annotation "<ship><suffix>_<n>". The upgrades panel buys through CreateCart_V2 ->
# InitiatePurchase (provider "Title" = in-game currency) -> CompletePurchase; one price per level.
import upgrades
UPGRADE_PRICES = tuple(int(p) for p in os.environ.get(
    "MB_UPGRADE_PRICES", ",".join(str(p) for p in upgrades.DEFAULT_PRICES)).split(","))
_ORDINAL = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th", 5: "5th"}
_CATALOG += [
    {
        "ObjectName": upgrades.item_name(lv),
        "DisplayName": f"!LOC{165 + lv:04d}:{_ORDINAL[lv]} level ship upgrade",   # LOC0166..0170
        "ClassName": "ShipUpgrade",
        "Description": "",
        "VCAmount": {"CR": upgrades.price(lv, UPGRADE_PRICES)},
        "IsFree": False,
        "CatalogVersion": "2",
    }
    for lv in range(1, upgrades.MAX_LEVEL + 1)
]
_CATALOG_BY_NAME = {c["ObjectName"]: c for c in _CATALOG}
_ORDERS = {}                  # OrderId -> {"player": id, "lines": [...], "total": int, "state": str}
_ORDERS_LOCK = threading.Lock()
_ORDER_SEQ = [0]

# ── Accounts & persistence (mbdata.py / SQLite) ───────────────────────────────────
# Identity = the SteamID64 parsed from the Steam session ticket the client posts to
# /GC/Authenticate_v2 (mbdata.parse_steam_ticket; no signature check — LAN trust).
# Everything persistent (profile CustomizationData/KeyBindings/ProfileItems, currency
# CR/H3 + ledger, stats, match history) lives in $MB_DATA_DIR/moonbreakers.db, shared
# with every gs_stub instance. Design: docs/design/PLAYER_DATA.md.
#
# Currency codes the client actually reads (RE'd from the balance-display fn
# FUN_0043d0f0 -> GetVirtualCurrency(FUN_00725570); code literals "CR"/"H3" at 0x8fc7dc):
#   "CR" = Cred  (soft currency, earned in matches, buys upgrades)
#   "H3" = He-3  (premium currency, unlocks ships faster + buys boosts)
#
# Sessions: Authenticate mints a 'game' token returned as SessionTicket; the client
# echoes it as X-Authorization on every later request. Matchmake mints a single-use
# 'match' ticket that the client hands verbatim to gs_stub as its first TCP message.
#
# Same-box dev testing: two clients on one machine share a SteamID. A second
# Authenticate from the same SteamID+IP within mbdata's dup window gets a shadow
# player "<sid>#2" (MB_ALLOW_DUP_STEAM=1, default). Set 0 on a real LAN if you ever
# want a relaunch within 2 min to be treated as the same player regardless.
#
# Legacy ubernet_profile.json is NOT auto-imported; `python3 src/mbdata.py migrate-json
# ubernet_profile.json` then `mbdata.py claim <id> <steam_id>` if that progress matters.
import mbdata
STORE = mbdata.Store(os.path.join(_DATA_DIR, "moonbreakers.db"))
ALLOW_DUP_STEAM = os.environ.get("MB_ALLOW_DUP_STEAM", "1") != "0"
# Unknown/expired X-Authorization: 0 (default) = log + fall back to the most recently
# authenticated player (keeps a mid-session stub restart from stranding the client);
# 1 = HTTP 401. Client behaviour on 401 is untested — flip only with the GUI at hand.
STRICT_AUTH = os.environ.get("MB_STRICT_AUTH", "0") == "1"
GAME_SESSION_TTL = int(os.environ.get("MB_GAME_SESSION_TTL", str(24 * 3600)))
MATCH_TICKET_TTL = int(os.environ.get("MB_MATCH_TICKET_TTL", "300"))

# ── s72: /api/v1 — admin + monitoring API (admin_api.py, docs/ADMIN_API.md) ─────────────────────
# Exact-path dispatch ahead of the substring-matched game routes below, never header-logged. GETs
# are open on the LAN like /launcher/info; writes need the admin token (MB_ADMIN_TOKEN, else
# $MB_DATA_DIR/admin.token, created on first start). /api/v1/modes/<key>/... is proxied to that
# mode's gs_stub control port. The API gets its own Store connection so heavy analytics reads
# don't queue the game's login/profile requests.
import admin_http
import admin_api
API_PREFIX = "/api/v1"
ADMIN_TOKEN = admin_http.load_token(_DATA_DIR)
API = admin_api.ApiContext(mbdata.Store(os.path.join(_DATA_DIR, "moonbreakers.db")), _DATA_DIR,
                           GAME_REGIONS, token=ADMIN_TOKEN, launcher_info=_launcher_info, log=_log)
API_ROUTER = admin_api.build_router(API)

def _is_api(path):
    p = path.split("?", 1)[0]
    return p == API_PREFIX or p.startswith(API_PREFIX + "/")

_last_player_lock = threading.Lock()
_last_player = [None]            # most recently authenticated Player (fallback)

def _client_ip(handler) -> str:
    return handler.client_address[0] if handler.client_address else ""

def _authenticate(handler, body: bytes):
    """Authenticate_v2 → (Player, session_token). Malformed/missing ticket → synthetic
    identity 'anon:<ip>' so a broken Steam client still gets a persistent player."""
    steam_id = None
    try:
        req = json.loads(body) if body else {}
        t = mbdata.parse_steam_ticket((req.get("AuthData") or {}).get("SessionTicket", ""))
        if t is not None:
            steam_id = t.steam_id
            if t.app_id not in (None, 208030):
                _log(f"  [auth] WARN ticket app_id={t.app_id} (expected 208030)")
    except Exception as e:
        _log(f"  [auth] ticket parse failed: {e}")
    ip = _client_ip(handler)
    if steam_id is None:
        steam_id = f"anon:{ip or 'unknown'}"
        _log(f"  [auth] WARN no SteamID in ticket -> identity {steam_id!r}")
    player = STORE.player_for_steam(steam_id, ip, allow_dup=ALLOW_DUP_STEAM)
    token = STORE.new_session(player.id, "game", GAME_SESSION_TTL, ip)
    with _last_player_lock:
        _last_player[0] = player
    _log(f"  [auth] steam {steam_id} -> player {player.id} {player.display_name!r}"
         f"{' (shadow)' if player.is_shadow else ''} from {ip}")
    return player, token

def _player_for(handler):
    """Resolve X-Authorization → Player, or None (caller sends 401) under STRICT_AUTH.
    Non-strict: fall back to the last authenticated player (logged)."""
    tok = handler.headers.get("X-Authorization")
    player = STORE.session(tok, "game")
    if player is not None:
        return player
    with _last_player_lock:
        fallback = _last_player[0]
    if fallback is None:
        rows = STORE.players()
        fallback = max(rows, key=lambda p: p.last_seen_at or 0) if rows else None
    if STRICT_AUTH or fallback is None:
        _log(f"  [auth] unknown X-Authorization {tok!r} -> 401")
        return None
    _log(f"  [auth] WARN unknown X-Authorization {tok!r} -> fallback player "
         f"{fallback.id} {fallback.display_name!r}")
    return fallback

def _user_info(player) -> dict:
    """The UserInfo block the client reads (Authenticate + GET /GC/UserInfo)."""
    return {
        "UberName":        player.display_name,
        "DisplayName":     player.display_name,
        "UberId":          str(player.id),
        "VirtualCurrency": STORE.balances(player.id),
        "TicketIsValid":   True,
        "UserTitleData":   {k: str(v) for k, v in STORE.stats(player.id).items()},
    }

def _cart_line(player_id: int, item: dict) -> dict:
    """One CreateCart_V2 item -> {name, annotation, price, requires}. Raises upgrades.PurchaseError
    for an upgrade that can't be bought (already owned, out of order, bad name)."""
    name, note = str(item.get("Name", "")), str(item.get("Annotation") or "")
    level = upgrades.item_level(name)
    if level is None:                      # not an upgrade (ships are free and already owned)
        return {"name": name, "annotation": note, "price": 0, "requires": None}
    owned = [i["Annotation"] for i in STORE.items(player_id) if upgrades.item_level(i["ObjectName"])]
    ship, bit, note_level = upgrades.check_purchase(owned, note)
    if note_level != level:
        raise upgrades.PurchaseError(f"{name} does not match {note}")
    requires = None
    if level > 1:
        requires = (upgrades.item_name(level - 1), upgrades.annotation(ship, bit, level - 1))
    return {"name": name, "annotation": note, "price": upgrades.price(level, UPGRADE_PRICES),
            "requires": requires}


def _catalog_entry(name: str, price: int) -> dict:
    return _CATALOG_BY_NAME.get(name) or {
        "ObjectName": name, "DisplayName": name, "ClassName": "", "Description": "",
        "IsFree": price == 0, "CatalogVersion": "2"}


def _custom_as_list(custom: dict) -> list:
    return [{"Name": n, "Value": v} for n, v in custom.items()]


class UberNetStub(BaseHTTPRequestHandler):
    # HTTP/1.1 — keep-alive; curl reuses one connection (game opened all reqs on one).
    protocol_version = "HTTP/1.1"

    def read_body(self) -> bytes:
        n = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(n) if n else b""

    def _log_request(self, body: bytes = b"") -> int:
        global _req_counter
        with _log_lock:
            _req_counter += 1
            seq = _req_counter
        lines = [
            f"\n{'─'*70}",
            f"[{_ts()}] [{_tid()}] REQ #{seq:04d}  {self.command} {self.path}",
            f"{'─'*70}",
        ]
        for k, v in self.headers.items():
            lines.append(f"  {k}: {v}")
        if body:
            body_str = body.decode("utf-8", errors="replace")
            # Try pretty-printing JSON
            try:
                parsed = json.loads(body_str)
                body_str = json.dumps(parsed, indent=2)
            except Exception:
                pass
            lines.append(f"  ── body ({len(body)}b) ──")
            for line in body_str.splitlines():
                lines.append(f"    {line}")
        _log("\n".join(lines))
        return seq

    def _log_response(self, seq: int, code: int, data):
        body_str = json.dumps(data, indent=2)
        lines = [
            f"  ── response #{seq:04d}  HTTP {code} ──",
        ]
        for line in body_str.splitlines():
            lines.append(f"    {line}")
        lines.append(f"{'─'*70}")
        _log("\n".join(lines))

    def send_json(self, code: int, data, seq: int = 0):
        self._log_response(seq, code, data)
        body = json.dumps(data, separators=(",", ":")).encode()
        # Hex dump exact bytes (incl. any hidden BOM, whitespace, etc.)
        _log(f"  ── response #{seq:04d} bytes ({len(body)}b) ──\n{_hex_dump(body)}")
        self._send_body(code, body)

    def _launcher_name(self, body: bytes, seq: int):
        """s71: POST /launcher/name {steam_id, name} — the player launcher reports the persona name
        from the player's Steam client (the session ticket carries no name). Same LAN trust as the
        unsigned ticket; a name the host set by hand (name_source 'manual') is kept."""
        try:
            req = json.loads(body or b"{}")
            steam_id = str(req.get("steam_id", "")).strip()
            name = " ".join(str(req.get("name", "")).split())[:32]
            if not (steam_id.isdigit() and len(steam_id) == 17) or not name:
                raise ValueError("need a 17-digit steam_id and a name")
        except (ValueError, AttributeError) as e:
            self.send_json(400, {"result": "Error", "error": str(e)}, seq)
            return
        player = STORE.player_by_steam(steam_id)
        if player is None:
            try:
                player = STORE.create_player(steam_id, name)
            except mbdata.MbDataError:                 # created by a login in the meantime
                player = STORE.player_by_steam(steam_id)
        STORE.record_steam_persona(player.id, name)
        player = STORE.player(player.id)
        _log(f"  [launcher] steam {steam_id} -> player {player.id} shown as {player.display_name!r} "
             f"({player.name_source})")
        self.send_json(200, {"result": "Success", "display_name": player.display_name,
                             "name_source": player.name_source}, seq)

    def _send_body(self, code: int, body: bytes):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ── POST ───────────────────────────────────────────────────────────────────

    def _api(self):
        admin_http.serve(self, API_ROUTER, ADMIN_TOKEN, prefix=API_PREFIX, audit=_log)

    def do_PUT(self):
        if _is_api(self.path):
            self._api()
            return
        self.read_body()
        self._send_body(404, b'{"result":"NotFound"}')

    do_DELETE = do_PUT

    def do_POST(self):
        if _is_api(self.path):
            self._api()
            return
        body = self.read_body()
        seq = self._log_request(body)

        if self.path.split("?", 1)[0].rstrip("/") == "/launcher/name":
            self._launcher_name(body, seq)
            return

        if "Authenticate" in self.path:
            player, token = _authenticate(self, body)
            self.send_json(200, {
                "Registered":    True,
                "SessionTicket": token,
                "TicketIsValid": True,
                "UberId":        str(player.id),
                "UserInfo":      _user_info(player),
                "Data":          {},
                "Provider":      "Steam",
                "Canceled":      False,
            }, seq)
            return

        if "GetGameServerRegions" in self.path:
            self.send_json(200, _regions_response(), seq)
            return

        if "Matchmake" in self.path:
            try:
                req = json.loads(body) if body else {}
            except Exception:
                req = {}
            region = req.get("Region")
            port = _port_for_region(region)
            player = _player_for(self)
            if player is None:
                self.send_json(401, {"result": "Unauthorized"}, seq)
                return
            # Single-use ticket the client hands verbatim to gs_stub on connect →
            # gs_stub resolves player id/display name from the shared DB.
            ticket = STORE.new_session(player.id, "match", MATCH_TICKET_TTL, _client_ip(self))
            _log(f"  [matchmake] {player.display_name!r} (player {player.id}) region={region!r} "
                 f"-> game server {SERVER_HOST}:{port}")
            self.send_json(200, {
                "Ticket":         ticket,
                "ServerHostname": SERVER_HOST,
                "ServerPort":     port,
                "WebSocketPort":  WEBSOCKET_PORT,
            }, seq)
            return

        if "poll" in self.path:
            self.send_json(200, {"result": "Success", "notifications": []}, seq)
            return

        if "login" in self.path:
            player = _player_for(self)
            if player is None:
                self.send_json(401, {"result": "Unauthorized"}, seq)
                return
            self.send_json(200, {
                "Registered":    True,
                "SessionTicket": self.headers.get("X-Authorization", ""),
                "uber_id":       str(player.id),
                "uber_name":     player.display_name,
                "DisplayName":   player.display_name,
                "game":          "roids",
                "Canceled":      False,
            }, seq)
            return

        if "register" in self.path:
            self.send_json(200, {"result": "Success"}, seq)
            return

        if "Profile/Update" in self.path:
            try:
                req = json.loads(body) if body else {}
            except Exception:
                req = {}
            player = _player_for(self)
            if player is None:
                self.send_json(401, {"result": "Unauthorized"}, seq)
                return
            # CustomizationData is sent as a list of {Name, Value}; the game often
            # posts only the changed entries, so UPSERT by Name rather than replace.
            custom = {e["Name"]: e.get("Value")
                      for e in (req.get("CustomizationData") or []) if e.get("Name") is not None}
            # KeyBindings / ProfileItems: replace when the game sends a non-empty set.
            STORE.update_profile(player.id, custom=custom,
                                 keybindings=req.get("KeyBindings") or None,
                                 items=req.get("ProfileItems") or None)
            ncustom = len(STORE.profile(player.id)["CustomizationData"])
            _log(f"  [profile] {player.display_name} (UberId {player.id}) saved "
                 f"(+{len(custom)} CustomizationData, total keys={ncustom})")
            self.send_json(200, {"result": "Success"}, seq)
            return

        if any(k in self.path for k in ("CreateCart_V2", "InitiatePurchase", "CompletePurchase")):
            self._store_post(body, seq)
            return

        _log(f"  [UNHANDLED POST #{seq:04d}] {self.path}")
        self.send_json(200, {"result": "Success", "notifications": []}, seq)

    def _store_post(self, body: bytes, seq: int):
        """s70 store flow: CreateCart_V2 -> InitiatePurchase -> CompletePurchase (client parsers
        FUN_00753350 / FUN_007543f0 / FUN_00754af0). Cred is charged at CompletePurchase."""
        player = _player_for(self)
        if player is None:
            self.send_json(401, {"result": "Unauthorized"}, seq)
            return
        try:
            req = json.loads(body) if body else {}
        except Exception:
            req = {}
        if "CreateCart_V2" in self.path:
            try:
                lines = [_cart_line(player.id, it) for it in req.get("Items", [])]
            except upgrades.PurchaseError as e:
                _log(f"  [store] {player.display_name}: cart refused — {e}")
                self.send_json(400, {"result": "PurchaseNotAllowed", "Message": str(e)}, seq)
                return
            total = sum(line["price"] for line in lines)
            with _ORDERS_LOCK:
                _ORDER_SEQ[0] += 1
                oid = f"order-{player.id}-{_ORDER_SEQ[0]}"
                _ORDERS[oid] = {"player": player.id, "lines": lines, "total": total, "state": "cart"}
            _log(f"  [store] {player.display_name}: cart {oid} "
                 f"{[(l['name'], l['annotation']) for l in lines]} = {total} CR")
            self.send_json(200, {
                "result": "Success",
                "OrderId": oid,
                "Contents": [_catalog_entry(l["name"], l["price"]) for l in lines],
                "PaymentOptions": [{"ProviderName": "Title", "Currency": "CR", "Price": total}],
                "VirtualCurrency": STORE.balances(player.id),
            }, seq)
            return
        oid = str(req.get("OrderId", ""))
        with _ORDERS_LOCK:
            order = _ORDERS.get(oid)
            if order is not None and order["player"] != player.id:
                order = None
            if order is not None and "CompletePurchase" in self.path:
                _ORDERS.pop(oid, None)
        if order is None:
            _log(f"  [store] {player.display_name}: unknown order {oid!r}")
            self.send_json(400, {"result": "OrderNotFound", "OrderId": oid}, seq)
            return
        if "InitiatePurchase" in self.path:
            order["state"] = "initiated"
            _log(f"  [store] {player.display_name}: initiate {oid} via "
                 f"{req.get('ProviderName')!r} {req.get('Currency')!r}")
            self.send_json(200, {
                "result": "Success",
                "OrderId": oid,
                "Purchase": {"OrderId": oid, "ProviderName": req.get("ProviderName", "Title"),
                             "Currency": req.get("Currency", "CR"), "Price": order["total"]},
            }, seq)
            return
        granted = []
        try:
            for line in order["lines"]:
                granted.append(STORE.buy_item(player.id, line["name"], line["annotation"],
                                              price=line["price"], requires=line["requires"]))
        except mbdata.MbDataError as e:
            _log(f"  [store] {player.display_name}: complete {oid} failed — {e}")
            self.send_json(400, {"result": "PurchaseFailed", "Message": str(e), "OrderId": oid,
                                 "VirtualCurrency": STORE.balances(player.id), "Items": granted},
                           seq)
            return
        bal = STORE.balances(player.id)
        _log(f"  [store] {player.display_name}: bought {[g['Annotation'] or g['ObjectName'] for g in granted]}"
             f" for {order['total']} CR -> {bal}")
        self.send_json(200, {"result": "Success", "OrderId": oid, "VirtualCurrency": bal,
                             "Items": granted}, seq)

    # ── GET ────────────────────────────────────────────────────────────────────

    def do_GET(self):
        if _is_api(self.path):
            self._api()
            return
        body = self.read_body()
        if self.path.split("?", 1)[0].rstrip("/") == "/launcher/info":
            # Polled by every player launcher's server list — answered without logging.
            self._send_body(200, json.dumps(_launcher_info(), separators=(",", ":")).encode())
            return
        seq = self._log_request(body)

        if "GetGameServerRegions" in self.path:
            self.send_json(200, _regions_response(), seq)
            return

        if "login" in self.path:
            html = b"<html><body><h2>Auth complete. You can close this tab.</h2></body></html>"
            self._log_response(seq, 200, {"html": "(login page)"})
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if "UserInfo" in self.path:
            if DEBUG_HOLD:
                _log(f"  [DEBUG_HOLD] UserInfo paused {DEBUG_HOLD}s — attach winedbg now!")
                _log(f"    winedbg --gdb")
                _log(f"    (gdb) break *0x4f296c")
                _log(f"    (gdb) continue")
                time.sleep(DEBUG_HOLD)
                _log(f"  [DEBUG_HOLD] Releasing UserInfo response")
            player = _player_for(self)
            if player is None:
                self.send_json(401, {"result": "Unauthorized"}, seq)
                return
            self.send_json(200, {
                "result": "Success",
                **_user_info(player),
            }, seq)
            return

        if "PurchasableItems" in self.path:
            if DEBUG_HOLD:
                _log(f"  [DEBUG_HOLD] PurchasableItems paused {DEBUG_HOLD}s")
                time.sleep(DEBUG_HOLD)
                _log(f"  [DEBUG_HOLD] Releasing PurchasableItems")
            self.send_json(200, {"result": "Success", "Catalog": _CATALOG}, seq)
            return

        if "UserInventory" in self.path:
            if DEBUG_HOLD:
                _log(f"  [DEBUG_HOLD] UserInventory paused {DEBUG_HOLD}s")
                time.sleep(DEBUG_HOLD)
                _log(f"  [DEBUG_HOLD] Releasing UserInventory")
            player = _player_for(self)
            owned = STORE.items(player.id) if player is not None else []   # s70: bought upgrades
            self.send_json(200, {"result": "Success", "Inventory": _INVENTORY + owned,
                                 "Catalog": _CATALOG}, seq)
            return

        if "Profile" in self.path and "Update" not in self.path:
            if DEBUG_HOLD:
                _log(f"  [DEBUG_HOLD] Profile paused {DEBUG_HOLD}s")
                time.sleep(DEBUG_HOLD)
                _log(f"  [DEBUG_HOLD] Releasing Profile")
            player = _player_for(self)
            if player is None:
                self.send_json(401, {"result": "Unauthorized"}, seq)
                return
            p = STORE.profile(player.id)
            self.send_json(200, {
                "result":            "Success",
                "ProfileItems":      p["ProfileItems"],
                "CustomizationData": _custom_as_list(p["CustomizationData"]),
                "KeyBindings":       p["KeyBindings"],
            }, seq)
            return

        if "GetTitleData" in self.path:
            self.send_json(200, {"result": "Success", "Data": {}}, seq)
            return

        _log(f"  [UNHANDLED GET #{seq:04d}] {self.path}")
        self.send_json(200, {"result": "Success"}, seq)

    def log_message(self, *a):
        pass  # suppress default access log — our _log_request covers it

# ── Entry point ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Truncate log file on fresh start
    with open(LOG_FILE, "w") as f:
        f.write(f"# ubernet_stub v6 started {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    _log(f"UberNet stub v6  —  HTTP :{UBERNET_PORT}  WS :{WEBSOCKET_PORT}")
    _log(f"Logging to: {LOG_FILE}")
    _log(f"Launch game: mb.exe http://localhost:{UBERNET_PORT}")
    _log(f"Admin/monitoring API: http://{SERVER_HOST}:{UBERNET_PORT}{API_PREFIX}/ (admin token: "
         + ("MB_ADMIN_TOKEN" if os.environ.get("MB_ADMIN_TOKEN") else
            os.path.join(_DATA_DIR, admin_http.TOKEN_FILE)) + ")\n")
    s = ThreadingHTTPServer(("0.0.0.0", UBERNET_PORT), UberNetStub)
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        _log("\n[stub] Shutting down.")
