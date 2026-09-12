"""Secondary-weapon flight sim (s62) — torpedoes, rockets and missiles as simulated projectiles.

gs_stub spawns a NetPersistentShot that every client flies in a straight line from its create
(pos, vel); nothing on the client reports where it lands (the [4][shotNid] message is only its
lifetime running out), and the client never steers it. SecondarySim flies each shot on the server
and reports the first thing it really reaches — an enemy target (swept sphere, relative motion)
or static geometry supplied by the caller (carrier hulls) — and whether the shot had armed.

Retail rules mirrored here (mb_debug.exe, shot.cpp):
  * homing (shot tick FUN_00557a00, server branch only): each server tick the heading turns
    toward the target by min(rotationRate / angle, 1) of the way, i.e. at most `rotationRate`
    radians per tick, then vel = heading × desiredSpeed;
  * blast (FUN_00556700): every Targetable whose centre is within explosionRadius R takes
    damage × explosionDamageMultiplier × (R - d) / R.

Pure math on 3-tuples (no gs_stub import) so it unit-tests standalone:
tests/test_secondary_sim.py.
"""
import math

from turret_ballistics import _add, _cross, _dot, _len, _mul, _sub, direction, swept_sphere_hit


class Shot:
    __slots__ = ("nid", "pos", "vel", "speed", "age", "life", "arming", "radius", "team",
                 "target", "turn", "steered")

    def __init__(self, nid, pos, vel, life, arming, radius, team, target=None, turn=0.0):
        self.nid = nid
        self.pos = pos
        self.vel = vel
        self.speed = _len(vel)
        self.age = 0.0
        self.life = life
        self.arming = arming
        self.radius = radius
        self.team = team
        self.target = target
        self.turn = turn            # radians per retail server tick (spec rotationRate)
        self.steered = False        # set when homing changed vel; the caller clears it


def turn_toward(heading, want, max_angle):
    """Unit `heading` rotated toward unit `want` by at most `max_angle` radians."""
    angle = math.acos(max(-1.0, min(1.0, _dot(heading, want))))
    if angle <= max_angle or angle < 1e-9:
        return want
    axis = _cross(heading, want)
    n = _len(axis)
    if n < 1e-9:                                   # exactly opposite: any perpendicular axis
        axis = _cross(heading, (0.0, 0.0, 1.0) if abs(heading[2]) < 0.9 else (1.0, 0.0, 0.0))
        n = _len(axis)
    axis = _mul(axis, 1.0 / n)
    cs, sn = math.cos(max_angle), math.sin(max_angle)
    return _add(_add(_mul(heading, cs), _mul(_cross(axis, heading), sn)),
                _mul(axis, _dot(axis, heading) * (1.0 - cs)))


class SecondarySim:
    """Live secondaries by net id. Not thread-safe — the caller locks around add/remove/step."""

    def __init__(self):
        self.shots = {}

    def __len__(self):
        return len(self.shots)

    def add(self, nid, pos, vel, life, arming, radius, team, target=None, turn=0.0):
        self.shots[nid] = Shot(nid, tuple(pos), tuple(vel), life, arming, radius, team,
                               target, turn)

    def remove(self, nid):
        self.shots.pop(nid, None)

    def step(self, dt, targets, obstacle=None, locate=None, turn_hz=60.0):
        """Fly every shot dt seconds.

        targets: [(key, team, pos, vel, radius)] with `pos` at the END of the step. A shot only
        meets targets of a different team; contact = within radius + the shot's own radius.
        obstacle(shot, p0, p1) -> (fraction, key) for static geometry on the step, or None.
        locate(target_key) -> world position of a homing shot's target, or None (lost).
        turn_hz: retail server ticks per second (a homing shot turns shot.turn per tick).
        Returns [(kind, shot, key, point, armed)] with kind "target", "obstacle" or "expire";
        every shot named in an event is removed from the sim."""
        events = []
        for nid in list(self.shots):
            s = self.shots[nid]
            flight = min(dt, s.life - s.age)
            if flight <= 0.0:
                events.append(("expire", s, None, s.pos, s.age >= s.arming))
                del self.shots[nid]
                continue
            if s.target is not None and s.turn > 0.0 and locate is not None and s.speed > 0.0:
                tp = locate(s.target)
                want = direction(s.pos, tp) if tp is not None else None
                if want is not None:
                    heading = _mul(s.vel, 1.0 / s.speed)
                    new = turn_toward(heading, want, s.turn * turn_hz * flight)
                    if new != heading:
                        s.vel = _mul(new, s.speed)
                        s.steered = True
            p0 = s.pos
            p1 = _add(p0, _mul(s.vel, flight))
            best = None
            for key, team, pos, vel, radius in targets:
                if team == s.team:
                    continue
                c0 = _sub(pos, _mul(vel, dt))
                c1 = _sub(pos, _mul(vel, dt - flight))
                u = swept_sphere_hit(p0, p1, c0, c1, radius + s.radius)
                if u is not None and (best is None or u < best[0]):
                    best = (u, "target", key)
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


def blast_victims(point, radius, team, targets):
    """Retail blast falloff: [(key, falloff)] for `targets` [(key, team, pos)] NOT on `team`
    whose centre is within `radius` of `point`, falloff = (radius - d) / radius, nearest first."""
    hits = []
    for key, t_team, pos in targets:
        if t_team == team:
            continue
        d = math.dist(point, pos)
        if d < radius:
            hits.append((d, key, (radius - d) / radius))
    hits.sort(key=lambda h: h[0])
    return [(key, falloff) for _, key, falloff in hits]
