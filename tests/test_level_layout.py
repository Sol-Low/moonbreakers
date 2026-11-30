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
        low, high = ll.ROCK_NID_BANDS
        self.assertEqual([ll.nid_band(g) for g in range(4)], [low, high, low, high])
        self.assertEqual((ll.other_band(low), ll.other_band(high)), (high, low))
        self.assertGreaterEqual(low, 6000)                             # turret shots end at 5999
        self.assertLessEqual(low + ll.ROCK_NID_CAPACITY, high)         # the bands don't overlap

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


class RetailRecipes(unittest.TestCase):
    """s74: the shipped level factories (FUN_0045f6e0 / FUN_0045fb20 / FUN_0045ce80)."""

    def test_unknown_level_has_no_recipe(self):
        self.assertIsNone(ll.retail_rock_layout("nope", CARRIERS, 6000))

    def test_recipe_sizes_match_the_binary(self):
        def total(key):
            return sum(s[1] if s[0] == "batch" else s[5] if s[0] == "ring" else 1
                       for s in ll.RETAIL_RECIPES[key]["steps"])
        self.assertEqual((total("rock-field"), total("broadsides"), total("broken-moon")),
                         (275, 502, 1 + 60 + 40 + 14 * 19))

    def test_rock_types_per_level(self):
        sels = {key: {r[1] for r in ll.retail_rock_layout(key, CARRIERS, 6000)}
                for key in ll.RETAIL_RECIPES}
        self.assertEqual(sels["rock-field"], {4, 5, 6})                # medium + large, no moon
        self.assertEqual(sels["broadsides"], {1, 2, 3, 4, 5, 6})
        self.assertIn(0, sels["broken-moon"])                          # the moon itself

    def test_every_rock_clears_the_carriers_and_fits_the_band(self):
        for key in ll.RETAIL_RECIPES:
            rocks = ll.retail_rock_layout(key, CARRIERS, 6000)
            self.assertGreater(len(rocks), 150, key)
            self.assertLessEqual(len(rocks), ll.ROCK_NID_CAPACITY, key)
            self.assertEqual([r[0] for r in rocks], list(range(6000, 6000 + len(rocks))))
            for _, sel, pos, quat, spin in rocks:
                self.assertTrue(ll.clear_of_carriers(pos, ll.ROCK_RADIUS[sel], CARRIERS), key)
                self.assertAlmostEqual(math.sqrt(sum(c * c for c in quat)), 1.0, places=6)

    def test_deterministic(self):
        for key in ll.RETAIL_RECIPES:
            self.assertEqual(ll.retail_rock_layout(key, CARRIERS, 6000),
                             ll.retail_rock_layout(key, CARRIERS, 6000))

    def test_frames_put_the_retail_carrier_axis_on_x(self):
        place = ll.RETAIL_RECIPES["rock-field"]["place"]
        for got, want in zip(place((0.0, 4000.0, 0.0)), (-4000.0, 0.0, 0.0)):
            self.assertAlmostEqual(got, want, places=6)
        place = ll.RETAIL_RECIPES["broadsides"]["place"]               # exactly gs_stub's spacing
        for got, want in zip(place((-1500.0, 2000.0, 0.0)), CARRIERS[0]):
            self.assertAlmostEqual(got, want, places=6)

    def test_broken_moon_keeps_its_moon_clear_of_both_carriers(self):
        moon = [r for r in ll.retail_rock_layout("broken-moon", CARRIERS, 6000) if r[1] == 0]
        self.assertEqual(len(moon), 1)
        for c in CARRIERS:
            self.assertGreater(math.dist(moon[0][2], c), ll.ROCK_RADIUS[0] + ll.HULL_CLEARANCE)


class TurnedCarriers(unittest.TestCase):
    """Carriers placed like retail (carrier_frame): clearance is checked in each carrier's frame."""

    def setUp(self):
        import carrier_frame
        self.cf = carrier_frame

    def test_frame_at_yaw_0_matches_plain_position(self):
        f = self.cf.Frame((-2500.0, 0.0, 0.0))
        for p, r in (((-2500.0, 1500.0, 0.0), 54.0), ((0.0, 0.0, 0.0), 140.0), ((-2500.0, 0.0, 900.0), 54.0)):
            self.assertEqual(ll.clear_of_carriers(p, r, [f]), ll.clear_of_carriers(p, r, [f.pos]))

    def test_launch_corridor_turns_with_the_carrier(self):
        f = self.cf.Frame((0.0, 0.0, 0.0), 90.0)          # long axis now along world -X/+X
        self.assertFalse(ll.clear_of_carriers((-2500.0, 0.0, 0.0), 54.0, [f]))
        self.assertTrue(ll.clear_of_carriers((0.0, 2500.0, 0.0), 54.0, [f]))

    def test_second_carrier_sees_the_world_position(self):
        a = self.cf.Frame((-5000.0, 0.0, 0.0), 30.0)
        b = self.cf.Frame((5000.0, 0.0, 0.0), 0.0)
        self.assertFalse(ll.clear_of_carriers((5000.0, 0.0, 0.0), 54.0, [a, b]))

    def test_native_broken_moon_keeps_the_moon_and_clears_the_rest(self):
        frames = self.cf.retail_frames("broken-moon")
        rocks = ll.retail_rock_layout("broken-moon", frames, 6000, native=True)
        self.assertEqual([p for _, sel, p, _, _ in rocks if sel == 0], [(0.0, 0.0, 0.0)])
        for _, sel, p, _, _ in rocks:
            if sel:
                self.assertTrue(ll.clear_of_carriers(p, ll.ROCK_RADIUS[sel], frames))


if __name__ == "__main__":
    unittest.main()
