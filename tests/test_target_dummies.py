"""Unit tests for target_dummies.py — run with:  python3 -m unittest discover -s tests -t ."""
import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import target_dummies as td  # noqa: E402

ANCHOR = (-1300.0, 0.0, 0.0)


def _dot(a, b):
    return sum(a[i] * b[i] for i in range(3))


class PoseTest(unittest.TestCase):
    def test_parked_holds_and_faces_its_carrier(self):
        for t in (0.0, 5.0, 99.0):
            pos, heading = td.pose("parked", ANCHOR, t, toward=(1.0, 0.0, 0.0))
            self.assertEqual(pos, ANCHOR)
            self.assertEqual(heading, (-1.0, 0.0, 0.0))

    def test_strafe_stays_in_the_lane_and_faces_its_motion(self):
        prev = None
        for i in range(200):
            t = i * 0.1
            pos, heading = td.pose("strafe", ANCHOR, t)
            self.assertAlmostEqual(pos[0], ANCHOR[0])
            self.assertAlmostEqual(pos[2], ANCHOR[2])
            self.assertLessEqual(abs(pos[1] - ANCHOR[1]), td.STRAFE_AMPLITUDE + 1e-9)
            self.assertAlmostEqual(math.sqrt(_dot(heading, heading)), 1.0)
            if prev is not None:
                moved = tuple(pos[k] - prev[k] for k in range(3))
                if abs(moved[1]) > 1.0:
                    self.assertGreater(_dot(moved, heading), 0.0)
            prev = pos

    def test_orbit_keeps_its_radius_and_flies_tangent(self):
        for i in range(48):
            pos, heading = td.pose("orbit", ANCHOR, i * 0.5)
            r = tuple(pos[k] - ANCHOR[k] for k in range(3))
            self.assertAlmostEqual(math.sqrt(_dot(r, r)), td.ORBIT_RADIUS, places=6)
            self.assertAlmostEqual(_dot(r, heading), 0.0, places=6)

    def test_mirrored_side_for_the_other_team(self):
        pos, _ = td.pose("strafe", ANCHOR, td.STRAFE_PERIOD / 4, toward=(-1.0, 0.0, 0.0))
        self.assertAlmostEqual(pos[1], -td.STRAFE_AMPLITUDE)

    def test_speeds(self):
        self.assertEqual(td.speed("parked"), 0.0)
        self.assertAlmostEqual(td.speed("strafe"), 350.0 * 2 * math.pi / 14.0)
        self.assertLess(td.speed("orbit"), td.speed("strafe"))


if __name__ == "__main__":
    unittest.main()
