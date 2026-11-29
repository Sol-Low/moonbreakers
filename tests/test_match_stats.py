"""Unit tests for match_stats.py — run with:  python3 -m unittest discover -s tests -t ."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import match_stats as ms  # noqa: E402


class CreditTest(unittest.TestCase):
    def test_last_damager_kills_previous_assists(self):
        log = ms.DamageLog()
        log.hit("victim", "alice", 100.0)
        log.hit("victim", "bob", 105.0)
        log.hit("victim", "carol", 110.0)
        self.assertEqual(log.credit("victim", 111.0), ("carol", "bob"))

    def test_repeat_damage_refreshes_the_timestamp(self):
        log = ms.DamageLog()
        log.hit("victim", "alice", 100.0)
        log.hit("victim", "bob", 105.0)
        log.hit("victim", "alice", 108.0)
        self.assertEqual(log.credit("victim", 109.0), ("alice", "bob"))

    def test_window_expires_old_damage(self):
        log = ms.DamageLog(window=30.0)
        log.hit("victim", "alice", 100.0)
        log.hit("victim", "bob", 125.0)
        self.assertEqual(log.credit("victim", 131.0), ("bob", None))   # alice 31 s ago

    def test_turret_finish_still_credits_the_last_player(self):
        log = ms.DamageLog()
        log.hit("victim", "alice", 100.0)
        self.assertEqual(log.credit("victim", 120.0), ("alice", None))

    def test_no_damage_no_credit_and_log_cleared(self):
        log = ms.DamageLog()
        self.assertEqual(log.credit("victim", 5.0), (None, None))
        log.hit("victim", "alice", 1.0)
        log.credit("victim", 2.0)
        self.assertEqual(log.credit("victim", 3.0), (None, None))      # respawn starts clean

    def test_forget_a_leaver(self):
        log = ms.DamageLog()
        log.hit("victim", "leaver", 1.0)
        log.hit("leaver", "victim", 1.0)
        log.forget("leaver")
        self.assertEqual(log.credit("victim", 2.0), (None, None))
        self.assertNotIn("leaver", log.hits)


class StatsBlockTest(unittest.TestCase):
    def test_slot_order_matches_the_player_wire(self):
        block = ms.stats_block({"kills": 3, "assists": 2, "carrier_kills": 1, "turret_kills": 4,
                                "torpedo_kills": 5, "torpedo_hits": 6, "flag_pickups": 7,
                                "flag_kills": 8, "flag_retrievals": 9, "flag_returns": 10,
                                "flag_caps": 11, "deaths": 99})
        self.assertEqual(block, [3, 2, 1, 4, 5, 6, 0, 7, 8, 9, 10, 11])

    def test_empty(self):
        self.assertEqual(ms.stats_block({}), [0] * 12)


class RowsTest(unittest.TestCase):
    def test_order_and_columns(self):
        players = [("zed", 1, {"kills": 1}, 25),
                   ("amy", 0, {"kills": 2, "deaths": 1, "assists": 3, "turret_kills": 1}, 200),
                   ("bo", 0, {}, 200),
                   ("cy", 1, {"kills": 4}, 100)]
        rows = ms.scoreboard_rows(players, ctf=False)
        self.assertEqual([r.split()[0] for r in rows], ["amy", "bo", "cy", "zed"])
        self.assertIn("K  2  D  1  A  3", rows[0])
        self.assertIn("turrets 1", rows[0])
        self.assertTrue(rows[0].startswith("amy              GOV    200"))

    def test_ctf_columns(self):
        rows = ms.scoreboard_rows([("amy", 1, {"flag_caps": 2, "flag_returns": 1}, 450)], ctf=True)
        self.assertIn("PIR", rows[0])
        self.assertIn("caps 2  returns 1", rows[0])


class SearchAndDestroyTest(unittest.TestCase):
    def test_team_kills_sums_each_team(self):
        players = [(0, {"kills": 3}), (1, {"kills": 2}), (0, {"kills": 4, "deaths": 9}), (1, {})]
        self.assertEqual(ms.team_kills(players), {0: 7, 1: 2})

    def test_leader(self):
        self.assertEqual(ms.leader({0: 2, 1: 1}), 0)
        self.assertEqual(ms.leader({0: 0, 1: 5}), 1)
        self.assertIsNone(ms.leader({0: 3, 1: 3}))

    def test_kill_limit_needs_a_leader_at_the_limit(self):
        self.assertFalse(ms.kill_limit_reached({0: 69, 1: 10}))
        self.assertTrue(ms.kill_limit_reached({0: 70, 1: 10}))
        self.assertFalse(ms.kill_limit_reached({0: 5, 1: 5}, limit=5))   # tied: play on
        self.assertTrue(ms.kill_limit_reached({0: 4, 1: 6}, limit=5))

    def test_timeout_winner(self):
        import random
        self.assertEqual(ms.timeout_winner({0: 1, 1: 4}, random.Random(1)), 1)
        picks = {ms.timeout_winner({0: 2, 1: 2}, random.Random(s)) for s in range(20)}
        self.assertEqual(picks, {0, 1})

class BountyTest(unittest.TestCase):
    SPEC = {"xpBase": 100.0, "highValueTargetList": [
        {"xpThreshold": 5.0, "xpBonus": 0.0, "xpBounty": 2.5},
        {"xpThreshold": 8.0, "xpBonus": 0.0, "xpBounty": 5.0},
        {"xpThreshold": 15.0, "xpBonus": 0.0, "xpBounty": 10.0}]}

    def test_below_the_first_tier_pays_nothing(self):
        self.assertEqual(ms.bounty(self.SPEC, 499), 0)

    def test_guide_tiers(self):
        self.assertEqual([ms.bounty(self.SPEC, s) for s in (500, 800, 1500, 9000)],
                         [250, 500, 1000, 1000])

    def test_spec_without_tiers(self):
        self.assertEqual(ms.bounty({"xpBase": 100.0}, 5000), 0)


if __name__ == "__main__":
    unittest.main()
