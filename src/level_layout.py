"""Level asteroid layouts: where a level's rocks go, which net ids they use, and keeping them clear of
the carriers and their launch paths. Pure — gs_stub turns the placements into Rock creates.

s72 GUI test fixes:
  - A level swap destroyed the old rocks and re-created the SAME net ids (200..) in one burst; the
    client dropped the creates (the s69 black-skybox failure) and the new level had no asteroids.
    Each rebuild now takes the other of two nid bands (ROCK_NID_BANDS), like the Skybox's fresh ids.
  - Rocks clipped into carriers and sat in the launch path. The old rule only kept a 1200 u bubble
    around carrier centres, but the hull is ~940 x 2020 x 740 u and asteroids reach 888 u radius
    (moons 3145 u), and a moon that found no clear spot was placed anyway. Placement now keeps every
    rock's collision radius + HULL_CLEARANCE off the carrier hull box and out of the launch corridors
    (the tube flings a ship ~1100 u along the carrier's long Y axis); a moon that doesn't fit at the
    level's distance moves outward (MOON_PUSH_OUT), and is dropped only if it never fits.

Pure (no gs_stub import): tests/test_level_layout.py.
"""
import math
import random

# Both bands sit above the turret shots (5000..5999) and every player's shot range
# (1000 + slot * 100). s74: the retail recipes need up to ~500 rocks, more than 200..599 held.
ROCK_NID_BANDS = (6000, 7000)
ROCK_NID_CAPACITY = 1000

# Collision radius (world units) per Rock specSel — 0 = moon, 1..6 = asteroid_01..06 — measured from
# each rocks/*.json "collision" .papa x2.0 (the client renders .papa meshes at 2x: carrier fit s60,
# SHIP_MESH_SCALE).
ROCK_RADIUS = {0: 3145.0, 1: 54.0, 2: 140.0, 3: 245.0, 4: 411.0, 5: 820.0, 6: 888.0}

# Carrier hull box around the carrier position (ship_carrier_collision.papa x2, identity orientation).
CARRIER_HULL_MIN = (-482.0, -1066.0, -191.0)
CARRIER_HULL_MAX = (454.0, 957.0, 546.0)
HULL_CLEARANCE = 400.0            # free space between a rock's surface and the hull box
LAUNCH_AXIS = (0.0, 1.0, 0.0)     # the tubes run along the carrier's long axis; both ends kept clear
LAUNCH_CORRIDOR_LENGTH = 3500.0   # from the carrier centre, each way
LAUNCH_CORRIDOR_RADIUS = 450.0
MOON_TRIES = 200
MOON_PUSH_OUT = 2.0               # a moon that doesn't fit moves outward, up to 3x the level's distance


def nid_band(generation):
    """The rock nid base for the n-th world build."""
    return ROCK_NID_BANDS[generation % len(ROCK_NID_BANDS)]


def other_band(base):
    """The band a rebuild switches to, so no rock nid is destroyed and re-created at once."""
    return ROCK_NID_BANDS[1] if base == ROCK_NID_BANDS[0] else ROCK_NID_BANDS[0]


def box_distance(p, lo, hi):
    d = [max(lo[i] - p[i], 0.0, p[i] - hi[i]) for i in range(3)]
    return math.sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2])


def segment_distance(p, a, b):
    ab = [b[i] - a[i] for i in range(3)]
    ap = [p[i] - a[i] for i in range(3)]
    den = sum(c * c for c in ab)
    t = 0.0 if den == 0.0 else max(0.0, min(1.0, sum(ap[i] * ab[i] for i in range(3)) / den))
    return math.dist(p, [a[i] + t * ab[i] for i in range(3)])


