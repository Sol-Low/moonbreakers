"""Target dummy movement (s66) — where a practice target is and which way it faces at time t.

gs_stub runs each dummy as a bot player whose ship-state samples come from here instead of a game
client, so the normal relay emitter draws it moving on every screen. Patterns:
  parked — holds its anchor, nose toward `-toward` (facing the carrier it sits in front of);
  strafe — slides side to side across the approach lane (fighter speeds);
  orbit  — loops a vertical circle around its anchor (bomber speeds).

Pure math on 3-tuples (no gs_stub import): tests/test_target_dummies.py.
"""
import math

STRAFE_AMPLITUDE = 350.0
STRAFE_PERIOD = 14.0
ORBIT_RADIUS = 300.0
ORBIT_PERIOD = 24.0
UP = (0.0, 0.0, 1.0)


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return tuple(c / n for c in v) if n > 1e-9 else None


def _side(toward):
    """Horizontal axis across the approach lane (world Z is up)."""
    s = _unit((UP[1] * toward[2] - UP[2] * toward[1],
               UP[2] * toward[0] - UP[0] * toward[2],
               UP[0] * toward[1] - UP[1] * toward[0]))
    return s or (0.0, 1.0, 0.0)


def pose(pattern, anchor, t, toward=(1.0, 0.0, 0.0)):
    """(position, unit heading) of a dummy with this pattern at time t."""
    ax, ay, az = anchor
    if pattern == "strafe":
        side = _side(toward)
        w = 2.0 * math.pi / STRAFE_PERIOD
        off = STRAFE_AMPLITUDE * math.sin(w * t)
        vel = STRAFE_AMPLITUDE * w * math.cos(w * t)
        heading = side if vel >= 0.0 else tuple(-c for c in side)
        return (ax + side[0] * off, ay + side[1] * off, az + side[2] * off), heading
    if pattern == "orbit":
        side = _side(toward)
        th = 2.0 * math.pi * t / ORBIT_PERIOD
        c, s = math.cos(th), math.sin(th)
        pos = tuple(anchor[i] + ORBIT_RADIUS * (side[i] * c + UP[i] * s) for i in range(3))
        heading = _unit(tuple(-side[i] * s + UP[i] * c for i in range(3)))
        return pos, heading
    return (ax, ay, az), tuple(-c for c in toward)


def speed(pattern):
    """Top speed of a pattern (u/s) — for logs and sanity checks."""
    if pattern == "strafe":
        return STRAFE_AMPLITUDE * 2.0 * math.pi / STRAFE_PERIOD
    if pattern == "orbit":
        return ORBIT_RADIUS * 2.0 * math.pi / ORBIT_PERIOD
    return 0.0
