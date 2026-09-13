"""s72: gs_stub's live control API — match control, scores, players, dummies, config, restart.

gs_stub.main() calls start(module, port). The handlers act on the RUNNING gs_stub module passed in:
gs_stub runs as __main__, so `import gs_stub` here would load a second, disconnected copy.
Served by admin_http on 127.0.0.1:<GAMESERVER_PORT+1000> (MB_CONTROL_PORT, 0 = off); every call
needs the admin token. ubernet_stub proxies /api/v1/modes/<key>/... here. Reference:
docs/ADMIN_API.md.

Threading: gs_stub has no single tick thread — its Timers and loops already call these entry points
from arbitrary threads — so handlers call them directly. Calls that sleep (world reset + lobby,
match start) run on a worker thread and the request returns at once.

Config: CONFIG whitelists module globals. "live" ones are read on every use, so setting them takes
effect immediately; the others only matter at boot, so a change is kept as an override and applied
by /restart (os.execve of the same command line: same pid, stdout pipes kept, config carried in
MB_CONFIG_OVERRIDES).
"""
import json
import os
import random
import socket
import sys
import threading
import time

import admin_http
import lobby_vote
import match_stats
import mbdata
from admin_http import ApiError, Router

OVERRIDES_ENV = "MB_CONFIG_OVERRIDES"
RESTARTED_ENV = "MB_GS_RESTARTED"
MAX_DUMMY_SLOT = 94            # remote ship nid 11 + 2*slot must stay below the rocks (200+)

ROUTER = Router()
_gs = None                     # the live gs_stub module (set by start())
_defaults = {}                 # setting -> value before any override (env / built-in default)
_overrides = {}                # setting -> value changed through the API (survives /restart)
_dummy_lock = threading.Lock()
_dummy_loop_running = False


# ── config registry ─────────────────────────────────────────────────────────────────────
class Setting:
    def __init__(self, name, typ, help, lo=None, hi=None, live=True):
        self.name, self.typ, self.help, self.lo, self.hi, self.live = name, typ, help, lo, hi, live

    def coerce(self, value):
        v = admin_http.convert(value, self.typ, self.name)
        if self.lo is not None and v < self.lo or self.hi is not None and v > self.hi:
            raise ApiError(400, f"{self.name}: {v} outside {self.lo}..{self.hi}")
        return v


def _s(name, typ, help, lo=None, hi=None, live=True):
    return Setting(name, typ, help, lo, hi, live)


