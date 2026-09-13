"""s72: ubernet_stub's /api/v1 — monitoring + analytics reads (open on the LAN) and admin writes
(admin token). Handlers are pure over an mbdata.Store and the gs_stub status files, so tests run
them in-process; ubernet_stub only dispatches /api/v1/* to build_router(ctx). Live-match calls
(/modes/<key>/...) are proxied to that mode's gs_stub control port (gs_admin.py), found through
the control_port in its status file. Reference: docs/ADMIN_API.md.
"""
import json
import os
import time
import urllib.parse

import admin_http
import mbdata
import upgrades
from admin_http import ApiError, Router

API_VERSION = 1
STATUS_FRESH_S = 10.0          # gs_stub rewrites its status file every 2 s
MODE_KEYS = {0: "ca", 1: "sad", 2: "ctf"}
MATCH_MODE_CODES = {"ca": "CA", "sad": "SaD", "ctf": "CTF"}   # match.mode as gs_stub records it


class ApiContext:
    """What the handlers need: the Store, where the status files are, the mode list (ubernet_stub
    GAME_REGIONS: name/mode/port), the admin token and a few hooks tests replace."""

    def __init__(self, store, data_dir, regions, *, token=None, launcher_info=None, log=None,
                 forward=admin_http.forward, control_host="127.0.0.1", clock=time.time):
        self.store, self.data_dir, self.regions = store, data_dir, list(regions)
        self.token, self.launcher_info = token, launcher_info
        self.log = log or (lambda msg: None)
        self.forward, self.control_host, self.clock = forward, control_host, clock

    # -- game servers ------------------------------------------------------------------------
    def modes(self):
        now, out = self.clock(), []
        for r in self.regions:
            try:
                with open(os.path.join(self.data_dir, "status", f"gs_{r['port']}.json"),
                          encoding="utf-8") as fh:
                    st = json.load(fh)
                online = isinstance(st, dict) and now - float(st.get("updated", 0)) <= STATUS_FRESH_S
            except (OSError, ValueError, TypeError):
                st, online = None, False
            out.append({"key": MODE_KEYS.get(r["mode"], str(r["mode"])), "name": r["name"],
                        "mode": r["mode"], "port": r["port"], "online": online,
                        "control_port": st.get("control_port") if online else None,
                        "status": st if online else None})
        return out

    def mode(self, key):
        k = str(key).strip().lower()
        for m in self.modes():
            if k in (m["key"], str(m["port"]), m["name"].lower()):
                return m
        raise ApiError(404, f"unknown mode {key!r} (" + ", ".join(MODE_KEYS[r["mode"]]
                                                               for r in self.regions
                                                               if r["mode"] in MODE_KEYS) + ")")

    def _control_url(self, m, path, query=None):
        if not m["online"]:
            raise ApiError(502, f"the {m['name']} server is offline")
        if not m["control_port"]:
            raise ApiError(502, f"the {m['name']} server has no control API "
                                "(older gs_stub, or MB_CONTROL_PORT=0)")
        url = f"http://{self.control_host}:{m['control_port']}{path}"
        return url + ("?" + urllib.parse.urlencode(query) if query else "")

    def control(self, key, method, path, body=None, query=None, timeout=5.0):
        m = self.mode(key)
        return self.forward(self._control_url(m, path, query), method, body, self.token, timeout)

    def online_players(self):
        """player_id -> mode key, from the status files."""
        out = {}
        for m in self.modes():
            if m["online"]:
                for pid in m["status"].get("player_ids") or ():
                    if pid is not None:
                        out[pid] = m["key"]
        return out

    def notify(self, player_id):
        """Tell every online game server a player's row changed (rename -> live name, ban -> kick)."""
        results = {}
        for m in self.modes():
            if not (m["online"] and m["control_port"]):
                continue
            try:
                raw = self.forward(self._control_url(m, f"/players/by-id/{player_id}/refresh"),
                                   "POST", {}, self.token, 2.0)
                results[m["key"]] = (json.loads(raw.body or b"null") if raw.status == 200
                                     else {"error": f"HTTP {raw.status}"})
            except (ApiError, ValueError) as e:
                results[m["key"]] = {"error": getattr(e, "message", str(e))}
        return results


def _limit(req, default=50, cap=1000):
    return max(1, min(cap, req.arg("limit", default, int)))


def _match_mode(value):
    if not value:
        return None
    return MATCH_MODE_CODES.get(value.strip().lower(), value.strip())


