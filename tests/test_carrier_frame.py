import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import carrier_frame as cf  # noqa: E402


def qrot(q, v):     # same formula as gs_stub._qrot
    x, y, z, w = q
    tx = 2.0*(y*v[2]-z*v[1]); ty = 2.0*(z*v[0]-x*v[2]); tz = 2.0*(x*v[1]-y*v[0])
    return (v[0]+w*tx+(y*tz-z*ty), v[1]+w*ty+(z*tx-x*tz), v[2]+w*tz+(x*ty-y*tx))


class FrameTest(unittest.TestCase):
    def close(self, a, b, tol=1e-6):
        for x, y in zip(a, b):
            self.assertAlmostEqual(x, y, delta=tol)

    def test_yaw_zero_is_a_plain_offset_bit_exact(self):
        f = cf.Frame((-2500.0, 0.0, 0.0))
        self.assertEqual(f.to_world((360.46, -711.82, 168.95)), (-2500.0 + 360.46, -711.82, 168.95))
        q = (0.00046, -0.00046, -0.70778, 0.70643)
        self.assertEqual(f.orient(q), q)
        self.assertEqual(f.rotate((0.0, 1.0, 0.0)), (0.0, 1.0, 0.0))

    def test_yaw_90_turns_local_y_to_world_minus_x(self):
        f = cf.Frame((100.0, 0.0, 0.0), 90.0)
        self.close(f.rotate((0.0, 1.0, 0.0)), (-1.0, 0.0, 0.0))
        self.close(f.to_world((10.0, 0.0, 5.0)), (100.0, 10.0, 5.0))

    def test_round_trip_and_quat_matches_rotation(self):
        for yaw in (75.0, -165.0, 180.0, 270.0):
            f = cf.Frame((-2500.0, 2500.0, 0.0), yaw)
            p = (250.0, 430.0, 280.0)
            self.close(f.to_local(f.to_world(p)), p)
            self.close(qrot(f.quat, p), f.rotate(p))
            local_q = (0.10603, 0.0, 0.0, 0.99436)           # a turret mount quat
            v = (0.0, 1.0, 0.3)
            self.close(qrot(f.orient(local_q), v), f.rotate(qrot(local_q, v)), tol=1e-4)  # captured quat ~unit

    def test_retail_tables(self):
        gov, pir = cf.retail_frames("broken-moon")
        self.assertEqual((gov.pos, gov.yaw), ((-2500.0, 2500.0, 0.0), 75.0))
        self.assertEqual((pir.pos, pir.yaw), ((2500.0, -2500.0, 0.0), -165.0))
        self.assertIsNone(cf.retail_frames("nowhere"))
        self.assertEqual(cf.default_frames(), [cf.Frame((-2500.0, 0.0, 0.0)), cf.Frame((2500.0, 0.0, 0.0))])


if __name__ == "__main__":
    unittest.main()