CONFIG = {s.name: s for s in (
    # match flow
    _s("MATCH_SECS", float, "match clock in seconds, 0 = no limit (the HUD clock is client-side)", 0, 86400),
    _s("LOBBY_SECS", float, "lobby countdown once a player arrives", 1, 3600),
    _s("REMATCH", bool, "after a win: results, lobby, next match (off = stays over until empty)"),
    _s("REMATCH_POSTMATCH_SECS", float, "results screen length", 0, 120),
    _s("REMATCH_MATCHOVER_SECS", float, "match-over hold after the results", 0, 60),
    _s("REMATCH_LOBBY_SECS", float, "lobby countdown after a rematch", 1, 3600),
    _s("ROTATE_ON_REMATCH", bool, "roll a fresh mode + level for the next lobby"),
    _s("LOBBY_VOTE", bool, "lobby vetoes"),
    _s("LEVEL_SWAP", bool, "rebuild skybox + asteroids when the level changes"),
    _s("SKYBOX_GAP", float, "seconds from the old skybox destroy to the new create", 0, 10),
    _s("SAD_KILL_LIMIT", int, "Search and Destroy early win (HUD meter uses the client's baked value)", 1, 100000),
    _s("CTF_CAPTURE_LIMIT", int, "CTF captures to win (HUD meter is calibrated to 10)", 1, 1000),
    # spawning / combat
    _s("WAVE_SPAWN", bool, "launch in waves (off = launch immediately)"),
    _s("WAVE_INTERVAL", float, "seconds between spawn waves", 1, 300),
    _s("WAVE_MIN", float, "a wave sooner than this rolls to the following one", 0, 60),
    _s("RESPAWN_DELAY", float, "seconds after death before ship select reopens", 0, 60),
    _s("CARRIER_DAMAGE", bool, "carriers take torpedo damage (Carrier Assault)"),
    _s("CARRIER_DMG_SCALE", float, "torpedo damage multiplier against carriers", 0, 1000),
    _s("TORPEDO_SHOOTDOWN", bool, "guns can shoot torpedoes down"),
    _s("TORPEDO_HP", float, "gun damage needed to shoot a torpedo down", 1, 1e9),
    _s("HEALTH_REGEN", bool, "mirror the client's shield regen"),
    _s("HEALTH_SYNC_HZ", float, "health re-sync rate while regenerating", 0.1, 60),
    _s("DUMMY_CREDIT", bool, "target-dummy kills count for stats and Cred"),
    _s("TURRET_LEAD", bool, "turrets lead moving targets"),
    _s("TURRET_LOS_MESH", bool, "the carrier hull blocks turret line of sight"),
    _s("TURRET_ROUND_HIT_PAD", float, "extra hit radius for turret rounds (u)", 0, 1000),
    _s("SECONDARY_HIT_PAD", float, "extra hit radius for torpedoes and missiles (u)", 0, 1000),
    _s("MISSILE_TURN_HZ", float, "homing steering ticks per second", 1, 240),
    _s("SECONDARY_DIRECT_CAP", float, "cap on a direct secondary hit (0 = retail, none)", 0, 1e9),
    # misc
    _s("CHAT_RELAY", bool, "relay player chat"),
    _s("SHIP_UPGRADES", bool, "apply purchased ship upgrades (from the next ship pick)"),
    _s("LOG_PACKETS", bool, "hex-dump every packet to the log (very large)"),
    # boot-only: kept as an override and applied by /restart
    _s("TARGET_DUMMIES", bool, "spawn the six practice dummies at boot", live=False),
    _s("DUMMY_DISTANCE", float, "boot dummies' distance in front of the carrier", 0, 20000, live=False),
    _s("TURRET_PROJECTILES", bool, "simulated turret rounds (off = damage roll)", live=False),
    _s("SECONDARY_SIM", bool, "server-simulated torpedoes and missiles", live=False),
)}


def _setting(gs, name):
    s = CONFIG.get(name)
    if s is None or not hasattr(gs, name):
        raise ApiError(404, f"unknown setting {name!r} (GET /config lists them)")
    return s


def _snapshot_defaults(gs):
    for name in CONFIG:
        if name not in _defaults and hasattr(gs, name):
            _defaults[name] = getattr(gs, name)


def set_setting(gs, name, value, boot=False):
    """Validate + record one setting. Live settings (and everything at boot) are applied at once.
    Returns {"old", "new", "applied", "restart_required"}."""
    s = _setting(gs, name)
    _snapshot_defaults(gs)
    new = s.coerce(value)
    old = getattr(gs, name)
    apply = boot or s.live
    if apply:
        setattr(gs, name, new)
    if new == _defaults.get(name):
        _overrides.pop(name, None)
    else:
        _overrides[name] = new
    return {"old": old, "new": new, "applied": apply, "restart_required": not apply and new != old}


def revert_setting(gs, name):
    s = _setting(gs, name)
    _snapshot_defaults(gs)
    _overrides.pop(name, None)
    default, current = _defaults[name], getattr(gs, name)
    if s.live:
        setattr(gs, name, default)
    return {"old": current, "new": default, "applied": s.live,
            "restart_required": not s.live and default != current}


def apply_boot_overrides(gs, env=None):
    """gs_stub.main(): re-apply settings a /restart carried over. Returns {name: value} applied."""
    env = os.environ if env is None else env
    _snapshot_defaults(gs)
    raw = env.get(OVERRIDES_ENV)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        gs.log(f"[admin] {OVERRIDES_ENV} is not JSON; ignored")
        return {}
    applied = {}
    for name, value in (data.items() if isinstance(data, dict) else ()):
        try:
            applied[name] = set_setting(gs, name, value, boot=True)["new"]
        except ApiError as e:
            gs.log(f"[admin] override {name} ignored: {e.message}")
    return applied


