"""The engine's quaternion + forward-axis convention (s67), RE'd from mb_debug.exe.

zu::Quatf is stored (x, y, z, w). The forward direction every system uses — shot homing
(FUN_00557a00), weapon fire (FUN_00570340), turret AI (FUN_005693c0) — is
FUN_0042cf00(FUN_007a62c0(q)): FUN_007a62c0 returns the rotated local +Y axis
(2(xy - zw), 1 - 2(x² + z²), 2(yz + xw)) and FUN_0042cf00 negates it. So an object's nose is its
local -Y axis: turret barrels (s49 calibration), Mamba guns at local y = -4.75, shots.

gs_stub's older quat_forward assumed (w, x, y, z) with a +Z nose, which is why homing-missile
course updates turned the model the wrong way (the s62 "missile doesn't face its travel" report).

Pure (no gs_stub import): tests/test_engine_quat.py.
"""
import math

IDENTITY = (0.0, 0.0, 0.0, 1.0)
NOSE_LOCAL = (0.0, -1.0, 0.0)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return tuple(c / n for c in v) if n > 1e-12 else None


def forward(q):
    """World direction of the nose (local -Y) for an engine quaternion q = (x, y, z, w)."""
    x, y, z, w = q
    return (-(2.0 * (x * y - z * w)), -(1.0 - 2.0 * (x * x + z * z)), -(2.0 * (y * z + x * w)))


def multiply(a, b):
    """Hamilton product a ⊗ b in (x, y, z, w) layout (apply b, then a)."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def retarget(q0, from_dir, to_dir):
    """q0 turned by the shortest rotation that carries unit `from_dir` onto unit `to_dir`."""
    c = max(-1.0, min(1.0, sum(from_dir[i] * to_dir[i] for i in range(3))))
    axis = _unit(_cross(from_dir, to_dir))
    if axis is None:
        if c > 0.0:
            return tuple(q0)                       # already there
        ref = (0.0, 0.0, 1.0) if abs(from_dir[2]) < 0.9 else (1.0, 0.0, 0.0)
        axis = _unit(_cross(from_dir, ref))        # 180°: any perpendicular axis
    half = math.acos(c) / 2.0
    s = math.sin(half)
    return multiply((axis[0] * s, axis[1] * s, axis[2] * s, math.cos(half)), q0)


def facing(direction):
    """An engine quaternion whose nose points along `direction` (keeps the rotation minimal)."""
    d = _unit(direction) or NOSE_LOCAL
    return retarget(IDENTITY, NOSE_LOCAL, d)
