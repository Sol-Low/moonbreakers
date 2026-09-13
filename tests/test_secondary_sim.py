"""Unit tests for secondary_sim.py — run with:  python3 -m unittest discover -s tests -t ."""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import secondary_sim as ss  # noqa: E402

DT = 1.0 / 30


def _run(sim, targets_at, duration, obstacle=None, dt=DT, locate=None, turn_hz=60.0):
    """Step `sim` until empty or `duration`; targets_at(t) gives the target list at the END of a step."""
    events, t = [], 0.0
    while t < duration and len(sim):
        t += dt
        events += sim.step(dt, targets_at(t), obstacle, locate, turn_hz)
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
        self.assertEqual((kind, key, armed), ("target", "bomber", True))
        self.assertAlmostEqual(point[0], 675.0, places=6)      # 700 - (radius 15 + shot 10)
        self.assertAlmostEqual(shot.age, 6.75, places=6)
        self.assertEqual(len(sim), 0)

    def test_contact_before_arming_is_unarmed(self):
        sim = ss.SecondarySim()
        _torpedo(sim)
        ev = _run(sim, lambda t: [("fighter", 1, (300.0, 0.0, 0.0), (0, 0, 0), 15.0)], 20)
        self.assertEqual([(e[0], e[4]) for e in ev], [("target", False)])   # 2.75 s < 5 s

    def test_ship_that_flies_into_the_path_is_hit(self):
        # at fire time the ship is 337u off the torpedo's line — the old one-shot ray missed it
        sim = ss.SecondarySim()
        _torpedo(sim)
        ev = _run(sim, lambda t: [("crosser", 1, (700.0, -337.5 + 50.0 * t, 0.0),
                                   (0.0, 50.0, 0.0), 15.0)], 20)
        self.assertEqual([(e[0], e[2]) for e in ev], [("target", "crosser")])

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
        self.assertEqual([e[0] for e in ev], ["target"])

    def test_remove(self):
        sim = ss.SecondarySim()
        _torpedo(sim, nid=5)
        sim.remove(5)
        sim.remove(5)
        self.assertEqual(len(sim), 0)


class HomingTest(unittest.TestCase):
    TARGET = (0.0, 800.0, 0.0)          # 90° off the launch heading

    def _missile(self, turn):
        sim = ss.SecondarySim()
        sim.add(6, (0, 0, 0), (325.0, 0.0, 0.0), life=6.0, arming=0.0, radius=8.0, team=0,
                target="victim", turn=turn)
        return sim

    def _targets(self, t):
        return [("victim", 1, self.TARGET, (0, 0, 0), 15.0)]

    def test_turn_toward_is_capped(self):
        out = ss.turn_toward((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), 0.5)
        self.assertAlmostEqual(math.acos(out[0]), 0.5, places=9)
        self.assertAlmostEqual(math.sqrt(sum(v * v for v in out)), 1.0, places=9)
        self.assertEqual(ss.turn_toward((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), 2.0), (0.0, 1.0, 0.0))

    def test_tracking_missile_homes_onto_an_off_axis_target(self):
        sim = self._missile(turn=0.06)                          # tracking_missile rotationRate
        ev = _run(sim, self._targets, 7, locate=lambda k: self.TARGET)
        self.assertEqual([(e[0], e[2]) for e in ev], [("target", "victim")])

    def test_without_turn_it_flies_dumbfire(self):
        sim = self._missile(turn=0.0)
        ev = _run(sim, self._targets, 7, locate=lambda k: self.TARGET)
        self.assertEqual([e[0] for e in ev], ["expire"])

    def test_lost_target_flies_straight(self):
        sim = self._missile(turn=0.06)
        ev = _run(sim, self._targets, 7, locate=lambda k: None)
        self.assertEqual([e[0] for e in ev], ["expire"])

    def test_steered_flag_and_constant_speed(self):
        sim = self._missile(turn=0.06)
        sim.step(DT, self._targets(DT), locate=lambda k: self.TARGET)
        shot = sim.shots[6]
        self.assertTrue(shot.steered)
        self.assertAlmostEqual(math.sqrt(sum(v * v for v in shot.vel)), 325.0, places=6)
        self.assertGreater(shot.vel[1], 0.0)


class BlastTest(unittest.TestCase):
    def test_falloff_and_team(self):
        targets = [("far", 1, (0.0, 0.0, 600.0)),
                   ("edge", 1, (0.0, 499.0, 0.0)),
                   ("near", 1, (100.0, 0.0, 0.0)),
                   ("outside", 1, (0.0, 500.0, 0.0)),        # d == R -> no damage
                   ("friend", 0, (10.0, 0.0, 0.0))]
        got = ss.blast_victims((0.0, 0.0, 0.0), 500.0, 0, targets)
        self.assertEqual([k for k, _ in got], ["near", "edge"])
        self.assertAlmostEqual(got[0][1], 0.8)
        self.assertAlmostEqual(got[1][1], 0.002)


if __name__ == "__main__":
    unittest.main()
