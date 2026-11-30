"""Carrier frames: where a carrier sits and which way it faces (position + yaw about Z).

Everything mounted on a carrier is known in carrier-LOCAL coordinates (turret bones, launch tubes,
the Flag_Platform node, the hull mesh/box: long axis = local Y, Z up). A frame maps those into the
world: world = pos + Rz(yaw) * local. With yaw 0 this is a plain offset, which is what gs_stub
always did (carriers at (-2500, 0, 0) / (2500, 0, 0), identity orientation).

Retail places and turns the carriers per level (level factories, docs/sessions/RETAIL_RULES_
2026-11-12.md §6: FUN_00460290(pos, yawQuat, faction), yaw quat = FUN_0040b6d0 = about Z, degrees
-> radians). RETAIL_CARRIERS holds that table; the first entry of each level is assumed to be the
government carrier (faction 0) — the factory calls them in that order.
"""
import math

QUAT_IDENTITY = (0.0, 0.0, 0.0, 1.0)


def quat_mul(a, b):
    """Hamilton product a*b for (x, y, z, w) quaternions: rotate by b, then by a."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


class Frame:
    """A carrier's placement. yaw in degrees, counter-clockwise about +Z seen from above."""
    __slots__ = ("pos", "yaw", "_c", "_s", "quat")

    def __init__(self, pos, yaw=0.0):
        self.pos = (float(pos[0]), float(pos[1]), float(pos[2]))
        self.yaw = float(yaw)
        r = math.radians(self.yaw)
        self._c, self._s = math.cos(r), math.sin(r)
        if abs(self._s) < 1e-12:                    # keep the yaw-0 case bit-exact
            self._s = 0.0
        self.quat = (0.0, 0.0, math.sin(r / 2.0), math.cos(r / 2.0)) if self.yaw else QUAT_IDENTITY

    def __repr__(self):
        return f"Frame(pos={self.pos}, yaw={self.yaw:g})"

    def __eq__(self, other):
        return isinstance(other, Frame) and self.pos == other.pos and self.yaw == other.yaw

    def rotate(self, v):
        """A direction from carrier-local into world (no translation)."""
        if not self.yaw:
            return (v[0], v[1], v[2])
        c, s = self._c, self._s
        return (v[0] * c - v[1] * s, v[0] * s + v[1] * c, v[2])

    def unrotate(self, v):
        if not self.yaw:
            return (v[0], v[1], v[2])
        c, s = self._c, self._s
        return (v[0] * c + v[1] * s, -v[0] * s + v[1] * c, v[2])

    def to_world(self, local):
        x, y, z = self.rotate(local)
        return (self.pos[0] + x, self.pos[1] + y, self.pos[2] + z)

    def to_local(self, world):
        return self.unrotate((world[0] - self.pos[0], world[1] - self.pos[1], world[2] - self.pos[2]))

    def orient(self, local_quat=QUAT_IDENTITY):
        """A carrier-local orientation (e.g. a turret mount quat) in world space."""
        return quat_mul(self.quat, local_quat) if self.yaw else tuple(local_quat)


def default_frames(separation=5000.0):
    """gs_stub's classic placement: side by side on X, both facing +Y, no yaw."""
    return [Frame((-separation / 2.0, 0.0, 0.0)), Frame((separation / 2.0, 0.0, 0.0))]


# Retail level factories (RETAIL_RULES §6): [(pos, yaw) gov, (pos, yaw) pirates].
RETAIL_CARRIERS = {
    "rock-field": [((0.0, 4000.0, 0.0), 0.0), ((0.0, -4000.0, 0.0), 180.0)],
    "broadsides": [((-1500.0, 2000.0, 0.0), 90.0), ((1500.0, -2000.0, 0.0), 270.0)],
    "broken-moon": [((-2500.0, 2500.0, 0.0), 75.0), ((2500.0, -2500.0, 0.0), -165.0)],
}


def retail_frames(level_key):
    """[gov, pirates] Frames for a retail level, or None when the level has no retail table."""
    table = RETAIL_CARRIERS.get(level_key)
    return None if table is None else [Frame(p, y) for p, y in table]
