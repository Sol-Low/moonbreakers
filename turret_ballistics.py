"""Server-side turret ballistics (s61) — turret rounds as real projectiles, not a damage roll.

The client fires a turret's weapon itself while turret+0x170 is set (fire block of FUN_005693c0):
every shotPeriod each round leaves the pivot along the streamed barrel orientation (+0x10c),
jittered by a uniform +-0.01 rad pitch/yaw (DAT_00925f8c, drawn by FUN_00411060), at the weapon's
desiredSpeed for shotLifetime. Those rounds are client-local Simulated shots that never report a
hit, so gs_stub fires the same rounds here and damages a ship only when one actually reaches it.

Pure math on 3-tuples (no gs_stub import) so it unit-tests standalone:
tests/test_turret_ballistics.py.
"""
import math
import random

SPREAD_RAD = 0.01   # DAT_00925f8c: per-shot pitch/yaw jitter bound (radians)


def _add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _mul(a, s):
    return (a[0] * s, a[1] * s, a[2] * s)


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _len(a):
    return math.sqrt(_dot(a, a))


def direction(src, dst):
    """Unit vector src->dst, or None when the points coincide."""
    d = _sub(dst, src)
    n = _len(d)
    return None if n < 1e-9 else _mul(d, 1.0 / n)


def jitter_dir(d, spread=SPREAD_RAD, rng=random):
    """Unit direction `d` deflected by independent uniform [-spread, spread] rad angles about two
    axes perpendicular to it — the client's pitch/yaw jitter composed onto the barrel orient."""
    d = _mul(d, 1.0 / _len(d))
    if spread <= 0.0:
        return d
    ref = (0.0, 0.0, 1.0) if abs(d[2]) < 0.9 else (1.0, 0.0, 0.0)
    side = _cross(d, ref)
    side = _mul(side, 1.0 / _len(side))
    up = _cross(side, d)
    out = _add(d, _add(_mul(side, math.tan(rng.uniform(-spread, spread))),
                       _mul(up, math.tan(rng.uniform(-spread, spread)))))
    return _mul(out, 1.0 / _len(out))


def lead_point(muzzle, target_pos, target_vel, speed):
    """Where to aim so a round at `speed` meets a target holding `target_vel` — one step, as the
    retail server AI does it (FUN_005693c0: t = distance / shot speed, aim = pos + vel * t)."""
    if speed <= 0.0:
        return tuple(target_pos)
    t = _len(_sub(target_pos, muzzle)) / speed
    return _add(target_pos, _mul(target_vel, t))


def estimate_velocity(samples, window=0.2):
    """World velocity from an ascending list of (t, pos, ...) samples: the newest sample against the
    newest one at least `window` seconds older (else the oldest). (0,0,0) without two samples."""
    if len(samples) < 2:
        return (0.0, 0.0, 0.0)
    t1, p1 = samples[-1][0], samples[-1][1]
    t0, p0 = samples[0][0], samples[0][1]
    for s in reversed(samples[:-1]):
        if t1 - s[0] >= window:
            t0, p0 = s[0], s[1]
            break
    dt = t1 - t0
    if dt < 1e-6:
        return (0.0, 0.0, 0.0)
    return _mul(_sub(p1, p0), 1.0 / dt)


def swept_sphere_hit(p0, p1, c0, c1, radius):
    """First fraction u in [0, 1] of a step where a point moving p0->p1 comes within `radius` of a
    sphere centre moving c0->c1 over the same interval (relative motion, so a fast round can't
    tunnel through a ship between ticks), else None. 0.0 if it starts inside."""
    r0 = _sub(p0, c0)
    c = _dot(r0, r0) - radius * radius
    if c <= 0.0:
        return 0.0
    d = _sub(_sub(p1, c1), r0)
    a = _dot(d, d)
    if a < 1e-12:
        return None
    b = 2.0 * _dot(r0, d)
    disc = b * b - 4.0 * a * c
    if disc < 0.0:
        return None
    u = (-b - math.sqrt(disc)) / (2.0 * a)
    return u if 0.0 <= u <= 1.0 else None


def ray_aabb_enters(origin, d, lo, hi, max_t):
    """True if the ray origin + d*t, t in [0, max_t], touches the axis-aligned box [lo, hi]."""
    t0, t1 = 0.0, max_t
    for i in range(3):
        if abs(d[i]) < 1e-12:
            if origin[i] < lo[i] or origin[i] > hi[i]:
                return False
            continue
        a = (lo[i] - origin[i]) / d[i]
        b = (hi[i] - origin[i]) / d[i]
        if a > b:
            a, b = b, a
        t0, t1 = max(t0, a), min(t1, b)
        if t0 > t1:
            return False
    return True


class Round:
    __slots__ = ("pos", "dir", "speed", "left", "faction", "owner", "dmg")

    def __init__(self, pos, dir, speed, reach, faction, owner, dmg):
        self.pos = pos
        self.dir = dir
        self.speed = speed
        self.left = reach
        self.faction = faction
        self.owner = owner
        self.dmg = dmg


class RoundSim:
    """Live turret rounds. fire() launches a volley; step() flies every round forward and returns
    the hits. Not thread-safe — one thread owns it (gs_stub _turret_round_loop)."""

    def __init__(self, spread=SPREAD_RAD, rng=None):
        self.spread = spread
        self.rng = rng or random.Random()
        self.rounds = []

    def __len__(self):
        return len(self.rounds)

    def clear(self):
        self.rounds.clear()

    def fire(self, origin, aim_dir, speed, reach, dmg, faction, owner, count=1):
        """`count` rounds from `origin` along `aim_dir` (each jittered), flying at most `reach`."""
        for _ in range(count):
            self.rounds.append(Round(tuple(origin), jitter_dir(aim_dir, self.spread, self.rng),
                                     speed, reach, faction, owner, dmg))

    def step(self, dt, targets):
        """Advance all rounds by dt. targets = [(key, faction, pos, vel, radius)] with `pos` at the
        END of the step; a round hits the first target of a DIFFERENT faction its swept path
        reaches. Returns [(key, owner, dmg, impact)]; hit and spent rounds are dropped."""
        hits, live = [], []
        for r in self.rounds:
            travel = min(r.speed * dt, r.left)
            if travel <= 0.0:
                continue
            p0 = r.pos
            p1 = _add(p0, _mul(r.dir, travel))
            flight = travel / r.speed          # < dt when the round runs out mid-step
            best = None
            for key, faction, pos, vel, radius in targets:
                if faction == r.faction:
                    continue
                c0 = _sub(pos, _mul(vel, dt))
                c1 = _sub(pos, _mul(vel, dt - flight))
                u = swept_sphere_hit(p0, p1, c0, c1, radius)
                if u is not None and (best is None or u < best[0]):
                    best = (u, key)
            if best is not None:
                hits.append((best[1], r.owner, r.dmg, _add(p0, _mul(_sub(p1, p0), best[0]))))
                continue
            r.pos, r.left = p1, r.left - travel
            if r.left > 1e-6:
                live.append(r)
        self.rounds = live
        return hits
