"""Unit tests for lobby_vote.py — run with:  python3 -m unittest discover -s tests -t ."""
import json
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import lobby_vote as lv  # noqa: E402

CA, CTF = lv.MODE_CARRIER_ASSAULT, lv.MODE_CAPTURE_THE_FLAG


class NeededTest(unittest.TestCase):
    def test_retail_threshold(self):
        # FUN_00495800: all players below 3, else half rounded up (7 players -> 4, as in the lobby)
        self.assertEqual([lv.needed(n) for n in range(9)], [0, 1, 2, 2, 2, 3, 3, 4, 4])


class StartTest(unittest.TestCase):
    def test_ready_share_must_exceed_059(self):
        self.assertTrue(lv.should_start(1, 1, 0.0, 100.0))
        self.assertFalse(lv.should_start(1, 2, 0.0, 100.0))     # 0.5
        self.assertTrue(lv.should_start(2, 3, 0.0, 100.0))      # 0.67
        self.assertFalse(lv.should_start(0, 0, 200.0, 100.0))   # nobody here

    def test_timer_starts_regardless_of_ready(self):
        self.assertTrue(lv.should_start(0, 4, 100.0, 100.0))


class VetoTest(unittest.TestCase):
    def vote(self, modes=(CA, CTF), levels=3, mode=CA, level=0):
        return lv.LobbyVote(modes, levels, mode, level, rng=random.Random(7))

    def test_single_player_veto_rerolls_immediately(self):
        v = self.vote()
        changes = v.veto("alice", lv.VETO_MODE, {"alice"})
        self.assertEqual(changes, [(lv.VETO_MODE, CA, CTF)])
        self.assertEqual(v.mode, CTF)
        self.assertEqual(v.counts(), (0, 0))

    def test_count_below_threshold_holds(self):
        v = self.vote()
        people = {"a", "b", "c", "d"}                             # needed 2
        self.assertEqual(v.veto("a", lv.VETO_LEVEL, people), [])
        self.assertEqual(v.counts(), (0, 1))
        self.assertEqual(v.veto("a", lv.VETO_LEVEL, people), [])  # a second click is still one veto
        changes = v.veto("b", lv.VETO_LEVEL, people)
        self.assertEqual(len(changes), 1)
        kind, old, new = changes[0]
        self.assertEqual((kind, old), (lv.VETO_LEVEL, 0))
        self.assertNotEqual(new, 0)
        self.assertEqual(v.counts(), (0, 0))

    def test_leaver_vetoes_are_dropped(self):
        v = self.vote()
        v.veto("a", lv.VETO_MODE, {"a", "b", "c"})
        self.assertEqual(v.tally({"b", "c"}), [])
        self.assertEqual(v.counts(), (0, 0))

    def test_outsider_cannot_veto(self):
        v = self.vote()
        self.assertEqual(v.veto("ghost", lv.VETO_MODE, {"a", "b"}), [])
        self.assertEqual(v.counts(), (0, 0))

    def test_reroll_always_differs(self):
        v = self.vote(levels=3)
        for _ in range(50):
            old_mode, old_level = v.mode, v.level
            v.reroll_mode()
            v.reroll_level()
            self.assertNotEqual(v.mode, old_mode)
            self.assertNotEqual(v.level, old_level)

    def test_single_mode_server_keeps_its_mode(self):
        v = self.vote(modes=(CTF,), mode=CTF)
        self.assertEqual(v.veto("a", lv.VETO_MODE, {"a"}), [(lv.VETO_MODE, CTF, CTF)])
        self.assertEqual(v.mode, CTF)

    def test_rotate_clears_vetoes(self):
        v = self.vote()
        v.veto("a", lv.VETO_LEVEL, {"a", "b", "c"})
        v.rotate()
        self.assertEqual(v.counts(), (0, 0))
        self.assertEqual(v.wire_level(), v.level + 1)


class LevelsTest(unittest.TestCase):
    def test_load_levels_in_client_order(self):
        with tempfile.TemporaryDirectory() as root:
            d = os.path.join(root, "levels")
            os.makedirs(d)
            specs = {"broken-moon": ("!LOC0225:<Broken Moon>.\n", "starcube3"),
                     "rock-field": ("!LOC0226:<Rock Field>.\n", "starcube4")}
            for key, (name, sky) in specs.items():
                with open(os.path.join(d, key + ".json"), "w") as f:
                    json.dump({"name": name, "texture": f"/roids/{key}.png",
                               "skybox": f"/roids/specs/skyboxes/{sky}.json", "factory": key}, f)
            with open(os.path.join(d, "levels.json"), "w") as f:
                json.dump(["/roids/specs/levels/broken-moon.json",
                           "/roids/specs/levels/rock-field.json"], f)
            levels = lv.load_levels(root)
        self.assertEqual([(l["key"], l["name"], l["skybox"]) for l in levels],
                         [("broken-moon", "Broken Moon", "starcube3"),
                          ("rock-field", "Rock Field", "starcube4")])
        self.assertEqual(lv.level_index(levels, "Rock Field"), 1)
        self.assertEqual(lv.level_index(levels, "nowhere", default=0), 0)


if __name__ == "__main__":
    unittest.main()
