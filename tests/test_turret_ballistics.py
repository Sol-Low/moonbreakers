"""Unit tests for turret_ballistics.py — run with:  python3 -m unittest discover -s tests -t ."""
import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import turret_ballistics as tb  # noqa: E402


def _angle(a, b):
    return math.acos(max(-1.0, min(1.0, tb._dot(a, b) / (tb._len(a) * tb._len(b)))))


def _fly(sim, target_start, target_vel, radius, dt=1.0 / 30, duration=6.0, faction=1):
    """Step `sim` against one target moving at constant velocity; return the hits."""
    hits, t = [], 0.0
    while t < duration and len(sim):
        t += dt
        pos = tb._add(target_start, tb._mul(target_vel, t))
        hits += sim.step(dt, [("ship", faction, pos, target_vel, radius)])
    return hits


class JitterTest(unittest.TestCase):
    def test_zero_spread_is_identity(self):
        d = tb.jitter_dir((0.0, 3.0, 4.0), 0.0)
        self.assertAlmostEqual(d[1], 0.6)
        self.assertAlmostEqual(d[2], 0.8)

    def test_unit_length_and_bounded(self):
        rng = random.Random(1)
        for base in ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.3, -0.5, 0.8)):
            worst = 0.0
            for _ in range(2000):
                d = tb.jitter_dir(base, tb.SPREAD_RAD, rng)
                self.assertAlmostEqual(tb._len(d), 1.0, places=9)
                worst = max(worst, _angle(d, base))
            self.assertLessEqual(worst, tb.SPREAD_RAD * math.sqrt(2) + 1e-9)
            self.assertGreater(worst, tb.SPREAD_RAD * 0.5)   # it really does jitter


class LeadAndVelocityTest(unittest.TestCase):
    def test_stationary_target_is_its_own_lead(self):
        self.assertEqual(tb.lead_point((0, 0, 0), (100.0, 0.0, 0.0), (0, 0, 0), 500.0),
                         (100.0, 0.0, 0.0))

    def test_lead_uses_flight_time(self):
        p = tb.lead_point((0, 0, 0), (1000.0, 0.0, 0.0), (0.0, 100.0, 0.0), 500.0)
        self.assertAlmostEqual(p[1], 200.0)   # 2 s of flight at 100 u/s

    def test_velocity_estimate(self):
        samples = [(i * 0.05, (i * 5.0, 0.0, -i * 2.0), None) for i in range(10)]
        v = tb.estimate_velocity(samples, 0.2)
        self.assertAlmostEqual(v[0], 100.0)
        self.assertAlmostEqual(v[2], -40.0)
        self.assertEqual(tb.estimate_velocity(samples[:1]), (0.0, 0.0, 0.0))


class SweptHitTest(unittest.TestCase):
    def test_head_on(self):
        u = tb.swept_sphere_hit((0, 0, 0), (100, 0, 0), (50, 0, 0), (50, 0, 0), 10.0)
        self.assertAlmostEqual(u, 0.4)

    def test_miss(self):
        self.assertIsNone(tb.swept_sphere_hit((0, 0, 0), (100, 0, 0), (50, 20, 0), (50, 20, 0), 10))

    def test_no_tunnelling_on_a_huge_step(self):
        self.assertIsNotNone(tb.swept_sphere_hit((0, 0, 0), (1e5, 0, 0), (5e4, 3, 0), (5e4, 3, 0), 5))

    def test_starts_inside(self):
        self.assertEqual(tb.swept_sphere_hit((1, 0, 0), (100, 0, 0), (0, 0, 0), (0, 0, 0), 5), 0.0)

    def test_moving_ship_flies_into_the_round(self):
        # static at the end position the round would miss; the ship crossed its path mid-step
        self.assertIsNone(tb.swept_sphere_hit((0, 0, 0), (100, 0, 0), (50, -40, 0), (50, -40, 0), 5))
        self.assertIsNotNone(tb.swept_sphere_hit((0, 0, 0), (100, 0, 0), (50, 40, 0), (50, -40, 0), 5))

    def test_ray_aabb(self):
        lo, hi = (-1, -1, -1), (1, 1, 1)
        self.assertTrue(tb.ray_aabb_enters((-5, 0, 0), (1, 0, 0), lo, hi, 10))
        self.assertFalse(tb.ray_aabb_enters((-5, 0, 0), (1, 0, 0), lo, hi, 3))      # too short
        self.assertFalse(tb.ray_aabb_enters((-5, 3, 0), (1, 0, 0), lo, hi, 10))     # passes by
        self.assertFalse(tb.ray_aabb_enters((5, 0, 0), (1, 0, 0), lo, hi, 10))      # behind


class RoundSimTest(unittest.TestCase):
    def _sim(self):
        return tb.RoundSim(spread=0.0, rng=random.Random(0))

    def test_hit_reports_owner_damage_and_impact(self):
        sim = self._sim()
        sim.fire((0, 0, 0), (1, 0, 0), 500.0, 2500.0, 2.0, faction=0, owner=701)
        hits = _fly(sim, (1000.0, 0.0, 0.0), (0, 0, 0), 20.0)
        self.assertEqual(len(hits), 1)
        key, owner, dmg, impact = hits[0]
        self.assertEqual((key, owner, dmg), ("ship", 701, 2.0))
        self.assertAlmostEqual(impact[0], 980.0, places=6)
        self.assertEqual(len(sim), 0)

    def test_same_faction_is_not_hit(self):
        sim = self._sim()
        sim.fire((0, 0, 0), (1, 0, 0), 500.0, 2500.0, 2.0, faction=1, owner=701)
        self.assertEqual(_fly(sim, (1000.0, 0.0, 0.0), (0, 0, 0), 20.0, faction=1), [])

    def test_round_expires_at_reach(self):
        sim = self._sim()
        sim.fire((0, 0, 0), (1, 0, 0), 500.0, 600.0, 2.0, faction=0, owner=701)
        self.assertEqual(_fly(sim, (700.0, 0.0, 0.0), (0, 0, 0), 20.0), [])   # just out of reach
        self.assertEqual(len(sim), 0)

    def test_count_fires_a_volley(self):
        sim = self._sim()
        sim.fire((0, 0, 0), (1, 0, 0), 500.0, 2500.0, 2.0, faction=0, owner=701, count=2)
        self.assertEqual(len(_fly(sim, (1000.0, 0.0, 0.0), (0, 0, 0), 20.0)), 2)

    def test_lead_hits_a_crossing_ship_and_no_lead_misses(self):
        start, vel, speed, radius = (1000.0, 0.0, 0.0), (0.0, 100.0, 0.0), 500.0, 25.0
        led = self._sim()
        led.fire((0, 0, 0), tb.direction((0, 0, 0), tb.lead_point((0, 0, 0), start, vel, speed)),
                 speed, 2500.0, 2.0, faction=0, owner=701)
        self.assertEqual(len(_fly(led, start, vel, radius)), 1)
        unled = self._sim()
        unled.fire((0, 0, 0), (1, 0, 0), speed, 2500.0, 2.0, faction=0, owner=701)
        self.assertEqual(_fly(unled, start, vel, radius), [])


if __name__ == "__main__":
    unittest.main()
