"""Unit tests for weapon_damage.py (retail takeDamage bonus rule)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import weapon_damage as wd


class ShipHit(unittest.TestCase):
    def test_flat_weapon_ignores_health(self):
        self.assertEqual(wd.ship_hit(45.0, 5000.0), 45.0)

    def test_bonus_scales_with_remaining_health(self):
        self.assertEqual(wd.ship_hit(200.0, 5000.0, 0.35), 1750.0)

    def test_base_damage_is_the_floor(self):
        self.assertEqual(wd.ship_hit(200.0, 400.0, 0.35), 200.0)

    def test_dead_target_takes_base_damage(self):
        self.assertEqual(wd.ship_hit(200.0, -10.0, 0.35), 200.0)


class BurstDamage(unittest.TestCase):
    def test_flat_burst_sums(self):
        self.assertEqual(wd.burst_damage([(45.0, 0.0)] * 3, 1000.0), 135.0)

    def test_each_bullet_sees_the_health_left(self):
        # 0.5 × 1000 = 500, then 0.5 × 500 = 250
        self.assertEqual(wd.burst_damage([(100.0, 0.5)] * 2, 1000.0), 750.0)

    def test_scale_applies_per_bullet(self):
        # (0.5 × 1000) × 0.5 = 250, then (0.5 × 750) × 0.5 = 187.5
        self.assertEqual(wd.burst_damage([(100.0, 0.5)] * 2, 1000.0, scale=0.5), 437.5)

    def test_empty_burst(self):
        self.assertEqual(wd.burst_damage([], 1000.0), 0.0)


if __name__ == "__main__":
    unittest.main()