def config_view(gs):
    _snapshot_defaults(gs)
    rows = []
    for name, s in CONFIG.items():
        if not hasattr(gs, name):
            continue
        rows.append({"name": name, "type": s.typ.__name__, "value": getattr(gs, name),
                     "default": _defaults.get(name), "override": _overrides.get(name),
                     "live": s.live, "min": s.lo, "max": s.hi, "help": s.help})
    return {"settings": rows, "overrides": dict(_overrides)}


# ── argument helpers ────────────────────────────────────────────────────────────────────
_MODE_ALIASES = {"ca": 0, "carrier": 0, "carrier assault": 0, "sad": 1, "s&d": 1, "snd": 1,
                 "search and destroy": 1, "ctf": 2, "capture the flag": 2}


def mode_arg(value):
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool) or str(value).strip().isdigit():
        mode = int(value)
        if mode in lobby_vote.MODE_NAMES:
            return mode
    else:
        key = str(value).strip().lower()
        if key in _MODE_ALIASES:
            return _MODE_ALIASES[key]
        for mode, name in lobby_vote.MODE_NAMES.items():
            if name.lower() == key:
                return mode
    raise ApiError(400, f"unknown mode {value!r} (ca, sad, ctf or 0/1/2)")


def level_arg(levels, value):
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool) or str(value).strip().isdigit():
        idx = int(value)
        if 0 <= idx < len(levels):
            return idx
    else:
        key = str(value).strip().lower()
        for i, lv in enumerate(levels):
            if key in (str(lv.get("key", "")).lower(), str(lv.get("name", "")).lower()):
                return i
    raise ApiError(400, f"unknown level {value!r} ("
                   + ", ".join(str(lv.get("key")) for lv in levels) + " or an index)")


def _team(req, required=False):
    team = req.need("team", int) if required else req.get("team", None, int)
    if team is not None and team not in (0, 1):
        raise ApiError(400, "team must be 0 (government) or 1 (pirates)")
    return team


def _worker(fn, *args):
    def run():
        try:
            fn(*args)
        except Exception as e:
            _gs.log(f"[admin] {getattr(fn, '__name__', fn)} failed: {type(e).__name__}: {e}")
    threading.Thread(target=run, daemon=True).start()


# ── views ───────────────────────────────────────────────────────────────────────────────
def _phase(gs):
    with gs._lobby_lock:
        return gs._phase


def _player_json(c):
    d = {"slot": c.slot, "player_id": c.player_id, "name": c.name, "team": c.carrier_idx,
         "dummy": c.is_dummy, "alive": c.alive, "synced": c.synced, "in_match": c.in_match,
         "ready": c.ready, "deployed": c.deployed, "ship": c.spec,
         "hp": round(float(c.hp), 1), "max_hp": round(float(c.max_hp), 1),
         "stats": dict(c.stats), "captures": c.captures}
    if c.is_dummy:
        d["pattern"] = getattr(c, "pattern", None)
    else:
        d["ip"] = c.addr[0] if isinstance(c.addr, tuple) else str(c.addr)
    return d


def _client(gs, slot):
    with gs._clients_lock:
        for c in gs._clients:
            if c.slot == slot:
                return c
    raise ApiError(404, f"no player in slot {slot}")


