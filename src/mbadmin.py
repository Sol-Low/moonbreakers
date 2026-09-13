#!/usr/bin/env python3
"""mbadmin — command line for the Moon Breakers admin + monitoring API (docs/ADMIN_API.md).

    python3 src/mbadmin.py status                      # modes, phases, who's on
    python3 src/mbadmin.py state ca                    # live match: clock, scores, players
    python3 src/mbadmin.py players | player 3 | matches --mode ctf | economy
    python3 src/mbadmin.py grant 3 CR 500              # player data (admin token)
    python3 src/mbadmin.py match ca start | match ca end --team gov | match ca lobby --secs 30
    python3 src/mbadmin.py dummies ca add 2 --pattern orbit
    python3 src/mbadmin.py config ca set MATCH_SECS 120
    python3 src/mbadmin.py restart ca

Server: --server or $MB_ADMIN_URL (default http://127.0.0.1:8080). Token: --token, $MB_ADMIN_TOKEN,
or the admin.token file in the server's data folder (found automatically on the server machine).
MODE = ca | sad | ctf. TEAM = gov | pirates (or 0 | 1).
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mblauncher.admin_client import AdminClient, AdminError, find_token  # noqa: E402

MODES = ("ca", "sad", "ctf")


# ── output ────────────────────────────────────────────────────────────────────────────────
def _ts(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "-"


def _dur(s):
    if s is None:
        return "-"
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"


def _table(rows, cols):
    cells = [[("-" if v is None else str(v)) for v in (fn(r) for _, fn in cols)] for r in rows]
    widths = [max([len(h)] + [len(c[i]) for c in cells]) for i, (h, _) in enumerate(cols)]
    print("  ".join(h.ljust(w) for (h, _), w in zip(cols, widths)).rstrip())
    for c in cells:
        print("  ".join(v.ljust(w) for v, w in zip(c, widths)).rstrip())
    if not rows:
        print("(none)")


def _kv(pairs):
    width = max((len(k) for k, _ in pairs), default=0)
    for k, v in pairs:
        print(f"{k.ljust(width)}  {'-' if v is None else v}")


def _team_name(t):
    return {0: "gov", 1: "pirates"}.get(t, t)


# ── commands: monitoring ──────────────────────────────────────────────────────────────────
def cmd_status(c, a):
    info = c.server()
    if a.json:
        return {"server": info, "modes": c.modes()}
    print(f"{info.get('name')}  —  {info.get('players_online', 0)} online"
          + (f"  —  {info['motd']}" if info.get("motd") else ""))
    _table(c.modes(), [
        ("MODE", lambda m: m["key"]), ("NAME", lambda m: m["name"]), ("PORT", lambda m: m["port"]),
        ("ONLINE", lambda m: "yes" if m["online"] else "no"),
        ("PHASE", lambda m: (m["status"] or {}).get("phase")),
        ("PLAYING", lambda m: (m["status"] or {}).get("mode_name")),
        ("LEVEL", lambda m: (m["status"] or {}).get("level")),
        ("PLAYERS", lambda m: ", ".join((m["status"] or {}).get("players") or []) or None),
        ("CONTROL", lambda m: m["control_port"])])


def cmd_state(c, a):
    s = c.state(a.mode)
    if a.json:
        return s
    clock = s.get("clock") or {}
    _kv([("phase", s["phase"] + (" (over)" if s.get("match_over") else "")),
         ("playing", f"{s['mode_name']} on {s['level_name']}"),
         ("clock", f"{_dur(clock.get('elapsed'))} elapsed, {_dur(clock.get('remaining'))} left"
          if clock else None),
         ("lobby", f"{s['lobby_remaining']:.0f}s left" if s.get("lobby_remaining") is not None else None),
         ("next", f"{s['next']['mode_name']} on {s['next']['level_name']} (vetoes {s['next']['vetoes']})"),
         ("scores", "  ".join(f"{_team_name(int(k))} {v:,.0f}" if v >= 1000 else f"{_team_name(int(k))} {v:g}"
                              for k, v in s["scores"].items())),
         ("carriers", "  ".join(f"{_team_name(x['team'])} {100 * x['hp'] / x['max_hp']:.0f}%"
                                for x in s["carriers"])),
         ("turrets", f"{s['turrets']['alive']}/{s['turrets']['total']} alive"),
         ("flags", "  ".join(f"{_team_name(f['team'])}:{f['state']}" for f in s["flags"]) or None),
         ("match row", s.get("match_id")), ("overrides", s.get("overrides") or None)])
    print()
    _table(s["players"], [
        ("SLOT", lambda p: p["slot"]), ("NAME", lambda p: p["name"]), ("ID", lambda p: p["player_id"]),
        ("TEAM", lambda p: _team_name(p["team"])),
        ("STATE", lambda p: "flying" if p["deployed"] else ("match" if p["in_match"] else "lobby")),
        ("HP", lambda p: f"{p['hp']:.0f}/{p['max_hp']:.0f}"),
        ("K/D/A", lambda p: "{}/{}/{}".format(*(p["stats"].get(k, 0) for k in ("kills", "deaths", "assists")))),
        ("SHIP", lambda p: p["ship"]), ("BOT", lambda p: p.get("pattern") if p["dummy"] else "")])


def cmd_players(c, a):
    rows = c.players()
    if a.json:
        return rows
    _table(rows, [
        ("ID", lambda p: p["id"]), ("NAME", lambda p: p["display_name"]),
        ("STEAM", lambda p: p["steam_id"]), ("CR", lambda p: p["balances"].get("CR")),
        ("H3", lambda p: p["balances"].get("H3")), ("MATCHES", lambda p: p["stats"]["matches"]),
        ("W/L", lambda p: f"{p['stats']['wins']}/{p['stats']['losses']}"),
        ("K/D", lambda p: f"{p['stats']['kills']}/{p['stats']['deaths']}"),
        ("SEEN", lambda p: _ts(p["last_seen_at"])), ("ONLINE", lambda p: p["online"]),
        ("FLAGS", lambda p: " ".join(f for f, on in (("admin", p["is_admin"]), ("BANNED", p["is_banned"])) if on))])


def cmd_player(c, a):
    d = c.player(a.id)
    if a.json:
        return d
    _kv([("id", d["id"]), ("name", f"{d['display_name']} ({d['name_source']})"),
         ("steam", d["steam_id"]), ("persona", d.get("steam_persona")),
         ("created", _ts(d["created_at"])), ("last seen", _ts(d["last_seen_at"])),
         ("online", d.get("online")), ("admin", d["is_admin"]), ("banned", d["is_banned"]),
         ("notes", d.get("notes")),
         ("balances", "  ".join(f"{k} {v}" for k, v in d["balances"].items())),
         ("sessions", "  ".join(f"{k}: {v['active']}" for k, v in d["sessions"].items()) or None),
         ("stats", "  ".join(f"{k}={v}" for k, v in d["stats"].items()) or None),
         ("items", ", ".join(i["Annotation"] or i["ObjectName"] for i in d["items"]) or None)])
    if d["recent_matches"]:
        print()
        _matches_table(d["recent_matches"], mine=True)


def _matches_table(rows, mine=False):
    cols = [("ID", lambda m: m["id"]), ("MODE", lambda m: m["mode"]), ("LEVEL", lambda m: m.get("level")),
            ("STARTED", lambda m: _ts(m["started_at"])), ("LENGTH", lambda m: _dur(m["duration_s"])),
            ("WINNER", lambda m: _team_name(m["winner_team"])), ("END", lambda m: m.get("end_reason")),
            ("PLAYERS", lambda m: m["players"])]
    if mine:
        cols += [("TEAM", lambda m: _team_name(m["team"])),
                 ("RESULT", lambda m: {True: "win", False: "loss", None: "-"}[m["won"]]),
                 ("K/D/A", lambda m: f"{m['kills']}/{m['deaths']}/{m['assists']}"), ("SCORE", lambda m: m["score"])]
    _table(rows, cols)


def cmd_matches(c, a):
    rows = c.matches(mode=a.mode, player=a.player, limit=a.limit, before=a.before)
    if a.json:
        return rows
    _matches_table(rows, mine=a.player is not None)


def cmd_match_info(c, a):
    d = c.match(a.id)
    if a.json:
        return d
    _kv([("match", d["id"]), ("mode", d["mode"]), ("level", d.get("level")), ("server", d.get("region")),
         ("started", _ts(d["started_at"])), ("length", _dur(d["duration_s"])),
         ("winner", _team_name(d["winner_team"])), ("ended by", d.get("end_reason"))])
    print()
    rewards = {r["player_id"]: r["delta"] for r in d["rewards"]}
    _table(d["players"], [
        ("PLAYER", lambda p: f"{p['display_name']} ({p['player_id']})"), ("TEAM", lambda p: _team_name(p["team"])),
        ("SHIP", lambda p: p["ship_id"]), ("K/D/A", lambda p: f"{p['kills']}/{p['deaths']}/{p['assists']}"),
        ("SCORE", lambda p: p["score"]), ("CRED", lambda p: rewards.get(p["player_id"])),
        ("EXTRA", lambda p: " ".join(f"{k}={v}" for k, v in p["extra"].items()) or None)])


def cmd_leaderboard(c, a):
    d = c.leaderboard(a.stat, a.n)
    if a.json:
        return d
    _table(d["rows"], [("#", lambda r: r["rank"]), ("PLAYER", lambda r: f"{r['name']} ({r['player_id']})"),
                       (d["stat"].upper(), lambda r: r["value"])])


def cmd_economy(c, a):
    since = time.time() - a.days * 86400 if a.days else None
    d = c.economy(int(since) if since else None)
    if a.json:
        return d
    print(f"{d['players']} players" + (f", flows over the last {a.days:g} days" if a.days else ""))
    _table(sorted(d["wallets"].items()), [("CURRENCY", lambda w: w[0]), ("TOTAL", lambda w: w[1]["total"]),
                                          ("WALLETS", lambda w: w[1]["players"]), ("RICHEST", lambda w: w[1]["max"])])
    print()
    _table(d["flows"], [("CURRENCY", lambda f: f["currency"]), ("KIND", lambda f: f["kind"]),
                        ("ENTRIES", lambda f: f["entries"]), ("EARNED", lambda f: f["earned"]),
                        ("SPENT", lambda f: f["spent"]), ("NET", lambda f: f["net"])])


def cmd_ledger(c, a):
    rows = c.ledger(player=a.player, reason=a.reason, limit=a.limit, before=a.before)
    if a.json:
        return rows
    _table(rows, [("ID", lambda e: e["id"]), ("WHEN", lambda e: _ts(e["ts"])), ("PLAYER", lambda e: e["player_id"]),
                  ("CUR", lambda e: e["currency"]), ("DELTA", lambda e: f"{e['delta']:+d}"),
                  ("REASON", lambda e: e["reason"]), ("MATCH", lambda e: e["match_id"])])


# ── commands: player data ─────────────────────────────────────────────────────────────────
def _done(result, a, summary):
    if a.json:
        return result
    print(summary)


def cmd_rename(c, a):
    r = c.edit_player(a.id, display_name=a.name)
    return _done(r, a, f"player {a.id} is now {r['player']['display_name']!r}"
                 + _live_note(r.get("live")))


def _live_note(live):
    if not live:
        return ""
    done = [k for k, v in live.items() if v.get("online")]
    return f" (live on {', '.join(done)})" if done else ""


def cmd_flag(c, a, field, value):
    r = c.edit_player(a.id, **{field: value})
    extra = f", {r['sessions_revoked']} session(s) revoked" if r.get("sessions_revoked") else ""
    return _done(r, a, f"player {a.id}: {field} = {value}{extra}{_live_note(r.get('live'))}")


def cmd_note(c, a):
    r = c.edit_player(a.id, notes=" ".join(a.text))
    return _done(r, a, f"player {a.id}: notes updated")


def cmd_grant(c, a):
    r = c.grant(a.id, a.currency, a.delta, a.reason)
    return _done(r, a, f"player {a.id}: " + "  ".join(f"{k} {v}" for k, v in r["balances"].items()))


def cmd_set_balance(c, a):
    r = c.set_balance(a.id, a.currency, a.value, a.reason)
    return _done(r, a, f"player {a.id}: " + "  ".join(f"{k} {v}" for k, v in r["balances"].items()))


def cmd_give_item(c, a):
    r = c.give_item(a.id, a.annotation, a.object_name, chain=not a.no_chain)
    names = ", ".join(g["Annotation"] or g["ObjectName"] for g in r["granted"]) or "nothing new"
    return _done(r, a, f"player {a.id}: granted {names} (players see it from their next ship pick)")


def cmd_take_item(c, a):
    r = c.take_item(a.id, a.annotation, a.object_name, chain=not a.no_chain)
    return _done(r, a, f"player {a.id}: removed " + ", ".join(x["Annotation"] or x["ObjectName"] for x in r["removed"]))


def cmd_reset_stats(c, a):
    r = c.reset_stats(a.id, a.rebuild)
    return _done(r, a, f"player {a.id}: stats " + ("rebuilt from match history" if a.rebuild else "cleared")
                 + (f" -> {r['stats']}" if r["stats"] else ""))


def cmd_revoke_sessions(c, a):
    r = c.revoke_sessions(a.id, a.kind)
    return _done(r, a, f"player {a.id}: {r['revoked']} session(s) revoked")


def cmd_export(c, a):
    return c.export()


def cmd_backup(c, a):
    r = c.backup()
    return _done(r, a, f"backup written on the server: {r['path']}")


# ── commands: live match ──────────────────────────────────────────────────────────────────
def cmd_match(c, a):
    if a.target.isdigit() and a.action is None:
        a.id = int(a.target)
        return cmd_match_info(c, a)
    if a.target not in MODES or a.action is None:
        raise SystemExit("usage: match ID | match MODE start|end|lobby|next|clock ...")
    m, act = a.target, a.action
    if act == "start":
        r = c.match_start(m)
        msg = f"{m}: starting for {', '.join(r['players'])}"
    elif act == "end":
        r = c.match_end(m, a.team)
        msg = f"{m}: match over, {_team_name(r['winner'])} win (scores {r['scores']})"
    elif act == "lobby":
        r = c.match_lobby(m, a.secs, a.rotate)
        msg = f"{m}: back to the lobby for {r['lobby_secs']:g}s"
    elif act == "next":
        r = c.match_next(m, a.mode or a.value, a.level)
        msg = f"{m}: next match {r['next_mode']} on {r['next_level']} ({r['applies']})"
    elif act == "clock":
        if a.value is None:
            raise SystemExit("usage: match MODE clock SECONDS_LEFT")
        r = c.match_clock(m, float(a.value), a.sync_hud)
        msg = f"{m}: {_dur(r['remaining'])} left on the server clock"
    else:
        raise SystemExit(f"unknown match action {act!r}")
    return _done(r, a, msg)


def cmd_score(c, a):
    r = c.set_score(a.mode, a.team, a.value)
    return _done(r, a, f"{a.mode}: {r}")


def cmd_pstats(c, a):
    counters = {}
    for pair in a.counters:
        k, sep, v = pair.partition("=")
        if not sep:
            raise SystemExit(f"counters look like kills=5, not {pair!r}")
        counters[k] = v
    r = c.set_player_stats(a.mode, a.slot, **counters)
    return _done(r, a, f"{a.mode}: {r['name']} stats {r['stats']}")


def cmd_hp(c, a):
    r = c.set_hp(a.mode, a.slot, a.hp)
    return _done(r, a, f"{a.mode}: {r['name']} " + ("killed" if r.get("killed") else f"hp {r['hp']:.0f}/{r['max_hp']:.0f}"))


def cmd_kill(c, a):
    r = c.kill(a.mode, a.slot)
    return _done(r, a, f"{a.mode}: {r['name']} killed")


def cmd_kick(c, a):
    r = c.kick(a.mode, a.slot, " ".join(a.reason or []))
    return _done(r, a, f"{a.mode}: " + (f"kicked {r['name']}" if "kicked" in r else f"removed dummy {a.slot}"))


def cmd_dummies(c, a):
    if a.action == "add":
        r = c.add_dummies(a.mode, a.arg or 1, a.team, a.pattern)
        msg = f"{a.mode}: added " + ", ".join(f"{d['name']} (slot {d['slot']}, {_team_name(d['team'])})"
                                             for d in r["added"]) + f"; {r['dummies']} dummies now"
    elif a.action == "remove":
        if a.arg is None:
            raise SystemExit("usage: dummies MODE remove SLOT")
        r = c.remove_dummy(a.mode, a.arg)
        msg = f"{a.mode}: removed slot {a.arg}; {r['dummies']} dummies left"
    else:
        r = c.clear_dummies(a.mode)
        msg = f"{a.mode}: removed {len(r['removed'])} dummies"
    return _done(r, a, msg)


def cmd_say(c, a):
    r = c.broadcast(a.mode, " ".join(a.text), a.team)
    return _done(r, a, f"{a.mode}: sent to {r['sent']} player(s): {r['text']}")


def cmd_config(c, a):
    m = a.mode
    if a.action in (None, "get"):
        d = c.config(m)
        if a.json:
            return d
        rows = [s for s in d["settings"] if not a.args or s["name"] in a.args]
        _table(rows, [("SETTING", lambda s: s["name"]), ("VALUE", lambda s: s["value"]),
                      ("DEFAULT", lambda s: s["default"]),
                      ("WHEN", lambda s: "live" if s["live"] else "restart"),
                      ("", lambda s: "*" if s["override"] is not None else ""), ("", lambda s: s["help"])])
        return None
    if a.action == "set":
        if not a.args or len(a.args) % 2:
            raise SystemExit("usage: config MODE set NAME VALUE [NAME VALUE ...]")
        r = c.set_config(m, dict(zip(a.args[::2], a.args[1::2])))
        lines = [f"{n}: {ch['old']} -> {ch['new']}" + ("" if ch["applied"] else "  (after `restart " + m + "`)")
                 for n, ch in r["changed"].items()]
        return _done(r, a, "\n".join(lines))
    if a.action == "reset":
        r = c.revert_config(m, a.args[0] if a.args else None)
        return _done(r, a, f"{m}: reverted {'all overrides' if not a.args else a.args[0]}")
    raise SystemExit("usage: config MODE [get [NAME...] | set NAME VALUE ... | reset [NAME]]")


def cmd_restart(c, a):
    r = c.restart(a.mode)
    return _done(r, a, f"{a.mode}: restarting in place (pid {r['pid']}); players reconnect; "
                       f"overrides kept: {r['overrides'] or 'none'}")


def cmd_log(c, a):
    r = c.log(a.mode, a.lines)
    if a.json:
        return r
    print("\n".join(r["lines"]))


# ── parser ────────────────────────────────────────────────────────────────────────────────
def build_parser():
    ap = argparse.ArgumentParser(prog="mbadmin", description="Moon Breakers admin + monitoring",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--server", default=os.environ.get("MB_ADMIN_URL", "http://127.0.0.1:8080"),
                    help="server address (default $MB_ADMIN_URL or http://127.0.0.1:8080)")
    ap.add_argument("--token", help="admin token (default $MB_ADMIN_TOKEN or the local admin.token)")
    ap.add_argument("--data-dir", help="where to look for admin.token")
    ap.add_argument("--json", action="store_true", help="print the raw JSON response")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def add(name, fn, help, **kw):
        p = sub.add_parser(name, help=help, **kw)
        p.set_defaults(fn=fn)
        return p

    mode = dict(choices=MODES, help="ca | sad | ctf")
    add("status", cmd_status, "server + every mode at a glance")
    add("state", cmd_state, "live match state of one mode").add_argument("mode", **mode)
    add("players", cmd_players, "all players with balances and stats")
    add("player", cmd_player, "one player in detail").add_argument("id", type=int)
    p = add("matches", cmd_matches, "match history")
    p.add_argument("--mode", choices=MODES); p.add_argument("--player", type=int)
    p.add_argument("--limit", type=int, default=20); p.add_argument("--before", type=int)
    p = add("match", cmd_match, "match ID = details; match MODE start|end|lobby|next|clock = control")
    p.add_argument("target", help="match id, or ca | sad | ctf")
    p.add_argument("action", nargs="?", choices=("start", "end", "lobby", "next", "clock"))
    p.add_argument("value", nargs="?", help="clock: seconds left; next: mode")
    p.add_argument("--team", help="end: gov | pirates (default: whoever leads)")
    p.add_argument("--secs", type=float, help="lobby: countdown seconds")
    p.add_argument("--rotate", action="store_true", help="lobby: roll a fresh mode + level")
    p.add_argument("--mode", help="next: ca | sad | ctf"); p.add_argument("--level", help="next: level key or name")
    p.add_argument("--sync-hud", action="store_true", help="clock: also re-send the HUD timer (experimental)")
    p = add("leaderboard", cmd_leaderboard, "top players for a stat")
    p.add_argument("stat", nargs="?", default="score"); p.add_argument("-n", type=int, default=20)
    add("economy", cmd_economy, "currency totals and flows").add_argument("--days", type=float)
    p = add("ledger", cmd_ledger, "currency ledger")
    p.add_argument("--player", type=int); p.add_argument("--reason", help="exact, or prefix with *")
    p.add_argument("--limit", type=int, default=50); p.add_argument("--before", type=int)

    p = add("rename", cmd_rename, "set a display name"); p.add_argument("id", type=int); p.add_argument("name")
    for name, field, value, help in (("ban", "is_banned", True, "ban (kicks + revokes sessions)"),
                                     ("unban", "is_banned", False, "lift a ban")):
        p = add(name, lambda c, a, f=field, v=value: cmd_flag(c, a, f, v), help)
        p.add_argument("id", type=int)
    p = add("set-admin", lambda c, a: cmd_flag(c, a, "is_admin", a.on == "on"), "admin flag on/off")
    p.add_argument("id", type=int); p.add_argument("on", choices=("on", "off"))
    p = add("note", cmd_note, "set the admin notes"); p.add_argument("id", type=int); p.add_argument("text", nargs="+")
    for name, fn, help in (("grant", cmd_grant, "add (or with a negative number remove) currency"),
                           ("set-balance", cmd_set_balance, "set a balance outright")):
        p = add(name, fn, help)
        p.add_argument("id", type=int); p.add_argument("currency", type=str.upper, choices=("CR", "H3"))
        p.add_argument("delta" if name == "grant" else "value", type=int); p.add_argument("--reason")
    for name, fn, help in (("give-item", cmd_give_item, "grant an item / upgrade (lower levels too)"),
                           ("take-item", cmd_take_item, "remove an item / upgrade (higher levels too)")):
        p = add(name, fn, help)
        p.add_argument("id", type=int); p.add_argument("annotation", help="e.g. LT_FTR_1_ENG_3")
        p.add_argument("--object-name", help="non-upgrade items"); p.add_argument("--no-chain", action="store_true")
    p = add("reset-stats", cmd_reset_stats, "clear lifetime stats"); p.add_argument("id", type=int)
    p.add_argument("--rebuild", action="store_true", help="recompute from match history instead")
    p = add("revoke-sessions", cmd_revoke_sessions, "log a player out"); p.add_argument("id", type=int)
    p.add_argument("--kind", choices=("game", "match"))
    add("export", cmd_export, "full database dump (JSON)")
    add("backup", cmd_backup, "database backup on the server")

    p = add("score", cmd_score, "CA: carrier health %% · CTF: captures")
    p.add_argument("mode", **mode); p.add_argument("team"); p.add_argument("value", type=float)
    p = add("pstats", cmd_pstats, "set a player's match counters (kills=5 deaths=2 ...)")
    p.add_argument("mode", **mode); p.add_argument("slot", type=int); p.add_argument("counters", nargs="+")
    p = add("hp", cmd_hp, "set a flying ship's health (0 kills)")
    p.add_argument("mode", **mode); p.add_argument("slot", type=int); p.add_argument("hp", type=float)
    p = add("kill", cmd_kill, "destroy a player's ship"); p.add_argument("mode", **mode); p.add_argument("slot", type=int)
    p = add("kick", cmd_kick, "disconnect a player (or remove a dummy)")
    p.add_argument("mode", **mode); p.add_argument("slot", type=int); p.add_argument("reason", nargs="*")
    p = add("dummies", cmd_dummies, "target dummies: add [N] | remove SLOT | clear")
    p.add_argument("mode", **mode); p.add_argument("action", choices=("add", "remove", "clear"))
    p.add_argument("arg", nargs="?", type=int); p.add_argument("--team"); p.add_argument("--pattern")
    p = add("say", cmd_say, "chat line to every player"); p.add_argument("mode", **mode)
    p.add_argument("text", nargs="+"); p.add_argument("--team")
    p = add("config", cmd_config, "live settings: get [NAME..] | set NAME VALUE .. | reset [NAME]")
    p.add_argument("mode", **mode); p.add_argument("action", nargs="?", choices=("get", "set", "reset"))
    p.add_argument("args", nargs="*")
    add("restart", cmd_restart, "restart a mode's game server in place").add_argument("mode", **mode)
    p = add("log", cmd_log, "tail a game server's log"); p.add_argument("mode", **mode)
    p.add_argument("-n", "--lines", type=int, default=100)
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    token = a.token or find_token(a.data_dir)
    client = AdminClient(a.server, token)
    try:
        result = a.fn(client, a)
    except AdminError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2 if e.status == 0 else 1
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if a.json and result is not None:
        json.dump(result, sys.stdout, indent=2, default=str)
        print()
    elif result is not None and a.cmd == "export":
        json.dump(result, sys.stdout, indent=2, default=str)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
