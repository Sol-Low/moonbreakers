"""Tests for mbadmin.py + mblauncher/admin_client.py (s72) against the /api/v1 handlers served
in-process (in-memory Store) and a fake gs_stub control port that records every proxied call."""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
import admin_api  # noqa: E402
import admin_http  # noqa: E402
import mbadmin  # noqa: E402
import mbdata  # noqa: E402
from admin_http import Router  # noqa: E402
from mblauncher import admin_client  # noqa: E402
from tests.test_mbdata import FakeClock  # noqa: E402

TOKEN = "cli-test-token"
REGIONS = [{"name": "Carrier Assault", "mode": 0, "port": 29990},
           {"name": "Search and Destroy", "mode": 1, "port": 29993},
           {"name": "Capture the Flag", "mode": 2, "port": 29992}]
STATE = {"phase": "Match", "match_over": False, "mode_name": "Carrier Assault", "level_name": "Rock Field",
         "clock": {"elapsed": 65.0, "remaining": 835.0, "limit": 900}, "lobby_remaining": None,
         "next": {"mode_name": "Capture the Flag", "level_name": "Broadsides", "vetoes": [0, 0]},
         "scores": {"0": 30000000.0, "1": 15000000.0},
         "carriers": [{"team": 0, "hp": 30000000, "max_hp": 30000000}, {"team": 1, "hp": 15000000, "max_hp": 30000000}],
         "turrets": {"alive": 40, "total": 40}, "flags": [], "match_id": 9, "overrides": {},
         "players": [{"slot": 0, "name": "Sol", "player_id": 1, "team": 0, "deployed": True, "in_match": True,
                      "hp": 80.0, "max_hp": 100.0, "stats": {"kills": 2}, "ship": "LT_FTR_1_GOV", "dummy": False}]}


class Fake:
    def __init__(self):
        self.calls = []
        r = Router()

        def any_call(req):
            self.calls.append((req.method, "/" + req.params["rest"], req.body))
            rest = req.params["rest"]
            if rest == "state":
                return STATE
            if rest == "match/end":
                return {"winner": req.body.get("team"), "scores": {"0": 1, "1": 0}}
            if rest == "config" and req.method == "PUT":
                return {"changed": {k: {"old": 1, "new": v, "applied": k != "TARGET_DUMMIES",
                                        "restart_required": k == "TARGET_DUMMIES"} for k, v in req.body.items()},
                        "restart_required": []}
            if rest == "dummies" and req.method == "POST":
                return {"added": [{"name": "Target 6 (orbit)", "slot": 46, "team": 1}], "dummies": 7}
            if rest == "broadcast":
                return {"sent": 1, "text": "[server] " + req.body.get("text", "")}
            if rest.startswith("players/") and rest.endswith("/stats"):
                return {"name": "Sol", "stats": req.body}
            if rest == "restart":
                return {"restarting": True, "pid": 4242, "overrides": {"MATCH_SECS": 60}}
            return {"ok": True, **req.body}                 # echo, e.g. match/clock -> remaining
        for method in ("GET", "POST", "PUT", "DELETE"):
            r.add(method, "/{rest:path}", any_call)
        self.srv = admin_http.start_server("127.0.0.1", 0, r, TOKEN, all_admin=True)
        self.port = self.srv.server_address[1]


