"""In-match statistics (s63): kill credit and the Tab scoreboard rows.

Kill credit follows the community guide's description of the original game: the last enemy
player to damage a ship within 30 s of its death gets the kill (even when a turret or a wall
finishes it), the player before them gets the assist — one of each. gs_stub keeps the counters
(named like mbdata.SCORING_EVENTS, plus "deaths") and sends the rows through the MCO scoreboard
text message, whose columns are free text.

Pure (no gs_stub import): tests/test_match_stats.py.
"""

KILL_CREDIT_WINDOW = 30.0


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