def state_view(gs):
    now = time.monotonic()
    with gs._lobby_lock:
        phase, started, deadline = gs._phase, gs._match_start_t, gs._lobby_deadline
        vote = {"mode": gs._vote.mode, "mode_name": gs._mode_name(gs._vote.mode),
                "level": gs._vote.level, "level_name": gs._level_name(gs._vote.level),
                "vetoes": gs._vote.counts()}
    mode, level = gs._built
    clock = None
    if phase == gs.PHASE_MATCH and started is not None:
        elapsed = now - started
        clock = {"elapsed": round(elapsed, 1), "limit": gs.MATCH_SECS,
                 "remaining": round(max(0.0, gs.MATCH_SECS - elapsed), 1) if gs.MATCH_SECS > 0 else None}
    with gs._clients_lock:
        clients = list(gs._clients)
    with gs._carrier_lock:
        carriers = [{"nid": nid, "team": c["team"], "hp": round(gs._carrier_hp.get(nid, 0.0)),
                     "max_hp": gs.CARRIER_MAX_HP} for nid, c in gs.CARRIERS.items()]
    with gs._turret_lock:
        turrets = {"alive": sum(1 for hp in gs._turret_hp.values() if hp > 0), "total": len(gs._turret_hp)}
    flags = [{"nid": fr.nid, "team": fr.team, "state": fr.state, "captures": fr.captures,
              "carrier_slot": fr.carrier.slot if fr.carrier is not None else None}
             for fr in gs._flags_rt.values()] if gs.SPAWN_FLAGS else []
    return {
        "port": gs.GAMESERVER_PORT, "pid": os.getpid(),
        "phase": gs._PHASE_NAMES.get(phase, str(phase)), "match_over": gs._match_over,
        "mode": mode, "mode_name": gs._mode_name(mode),
        "level": gs.LEVELS[level]["key"] if 0 <= level < len(gs.LEVELS) else level,
        "level_name": gs._level_name(level),
        "match_id": getattr(gs, "_match_id", None), "clock": clock,
        "lobby_remaining": round(max(0.0, deadline - now), 1)
        if phase == gs.PHASE_LOBBY and deadline is not None else None,
        "next": vote, "scores": {str(k): v for k, v in gs._team_scores().items()},
        "carriers": carriers, "turrets": turrets, "flags": flags,
        "players": [_player_json(c) for c in clients],
        "humans": sum(1 for c in clients if not c.is_dummy), "dummies": len(gs._dummies),
        "overrides": dict(_overrides),
    }


# ── routes: monitoring ──────────────────────────────────────────────────────────────────
@ROUTER.get("/")
def index(req):
    return {"routes": [f"{m} {p}" for m, p, _ in ROUTER.patterns()]}


@ROUTER.get("/state")
def get_state(req):
    return state_view(_gs)


@ROUTER.get("/log")
def log_tail(req):
    n = max(1, min(5000, req.arg("lines", 200, int)))
    path = _gs.LOG
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 512 * 1024))
            data = fh.read()
    except OSError as e:
        raise ApiError(404, f"log unavailable: {e}")
    return {"path": path, "lines": data.decode("utf-8", "replace").splitlines()[-n:]}


# ── routes: match flow ──────────────────────────────────────────────────────────────────
@ROUTER.post("/match/start")
def match_start(req):
    gs = _gs
    with gs._lobby_lock:
        if gs._phase != gs.PHASE_LOBBY:
            raise ApiError(409, f"not in the lobby (phase {gs._PHASE_NAMES.get(gs._phase, gs._phase)})")
        humans = gs._lobby_humans()
        if not humans:
            raise ApiError(409, "nobody is in the lobby")
        gs._lobby_deadline = time.monotonic()      # the lobby timer "ran out"
    _worker(gs._lobby_check)
    return {"starting": True, "players": [c.name for c in humans]}


@ROUTER.post("/match/end")
def match_end(req):
    gs = _gs
    team = _team(req)
    if _phase(gs) != gs.PHASE_MATCH or gs._match_over:
        raise ApiError(409, "no match is running")
    scores = gs._team_scores()
    if team is None:
        team = match_stats.timeout_winner(scores, random)
    if not gs._declare_winner(team, "admin"):
        raise ApiError(409, "the match already ended")
    return {"winner": team, "scores": {str(k): v for k, v in scores.items()}}


@ROUTER.post("/match/lobby")
def back_to_lobby(req):
    gs = _gs
    secs = req.get("secs", gs.LOBBY_SECS, float)
    if not 1 <= secs <= 3600:
        raise ApiError(400, "secs must be 1..3600")
    rotate = req.get("rotate", False, bool)
    with gs._rematch_lock:
        if gs._rematch_running:
            raise ApiError(409, "a rematch sequence is already heading to the lobby")

    def run():
        gs._abandon_match_record("admin")
        gs._reset_world_for_rematch()
        gs._begin_lobby(secs, rotate)
    _worker(run)
    return {"lobby_secs": secs, "rotate": rotate}


