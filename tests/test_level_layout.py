"""Unit tests for level_layout.py (s72 asteroid swap + carrier clearance fixes)."""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import level_layout as ll  # noqa: E402

CARRIERS = [(-2500.0, 0.0, 0.0), (2500.0, 0.0, 0.0)]      # gs_stub GOV / PIRATE_CARRIER_POS
SPIN = {"spin_max": 0.12, "moon_spin_max": 0.02}
LEVELS = {                                                  # gs_stub LEVEL_ROCKS
    "rock-field": {"seed": 1337, "count": 200, "extent": (6000.0, 6000.0, 700.0), "moons": 2,
                   "moon_distance": 6000.0, **SPIN},
    "broken-moon": {"seed": 2201, "count": 140, "extent": (4500.0, 4500.0, 1800.0), "moons": 4,
                    "moon_distance": 3800.0, **SPIN},
    "broadsides": {"seed": 3301, "count": 220, "extent": (7000.0, 2600.0, 450.0), "moons": 1,
                   "moon_distance": 7500.0, **SPIN},
}


class Bands(unittest.TestCase):
    def test_alternate_and_never_overlap_other_ids(self):
        self.assertEqual([ll.nid_band(g) for g in range(4)], [200, 6000, 200, 6000])
        self.assertEqual((ll.other_band(200), ll.other_band(6000)), (6000, 200))
        low, high = ll.ROCK_NID_BANDS
        self.assertLessEqual(low + ll.ROCK_NID_CAPACITY, 600)          # tracers start at 600
        self.assertGreaterEqual(high, 6000)                            # turret shots end at 5999

    def test_swap_uses_disjoint_nids(self):
        for key, params in LEVELS.items():
            a = {nid for nid, *_ in ll.rock_layout(params, CARRIERS, 200)}
            b = {nid for nid, *_ in ll.rock_layout(LEVELS["rock-field"], CARRIERS, ll.other_band(200))}
            self.assertFalse(a & b, key)


class Layouts(unittest.TestCase):
    def test_every_rock_clears_hulls_and_launch_corridors(self):
        for key, params in LEVELS.items():
            rocks = ll.rock_layout(params, CARRIERS, 200)
            self.assertGreater(len(rocks), 50, key)
            for nid, sel, pos, quat, spin in rocks:
                r = ll.ROCK_RADIUS[sel]
                for c in CARRIERS:
                    lo = [c[i] + ll.CARRIER_HULL_MIN[i] for i in range(3)]
                    hi = [c[i] + ll.CARRIER_HULL_MAX[i] for i in range(3)]
                    self.assertGreaterEqual(ll.box_distance(pos, lo, hi), r + ll.HULL_CLEARANCE, (key, nid))
                    for sign in (1, -1):
                        end = (c[0], c[1] + sign * ll.LAUNCH_CORRIDOR_LENGTH, c[2])
                        self.assertGreaterEqual(ll.segment_distance(pos, c, end),
                                                r + ll.LAUNCH_CORRIDOR_RADIUS, (key, nid))

    def test_deterministic_contiguous_and_band_independent(self):
        params = LEVELS["broken-moon"]
        a = ll.rock_layout(params, CARRIERS, 200)
        self.assertEqual(a, ll.rock_layout(params, CARRIERS, 200))
        self.assertEqual([nid for nid, *_ in a], list(range(200, 200 + len(a))))
        b = ll.rock_layout(params, CARRIERS, 6000)
        self.assertEqual([r[1:] for r in a], [r[1:] for r in b])       # same rocks, other ids

    def test_unit_quats_and_every_level_keeps_its_moons(self):
        for key, params in LEVELS.items():
            rocks = ll.rock_layout(params, CARRIERS, 200)
            for _, sel, pos, quat, spin in rocks:
                self.assertAlmostEqual(math.sqrt(sum(c * c for c in quat)), 1.0, places=6)
            moons = [r for r in rocks if r[1] == 0]
            self.assertEqual(len(moons), params["moons"], key)     # Broken Moon's moons moved out

    def test_a_moon_that_cannot_fit_is_dropped(self):
        tiny = dict(LEVELS["broken-moon"], count=0, moons=3, moon_distance=10.0,
                    extent=(10.0, 10.0, 10.0))                         # always on top of a carrier
        self.assertEqual(ll.rock_layout(tiny, [(0.0, 0.0, 0.0)], 200), [])

    def test_old_bubble_rule_would_clip(self):
        # a large asteroid 1300 u off the carrier centre along its long axis passed the old 1200 u
        # bubble but sits inside the hull box + clearance
        pos = (-2500.0, 1300.0, 0.0)
        self.assertGreater(math.dist(pos, CARRIERS[0]), 1200.0)
        self.assertFalse(ll.clear_of_carriers(pos, ll.ROCK_RADIUS[6], CARRIERS))
        self.assertTrue(ll.clear_of_carriers((0.0, 3500.0, 0.0), ll.ROCK_RADIUS[1], CARRIERS))


if __name__ == "__main__":
    unittest.main()