def item_targets(object_name, annotation, chain=True, upward=False):
    """(object_name, annotation) pairs an item grant / removal acts on. An upgrade annotation alone
    (LT_FTR_1_ENG_3) names SHIPUPGRADE_3; with chain it also covers the lower levels (give) or the
    higher ones (upward, take). Pure — the Server Manager uses it for offline edits too."""
    ann = annotation or ""
    parsed = upgrades.parse_annotation(ann)
    if object_name is None:
        if parsed is None:
            raise ApiError(400, "give object_name, or an upgrade annotation like LT_FTR_1_ENG_2")
        object_name = upgrades.item_name(parsed[2])
    level = upgrades.item_level(object_name)
    if level is None or parsed is None:
        return [(object_name, ann)]
    ship, bit, ann_level = parsed
    if ann_level != level:
        raise ApiError(400, f"{object_name} does not match {ann}")
    if not chain:
        return [(object_name, ann)]
    levels = range(level, upgrades.MAX_LEVEL + 1) if upward else range(1, level + 1)
    return [(upgrades.item_name(lv), upgrades.annotation(ship, bit, lv)) for lv in levels]


def _item_targets(req, upward):
    return item_targets(req.get("object_name", None, str), req.get("annotation", "", str),
                        req.get("chain", True, bool), upward)