@ROUTER.post("/match/next")
def next_match(req):
    gs = _gs
    mode = mode_arg(req.get("mode"))
    level = level_arg(gs.LEVELS, req.get("level"))
    if mode is None and level is None:
        raise ApiError(400, "give mode and/or level")
    with gs._lobby_lock:
        if mode is not None:
            gs._vote.mode = mode
        if level is not None:
            gs._vote.level = level
        gs._vote.clear()
        phase, vm, vl = gs._phase, gs._vote.mode, gs._vote.level
    if phase == gs.PHASE_LOBBY:
        gs._broadcast_lobby_state()
    return {"next_mode": gs._mode_name(vm), "next_level": gs._level_name(vl),
            "applies": "now (lobby)" if phase == gs.PHASE_LOBBY else "at the next lobby -> match"}


@ROUTER.post("/match/clock")
def match_clock(req):
    gs = _gs
    remaining = req.need("remaining", float)
    if remaining < 0:
        raise ApiError(400, "remaining must be >= 0")
    with gs._lobby_lock:
        if gs._phase != gs.PHASE_MATCH or gs._match_start_t is None:
            raise ApiError(409, "no match clock is running")
        if gs.MATCH_SECS <= 0:
            raise ApiError(409, "the match has no time limit (MATCH_SECS=0)")
        gs._match_start_t = time.monotonic() - (gs.MATCH_SECS - remaining)
    if req.get("sync_hud", False, bool):            # untested: re-send Match(3) with the new timer
        gs._broadcast_all(gs._mco_state(3, -1, gs._match_timer()))
    return {"remaining": remaining}


# ── routes: scores + players ────────────────────────────────────────────────────────────
@ROUTER.post("/scores")
def set_score(req):
    gs = _gs
    team = _team(req, required=True)
    check_win = req.get("check_win", True, bool)
    running = _phase(gs) == gs.PHASE_MATCH and not gs._match_over
    if gs.GAME_MODE == gs.MODE_CARRIER_ASSAULT:
        pct = req.get("percent", None, float)
        if pct is None:
            pct = req.need("value", float)
        if not 0 <= pct <= 100:
            raise ApiError(400, "Carrier Assault score = carrier health percent 0..100")
        nid = next((n for n, c in gs.CARRIERS.items() if c["team"] == team), None)
        if nid is None:
            raise ApiError(404, f"team {team} has no carrier")
        hp = gs.CARRIER_MAX_HP * pct / 100.0
        with gs._carrier_lock:
            gs._carrier_hp[nid] = hp
        gs._send_carrier_health(nid, hp)
        gs._broadcast_scoreboard()
        if hp <= 0 and check_win and running:
            gs._broadcast_all(gs.repl_carrier_death(nid))
            gs._declare_winner(1 - team, "admin")
        return {"mode": "CA", "team": team, "carrier_hp": hp, "percent": pct}
    if gs.GAME_MODE == gs.MODE_CAPTURE_THE_FLAG:
        value = req.need("value", int)
        if value < 0:
            raise ApiError(400, "captures must be >= 0")
        fr = next((f for f in gs._flags_rt.values() if f.team == 1 - team), None)
        if fr is None:
            raise ApiError(404, "no enemy flag for that team")
        fr.captures = value                         # team T's score = captures of the ENEMY flag
        gs._ctf_score[team] = value
        gs._broadcast_all(gs.repl_flag_score(fr.nid, value))
        gs._broadcast_scoreboard()
        if check_win and running and value >= gs.CTF_CAPTURE_LIMIT:
            gs._declare_winner(team, "admin")
        return {"mode": "CTF", "team": team, "captures": value}
    raise ApiError(400, "Search and Destroy scores are team kills: set players' kills with "
                        "POST /players/<slot>/stats")


