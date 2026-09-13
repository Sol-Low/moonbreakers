"""Integration test: run ubernet_stub.py as a real process on spare ports and replay
the client's login flow over HTTP (no game needed). Verifies the wire shape the client
reads and that the shared DB hands the match ticket to a gs_stub-style consumer.

    python3 -m unittest tests.test_ubernet_http -v
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
sys.path.insert(0, SRC)
import mbdata  # noqa: E402
from tests.test_mbdata import TICKET_A, TICKET_B, SID  # noqa: E402

PORT = int(os.environ.get("MB_TEST_UBERNET_PORT", "18080"))
WS_PORT = int(os.environ.get("MB_TEST_WS_PORT", "19091"))
BASE = f"http://127.0.0.1:{PORT}"


def call(method, path, body=None, token=None, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Authorization", token)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, (r.read() if raw else json.loads(r.read() or b"{}"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class UberNetHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        env = dict(os.environ, UBERNET_PORT=str(PORT), WEBSOCKET_PORT=str(WS_PORT),
                   MB_DATA_DIR=cls.tmp.name, MB_STRICT_AUTH="0")
        cls.proc = subprocess.Popen([sys.executable, os.path.join(SRC, "ubernet_stub.py")], cwd=ROOT, env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                urllib.request.urlopen(BASE + "/ping", timeout=1)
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

    def auth(self, ticket=TICKET_A):
        st, r = call("POST", "/GC/Authenticate_v2",
                     {"AuthData": {"Provider": "Steam", "SessionTicket": ticket}, "TitleId": "2"})
        self.assertEqual(st, 200)
        return r

    def test_full_login_flow(self):
        r = self.auth()
        # Wire shape the client reads (docs/sessions/AUTH_2026-05.md + ARCHITECTURE §1).
        self.assertTrue(r["Registered"])
        self.assertTrue(r["TicketIsValid"])
        self.assertEqual(r["Provider"], "Steam")
        tok = r["SessionTicket"]
        self.assertGreaterEqual(len(tok), 24)
        self.assertEqual(r["UberId"], "1")
        ui = r["UserInfo"]
        self.assertEqual(ui["DisplayName"], "Player1")
        self.assertEqual(ui["UberName"], "Player1")
        self.assertEqual(ui["UberId"], "1")
        self.assertEqual(ui["VirtualCurrency"], {"CR": 50000, "H3": 5000})
        self.assertEqual(ui["UserTitleData"], {})

        st, u = call("GET", "/GC/UserInfo", token=tok)
        self.assertEqual((st, u["result"], u["DisplayName"]), (200, "Success", "Player1"))
        self.assertEqual(u["VirtualCurrency"], {"CR": 50000, "H3": 5000})

        # Profile: fresh player has tutorials pre-dismissed; partial upsert persists.
        st, p = call("GET", "/GC/Profile", token=tok)
        self.assertEqual(st, 200)
        names = {e["Name"]: e["Value"] for e in p["CustomizationData"]}
        self.assertEqual(names["HELPID_Hangar_First_Time"], "1")
        self.assertEqual(p["KeyBindings"], [])
        st, _ = call("POST", "/GC/Profile/Update", token=tok, body={
            "CustomizationData": [{"Name": "MusicVolume", "Value": "0.4"},
                                  {"Name": "HELPID_Hangar_First_Time", "Value": "0"}],
            "KeyBindings": [{"Action": "fire", "Key": "MOUSE1"}], "ProfileItems": []})
        self.assertEqual(st, 200)
        st, p = call("GET", "/GC/Profile", token=tok)
        names = {e["Name"]: e["Value"] for e in p["CustomizationData"]}
        self.assertEqual((names["MusicVolume"], names["HELPID_Hangar_First_Time"]), ("0.4", "0"))
        self.assertEqual(names["HELPID_Lobby_First_Time"], "1")           # untouched
        self.assertEqual(p["KeyBindings"], [{"Action": "fire", "Key": "MOUSE1"}])

        # Matchmake mints a match ticket; a gs_stub-style consumer on the same DB
        # resolves it exactly once.
        st, m = call("POST", "/GameAcquisition/Matchmake", token=tok,
                     body={"BuildVersion": "x", "Region": "Capture the Flag"})
        self.assertEqual(st, 200)
        self.assertEqual(m["ServerPort"], 9092)
        self.assertNotEqual(m["Ticket"], "gameticket123")
        gs = mbdata.Store(os.path.join(self.tmp.name, "moonbreakers.db"))
        try:
            pl = gs.consume_match_ticket(m["Ticket"])
            self.assertEqual((pl.id, pl.display_name, pl.steam_id), (1, "Player1", SID))
            self.assertIsNone(gs.consume_match_ticket(m["Ticket"]))
            # A display-name change in the DB shows up on the next UserInfo.
            gs.set_display_name(1, "Sol")
        finally:
            gs.close()
        st, u = call("GET", "/GC/UserInfo", token=tok)
        self.assertEqual(u["DisplayName"], "Sol")

        # Each game mode is its own region -> its own game-server port.
        st, m = call("POST", "/GameAcquisition/Matchmake", token=tok,
                     body={"BuildVersion": "x", "Region": "Search and Destroy"})
        self.assertEqual((st, m["ServerPort"]), (200, 9093))

        # Second client on the same box (same SteamID, seconds later) → shadow player 2.
        r2 = self.auth(TICKET_B)
        self.assertEqual(r2["UberId"], "2")
        self.assertEqual(r2["UserInfo"]["DisplayName"], "Player2")
        self.assertNotEqual(r2["SessionTicket"], tok)
        # Each token resolves to its own player.
        self.assertEqual(call("GET", "/GC/UserInfo", token=tok)[1]["UberId"], "1")
        self.assertEqual(call("GET", "/GC/UserInfo", token=r2["SessionTicket"])[1]["UberId"], "2")

        # Non-strict: an unknown token falls back to the last authenticated player.
        st, u = call("GET", "/GC/UserInfo", token="stubtoken-1")
        self.assertEqual((st, u["UberId"]), (200, "2"))

        # Malformed ticket still yields a persistent identity (anon:<ip>).
        r3 = self.auth("deadbeef")
        self.assertEqual(r3["UberId"], "3")
        s = mbdata.Store(os.path.join(self.tmp.name, "moonbreakers.db"))
        try:
            self.assertEqual(s.player(3).steam_id, "anon:127.0.0.1")
        finally:
            s.close()

    def test_upgrade_purchase(self):
        tok = self.auth()["SessionTicket"]
        st, u = call("GET", "/GC/UserInfo", token=tok)
        cred = u["VirtualCurrency"]["CR"]

        st, cat = call("GET", "/GameClient/PurchasableItems?catalogVersion=2", token=tok)
        prices = {c["ObjectName"]: c.get("VCAmount") for c in cat["Catalog"]}
        self.assertEqual(prices["SHIPUPGRADE_1"], {"CR": 1000})
        self.assertEqual(prices["SHIPUPGRADE_5"], {"CR": 15000})

        cart = {"Items": [{"Name": "SHIPUPGRADE_1", "Quantity": 1, "Annotation": "LT_FTR_1_ENG_1"}],
                "CatalogVersion": "2"}
        st, c = call("POST", "/GameClient/CreateCart_V2", cart, token=tok)
        self.assertEqual(st, 200)
        self.assertEqual(c["Contents"][0]["ObjectName"], "SHIPUPGRADE_1")
        self.assertEqual(c["PaymentOptions"], [{"ProviderName": "Title", "Currency": "CR",
                                                "Price": 1000}])
        oid = c["OrderId"]
        st, i = call("POST", "/GameClient/InitiatePurchase",
                     {"OrderId": oid, "ProviderName": "Title", "Currency": "CR"}, token=tok)
        self.assertEqual((st, i["result"]), (200, "Success"))
        self.assertIn("Purchase", i)
        st, done = call("POST", "/GameClient/CompletePurchase", {"OrderId": oid}, token=tok)
        self.assertEqual(st, 200)
        self.assertEqual([(g["ObjectName"], g["Annotation"]) for g in done["Items"]],
                         [("SHIPUPGRADE_1", "LT_FTR_1_ENG_1")])
        self.assertEqual(done["VirtualCurrency"]["CR"], cred - 1000)

        st, inv = call("GET", "/GC/UserInventory?CatalogVersion=2", token=tok)
        self.assertIn("LT_FTR_1_ENG_1", [x["Annotation"] for x in inv["Inventory"]])
        self.assertIn("LT_FTR_1", [x["ObjectName"] for x in inv["Inventory"]])     # ships still there

        # out of order, already owned, and a replayed order are all refused without charging
        for note, level in (("LT_FTR_1_ENG_3", 3), ("LT_FTR_1_ENG_1", 1)):
            st, bad = call("POST", "/GameClient/CreateCart_V2",
                           {"Items": [{"Name": f"SHIPUPGRADE_{level}", "Quantity": 1,
                                       "Annotation": note}]}, token=tok)
            self.assertEqual((st, bad["result"]), (400, "PurchaseNotAllowed"), note)
        st, again = call("POST", "/GameClient/CompletePurchase", {"OrderId": oid}, token=tok)
        self.assertEqual(st, 400)
        self.assertEqual(call("GET", "/GC/UserInfo", token=tok)[1]["VirtualCurrency"]["CR"],
                         cred - 1000)


if __name__ == "__main__":
    unittest.main()