def clear_of_carriers(pos, radius, carriers):
    """True when a rock of `radius` at `pos` keeps off every carrier hull and launch corridor.
    A carrier is its world position (unturned) or a carrier_frame.Frame (anything with to_local):
    the hull box and launch axis are carrier-local, so a turned carrier is checked in its frame."""
    for c in carriers:
        p = pos
        if hasattr(c, "to_local"):
            p, c = c.to_local(pos), (0.0, 0.0, 0.0)
        lo = [c[i] + CARRIER_HULL_MIN[i] for i in range(3)]
        hi = [c[i] + CARRIER_HULL_MAX[i] for i in range(3)]
        if box_distance(p, lo, hi) < radius + HULL_CLEARANCE:
            return False
        for sign in (1.0, -1.0):
            end = [c[i] + sign * LAUNCH_AXIS[i] * LAUNCH_CORRIDOR_LENGTH for i in range(3)]
            if segment_distance(p, c, end) < radius + LAUNCH_CORRIDOR_RADIUS:
                return False
    return True


def rock_layout(params, carriers, base_nid):
    """[(nid, spec_sel, pos, quat, spin)] for one level, nids from base_nid up. Deterministic for
    the same params, so every client and reconnect agree and a rebuild can destroy exactly these.

    params: seed, count (slab candidates), extent (half-extents), moons, moon_distance,
            spin_max, moon_spin_max."""
    rng = random.Random(params["seed"])
    ex, ey, ez = params["extent"]

    def rand_quat():
        q = [rng.gauss(0, 1) for _ in range(4)]
        n = math.sqrt(sum(c * c for c in q)) or 1.0
        return tuple(c / n for c in q)

    def spin(mx):
        return tuple(rng.uniform(-mx, mx) for _ in range(3))

    out = []
    for _ in range(params["count"]):                    # asteroid slab (specSel 1..6)
        pos = (rng.uniform(-ex, ex), rng.uniform(-ey, ey), rng.uniform(-ez, ez))
        sel = rng.randint(1, 6)
        quat, sp = rand_quat(), spin(params["spin_max"])
        if clear_of_carriers(pos, ROCK_RADIUS[sel], carriers):
            out.append((sel, pos, quat, sp))
    for _ in range(params["moons"]):                    # large moons (specSel 0), far out
        for attempt in range(MOON_TRIES):
            ang = rng.uniform(0, 2 * math.pi)
            reach = 1.0 + MOON_PUSH_OUT * attempt / MOON_TRIES   # spiral outward until one fits
            dist = params["moon_distance"] * rng.uniform(0.8, 1.2) * reach
            pos = (math.cos(ang) * dist, math.sin(ang) * dist, rng.uniform(-ez, ez))
            if clear_of_carriers(pos, ROCK_RADIUS[0], carriers):
                out.append((0, pos, rand_quat(), spin(params["moon_spin_max"])))
                break
    if len(out) > ROCK_NID_CAPACITY:
        raise ValueError(f"{len(out)} rocks exceed the {ROCK_NID_CAPACITY}-nid band")
    return [(base_nid + i, sel, pos, quat, sp) for i, (sel, pos, quat, sp) in enumerate(out)]


# ── s74: the retail level recipes (mb_debug.exe level factory FUN_0045ccf0) ──────────────────────
# Each level spec's "factory" names a compiled builder: rock-field FUN_0045f6e0, broadsides
# FUN_0045fb20, broken-moon FUN_0045ce80. They are made of three calls, mirrored below:
#   batch FUN_00460b10(count, centre, half-extents, yaw quat, spin, type): `count` rocks of one
#     rocks/*.json "type" (small 0 / medium 1 / large 2, picked at random among the specs of that
#     type), each at centre + yaw × (rand ±hx, rand ±hy, rand ±hz), random orientation, spin =
#     random axis × rand(0, pi × spin) rad/s. A rock that would touch an existing one is skipped
#     (FUN_00460e50 with its collision test on).
#   ring  FUN_00460660(centre, r_in, r_out, height, count, type, spin): one rock every 2pi/count
#     around the centre at r_in + rand(0, r_out - r_in), z ± height/2.
#   moon: one Rock built straight from the default (moon) spec at the origin.
# Yaws are radians; rock-field's second batch passes -75 with no degree conversion, as shipped.
# Retail also puts the carriers per level — rock-field (0, ±4000, 0) yaw 0 / 180°, broadsides
# (∓1500, ±2000, 0) yaw 90 / 270°, broken-moon (∓2500, ±2500, 0) yaw 75 / -165° and clears a
# 2500 x 3500 x 2500 box around each (FUN_004608f0) — but gs_stub's carriers are fixed at
# (∓2500, 0, 0) with no yaw, so each recipe is turned ("place") to put its carrier axis on X, and
# clear_of_carriers keeps hulls and launch paths free instead of the retail box.
SMALL, MEDIUM, LARGE = 0, 1, 2
ROCK_TYPE_SELS = {SMALL: (1, 2, 3), MEDIUM: (4,), LARGE: (5, 6)}     # specSel per rocks/*.json type
# Rock-rock overlap uses the .papa radius as authored (half of ROCK_RADIUS): Broken Moon's ring
# sits 2500-3000 u from a moon whose mesh is ~1570 u, so the recipes only make sense at 1x. Carrier
# clearance keeps the conservative 2x radius either way.
OVERLAP_SCALE = 0.35     # x0.5 for the authored size, x0.7 because the meshes are far from spheres
_DEG = math.pi / 180.0