@ROUTER.post("/players/{slot:int}/stats")
def set_player_stats(req):
    gs = _gs
    c = _client(gs, req.params["slot"])
    check_win = bool(req.body.get("check_win", True))
    allowed = set(mbdata.SCORING_EVENTS) | {"deaths"}
    changes = {}
    for k, v in req.body.items():
        if k == "check_win":
            continue
        if k not in allowed:
            raise ApiError(400, f"unknown counter {k!r} (one of {', '.join(sorted(allowed))})")
        n = admin_http.convert(v, int, k)
        if n < 0:
            raise ApiError(400, f"{k} must be >= 0")
        changes[k] = n
    if not changes:
        raise ApiError(400, "no counters given")
    c.stats.update(changes)
    if "flag_caps" in changes:
        c.captures = changes["flag_caps"]
    gs._broadcast_scoreboard()
    if (check_win and gs.GAME_MODE == gs.MODE_SEARCH_AND_DESTROY and not gs._match_over
            and _phase(gs) == gs.PHASE_MATCH):
        kills = gs._team_scores()
        if match_stats.kill_limit_reached(kills, gs.SAD_KILL_LIMIT):
            gs._declare_winner(match_stats.leader(kills), "admin")
    return _player_json(c)


@ROUTER.post("/players/{slot:int}/hp")
def set_player_hp(req):
    gs = _gs
    c = _client(gs, req.params["slot"])
    hp = req.need("hp", float)
    if not c.deployed:
        raise ApiError(409, f"{c.name} has no ship out")
    if hp <= 0:
        gs.apply_damage(c, c.hp + 1.0, gs._ship_pos(c) or (0.0, 0.0, 0.0))
        return {"killed": True, **_player_json(c)}
    c.hp = min(hp, c.max_hp)
    gs._send_health(c, time.monotonic())
    return _player_json(c)


@ROUTER.post("/players/{slot:int}/kill")
def kill_player(req):
    gs = _gs
    c = _client(gs, req.params["slot"])
    if not c.deployed:
        raise ApiError(409, f"{c.name} has no ship out")
    gs.apply_damage(c, c.hp + 1.0, gs._ship_pos(c) or (0.0, 0.0, 0.0))
    return {"killed": True, **_player_json(c)}


KICK_NOTICE_SECS = 2.0         # GUI test: closing at once showed "Lost connection" before the chat line


def _kick(gs, c, reason="", delay=None):
    if reason:
        gs._chat_notice([c], f"[server] kicked: {reason}")
    gs.log(f"[admin] kick {c.name} (slot {c.slot}){': ' + reason if reason else ''}")

    def close():
        try:
            c.conn.shutdown(socket.SHUT_RDWR)      # handle()'s finally does the cleanup
        except OSError:
            pass
    wait = KICK_NOTICE_SECS if delay is None else delay
    if reason and wait > 0:
        threading.Timer(wait, close).start()       # let the client show the reason first
    else:
        close()


@ROUTER.post("/players/{slot:int}/kick")
def kick_player(req):
    gs = _gs
    c = _client(gs, req.params["slot"])
    if c.is_dummy:
        _remove_dummy(gs, c)
        return {"removed_dummy": c.slot}
    _kick(gs, c, req.get("reason", "", str))
    return {"kicked": c.slot, "name": c.name}


@ROUTER.post("/players/by-id/{pid:int}/refresh")
def refresh_player(req):
    """After a DB edit (rename, ban): update the live name / kick a banned player."""
    gs = _gs
    pid = req.params["pid"]
    with gs._clients_lock:
        rows = [c for c in gs._clients if c.player_id == pid and not c.is_dummy]
    if not rows:
        return {"online": False}
    p = gs.STORE.player(pid)
    for c in rows:
        if p.is_banned:
            _kick(gs, c, "banned")
        else:
            c.name = p.display_name
    if not p.is_banned:
        gs._broadcast_scoreboard()
    return {"online": True, "slots": [c.slot for c in rows], "name": p.display_name,
            "kicked": p.is_banned}