class Cli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fake = Fake()
        os.makedirs(os.path.join(cls.tmp.name, "status"))
        with open(os.path.join(cls.tmp.name, "status", "gs_29990.json"), "w") as fh:
            json.dump({"phase": "Match", "mode_name": "Carrier Assault", "level": "Rock Field",
                       "players": ["Sol"], "player_ids": [1], "control_port": cls.fake.port,
                       "updated": time.time() + 3600}, fh)
        cls.store = mbdata.Store(":memory:", clock=FakeClock(), starting={"CR": 100, "H3": 0})
        cls.p = cls.store.player_for_steam("76561198000000001")
        ctx = admin_api.ApiContext(cls.store, cls.tmp.name, REGIONS, token=TOKEN,
                                   launcher_info=lambda: {"name": "CLI server", "players_online": 1})
        cls.srv = admin_http.start_server("127.0.0.1", 0, admin_api.build_router(ctx), TOKEN, all_admin=False,
                                          prefix="/api/v1")
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        for s in (cls.srv, cls.fake.srv):
            s.shutdown()
            s.server_close()
        cls.store.close()
        cls.tmp.cleanup()

    def run_cli(self, *args, token=TOKEN):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--server", self.url] + (["--token", token] if token else []) + list(args)
        # a real server running from this checkout leaves admin.token at the repo root; keep it out
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(mbadmin, "find_token", return_value=None):
            code = mbadmin.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_status_and_state(self):
        code, out, _ = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("CLI server", out)
        self.assertRegex(out, r"ca\s+Carrier Assault\s+29990\s+yes\s+Match")
        code, out, _ = self.run_cli("state", "ca")
        self.assertIn("1:05 elapsed, 13:55 left", out)
        self.assertIn("pirates 50%", out)
        self.assertRegex(out, r"0\s+Sol\s+1\s+gov\s+flying\s+80/100\s+2/0/0")

    def test_players_json_and_grant(self):
        code, out, _ = self.run_cli("--json", "players")
        self.assertEqual(json.loads(out)[0]["online"], "ca")
        code, out, _ = self.run_cli("grant", str(self.p.id), "cr", "25")
        self.assertEqual((code, out.strip()), (0, f"player {self.p.id}: CR 125  H3 0"))
        code, out, _ = self.run_cli("give-item", str(self.p.id), "LT_FTR_1_ENG_2")
        self.assertIn("LT_FTR_1_ENG_1, LT_FTR_1_ENG_2", out)
        code, out, _ = self.run_cli("player", str(self.p.id))
        self.assertIn("CR 125", out)

    def test_errors_exit_nonzero(self):
        code, _, err = self.run_cli("grant", str(self.p.id), "CR", "5", token=None)
        self.assertEqual(code, 1)
        self.assertIn("HTTP 401", err)
        self.assertIn("no admin token", err)
        code, _, err = self.run_cli("player", "999")
        self.assertEqual(code, 1)
        code, _, err = self.run_cli("--server", "http://127.0.0.1:9", "status")
        self.assertEqual(code, 2)
        self.assertIn("can't reach", err)

    def test_live_commands_are_proxied(self):
        self.fake.calls.clear()
        self.assertEqual(self.run_cli("match", "ca", "end", "--team", "pirates")[0], 0)
        self.assertEqual(self.run_cli("config", "ca", "set", "MATCH_SECS", "60", "TARGET_DUMMIES", "0")[0], 0)
        self.assertEqual(self.run_cli("pstats", "ca", "0", "kills=5", "deaths=1")[0], 0)
        code, out, _ = self.run_cli("dummies", "ca", "add", "1", "--pattern", "orbit", "--team", "pir")
        self.assertIn("Target 6 (orbit) (slot 46, pirates)", out)
        self.assertEqual(self.run_cli("say", "ca", "hello", "there")[0], 0)
        self.assertEqual(self.run_cli("match", "ca", "clock", "90")[0], 0)
        code, out, _ = self.run_cli("restart", "ca")
        self.assertIn("pid 4242", out)
        self.assertEqual(self.fake.calls[:6], [
            ("POST", "/match/end", {"team": 1}),
            ("PUT", "/config", {"MATCH_SECS": "60", "TARGET_DUMMIES": "0"}),
            ("POST", "/players/0/stats", {"kills": "5", "deaths": "1"}),
            ("POST", "/dummies", {"count": 1, "team": 1, "pattern": "orbit"}),
            ("POST", "/broadcast", {"text": "hello there", "team": None}),
            ("POST", "/match/clock", {"remaining": 90.0, "sync_hud": False})])

    def test_bad_team_and_usage(self):
        code, _, err = self.run_cli("match", "ca", "end", "--team", "aliens")
        self.assertEqual(code, 1)
        self.assertIn("team must be", err)
        with self.assertRaises(SystemExit):
            self.run_cli("config", "ca", "set", "MATCH_SECS")


class TokenLookup(unittest.TestCase):
    def test_env_then_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(admin_client.find_token(d, env={"MB_ADMIN_TOKEN": "e"}), "e")
            with open(os.path.join(d, "admin.token"), "w") as fh:
                fh.write("from-file\n")
            self.assertEqual(admin_client.find_token(d, env={}), "from-file")
            self.assertEqual(admin_client.AdminClient("10.0.0.5:8080").base, "http://10.0.0.5:8080/api/v1")


if __name__ == "__main__":
    unittest.main()