def build_router(ctx):
    r = Router()
    S = ctx.store

    # -- index / server / modes ---------------------------------------------------------------
    @r.get("/")
    def index(req):
        return {"api_version": API_VERSION,
                "routes": [f"{m} {p}" + (" [admin]" if (admin if admin is not None else m != "GET") else "")
                           for m, p, admin in r.patterns()]}

    @r.get("/server")
    def server(req):
        info = dict(ctx.launcher_info()) if ctx.launcher_info else {}
        info.update({"api_version": API_VERSION, "admin_enabled": bool(ctx.token)})
        return info

    @r.get("/modes")
    def modes(req):
        return {"modes": ctx.modes()}

    @r.get("/modes/{key}/state")
    def mode_state(req):
        return ctx.control(req.params["key"], "GET", "/state")

    @r.get("/modes/{key}/config")
    def mode_config(req):
        return ctx.control(req.params["key"], "GET", "/config")

    def proxy(method):
        def handler(req):
            return ctx.control(req.params["key"], method, "/" + req.params["rest"],
                               body=req.body if method != "GET" else None, query=req.query or None)
        return handler

    r.add("GET", "/modes/{key}/{rest:path}", proxy("GET"), admin=True)      # e.g. /log
    for method in ("POST", "PUT", "DELETE"):
        r.add(method, "/modes/{key}/{rest:path}", proxy(method))

    # -- players (reads) ----------------------------------------------------------------------
    @r.get("/players")
    def players(req):
        online = ctx.online_players()
        rows = S.player_summaries()
        for p in rows:
            p["online"] = online.get(p["id"])
        return {"players": rows}

    @r.get("/players/{id:int}")
    def player(req):
        pid = req.params["id"]
        d = S.player_detail(pid, recent=max(0, min(100, req.arg("recent", 10, int))))
        d["online"] = ctx.online_players().get(pid)
        return d

    @r.get("/players/{id:int}/ledger")
    def player_ledger(req):
        pid = req.params["id"]
        S.player(pid)
        return {"entries": S.ledger(pid, _limit(req), before_id=req.arg("before", None, int),
                                    reason=req.arg("reason"))}

    @r.get("/players/{id:int}/profile")
    def player_profile(req):
        return S.profile(req.params["id"])

    # -- analytics ----------------------------------------------------------------------------
    @r.get("/matches")
    def matches(req):
        return {"matches": S.matches(_limit(req), before_id=req.arg("before", None, int),
                                     mode=_match_mode(req.arg("mode")),
                                     player_id=req.arg("player", None, int))}

    @r.get("/matches/{id:int}")
    def match(req):
        return S.match_detail(req.params["id"])

    @r.get("/leaderboard")
    def leaderboard(req):
        stat = req.arg("stat", "score")
        rows = S.leaderboard(stat, max(1, min(500, req.arg("n", 20, int))))
        return {"stat": stat, "rows": [{"rank": i + 1, "player_id": p.id, "name": p.display_name,
                                        "value": v} for i, (p, v) in enumerate(rows)]}

    @r.get("/economy")
    def economy(req):
        return S.economy(since=req.arg("since", None, int))

    @r.get("/ledger")
    def ledger(req):
        return {"entries": S.ledger(req.arg("player", None, int), _limit(req),
                                    before_id=req.arg("before", None, int), reason=req.arg("reason"))}

    @r.get("/export", admin=True)
    def export(req):
        return S.export()

    # -- players (admin writes) ---------------------------------------------------------------
    @r.post("/players/{id:int}")
    def edit_player(req):
        pid = req.params["id"]
        name = req.get("display_name", None, str)
        is_admin = req.get("is_admin", None, bool)
        is_banned = req.get("is_banned", None, bool)
        notes = req.get("notes", None, str)
        if name is None and is_admin is None and is_banned is None and notes is None:
            raise ApiError(400, "nothing to change (display_name, is_admin, is_banned, notes)")
        S.player(pid)
        if name is not None:
            S.set_display_name(pid, name, "manual")
        if is_admin is not None or is_banned is not None or notes is not None:
            S.set_flags(pid, is_admin=is_admin, is_banned=is_banned, notes=notes)
        revoked = S.revoke_all(pid) if is_banned else 0
        live = ctx.notify(pid) if name is not None or is_banned is not None else {}
        ctx.log(f"[admin] player {pid}: " + ", ".join(
            f"{k}={v!r}" for k, v in (("display_name", name), ("is_admin", is_admin),
                                      ("is_banned", is_banned), ("notes", notes)) if v is not None))
        return {"player": S.player_detail(pid), "sessions_revoked": revoked, "live": live}

    @r.post("/players/{id:int}/currency")
    def currency(req):
        pid = req.params["id"]
        cur = req.need("currency", str).upper()
        reason = req.get("reason", "admin", str)
        has_set, has_delta = req.body.get("set") is not None, req.body.get("delta") is not None
        if has_set == has_delta:
            raise ApiError(400, "give exactly one of delta or set")
        if has_set:
            S.set_balance(pid, cur, req.need("set", int), reason)
        else:
            S.grant(pid, cur, req.need("delta", int), reason)
        return {"balances": S.balances(pid)}

    @r.post("/players/{id:int}/items")
    def give_item(req):
        pid = req.params["id"]
        S.player(pid)
        owned = {(i["ObjectName"], i["Annotation"]) for i in S.items(pid)}
        granted = [S.buy_item(pid, o, a, price=0, reason="admin")
                   for o, a in _item_targets(req, upward=False) if (o, a) not in owned]
        return {"granted": granted, "items": S.items(pid)}

    @r.delete("/players/{id:int}/items")
    def take_item(req):
        pid = req.params["id"]
        removed = [{"ObjectName": o, "Annotation": a}
                   for o, a in _item_targets(req, upward=True) if S.revoke_item(pid, o, a)]
        if not removed:
            raise ApiError(404, "the player doesn't own that item")
        return {"removed": removed, "items": S.items(pid)}

    @r.post("/players/{id:int}/stats/reset")
    def reset_stats(req):
        return {"stats": S.reset_stats(req.params["id"], rebuild=req.get("rebuild", False, bool))}

    @r.post("/players/{id:int}/profile")
    def edit_profile(req):
        pid = req.params["id"]
        custom, delete = req.get("custom"), req.get("delete")
        keybindings, items = req.get("keybindings"), req.get("items")
        if custom is not None and not isinstance(custom, dict):
            raise ApiError(400, "custom must be an object {name: value}")
        for name, v in (("delete", delete), ("keybindings", keybindings), ("items", items)):
            if v is not None and not isinstance(v, list):
                raise ApiError(400, f"{name} must be a list")
        S.update_profile(pid, custom=custom, keybindings=keybindings, items=items)
        deleted = S.delete_profile_keys(pid, delete) if delete else 0
        return {"profile": S.profile(pid), "deleted": deleted}

    @r.post("/players/{id:int}/sessions/revoke")
    def revoke_sessions(req):
        pid = req.params["id"]
        kind = req.get("kind", None, str)
        if kind not in (None, "game", "match"):
            raise ApiError(400, "kind must be game or match")
        S.player(pid)
        return {"revoked": S.revoke_all(pid, kind)}

    @r.post("/backup")
    def backup(req):
        dest_dir = os.path.join(ctx.data_dir, "backups")
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, time.strftime("moonbreakers-%Y%m%d-%H%M%S-api.db"))
        return {"path": S.backup(dest)}

    return r