@ROUTER.post("/broadcast")
def broadcast(req):
    gs = _gs
    text = " ".join(req.need("text", str).split())
    if not text:
        raise ApiError(400, "text is empty")
    team = _team(req)
    prefix = req.get("prefix", "[server] ", str)
    line = (prefix + text)[:gs.CHAT_MAX_LEN]
    with gs._clients_lock:
        recipients = [c for c in gs._clients if c.alive and c.synced and not c.is_dummy
                      and (team is None or c.carrier_idx == team)]
    gs._chat_notice(recipients, line)
    gs.log(f"[admin] broadcast to {len(recipients)}: {line}")
    return {"sent": len(recipients), "text": line}


# ── routes: target dummies ──────────────────────────────────────────────────────────────
def _ensure_dummy_loop(gs):
    global _dummy_loop_running
    if not _dummy_loop_running:
        _dummy_loop_running = True
        threading.Thread(target=gs._dummy_loop, daemon=True).start()


def _remove_dummy(gs, d):
    d.alive = False
    was_deployed, d.deployed = d.deployed, False
    with gs._clients_lock:
        if d in gs._clients:
            gs._clients.remove(d)
    try:
        gs._dummies.remove(d)
    except ValueError:
        pass
    with gs._kill_log_lock:
        gs._kill_log.forget(d)
    time.sleep(0.05)               # let an in-flight 60 Hz relay frame for its ship go out first
    if was_deployed:
        gs._broadcast_others(d, gs.repl_destroy(d.rship))
    gs._broadcast_others(d, gs.repl_destroy(d.rplayer))
    gs.log(f"[admin] removed dummy {d.name} (slot {d.slot})")


@ROUTER.post("/dummies")
def add_dummies(req):
    gs = _gs
    if not (gs.MULTIPLAYER and gs.MP_SHIPS and gs.MP_INTERP_UPSAMPLE):
        raise ApiError(409, "dummies need MULTIPLAYER, MP_SHIPS and MP_INTERP_UPSAMPLE")
    count = req.get("count", 1, int)
    if not 1 <= count <= 20:
        raise ApiError(400, "count must be 1..20")
    team = _team(req)
    layouts = {p: (p, spec, off) for p, spec, off in gs.DUMMY_LAYOUT}
    pattern = req.get("pattern", None, str)
    if pattern is not None and pattern not in layouts:
        raise ApiError(400, f"pattern must be one of {', '.join(layouts)}")
    added = []
    with _dummy_lock:
        for _ in range(count):
            used = {d.slot - gs.DUMMY_SLOT_BASE for d in gs._dummies}
            idx = 0
            while idx in used:
                idx += 1
            if gs.DUMMY_SLOT_BASE + idx > MAX_DUMMY_SLOT:
                raise ApiError(409, f"dummy limit reached ({len(gs._dummies)} dummies)")
            t = team if team is not None else idx % 2
            if t == 0 and not gs.PIRATE_CARRIER:
                raise ApiError(409, "government dummies sit in front of the pirate carrier, which is off")
            pat, spec, off = layouts[pattern] if pattern else gs.DUMMY_LAYOUT[idx % len(gs.DUMMY_LAYOUT)]
            cpos, toward = ((gs.GOV_CARRIER_POS, (1.0, 0.0, 0.0)) if t == 1
                            else (gs.PIRATE_CARRIER_POS, (-1.0, 0.0, 0.0)))
            stack = sum(1 for d in gs._dummies if d.carrier_idx == t and d.pattern == pat)
            anchor = tuple(cpos[i] + toward[i] * gs.DUMMY_DISTANCE + off[i] for i in range(3))
            anchor = (anchor[0], anchor[1], anchor[2] + 400.0 * stack)   # stack extras upward
            d = gs.DummyClient(idx, t, spec + ("_PIR" if t == 1 else "_GOV"), pat, anchor, toward)
            d.name = f"Target {idx} ({pat})"
            with gs._clients_lock:
                gs._clients.append(d)
            gs._dummies.append(d)
            gs._broadcast_others(d, gs._player_create_msg(d.rplayer, d.name, d.carrier_idx))
            gs._respawn_dummy(d, time.monotonic())
            added.append(_player_json(d))
        _ensure_dummy_loop(gs)
    gs._broadcast_scoreboard()
    gs.log(f"[admin] added {len(added)} dummy(ies): {', '.join(a['name'] for a in added)}")
    return {"added": added, "dummies": len(gs._dummies)}


