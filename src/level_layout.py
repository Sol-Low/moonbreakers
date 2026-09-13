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

# 200..599 sits below the tracers (600); 6000.. is above the turret shots (5000..5999) and every
# player's shot range (1000 + slot * 100).
ROCK_NID_BANDS = (200, 6000)
ROCK_NID_CAPACITY = 400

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
    """True when a rock of `radius` at `pos` keeps off every carrier hull and launch corridor."""
    for c in carriers:
        lo = [c[i] + CARRIER_HULL_MIN[i] for i in range(3)]
        hi = [c[i] + CARRIER_HULL_MAX[i] for i in range(3)]
        if box_distance(pos, lo, hi) < radius + HULL_CLEARANCE:
            return False
        for sign in (1.0, -1.0):
            end = [c[i] + sign * LAUNCH_AXIS[i] * LAUNCH_CORRIDOR_LENGTH for i in range(3)]
            if segment_distance(pos, c, end) < radius + LAUNCH_CORRIDOR_RADIUS:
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
