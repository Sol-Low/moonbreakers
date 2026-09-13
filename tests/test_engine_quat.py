"""Unit tests for engine_quat.py — run with:  python3 -m unittest discover -s tests -t ."""
import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import engine_quat as eq  # noqa: E402


def client_forward(q):
    """Literal transcription of FUN_007a62c0 (q[0..3]) followed by FUN_0042cf00 (negate)."""
    c = q[0] * 2.0
    t = q[2] * 2.0
    r2 = t * q[1] + c * q[3]
    r1 = 1.0 - (c * q[0] + t * q[2])
    r0 = c * q[1] - t * q[3]
    return (-r0, -r1, -r2)


def rand_unit(rng):
    while True:
        v = tuple(rng.uniform(-1, 1) for _ in range(3))
        n = math.sqrt(sum(c * c for c in v))
        if 0.1 < n <= 1.0:
            return tuple(c / n for c in v)


def rand_quat(rng):
    q = tuple(rng.gauss(0, 1) for _ in range(4))
    n = math.sqrt(sum(c * c for c in q))
    return tuple(c / n for c in q)


class ForwardTest(unittest.TestCase):
    def test_matches_the_client_code(self):
        rng = random.Random(7)
        for _ in range(200):
            q = rand_quat(rng)
            for a, b in zip(eq.forward(q), client_forward(q)):
                self.assertAlmostEqual(a, b, places=12)

    def test_identity_nose_is_minus_y(self):
        self.assertEqual(eq.forward(eq.IDENTITY), (-0.0, -1.0, -0.0))


class RetargetTest(unittest.TestCase):
    def test_facing_points_the_nose(self):
        rng = random.Random(11)
        for _ in range(200):
            d = rand_unit(rng)
            q = eq.facing(d)
            self.assertAlmostEqual(math.sqrt(sum(c * c for c in q)), 1.0, places=9)
            for a, b in zip(eq.forward(q), d):
                self.assertAlmostEqual(a, b, places=9)

    def test_retarget_from_an_arbitrary_launch_orientation(self):
        rng = random.Random(3)
        for _ in range(200):
            q0 = rand_quat(rng)
            f1 = rand_unit(rng)
            q1 = eq.retarget(q0, eq.forward(q0), f1)
            for a, b in zip(eq.forward(q1), f1):
                self.assertAlmostEqual(a, b, places=9)

    def test_opposite_and_same_direction(self):
        q = eq.facing((0.0, 1.0, 0.0))                   # exactly 180° from the identity nose
        for a, b in zip(eq.forward(q), (0.0, 1.0, 0.0)):
            self.assertAlmostEqual(a, b, places=9)
        self.assertEqual(eq.retarget(eq.IDENTITY, (0.0, -1.0, 0.0), (0.0, -1.0, 0.0)), eq.IDENTITY)


if __name__ == "__main__":
    unittest.main()
