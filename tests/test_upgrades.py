"""Unit tests for upgrades.py — run with:  python3 -m unittest discover -s tests -t ."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import upgrades as up  # noqa: E402

ENG, BOOST, SHIELD, TANK, PUMP, MAG, REGEN, MISS, TORP, BEAM = (
    0x001, 0x002, 0x004, 0x008, 0x010, 0x020, 0x040, 0x080, 0x100, 0x200)


class CategoriesTest(unittest.TestCase):
    def test_ship_mask(self):
        self.assertEqual(up.ship_mask(["Common", "Magazine", "MissileFuel"]),
                         ENG | BOOST | SHIELD | TANK | PUMP | REGEN | MAG | MISS)
        self.assertEqual(up.ship_mask(["common", "LaserDistance", "missilefuel"]),
                         up.COMMON | BEAM | MISS)
        self.assertEqual(up.ship_mask(["Common", "Magazine", "TorpedoFuel"]) & TORP, TORP)
        self.assertEqual(up.ship_mask(["nonsense", None]), 0)

    def test_table_matches_client(self):
        self.assertEqual([u[3] for u in up.UPGRADES][:8],
                         ["Engine", "Boost Speed", "Fuel Tank", "Fuel Pump", "Shielding",
                          "Shield Regenerator", "Magazine", "Missile Fuel"])   # the panel rows
        self.assertEqual(sorted(up.CONFIG_INDEX.values()), list(range(10)))


class NamesTest(unittest.TestCase):
    def test_items(self):
        self.assertEqual(up.item_name(3), "SHIPUPGRADE_3")
        self.assertEqual(up.item_level("SHIPUPGRADE_5"), 5)
        self.assertIsNone(up.item_level("SHIPUPGRADE_6"))
        self.assertIsNone(up.item_level("LT_FTR_1"))

    def test_parse_annotation(self):
        self.assertEqual(up.parse_annotation("LT_FTR_1_SHIELDREGEN_3"), ("LT_FTR_1", REGEN, 3))
        self.assertEqual(up.parse_annotation("LT_FTR_1_SHIELD_3"), ("LT_FTR_1", SHIELD, 3))
        self.assertEqual(up.parse_annotation("MED_FTR_3_GOV_Laserbeam_5"), ("MED_FTR_3_GOV", BEAM, 5))
        self.assertEqual(up.parse_annotation("BMR_1_TORPFUEL_1"), ("BMR_1", TORP, 1))
        for bad in ("", "LT_FTR_1_ENG_6", "LT_FTR_1_WINGS_2", "_ENG_1", None):
            self.assertIsNone(up.parse_annotation(bad), bad)

    def test_roundtrip(self):
        for bit, _, _, _ in up.UPGRADES:
            for level in range(1, 6):
                text = up.annotation("HVY_FTR_2_PIR", bit, level)
                self.assertEqual(up.parse_annotation(text), ("HVY_FTR_2_PIR", bit, level))


class StatsTest(unittest.TestCase):
    def test_screenshot_mamba(self):
        owned = ["LT_FTR_1_ENG_1", "LT_FTR_1_ENG_2", "LT_FTR_1_ENG_3",
                 "LT_FTR_1_SHIELDREGEN_1", "LT_FTR_1_SHIELDREGEN_2", "LT_FTR_1_SHIELDREGEN_3",
                 "LT_FTR_1_MAG_1", "LT_FTR_2_ENG_1"]
        mask = up.ship_mask(["common", "Magazine", "missilefuel"])
        m = up.multipliers(up.owned_levels(owned, "LT_FTR_1_GOV"), mask)
        cfg = up.apply_config([100.0, 2.5, 500.0, 25.0, 1.0, 1.0, 5.0, 1.0, 1.0, 1.0], m)
        self.assertAlmostEqual(cfg[0], 105.0)             # Max Speed 105.0
        self.assertAlmostEqual(cfg[6], 5.25)              # Shield Regen 5.25
        self.assertAlmostEqual(16.67 * cfg[5], 16.8367)   # Fire Rate 16.83
        self.assertEqual(cfg[1:5], [2.5, 500.0, 25.0, 1.0])

    def test_full_upgrade_and_missing_category(self):
        owned = [up.annotation("BMR_1", BEAM, lv) for lv in range(1, 6)] + \
                [up.annotation("BMR_1", TORP, lv) for lv in range(1, 6)]
        m = up.multipliers(up.owned_levels(owned, "BMR_1_PIR"),
                           up.ship_mask(["Common", "Magazine", "TorpedoFuel"]))
        self.assertAlmostEqual(m[TORP], 1.12)
        self.assertEqual(m[BEAM], 1.0)                    # bombers have no beam upgrade

    def test_aliases(self):
        self.assertEqual(up.ship_aliases("LT_FTR_1_GOV"), {"LT_FTR_1_GOV", "LT_FTR_1"})
        self.assertEqual(up.owned_levels(["LT_FTR_1_GOV_MAG_2"], "LT_FTR_1_GOV"), {MAG: {2}})
        self.assertEqual(up.owned_levels(["LT_FTR_1_GOV_MAG_2"], "LT_FTR_1_PIR"), {})


class PurchaseTest(unittest.TestCase):
    def test_in_order(self):
        self.assertEqual(up.check_purchase([], "LT_FTR_1_ENG_1"), ("LT_FTR_1", ENG, 1))
        with self.assertRaises(up.PurchaseError):
            up.check_purchase([], "LT_FTR_1_ENG_2")
        self.assertEqual(up.check_purchase(["LT_FTR_1_ENG_1"], "LT_FTR_1_ENG_2")[2], 2)

    def test_owned_bad_and_category(self):
        with self.assertRaises(up.PurchaseError):
            up.check_purchase(["LT_FTR_1_ENG_1"], "LT_FTR_1_ENG_1")
        with self.assertRaises(up.PurchaseError):
            up.check_purchase([], "LT_FTR_1")
        with self.assertRaises(up.PurchaseError):
            up.check_purchase([], "LT_FTR_1_TORPFUEL_1", mask=up.ship_mask(["common"]))

    def test_price(self):
        self.assertEqual(up.price(5), 15000)
        self.assertEqual(up.price(1, prices=(7, 8, 9, 10, 11)), 7)


if __name__ == "__main__":
    unittest.main()
