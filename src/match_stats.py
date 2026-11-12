"""In-match statistics (s63): kill credit and the Tab scoreboard rows.

Kill credit follows the community guide's description of the original game: the last enemy
player to damage a ship within 30 s of its death gets the kill (even when a turret or a wall
finishes it), the player before them gets the assist — one of each. gs_stub keeps the counters
(named like mbdata.SCORING_EVENTS, plus "deaths") and sends the rows through the MCO scoreboard
text message, whose columns are free text.

Pure (no gs_stub import): tests/test_match_stats.py.
"""

KILL_CREDIT_WINDOW = 30.0

# roids::Player stats block (Player::Deserialize dirty 0x04 -> Player_ReadStatsBlock 0x4797e0:
# 12 plain varints into player+0x70..+0x9c). The Tab table (FUN_00526d30) reads the slots through
# getters 0x47d190..0x47d2d0 and the client's own score (FUN_0047b220) weights slot i by scoring
# spec entry i+1, so the order is the spec's per-event key order; +0x88 has no getter.
PLAYER_STATS_ORDER = ("kills", "assists", "carrier_kills", "turret_kills", "torpedo_kills",
                      "torpedo_hits", None, "flag_pickups", "flag_kills", "flag_retrievals",
                      "flag_returns", "flag_caps")


def stats_block(stats):
    """The 12 stats-block values for a player's counters dict."""
    return [int(stats.get(name, 0)) if name else 0 for name in PLAYER_STATS_ORDER]


class DamageLog:
    """When each attacker last damaged each victim. Keys only need to be hashable."""

    def __init__(self, window=KILL_CREDIT_WINDOW):
        self.window = window
        self.hits = {}

    def hit(self, victim, attacker, now):
        self.hits.setdefault(victim, {})[attacker] = now

    def credit(self, victim, now):
        """(killer, assist) for `victim` dying at `now` — most recent damager inside the window,
        then the one before — and forget its log (a respawned ship starts clean)."""
        recent = sorted(((t, a) for a, t in self.hits.pop(victim, {}).items()
                         if now - t <= self.window), key=lambda h: -h[0])
        killer = recent[0][1] if recent else None
        assist = recent[1][1] if len(recent) > 1 else None
        return killer, assist

    def forget(self, who):
        """Drop everything about a player who left (as victim and as attacker)."""
        self.hits.pop(who, None)
        for log in self.hits.values():
            log.pop(who, None)


def bounty(scoring, life_score):
    """Cred for killing a high-value target: a player who scored `life_score` in the life that
    just ended. Scoring spec `highValueTargetList` tiers are multiples of xpBase (500 / 800 / 1500
    score in one life -> 250 / 500 / 1000, the community guide's bounty figures); the highest
    tier reached pays."""
    base = float(scoring.get("xpBase", 100.0))
    best = 0.0
    for tier in scoring.get("highValueTargetList") or ():
        if life_score >= float(tier.get("xpThreshold", 0.0)) * base:
            best = max(best, float(tier.get("xpBounty", 0.0)))
    return int(round(best * base))


def scoreboard_rows(players, ctf):
    """Tab rows for [(name, team, stats, score)], grouped by team then best score first."""
    rows = []
    for name, team, st, score in sorted(players, key=lambda p: (p[1], -p[3], p[0])):
        g = st.get
        row = (f"{name[:16]:<16} {'GOV' if team == 0 else 'PIR'}  {score:>5}   "
               f"K {g('kills', 0):>2}  D {g('deaths', 0):>2}  A {g('assists', 0):>2}")
        if ctf:
            row += f"   caps {g('flag_caps', 0)}  returns {g('flag_returns', 0)}"
        else:
            row += f"   turrets {g('turret_kills', 0)}  torpedo hits {g('torpedo_hits', 0)}"
        rows.append(row)
    return rows


# ── Search and Destroy + the match clock (s69 RE, mb_debug.exe) ──────────────────────────────────
# Retail win check FUN_00493120 (server only, every Match tick):
#   mode 1: a team's score = the sum of its players' kills (FUN_00493550 over Player stats slot 0,
#           getter 0x47d190). The match ends early once the totals differ and one reaches
#           FUN_00493510 (also the HUD meter's denominator, FUN_004959e0); the leader wins. This
#           debug build returns 1000; the shipped game used 70 (community guide), which the client
#           patcher bakes in (wdbg/patch_url_permanent.py MB_SAD_KILLS).
#   every mode: the match ends when now - phase start (W+0x130 - W+0x138) exceeds FUN_00494a70 =
#           900 s (the same for all modes, 0x908ea8..0x908eb4); the leader wins, a tie picks a
#           random team. Match(3) is SetPhase(3, 0), so the HUD clock (FUN_0044a290) shows
#           900 - elapsed.
SAD_KILL_LIMIT = 70
MATCH_SECS = 900.0


def team_kills(players):
    """{team: kills} over [(team, stats)] — the Search and Destroy team score."""
    out = {0: 0, 1: 0}
    for team, st in players:
        if team in out:
            out[team] += int(st.get("kills", 0))
    return out


def leader(scores):
    """The team with strictly the higher score in {0: a, 1: b}, else None."""
    a, b = scores.get(0, 0), scores.get(1, 0)
    return 0 if a > b else 1 if b > a else None


def kill_limit_reached(kills, limit=SAD_KILL_LIMIT):
    """FUN_00493120 mode 1: the totals differ and a team has reached the limit."""
    return leader(kills) is not None and max(kills.get(0, 0), kills.get(1, 0)) >= limit


def timeout_winner(scores, rng):
    """Winner when the match clock runs out: the leader, else a random team (retail rand())."""
    team = leader(scores)
    return team if team is not None else rng.choice((0, 1))
