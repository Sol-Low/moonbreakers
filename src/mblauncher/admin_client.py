"""s72: client for the Moon Breakers admin + monitoring API (ubernet_stub /api/v1,
docs/ADMIN_API.md). Stdlib only; used by src/mbadmin.py and the Server Manager.

Reads need no token. Writes and live-match control need the admin token: pass it, or let
find_token() take $MB_ADMIN_TOKEN or the admin.token file a local server created in its data folder.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8080"
API_PREFIX = "/api/v1"
TOKEN_FILE = "admin.token"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEAMS = {"0": 0, "gov": 0, "government": 0, "1": 1, "pir": 1, "pirate": 1, "pirates": 1}


class AdminError(Exception):
    """An API call failed: status = HTTP status (0 = server unreachable)."""

    def __init__(self, status, message):
        super().__init__(f"HTTP {status}: {message}" if status else message)
        self.status = status
        self.message = message


def find_token(data_dir=None, env=None):
    env = os.environ if env is None else env
    tok = (env.get("MB_ADMIN_TOKEN") or "").strip()
    if tok:
        return tok
    import mbpaths
    for d in (data_dir, env.get("MB_DATA_DIR"), mbpaths.default_data_dir(), REPO_ROOT):
        if not d:
            continue
        try:
            with open(os.path.join(d, TOKEN_FILE), encoding="utf-8") as fh:
                tok = fh.read().strip()
            if tok:
                return tok
        except OSError:
            pass
    return None


def team_arg(value):
    """0/1/gov/pirates -> 0 or 1 (None stays None)."""
    if value is None:
        return None
    t = TEAMS.get(str(value).strip().lower())
    if t is None:
        raise ValueError(f"team must be gov/0 or pirates/1, not {value!r}")
    return t


class AdminClient:
    def __init__(self, base_url=DEFAULT_URL, token=None, timeout=10.0):
        base = (base_url or DEFAULT_URL).rstrip("/")
        if "://" not in base:
            base = "http://" + base
        if not base.endswith(API_PREFIX):
            base += API_PREFIX
        self.base, self.token, self.timeout = base, token, timeout

    # -- transport --------------------------------------------------------------------------
    def request(self, method, path, body=None, query=None):
        url = self.base + path
        if query:
            q = {k: v for k, v in query.items() if v is not None}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        data = json.dumps(body).encode() if body is not None else None
        rq = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            rq.add_header("Content-Type", "application/json")
        if self.token:
            rq.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(rq, timeout=self.timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            with e:
                raw = e.read()
            try:
                msg = json.loads(raw).get("error") or raw.decode("utf-8", "replace")
            except (ValueError, AttributeError):
                msg = raw.decode("utf-8", "replace") or e.reason
            if e.code == 401 and not self.token:
                msg += " (no admin token: pass --token, set MB_ADMIN_TOKEN, or run on the server)"
            elif e.code == 401:
                msg += " (the admin token was rejected: pass --token with this server's admin.token)"
            raise AdminError(e.code, msg)
        except (urllib.error.URLError, OSError) as e:
            raise AdminError(0, f"can't reach {self.base}: {getattr(e, 'reason', e)}")
        return json.loads(raw) if raw else None

    def get(self, path, **query):
        return self.request("GET", path, query=query)

    def post(self, path, body=None):
        return self.request("POST", path, body if body is not None else {})

    # -- monitoring + analytics ---------------------------------------------------------------
    def server(self):
        return self.get("/server")

    def modes(self):
        return self.get("/modes")["modes"]

    def players(self):
        return self.get("/players")["players"]

    def player(self, pid):
        return self.get(f"/players/{int(pid)}")

    def player_profile(self, pid):
        return self.get(f"/players/{int(pid)}/profile")

    def matches(self, mode=None, player=None, limit=20, before=None):
        return self.get("/matches", mode=mode, player=player, limit=limit, before=before)["matches"]

    def match(self, mid):
        return self.get(f"/matches/{int(mid)}")

    def leaderboard(self, stat="score", n=20):
        return self.get("/leaderboard", stat=stat, n=n)

    def economy(self, since=None):
        return self.get("/economy", since=since)

    def ledger(self, player=None, reason=None, limit=50, before=None):
        return self.get("/ledger", player=player, reason=reason, limit=limit, before=before)["entries"]

    def export(self):
        return self.get("/export")

    # -- player data (admin) ------------------------------------------------------------------
    def edit_player(self, pid, **fields):
        return self.post(f"/players/{int(pid)}", {k: v for k, v in fields.items() if v is not None})

    def grant(self, pid, currency, delta, reason=None):
        return self.post(f"/players/{int(pid)}/currency",
                         {"currency": currency, "delta": int(delta), "reason": reason})

    def set_balance(self, pid, currency, value, reason=None):
        return self.post(f"/players/{int(pid)}/currency",
                         {"currency": currency, "set": int(value), "reason": reason})

    def give_item(self, pid, annotation="", object_name=None, chain=True):
        return self.post(f"/players/{int(pid)}/items",
                         {"annotation": annotation, "object_name": object_name, "chain": chain})

    def take_item(self, pid, annotation="", object_name=None, chain=True):
        return self.request("DELETE", f"/players/{int(pid)}/items",
                            {"annotation": annotation, "object_name": object_name, "chain": chain})

    def reset_stats(self, pid, rebuild=False):
        return self.post(f"/players/{int(pid)}/stats/reset", {"rebuild": rebuild})

    def edit_profile(self, pid, custom=None, delete=None, keybindings=None, items=None):
        return self.post(f"/players/{int(pid)}/profile", {"custom": custom, "delete": delete,
                                                          "keybindings": keybindings, "items": items})

    def revoke_sessions(self, pid, kind=None):
        return self.post(f"/players/{int(pid)}/sessions/revoke", {"kind": kind})

    def backup(self):
        return self.post("/backup")

    # -- live match (proxied to the mode's gs_stub) -------------------------------------------
    def mode_call(self, mode, method, path, body=None, **query):
        return self.request(method, f"/modes/{mode}{path}", body, query or None)

    def state(self, mode):
        return self.mode_call(mode, "GET", "/state")

    def match_start(self, mode):
        return self.mode_call(mode, "POST", "/match/start", {})

    def match_end(self, mode, team=None):
        return self.mode_call(mode, "POST", "/match/end", {"team": team_arg(team)})

    def match_lobby(self, mode, secs=None, rotate=False):
        return self.mode_call(mode, "POST", "/match/lobby", {"secs": secs, "rotate": rotate})

    def match_next(self, mode, next_mode=None, level=None):
        return self.mode_call(mode, "POST", "/match/next", {"mode": next_mode, "level": level})

    def match_clock(self, mode, remaining, sync_hud=False):
        return self.mode_call(mode, "POST", "/match/clock", {"remaining": remaining, "sync_hud": sync_hud})

    def set_score(self, mode, team, value):
        return self.mode_call(mode, "POST", "/scores", {"team": team_arg(team), "value": value})

    def set_player_stats(self, mode, slot, **counters):
        return self.mode_call(mode, "POST", f"/players/{int(slot)}/stats", counters)

    def set_hp(self, mode, slot, hp):
        return self.mode_call(mode, "POST", f"/players/{int(slot)}/hp", {"hp": hp})

    def kill(self, mode, slot):
        return self.mode_call(mode, "POST", f"/players/{int(slot)}/kill", {})

    def kick(self, mode, slot, reason=""):
        return self.mode_call(mode, "POST", f"/players/{int(slot)}/kick", {"reason": reason})

    def add_dummies(self, mode, count=1, team=None, pattern=None):
        return self.mode_call(mode, "POST", "/dummies",
                              {"count": count, "team": team_arg(team), "pattern": pattern})

    def remove_dummy(self, mode, slot):
        return self.mode_call(mode, "DELETE", f"/dummies/{int(slot)}")

    def clear_dummies(self, mode):
        return self.mode_call(mode, "DELETE", "/dummies")

    def broadcast(self, mode, text, team=None):
        return self.mode_call(mode, "POST", "/broadcast", {"text": text, "team": team_arg(team)})

    def config(self, mode):
        return self.mode_call(mode, "GET", "/config")

    def set_config(self, mode, values):
        return self.mode_call(mode, "PUT", "/config", dict(values))

    def revert_config(self, mode, name=None):
        return self.mode_call(mode, "DELETE", f"/config/{name}" if name else "/config")

    def restart(self, mode):
        return self.mode_call(mode, "POST", "/restart", {})

    def log(self, mode, lines=200):
        return self.mode_call(mode, "GET", "/log", lines=lines)
