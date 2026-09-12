"""Secondary-weapon flight sim (s62) — torpedoes, rockets and missiles as simulated projectiles.

gs_stub spawns a NetPersistentShot that every client flies in a straight line from its create
(pos, vel); nothing on the client reports where it lands (the [4][shotNid] message is only its
lifetime running out). SecondarySim flies the same line on the server and reports the first
thing each shot really reaches — an enemy ship (swept sphere, relative motion) or static geometry
supplied by the caller (carrier hulls) — and whether the shot had armed by then.

Pure math on 3-tuples (no gs_stub import) so it unit-tests standalone:
tests/test_secondary_sim.py.
"""
import math

from turret_ballistics import _add, _mul, _sub, swept_sphere_hit


class Shot:
    __slots__ = ("nid", "pos", "vel", "age", "life", "arming", "radius", "team")

    def __init__(self, nid, pos, vel, life, arming, radius, team):
        self.nid = nid
        self.pos = pos
        self.vel = vel
        self.age = 0.0
        self.life = life
        self.arming = arming
        self.radius = radius
        self.team = team


class SecondarySim:
    """Live secondaries by net id. Not thread-safe — the caller locks around add/remove/step."""

    def __init__(self):
        self.shots = {}

    def __len__(self):
        return len(self.shots)

    def add(self, nid, pos, vel, life, arming, radius, team):
        self.shots[nid] = Shot(nid, tuple(pos), tuple(vel), life, arming, radius, team)

    def remove(self, nid):
        self.shots.pop(nid, None)

    def step(self, dt, ships, obstacle=None):
        """Fly every shot dt seconds.

        ships: [(key, team, pos, vel, hull_radius)] with `pos` at the END of the step. A shot only
        meets ships of a different team; contact = within hull_radius + the shot's own radius.
        obstacle(shot, p0, p1) -> (fraction, key) for static geometry on the step, or None.
        Returns [(kind, shot, key, point, armed)] with kind "ship", "obstacle" or "expire";
        every shot named in an event is removed from the sim."""
        events = []
        for nid in list(self.shots):
            s = self.shots[nid]
            flight = min(dt, s.life - s.age)
            if flight <= 0.0:
                events.append(("expire", s, None, s.pos, s.age >= s.arming))
                del self.shots[nid]
                continue
            p0 = s.pos
            p1 = _add(p0, _mul(s.vel, flight))
            best = None
            for key, team, pos, vel, hull in ships:
                if team == s.team:
                    continue
                c0 = _sub(pos, _mul(vel, dt))
                c1 = _sub(pos, _mul(vel, dt - flight))
                u = swept_sphere_hit(p0, p1, c0, c1, hull + s.radius)
                if u is not None and (best is None or u < best[0]):
                    best = (u, "ship", key)
            if obstacle is not None:
                hit = obstacle(s, p0, p1)
                if hit is not None and (best is None or hit[0] < best[0]):
                    best = (hit[0], "obstacle", hit[1])
            if best is not None:
                u, kind, key = best
                s.age += u * flight
                s.pos = _add(p0, _mul(_sub(p1, p0), u))
                events.append((kind, s, key, s.pos, s.age >= s.arming))
                del self.shots[nid]
                continue
            s.pos, s.age = p1, s.age + flight
        return events


def splash_victims(point, radius, team, targets):
    """Keys of `targets` [(key, team, pos, hull_radius)] NOT on `team` whose hull is within
    `radius` of `point`, nearest first."""
    hits = []
    for key, t_team, pos, hull in targets:
        if t_team == team:
            continue
        d = math.dist(point, pos)
        if d <= radius + hull:
            hits.append((d, key))
    hits.sort(key=lambda h: h[0])
    return [key for _, key in hits]
