"""Tests for admin_api.py (s72 /api/v1): handlers served in-process over an in-memory Store with a
fake gs_stub control port, plus one real ubernet_stub process for the dispatch / auth / logging
wiring.

    python3 -m unittest tests.test_admin_api -v
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
sys.path.insert(0, SRC)
import admin_api  # noqa: E402
import admin_http  # noqa: E402
import mbdata  # noqa: E402
from admin_http import Router  # noqa: E402
from tests.test_mbdata import FakeClock, TICKET_A  # noqa: E402

TOKEN = "api-test-token"
REGIONS = [{"name": "Carrier Assault", "mode": 0, "port": 19990},
           {"name": "Search and Destroy", "mode": 1, "port": 19993},
           {"name": "Capture the Flag", "mode": 2, "port": 19992}]


def call(port, method, path, body=None, token=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    rq = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    rq.add_header("Content-Type", "application/json")
    if token:
        rq.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        rq.add_header(k, v)
    try:
        with urllib.request.urlopen(rq, timeout=5) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        with e:
            return e.code, json.loads(e.read() or b"null")


class FakeControl:
    """A gs_stub control port: records calls, requires the token like gs_admin."""

    def __init__(self):
        self.calls = []
        r = Router()
        r.get("/state")(lambda req: {"phase": "Lobby", "players": []})
        r.get("/log")(lambda req: {"lines": ["x"] * int(req.arg("lines", 1, int))})

        def record(req):
            self.calls.append((req.method, req.path, req.body))
            return {"ok": True, "path": req.path}
        for method, pattern in (("POST", "/match/end"), ("POST", "/players/by-id/{pid:int}/refresh"),
                                ("DELETE", "/dummies")):
            r.add(method, pattern, record)
        self.srv = admin_http.start_server("127.0.0.1", 0, r, TOKEN, all_admin=True)
        self.port = self.srv.server_address[1]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class ApiInProcess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.control = FakeControl()
        os.makedirs(os.path.join(cls.tmp.name, "status"))
        now = time.time()
        cls.write_status(19990, {"port": 19990, "mode": 0, "phase": "Lobby", "players": ["Player1"],
                                 "player_ids": [1], "control_port": cls.control.port, "updated": now})
        cls.write_status(19993, {"port": 19993, "mode": 1, "control_port": 1, "updated": now - 60})
        cls.clock = FakeClock()
        cls.store = mbdata.Store(":memory:", clock=cls.clock, starting={"CR": 1000, "H3": 0})
        cls.a = cls.store.player_for_steam("76561198000000001")
        cls.b = cls.store.player_for_steam("76561198000000002")
        mid = cls.store.match_start("CA", "gs:19990", "rock-field")
        cls.clock.tick(300)
        cls.store.match_end(mid, 0, players=[
            {"player_id": cls.a.id, "team": 0, "kills": 5, "score": 700},
            {"player_id": cls.b.id, "team": 1, "kills": 2, "score": 200}],
            rewards=[{"player_id": cls.a.id, "currency": "CR", "delta": 700, "reason": "match_win"}],
            end_reason="timeout")
        cls.logs = []
        cls.ctx = admin_api.ApiContext(cls.store, cls.tmp.name, REGIONS, token=TOKEN,
                                       launcher_info=lambda: {"name": "Test server"},
                                       log=cls.logs.append)
        cls.srv = admin_http.start_server("127.0.0.1", 0, admin_api.build_router(cls.ctx), TOKEN,
                                          all_admin=False)
        cls.port = cls.srv.server_address[1]

    @classmethod
    def write_status(cls, port, data):
        with open(os.path.join(cls.tmp.name, "status", f"gs_{port}.json"), "w") as fh:
            json.dump(data, fh)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.control.close()
        cls.store.close()
        cls.tmp.cleanup()

    def get(self, path, token=None):
        return call(self.port, "GET", path, token=token)

    def post(self, path, body=None, token=TOKEN, method="POST"):
        return call(self.port, method, path, body if body is not None else {}, token=token)

    # -- monitoring + proxy -------------------------------------------------------------------
    def test_server_and_modes(self):
        st, info = self.get("/server")
        self.assertEqual((st, info["name"], info["api_version"], info["admin_enabled"]),
                         (200, "Test server", 1, True))
        st, body = self.get("/modes")
        modes = {m["key"]: m for m in body["modes"]}
        self.assertTrue(modes["ca"]["online"])
        self.assertEqual(modes["ca"]["control_port"], self.control.port)
        self.assertFalse(modes["sad"]["online"])          # stale status file
        self.assertFalse(modes["ctf"]["online"])          # no status file
        self.assertIn("GET /players", {r.replace(" [admin]", "") for r in self.get("/")[1]["routes"]})

    def test_proxy(self):
        self.assertEqual(self.get("/modes/ca/state"), (200, {"phase": "Lobby", "players": []}))
        self.assertEqual(self.get("/modes/19990/state")[0], 200)                     # by port
        self.assertEqual(self.get("/modes/sad/state")[0], 502)                       # offline
        self.assertEqual(self.get("/modes/nope/state")[0], 404)
        self.assertEqual(self.get("/modes/ca/log?lines=3")[0], 401)                  # admin read
        self.assertEqual(self.get("/modes/ca/log?lines=3", token=TOKEN), (200, {"lines": ["x"] * 3}))
        self.assertEqual(self.post("/modes/ca/match/end", {"team": 0}, token=None)[0], 401)
        st, body = self.post("/modes/ca/match/end", {"team": 0})
        self.assertEqual((st, body["path"]), (200, "/match/end"))
        self.assertIn(("POST", "/match/end", {"team": 0}), self.control.calls)
        self.assertEqual(self.post("/modes/ca/dummies", method="DELETE")[0], 200)
        self.assertEqual(self.post("/modes/ca/nope")[0], 404)                        # the gs 404

    # -- reads --------------------------------------------------------------------------------
    def test_player_reads(self):
        st, body = self.get("/players")
        rows = {p["id"]: p for p in body["players"]}
        self.assertEqual((rows[self.a.id]["online"], rows[self.b.id]["online"]), ("ca", None))
        self.assertEqual(rows[self.a.id]["stats"]["kills"], 5)
        st, d = self.get(f"/players/{self.a.id}")
        self.assertEqual((st, d["online"], len(d["recent_matches"])), (200, "ca", 1))
        self.assertEqual(self.get("/players/999")[0], 404)
        self.assertEqual(self.get(f"/players/{self.a.id}/ledger?limit=1")[1]["entries"][0]["reason"],
                         "match_win")
        self.assertIn("CustomizationData", self.get(f"/players/{self.a.id}/profile")[1])

    def test_analytics_reads(self):
        m = self.get("/matches?mode=ca")[1]["matches"][0]
        self.assertEqual((m["mode"], m["duration_s"], m["level"], m["end_reason"]),
                         ("CA", 300, "rock-field", "timeout"))
        self.assertEqual(self.get("/matches?mode=ctf")[1]["matches"], [])
        self.assertEqual(len(self.get(f"/matches/{m['id']}")[1]["players"]), 2)
        lb = self.get("/leaderboard?stat=kills&n=1")[1]
        self.assertEqual(lb["rows"], [{"rank": 1, "player_id": self.a.id, "name": "Player1", "value": 5}])
        self.assertIn("CR", self.get("/economy")[1]["wallets"])
        self.assertTrue(all(e["reason"] == "starting"
                            for e in self.get("/ledger?reason=starting")[1]["entries"]))
        self.assertEqual(self.get("/export")[0], 401)
        self.assertIn("item", self.get("/export", token=TOKEN)[1])

    # -- writes -------------------------------------------------------------------------------
    def test_edit_player_notifies_live_servers(self):
        p = self.store.player_for_steam("76561198000000003")
        self.store.new_session(p.id, "game", 3600)
        self.assertEqual(self.post(f"/players/{p.id}", {"display_name": "Zed"}, token=None)[0], 401)
        self.assertEqual(self.post(f"/players/{p.id}", {"display_name": "Zed"}, token="nope")[0], 401)
        self.assertEqual(self.post(f"/players/{p.id}", {})[0], 400)
        self.assertEqual(self.post(f"/players/{p.id}", {"display_name": "x" * 40})[0], 400)
        st, body = self.post(f"/players/{p.id}", {"display_name": "Zed", "notes": "tester"})
        self.assertEqual((st, body["player"]["display_name"], body["player"]["notes"]), (200, "Zed", "tester"))
        self.assertEqual(body["live"]["ca"]["path"], f"/players/by-id/{p.id}/refresh")
        st, body = self.post(f"/players/{p.id}", {"is_banned": True})
        self.assertEqual((body["sessions_revoked"], body["player"]["is_banned"]), (1, True))
        self.assertTrue(any("is_banned=True" in line for line in self.logs))
        self.assertEqual(self.post("/players/999", {"notes": "x"})[0], 404)

    def test_currency(self):
        pid = self.b.id
        self.assertEqual(self.post(f"/players/{pid}/currency", {"currency": "cr", "delta": 5})[1],
                         {"balances": {"CR": 1005, "H3": 0}})
        self.assertEqual(self.post(f"/players/{pid}/currency", {"currency": "H3", "set": 42})[1]["balances"]["H3"], 42)
        self.assertEqual(self.post(f"/players/{pid}/currency", {"currency": "CR"})[0], 400)
        self.assertEqual(self.post(f"/players/{pid}/currency", {"currency": "CR", "set": 1, "delta": 1})[0], 400)
        self.assertEqual(self.post(f"/players/{pid}/currency", {"currency": "CR", "delta": -99999})[0], 400)
        self.assertEqual(self.post(f"/players/{pid}/currency", {"currency": "XX", "delta": 1})[0], 400)

    def test_items_follow_upgrade_chains(self):
        p = self.store.player_for_steam("76561198000000004")
        st, body = self.post(f"/players/{p.id}/items", {"annotation": "LT_FTR_1_ENG_3"})
        self.assertEqual([g["ObjectName"] for g in body["granted"]],
                         ["SHIPUPGRADE_1", "SHIPUPGRADE_2", "SHIPUPGRADE_3"])
        self.assertEqual(self.post(f"/players/{p.id}/items", {"annotation": "LT_FTR_1_ENG_2"})[1]["granted"], [])
        st, body = self.post(f"/players/{p.id}/items", {"annotation": "LT_FTR_1_ENG_2"}, method="DELETE")
        self.assertEqual([r["Annotation"] for r in body["removed"]], ["LT_FTR_1_ENG_2", "LT_FTR_1_ENG_3"])
        self.assertEqual([i["Annotation"] for i in body["items"]], ["LT_FTR_1_ENG_1"])
        self.assertEqual(self.post(f"/players/{p.id}/items", {"annotation": "LT_FTR_1_ENG_2"},
                                   method="DELETE")[0], 404)
        self.assertEqual(self.post(f"/players/{p.id}/items", {"annotation": "banana"})[0], 400)
        self.assertEqual(self.post(f"/players/{p.id}/items", {"object_name": "SHIPUPGRADE_2",
                                                              "annotation": "LT_FTR_1_ENG_3"})[0], 400)
        st, body = self.post(f"/players/{p.id}/items", {"object_name": "SHIPUPGRADE_4",
                                                        "annotation": "BMR_1_MAG_4", "chain": False})
        self.assertEqual([g["Annotation"] for g in body["granted"]], ["BMR_1_MAG_4"])

    def test_stats_profile_sessions_backup(self):
        p = self.store.player_for_steam("76561198000000005")
        self.store.stat_add(p.id, "kills", 3)
        self.assertEqual(self.post(f"/players/{p.id}/stats/reset")[1], {"stats": {}})
        st, body = self.post(f"/players/{p.id}/profile", {"custom": {"A": "1", "B": "2"}, "delete": ["A"]})
        self.assertEqual((body["deleted"], body["profile"]["CustomizationData"].get("B")), (1, "2"))
        self.assertEqual(self.post(f"/players/{p.id}/profile", {"custom": ["bad"]})[0], 400)
        self.store.new_session(p.id, "match", 60)
        self.assertEqual(self.post(f"/players/{p.id}/sessions/revoke", {"kind": "match"})[1], {"revoked": 1})
        self.assertEqual(self.post(f"/players/{p.id}/sessions/revoke", {"kind": "web"})[0], 400)
        st, body = self.post("/backup")
        self.assertTrue(os.path.exists(body["path"]))


UB_PORT = int(os.environ.get("MB_TEST_API_UBERNET_PORT", "18484"))
UB_WS_PORT = int(os.environ.get("MB_TEST_API_WS_PORT", "19494"))


class UberNetApiWiring(unittest.TestCase):
    """The real ubernet_stub: /api/v1 dispatch, auth, no header logging, game routes untouched."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        env = dict(os.environ, UBERNET_PORT=str(UB_PORT), WEBSOCKET_PORT=str(UB_WS_PORT),
                   MB_DATA_DIR=cls.tmp.name, MB_ADMIN_TOKEN=TOKEN, MB_SERVER_NAME="Wiring")
        cls.proc = subprocess.Popen([sys.executable, os.path.join(SRC, "ubernet_stub.py")], cwd=ROOT,
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{UB_PORT}/api/v1/server", timeout=1).close()
                break
            except Exception:
                if cls.proc.poll() is not None:
                    raise RuntimeError("ubernet_stub died: " + cls.proc.stderr.read().decode())
                time.sleep(0.1)
        else:
            cls.proc.kill()
            raise RuntimeError("ubernet_stub did not come up")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.proc.wait()
        cls.proc.stderr.close()
        cls.tmp.cleanup()

    def test_dispatch_auth_and_logging(self):
        st, info = call(UB_PORT, "GET", "/api/v1/server")
        self.assertEqual((st, info["name"], info["api_version"]), (200, "Wiring", 1))
        self.assertEqual(call(UB_PORT, "GET", "/api/v1/nope")[0], 404)       # not the game's 200
        # a game login creates player 1, then the API edits it
        st, auth = call(UB_PORT, "POST", "/GC/Authenticate_v2",
                        {"AuthData": {"Provider": "Steam", "SessionTicket": TICKET_A}, "TitleId": "2"})
        self.assertEqual(st, 200)
        pid = int(auth["UberId"])
        self.assertEqual(call(UB_PORT, "POST", f"/api/v1/players/{pid}/currency",
                              {"currency": "CR", "delta": 77})[0], 401)
        st, body = call(UB_PORT, "POST", f"/api/v1/players/{pid}/currency",
                        {"currency": "CR", "delta": 77}, token=TOKEN)
        self.assertEqual((st, body["balances"]["CR"]), (200, 50077))
        self.assertEqual(call(UB_PORT, "PUT", "/api/v1/players", {}, token=TOKEN)[0], 405)
        self.assertEqual(call(UB_PORT, "DELETE", "/GC/Anything", {})[0], 404)
        # game routes still behave (substring routing untouched)
        st, prof = call(UB_PORT, "GET", "/GC/Profile", headers={"X-Authorization": auth["SessionTicket"]})
        self.assertEqual((st, prof["result"]), (200, "Success"))
        # the balance change is in the shared DB
        with mbdata.Store(os.path.join(self.tmp.name, "moonbreakers.db")) as s:
            self.assertEqual(s.ledger(pid, 1)[0]["reason"], "admin")
        with open(os.path.join(self.tmp.name, "ubernet_stub.log"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("REQ", "".join(l for l in text.splitlines() if "/api/v1" in l))
        self.assertIn(f"POST /api/v1/players/{pid}/currency", text)            # audit line
        self.assertIn("/GC/Profile", text)                                     # game requests still logged


if __name__ == "__main__":
    unittest.main()
