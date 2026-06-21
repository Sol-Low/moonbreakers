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
# Second game server for the alt game mode (CTF). Its gs_stub runs with
# MB_GAME_MODE=2 on this port; CA stays on GAMESERVER_PORT with MB_GAME_MODE=0.
GAMESERVER_PORT_CTF = int(os.environ.get("GAMESERVER_PORT_CTF", "9092"))
_DATA_DIR = os.environ.get("MB_DATA_DIR", os.path.dirname(os.path.abspath(__file__)))

# ── Game-mode-as-region routing ──────────────────────────────────────────────
# The game has no client-side mode picker we can drive, but the matchmaker DOES
# send the player's selected region name back in the Matchmake request body
# ("Region", decoded from client FUN_00788070). So we surface each game mode as
# its own "region": the player picks a region → Matchmake returns that mode's
# game-server port → a gs_stub running that GAME_MODE. Run one gs_stub per port
# (see run_server.sh): CA on GAMESERVER_PORT (mode 0), CTF on GAMESERVER_PORT_CTF
# (mode 2). Region NAME is matched case-insensitively; unknown/empty → first (CA).
GAME_REGIONS = [
    {"name": "Carrier Assault",  "port": GAMESERVER_PORT},
    {"name": "Capture the Flag", "port": GAMESERVER_PORT_CTF},
]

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

# Currency codes the client actually reads (RE'd from the balance-display fn
# FUN_0043d0f0 -> GetVirtualCurrency(FUN_00725570); code literals "CR"/"H3" at 0x8fc7dc):
#   "CR" = Cred  (credibility / soft currency, earned in matches, buys upgrades)
#   "H3" = He-3  (premium currency, unlocks ships faster + buys boosts)
# The old "UN" code was never read by the client, so currency displayed as 0/0.
CUR_CRED = "CR"
CUR_HE3  = "H3"
START_CRED = 50000     # generous starting balances (match-reward earning not wired yet)
START_HE3  = 5000
_VIRTUAL_CURRENCY = {CUR_CRED: START_CRED, CUR_HE3: START_HE3}

def _grant_currency(uber_id: str, code: str, delta: int) -> int:
    """Add (or subtract, if delta<0) currency for an account; persists. Returns new balance.
    Clamps at 0. Used by purchases (spend) and, later, match rewards (earn)."""
    with _profile_lock:
        cur = _profile_for(uber_id)["VirtualCurrency"]
        cur[code] = max(0, int(cur.get(code, 0)) + int(delta))
        _save_profiles()
        return cur[code]

# ── Persistent player profile ────────────────────────────────────────────────────
# The game stores account progress as Profile "CustomizationData" key/value pairs:
#   - HELPID_*  tutorial/help "seen" flags (Value "1" once dismissed) -> persisting
#     these stops the tutorial prompts reappearing every launch
#   - settings: GraphicsDetail, MusicVolume, SoundFXVolume, VoiceoverVolume, region
#   - UI state: SMARTUI_LastGroupSelected
# It WRITES them via POST /GC/Profile/Update and READS them via GET /GC/Profile. We
# persist to a JSON file so progress survives restarts (keyed by UberId for future
# multi-account support; currently a single account "1" = Player1).
PROFILE_FILE = os.path.join(_DATA_DIR, "ubernet_profile.json")
_profile_lock = threading.Lock()

