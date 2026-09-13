"""Unit tests for gs_admin.py (s72 gs_stub control API) against a fake gs_stub module — the full
control server needs the game specs, so the live handlers are exercised by the GUI test instead."""
import json
import os
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import gs_admin  # noqa: E402
from admin_http import ApiError  # noqa: E402

LEVELS = [{"key": "broken-moon", "name": "Broken Moon"}, {"key": "rock-field", "name": "Rock Field"}]


def fake_gs():
    logs = []
    return types.SimpleNamespace(MATCH_SECS=900.0, LOBBY_SECS=120.0, REMATCH=True,
                                 SAD_KILL_LIMIT=70, TARGET_DUMMIES=True, TURRET_PROJECTILES=True,
                                 LEVELS=LEVELS, logs=logs, log=logs.append)


class ConfigRegistry(unittest.TestCase):
    def setUp(self):
        gs_admin._defaults.clear()
        gs_admin._overrides.clear()
        self.gs = fake_gs()

    def test_live_setting_applies_and_reverts(self):
        ch = gs_admin.set_setting(self.gs, "MATCH_SECS", "60")
        self.assertEqual((ch["old"], ch["new"], ch["applied"], ch["restart_required"]),
                         (900.0, 60.0, True, False))
        self.assertEqual(self.gs.MATCH_SECS, 60.0)
        self.assertEqual(gs_admin._overrides, {"MATCH_SECS": 60.0})
        gs_admin.set_setting(self.gs, "REMATCH", "off")
        self.assertIs(self.gs.REMATCH, False)
        gs_admin.revert_setting(self.gs, "MATCH_SECS")
        self.assertEqual(self.gs.MATCH_SECS, 900.0)
        self.assertEqual(gs_admin._overrides, {"REMATCH": False})
        gs_admin.set_setting(self.gs, "REMATCH", True)                  # back to default -> no override
        self.assertEqual(gs_admin._overrides, {})

    def test_boot_only_setting_waits_for_restart(self):
        ch = gs_admin.set_setting(self.gs, "TARGET_DUMMIES", False)
        self.assertEqual((ch["applied"], ch["restart_required"]), (False, True))
        self.assertIs(self.gs.TARGET_DUMMIES, True)                     # unchanged while running
        self.assertEqual(gs_admin._overrides, {"TARGET_DUMMIES": False})

    def test_validation(self):
        for name, value, status in (("MATCH_SECS", -1, 400), ("MATCH_SECS", "abc", 400),
                                    ("SAD_KILL_LIMIT", 1.5, 400), ("NOPE", 1, 404),
                                    ("CTF_CAPTURE_LIMIT", 10, 404)):     # not on this fake module
            with self.assertRaises(ApiError) as cm:
                gs_admin.set_setting(self.gs, name, value)
            self.assertEqual(cm.exception.status, status, name)
        self.assertEqual(gs_admin._overrides, {})

    def test_boot_overrides_roundtrip(self):
        gs_admin.set_setting(self.gs, "MATCH_SECS", 30)
        gs_admin.set_setting(self.gs, "TURRET_PROJECTILES", False)
        env = {gs_admin.OVERRIDES_ENV: json.dumps(gs_admin._overrides)}
        # "restart": a fresh module + registry state, then main() applies the carried overrides
        gs_admin._defaults.clear(); gs_admin._overrides.clear()
        gs2 = fake_gs()
        env[gs_admin.OVERRIDES_ENV] = json.dumps({**json.loads(env[gs_admin.OVERRIDES_ENV]),
                                                  "NOPE": 1, "SAD_KILL_LIMIT": "x"})
        applied = gs_admin.apply_boot_overrides(gs2, env)
        self.assertEqual(applied, {"MATCH_SECS": 30.0, "TURRET_PROJECTILES": False})
        self.assertEqual((gs2.MATCH_SECS, gs2.TURRET_PROJECTILES), (30.0, False))   # boot-only applied
        self.assertEqual(len(gs2.logs), 2)                                           # two ignored
        view = {r["name"]: r for r in gs_admin.config_view(gs2)["settings"]}
        self.assertEqual((view["MATCH_SECS"]["default"], view["MATCH_SECS"]["override"]), (900.0, 30.0))
        self.assertFalse(view["TURRET_PROJECTILES"]["live"])
        self.assertNotIn("CTF_CAPTURE_LIMIT", view)
        self.assertEqual(gs_admin.apply_boot_overrides(fake_gs(), {gs_admin.OVERRIDES_ENV: "{bad"}), {})


class Arguments(unittest.TestCase):
    def test_modes(self):
        m = gs_admin.mode_arg
        self.assertEqual([m("ctf"), m("Search and Destroy"), m(0), m("1"), m(None)], [2, 1, 0, 1, None])
        for bad in ("deathmatch", 7, "9"):
            with self.assertRaises(ApiError):
                m(bad)

    def test_levels(self):
        lv = gs_admin.level_arg
        self.assertEqual([lv(LEVELS, "rock-field"), lv(LEVELS, "broken moon"), lv(LEVELS, 1),
                          lv(LEVELS, None)], [1, 0, 1, None])
        for bad in ("broadsides", 2, "-1"):
            with self.assertRaises(ApiError):
                lv(LEVELS, bad)


class Kick(unittest.TestCase):
    def test_reason_goes_out_before_the_disconnect(self):
        events = []
        c = types.SimpleNamespace(name="P", slot=0,
                                  conn=types.SimpleNamespace(shutdown=lambda how: events.append("shutdown")))
        gs = types.SimpleNamespace(log=lambda m: None, _chat_notice=lambda players, text: events.append(text))
        gs_admin._kick(gs, c, "afk", delay=0.05)
        self.assertEqual(events, ["[server] kicked: afk"])                 # socket still open
        deadline = time.time() + 2
        while len(events) < 2 and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(events, ["[server] kicked: afk", "shutdown"])
        events.clear()
        gs_admin._kick(gs, c)                                               # no reason: at once
        self.assertEqual(events, ["shutdown"])


class Routes(unittest.TestCase):
    def test_every_route_registered(self):
        routes = {f"{m} {p}" for m, p, _ in gs_admin.ROUTER.patterns()}
        for r in ("GET /state", "POST /match/start", "POST /match/end", "POST /match/lobby",
                  "POST /match/next", "POST /match/clock", "POST /scores",
                  "POST /players/{slot:int}/hp", "POST /players/{slot:int}/kick",
                  "POST /players/by-id/{pid:int}/refresh", "POST /dummies", "DELETE /dummies",
                  "GET /config", "PUT /config", "POST /restart", "GET /log", "POST /broadcast"):
            self.assertIn(r, routes)
        _, params, _ = gs_admin.ROUTER.match("POST", "/players/by-id/7/refresh")
        self.assertEqual(params, {"pid": 7})


if __name__ == "__main__":
    unittest.main()