@ROUTER.delete("/dummies/{slot:int}")
def delete_dummy(req):
    gs = _gs
    c = _client(gs, req.params["slot"])
    if not c.is_dummy:
        raise ApiError(400, f"slot {c.slot} is a player, not a dummy (use /players/<slot>/kick)")
    with _dummy_lock:
        _remove_dummy(gs, c)
    gs._broadcast_scoreboard()
    return {"removed": [c.slot], "dummies": len(gs._dummies)}


@ROUTER.delete("/dummies")
def clear_dummies(req):
    gs = _gs
    with _dummy_lock:
        gone = list(gs._dummies)
        for d in gone:
            _remove_dummy(gs, d)
    gs._broadcast_scoreboard()
    return {"removed": [d.slot for d in gone], "dummies": len(gs._dummies)}


# ── routes: config + restart ────────────────────────────────────────────────────────────
@ROUTER.get("/config")
def get_config(req):
    return config_view(_gs)


@ROUTER.put("/config")
def put_config(req):
    gs = _gs
    if not req.body:
        raise ApiError(400, 'body = {"SETTING": value, ...}')
    for name, value in req.body.items():           # validate everything before changing anything
        _setting(gs, name).coerce(value)
    changed = {name: set_setting(gs, name, value) for name, value in req.body.items()}
    for name, ch in changed.items():
        gs.log(f"[admin] config {name}: {ch['old']!r} -> {ch['new']!r}"
               + ("" if ch["applied"] else " (applies on restart)"))
    return {"changed": changed,
            "restart_required": sorted(n for n, ch in changed.items() if ch["restart_required"])}


@ROUTER.delete("/config/{name}")
def delete_config(req):
    gs = _gs
    ch = revert_setting(gs, req.params["name"])
    gs.log(f"[admin] config {req.params['name']} reverted to {ch['new']!r}")
    return ch


@ROUTER.delete("/config")
def delete_all_config(req):
    gs = _gs
    return {name: revert_setting(gs, name) for name in list(_overrides)}


def _exec_restart():
    gs = _gs
    try:
        gs._abandon_match_record("abandoned")
    except Exception as e:
        gs.log(f"[admin] restart: match record failed: {e}")
    env = dict(os.environ)
    env[RESTARTED_ENV] = "1"
    if _overrides:
        env[OVERRIDES_ENV] = json.dumps(_overrides)
    else:
        env.pop(OVERRIDES_ENV, None)
    argv = list(getattr(sys, "orig_argv", None) or [sys.executable] + sys.argv)
    gs.log(f"[admin] restarting in place: {' '.join(argv)} (overrides {json.dumps(_overrides)})")
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os.execve(sys.executable, [sys.executable] + argv[1:], env)


@ROUTER.post("/restart")
def restart(req):
    if os.name != "posix":
        raise ApiError(501, "in-place restart needs POSIX exec; restart the server from the Server Manager")
    threading.Timer(0.3, _exec_restart).start()
    return {"restarting": True, "pid": os.getpid(), "overrides": dict(_overrides)}


# ── startup ─────────────────────────────────────────────────────────────────────────────
def start(gs, port, token=None, host=None):
    """Serve the control API for the live module `gs`; returns the HTTP server."""
    global _gs, _dummy_loop_running
    _gs = gs
    _snapshot_defaults(gs)
    _dummy_loop_running = bool(gs.TARGET_DUMMIES and gs.MULTIPLAYER and gs.MP_SHIPS
                               and gs.MP_INTERP_UPSAMPLE)
    token = token or admin_http.load_token(gs._DATA_DIR)
    host = host or os.environ.get("MB_CONTROL_HOST", "127.0.0.1")
    return admin_http.start_server(host, port, ROUTER, token, all_admin=True, audit=gs.log,
                                   name="gs-control")