def _batch(count, rock_type, half, centre=(0.0, 0.0, 0.0), yaw=0.0, spin=0.0):
    return ("batch", count, rock_type, half, centre, yaw, spin)


def _moon_clusters():
    """Broken Moon's 14 debris clusters around the moon: 1 large + 8 medium + 10 small each."""
    out = []
    centres = [(0, 3000, 150), (1500, 2500, 100), (2500, 1500, -200), (2800, 2800, 1000),
               (2800, 2800, -1000), (3000, 0, 0), (2500, -1500, -500), (1500, -2500, -250),
               (0, -3000, 0), (-1500, -2500, -200), (-2500, -1500, -100), (-3000, 0, 250),
               (-2500, 1500, -250), (-1500, 2500, -500)]
    for c in centres:
        big = abs(c[2]) == 1000                      # the two stacked clusters are taller
        out.append(_batch(1, LARGE, (1000, 1000, 750) if big else (500, 500, 100), c, -45 * _DEG))
        out.append(_batch(8, MEDIUM, (1500, 1500, 1000 if big else 50), c, -45 * _DEG, 0.02))
        # the (-3000, 0, 250) cluster's small batch is centred at z = 0 in the binary
        sc = (c[0], c[1], 0) if c == (-3000, 0, 250) else c
        out.append(_batch(10, SMALL, (1500, 1500, 750 if big else 25), sc, -45 * _DEG, 0.05))
    return out


def _rot_z(deg):
    cs, sn = math.cos(deg * _DEG), math.sin(deg * _DEG)
    return lambda p: (p[0] * cs - p[1] * sn, p[0] * sn + p[1] * cs, p[2])


def _moon_frame(p):
    """Broken Moon: retail's carriers sit 3536 u from the moon, on opposite sides, in the ring's
    plane. gs_stub's are 5000 u apart, so the formation stands on edge (ring in the XZ plane) with
    the moon 3110 u below the midpoint: both carriers end up ~4000 u from it, beside the ring, and
    the launch paths (±Y) leave the ring plane at right angles."""
    return (p[0], -p[2], p[1] - 3110.0)


RETAIL_RECIPES = {
    "rock-field": {"seed": 1337, "place": _rot_z(90.0), "steps": (
        _batch(75, LARGE, (4000, 3000, 3000)),
        _batch(200, MEDIUM, (10000, 4500, 1500), yaw=-75.0, spin=0.02),
    )},
    "broadsides": {"seed": 3301, "place": _rot_z(math.degrees(math.atan2(4.0, 3.0))), "steps": (
        _batch(8, LARGE, (2000, 2000, 2000), (4500, -1000, 200)),
        _batch(25, MEDIUM, (3000, 3000, 2800), (4500, -1000, 200)),
        _batch(8, LARGE, (2000, 2000, 2000), (-4500, 1000, 200)),
        _batch(25, MEDIUM, (3000, 3000, 2800), (-4500, 1000, 200)),
        _batch(3, LARGE, (2000, 2000, 3000), (3500, 2500, -300)),
        _batch(15, MEDIUM, (3000, 3000, 2000), (3500, 2500, -300)),
        _batch(3, LARGE, (2000, 2000, 3000), (-3500, -2500, -300)),
        _batch(15, MEDIUM, (3000, 3000, 2000), (-3500, -2500, -300)),
        _batch(200, SMALL, (8000, 3000, 100), (0, 0, -200)),
        _batch(200, MEDIUM, (8000, 2500, 100), (0, 0, -200)),
    )},
    "broken-moon": {"seed": 2201, "place": _moon_frame, "steps": (
        ("moon", (0.0, 0.0, 0.0)),
        ("ring", (0.0, 0.0, 0.0), 2500.0, 3000.0, 250.0, 60, MEDIUM, 0.03),
        _batch(30, MEDIUM, (2000, 200, 2000), yaw=-55 * _DEG, spin=0.02),
        _batch(10, SMALL, (2000, 2000, 1000), yaw=-55 * _DEG, spin=0.02),
    ) + tuple(_moon_clusters())},
}


