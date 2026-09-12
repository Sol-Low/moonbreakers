"""Unit tests for secondary_sim.py — run with:  python3 -m unittest discover -s tests -t ."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import secondary_sim as ss  # noqa: E402

DT = 1.0 / 30


def _run(sim, ships_at, duration, obstacle=None, dt=DT):
    """Step `sim` until empty or `duration`; ships_at(t) gives the ship list at the END of a step."""
    events, t = [], 0.0
    while t < duration and len(sim):
        t += dt
        events += sim.step(dt, ships_at(t), obstacle)
    return events


def _torpedo(sim, nid=1000, team=0, life=20.0, arming=5.0, vel=(100.0, 0.0, 0.0)):
    sim.add(nid, (0.0, 0.0, 0.0), vel, life=life, arming=arming, radius=10.0, team=team)


class FlightTest(unittest.TestCase):
    def test_armed_hit_on_a_parked_ship(self):
        sim = ss.SecondarySim()
        _torpedo(sim)
        ev = _run(sim, lambda t: [("bomber", 1, (700.0, 0.0, 0.0), (0, 0, 0), 15.0)], 20)
        self.assertEqual(len(ev), 1)
        kind, shot, key, point, armed = ev[0]
        self.assertEqual((kind, key, armed), ("ship", "bomber", True))
        self.assertAlmostEqual(point[0], 675.0, places=6)      # 700 - (hull 15 + shot 10)
        self.assertAlmostEqual(shot.age, 6.75, places=6)
        self.assertEqual(len(sim), 0)

    def test_contact_before_arming_is_unarmed(self):
        sim = ss.SecondarySim()
        _torpedo(sim)
        ev = _run(sim, lambda t: [("fighter", 1, (300.0, 0.0, 0.0), (0, 0, 0), 15.0)], 20)
        self.assertEqual([(e[0], e[4]) for e in ev], [("ship", False)])   # 2.75 s < 5 s

    def test_ship_that_flies_into_the_path_is_hit(self):
        # at fire time the ship is 337u off the torpedo's line — the old one-shot ray missed it
        sim = ss.SecondarySim()
        _torpedo(sim)
        ev = _run(sim, lambda t: [("crosser", 1, (700.0, -337.5 + 50.0 * t, 0.0),
                                   (0.0, 50.0, 0.0), 15.0)], 20)
        self.assertEqual([(e[0], e[2]) for e in ev], [("ship", "crosser")])

    def test_same_team_is_ignored(self):
        sim = ss.SecondarySim()
        _torpedo(sim, life=10.0)
        ev = _run(sim, lambda t: [("wingman", 0, (500.0, 0.0, 0.0), (0, 0, 0), 15.0)], 20)
        self.assertEqual([e[0] for e in ev], ["expire"])

    def test_obstacle_before_the_ship_wins(self):
        sim = ss.SecondarySim()
        _torpedo(sim)

        def hull(shot, p0, p1):
            if p0[0] < 400.0 <= p1[0]:
                return ((400.0 - p0[0]) / (p1[0] - p0[0]), "carrier-3")
            return None

        ev = _run(sim, lambda t: [("bomber", 1, (700.0, 0.0, 0.0), (0, 0, 0), 15.0)], 20, hull)
        self.assertEqual([(e[0], e[2]) for e in ev], [("obstacle", "carrier-3")])
        self.assertAlmostEqual(ev[0][3][0], 400.0, places=6)

    def test_expires_at_lifetime(self):
        sim = ss.SecondarySim()
        sim.add(7, (0, 0, 0), (400.0, 0, 0), life=3.5, arming=0.0, radius=8.0, team=1)
        ev = _run(sim, lambda t: [], 10)
        self.assertEqual([e[0] for e in ev], ["expire"])
        self.assertAlmostEqual(ev[0][1].age, 3.5, places=6)
        self.assertEqual(len(sim), 0)

    def test_fast_shot_big_step_does_not_tunnel(self):
        sim = ss.SecondarySim()
        sim.add(9, (0, 0, 0), (2000.0, 0, 0), life=5.0, arming=0.0, radius=8.0, team=0)
        ev = _run(sim, lambda t: [("ship", 1, (1500.0, 5.0, 0.0), (0, 0, 0), 10.0)], 5, dt=1.0)
        self.assertEqual([e[0] for e in ev], ["ship"])

    def test_remove(self):
        sim = ss.SecondarySim()
        _torpedo(sim, nid=5)
        sim.remove(5)
        sim.remove(5)
        self.assertEqual(len(sim), 0)


class SplashTest(unittest.TestCase):
    def test_radius_hull_and_team(self):
        targets = [("far", 1, (0.0, 0.0, 600.0), 10.0),
                   ("edge", 1, (0.0, 505.0, 0.0), 10.0),     # 505 <= 500 + hull 10
                   ("near", 1, (450.0, 0.0, 0.0), 10.0),
                   ("friend", 0, (10.0, 0.0, 0.0), 10.0)]
        self.assertEqual(ss.splash_victims((0.0, 0.0, 0.0), 500.0, 0, targets), ["near", "edge"])


if __name__ == "__main__":
    unittest.main()