# Fresh-profile defaults: mark every known first-time/help prompt as already seen so a
# brand-new save starts with tutorials OFF (evergreen). Any HELPID not listed here just
# appears once and then persists after the game posts it dismissed.
_DEFAULT_HELP_SEEN = {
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

def _load_profiles() -> dict:
    try:
        with open(PROFILE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        # No save yet -> seed the single account with tutorials pre-dismissed.
        return {"1": {"CustomizationData": dict(_DEFAULT_HELP_SEEN),
                      "KeyBindings": [], "ProfileItems": []}}

_PROFILES = _load_profiles()   # { uber_id: {"CustomizationData": {name: value}, "KeyBindings": [...], "ProfileItems": [...]} }

def _profile_for(uber_id: str) -> dict:
    new = str(uber_id) not in _PROFILES
    p = _PROFILES.setdefault(str(uber_id), {})
    # New accounts start with tutorials pre-dismissed (evergreen), same as account 1.
    p.setdefault("CustomizationData", dict(_DEFAULT_HELP_SEEN) if new else {})
    p.setdefault("KeyBindings", [])
    p.setdefault("ProfileItems", [])
    # Per-account currency (persisted). Track B earns/spends these.
    cur = p.setdefault("VirtualCurrency", dict(_VIRTUAL_CURRENCY))
    cur.pop("UN", None)                              # drop legacy code the client never read
    cur.setdefault(CUR_CRED, START_CRED)             # ensure the real codes exist
    cur.setdefault(CUR_HE3, START_HE3)
    return p

def _save_profiles():
    try:
        tmp = PROFILE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_PROFILES, f, indent=2)
        os.replace(tmp, PROFILE_FILE)
    except Exception as e:
        _log(f"[profile] save failed: {e}")

def _custom_as_list(p: dict) -> list:
    return [{"Name": n, "Value": v} for n, v in p["CustomizationData"].items()]


# ── Accounts (per-login identity) ────────────────────────────────────────────────
# Two same-machine clients share one Steam account (the auth ticket embeds the same
# SteamID; only per-request nonces differ), so we can't tell them apart by ticket
# content. Instead we assign accounts by LOGIN ORDER: the 1st Authenticate -> Player1,
# the 2nd -> Player2, etc. We hand each a DISTINCT SessionTicket, and the client echoes
# it back as the "X-Authorization" header on every later request, so we map each request
# to its account. (On real LAN with different Steam accounts this order scheme still
# works; SteamID-keyed accounts would be a future refinement for stable cross-session
# identity.) Profiles + currency are persisted per UberId in ubernet_profile.json.
ACCOUNT_NAMES = ["Player1", "Player2", "Player3", "Player4"]
_accounts_by_ticket = {}      # session_ticket -> {"uber_id","name","ticket"}
_accounts_seq = [0]
_accounts_lock = threading.Lock()

def _new_account() -> dict:
    """Allocate the next account by login order and register its session ticket."""
    with _accounts_lock:
        n = _accounts_seq[0]; _accounts_seq[0] += 1
        uid = str(n + 1)                                  # UberId "1","2",...
        name = ACCOUNT_NAMES[n] if n < len(ACCOUNT_NAMES) else f"Player{n + 1}"
        ticket = f"stubtoken-{uid}"
        acct = {"uber_id": uid, "name": name, "ticket": ticket}
        _accounts_by_ticket[ticket] = acct
    _log(f"  [account] login #{uid} -> {name!r} (ticket {ticket})")
    return acct

def _account_for(handler) -> dict:
    """Resolve a request's account from the X-Authorization session ticket the client
    echoes after auth. Falls back to account 1 for pre-auth / unknown-ticket calls."""
    tok = handler.headers.get("X-Authorization")
    acct = _accounts_by_ticket.get(tok)
    if acct is None:
        acct = _accounts_by_ticket.get("stubtoken-1") \
               or {"uber_id": "1", "name": ACCOUNT_NAMES[0], "ticket": "stubtoken-1"}
    return acct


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
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ── POST ───────────────────────────────────────────────────────────────────

    def do_POST(self):
        body = self.read_body()
        seq = self._log_request(body)

        if "Authenticate" in self.path:
            acct = _new_account()
            with _profile_lock:
                cur = _profile_for(acct["uber_id"])["VirtualCurrency"]
            self.send_json(200, {
                "Registered":    True,
                "SessionTicket": acct["ticket"],
                "TicketIsValid": True,
                "UberId":        acct["uber_id"],
                "UserInfo": {
                    "UberName":        acct["name"],
                    "DisplayName":     acct["name"],
                    "UberId":          acct["uber_id"],
                    "VirtualCurrency": cur,
                    "TicketIsValid":   True,
                    "UserTitleData":   {},
                },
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
            _log(f"  [matchmake] region={region!r} -> game server "
                 f"{SERVER_HOST}:{port}")
            self.send_json(200, {
                "Ticket":         "gameticket123",
                "ServerHostname": SERVER_HOST,
                "ServerPort":     port,
                "WebSocketPort":  WEBSOCKET_PORT,
            }, seq)
            return

        if "poll" in self.path:
            self.send_json(200, {"result": "Success", "notifications": []}, seq)
            return

        if "login" in self.path:
            acct = _account_for(self)
            self.send_json(200, {
                "Registered":    True,
                "SessionTicket": acct["ticket"],
                "uber_id":       acct["uber_id"],
                "uber_name":     acct["name"],
                "DisplayName":   acct["name"],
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
            acct = _account_for(self)
            with _profile_lock:
                p = _profile_for(acct["uber_id"])
                # CustomizationData is sent as a list of {Name, Value}; the game often
                # posts only the changed entries, so UPSERT by Name rather than replace.
                for entry in (req.get("CustomizationData") or []):
                    name = entry.get("Name")
                    if name is not None:
                        p["CustomizationData"][name] = entry.get("Value")
                # KeyBindings / ProfileItems: replace when the game sends a non-empty set.
                if req.get("KeyBindings"):
                    p["KeyBindings"] = req["KeyBindings"]
                if req.get("ProfileItems"):
                    p["ProfileItems"] = req["ProfileItems"]
                _save_profiles()
                ncustom = len(p["CustomizationData"])
            _log(f"  [profile] {acct['name']} (UberId {acct['uber_id']}) saved "
                 f"(CustomizationData keys={ncustom})")
            self.send_json(200, {"result": "Success"}, seq)
            return

        if "CreateCart_V2" in self.path:
            req = json.loads(body) if body else {}
            items = req.get("Items", [])
            granted = [
                {"ObjectName": it["Name"], "ItemUnitId": f"cart-{i+1:03d}", "Annotation": ""}
                for i, it in enumerate(items)
            ]
            self.send_json(200, {"result": "Success", "Contents": granted}, seq)
            return

        _log(f"  [UNHANDLED POST #{seq:04d}] {self.path}")
        self.send_json(200, {"result": "Success", "notifications": []}, seq)

    # ── GET ────────────────────────────────────────────────────────────────────

    def do_GET(self):
        body = self.read_body()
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
            acct = _account_for(self)
            with _profile_lock:
                cur = _profile_for(acct["uber_id"])["VirtualCurrency"]
            _user = {
                "UberName":        acct["name"],
                "DisplayName":     acct["name"],
                "UberId":          acct["uber_id"],
                "VirtualCurrency": cur,
                "TicketIsValid":   True,
                "UserTitleData":   {},
            }
            self.send_json(200, {
                "result": "Success",
                **_user,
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
            self.send_json(200, {"result": "Success", "Inventory": _INVENTORY, "Catalog": _CATALOG}, seq)
            return

        if "Profile" in self.path and "Update" not in self.path:
            if DEBUG_HOLD:
                _log(f"  [DEBUG_HOLD] Profile paused {DEBUG_HOLD}s")
                time.sleep(DEBUG_HOLD)
                _log(f"  [DEBUG_HOLD] Releasing Profile")
            acct = _account_for(self)
            with _profile_lock:
                p = _profile_for(acct["uber_id"])
                resp = {
                    "result":            "Success",
                    "ProfileItems":      list(p["ProfileItems"]),
                    "CustomizationData": _custom_as_list(p),
                    "KeyBindings":       list(p["KeyBindings"]),
                }
            self.send_json(200, resp, seq)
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
    _log(f"Launch game: mb.exe http://localhost:{UBERNET_PORT}\n")
    s = ThreadingHTTPServer(("0.0.0.0", UBERNET_PORT), UberNetStub)
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        _log("\n[stub] Shutting down.")