def _rand_axis(rng):
    z = rng.uniform(-1.0, 1.0)
    a = rng.uniform(0.0, 2.0 * math.pi)
    r = math.sqrt(max(0.0, 1.0 - z * z))
    return (r * math.cos(a), r * math.sin(a), z)


def retail_rock_layout(key, carriers, base_nid, native=False):
    """[(nid, spec_sel, pos, quat, spin)] for a retail level recipe (None for an unknown key), every
    rock clear of the carriers. Deterministic per level.
    native=False: turned into gs_stub's classic frame (carriers side by side on X, `place`).
    native=True: retail's own coordinates, for carriers placed like retail (carrier_frame
    RETAIL_CARRIERS); the moon is then never cleared away, so its size in game shows whether rocks
    render at 1x (it fits between the carriers) or 2x (it swallows them)."""
    recipe = RETAIL_RECIPES.get(key)
    if recipe is None:
        return None
    rng = random.Random(recipe["seed"])
    place = (lambda p: p) if native else recipe["place"]
    placed = []                                       # (sel, retail pos, quat, spin)

    def add(sel, pos, spin_param, check=True):
        ax, ang = _rand_axis(rng), rng.uniform(0.0, 2.0 * math.pi)
        sn = math.sin(ang / 2.0)
        quat = (ax[0] * sn, ax[1] * sn, ax[2] * sn, math.cos(ang / 2.0))
        sx, rate = _rand_axis(rng), rng.uniform(0.0, math.pi * spin_param)
        r = ROCK_RADIUS[sel] * OVERLAP_SCALE
        if check and any(math.dist(pos, q) < r + ROCK_RADIUS[s2] * OVERLAP_SCALE
                         for s2, q, _, _ in placed):
            return                                    # retail skips a rock that touches another
        placed.append((sel, pos, quat, (sx[0] * rate, sx[1] * rate, sx[2] * rate)))

    for step in recipe["steps"]:
        if step[0] == "moon":
            add(0, step[1], 0.0, check=False)
        elif step[0] == "ring":
            _, c, r_in, r_out, height, count, rock_type, spin = step
            for i in range(count):
                ang = 2.0 * math.pi * i / count
                r = r_in + rng.uniform(0.0, r_out - r_in)
                z = rng.uniform(-height / 2.0, height / 2.0)
                add(rng.choice(ROCK_TYPE_SELS[rock_type]),
                    (c[0] + r * math.cos(ang), c[1] + r * math.sin(ang), c[2] + z), spin)
        else:
            _, count, rock_type, half, c, yaw, spin = step
            cs, sn = math.cos(yaw), math.sin(yaw)
            for _ in range(count):
                sel = rng.choice(ROCK_TYPE_SELS[rock_type])
                x, y, z = (rng.uniform(-h, h) for h in half)
                add(sel, (c[0] + x * cs - y * sn, c[1] + x * sn + y * cs, c[2] + z), spin)
    out = [(sel, place(pos), quat, sp) for sel, pos, quat, sp in placed]
    out = [r for r in out if (native and r[0] == 0)
           or clear_of_carriers(r[1], ROCK_RADIUS[r[0]], carriers)]
    if len(out) > ROCK_NID_CAPACITY:
        raise ValueError(f"{len(out)} rocks exceed the {ROCK_NID_CAPACITY}-nid band")
    return [(base_nid + i, sel, pos, quat, sp) for i, (sel, pos, quat, sp) in enumerate(out)]
