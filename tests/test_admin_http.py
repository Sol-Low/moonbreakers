"""Unit tests for admin_http.py (s72 admin API plumbing) — no game install needed."""
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import admin_http  # noqa: E402
import mbdata  # noqa: E402
from admin_http import ApiError, Router  # noqa: E402

TOKEN = "t0ken-for-tests"


def call(port, method, path, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    rq = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    if token:
        rq.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(rq, timeout=5) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        with e:
            return e.code, json.loads(e.read() or b"null")


class Token(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_env_wins_and_file_is_created_once(self):
        self.assertEqual(admin_http.load_token(self.tmp.name, env={"MB_ADMIN_TOKEN": " abc "}), "abc")
        self.assertIsNone(admin_http.load_token(self.tmp.name, env={}, create=False))
        t1 = admin_http.load_token(self.tmp.name, env={})
        t2 = admin_http.load_token(self.tmp.name, env={})
        self.assertEqual(t1, t2)
        self.assertGreaterEqual(len(t1), 24)
        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(os.path.join(self.tmp.name, "admin.token")).st_mode)
            self.assertEqual(mode, 0o600)

    def test_concurrent_creation_agrees(self):
        got, go = [], threading.Event()

        def load():
            go.wait()
            got.append(admin_http.load_token(self.tmp.name, env={}))
        ts = [threading.Thread(target=load) for _ in range(8)]
        [t.start() for t in ts]; go.set(); [t.join() for t in ts]
        self.assertEqual(len(set(got)), 1)

    def test_token_ok(self):
        self.assertTrue(admin_http.token_ok(f"Bearer {TOKEN}", TOKEN))
        self.assertTrue(admin_http.token_ok(f"bearer  {TOKEN}", TOKEN))
        self.assertFalse(admin_http.token_ok("Bearer nope", TOKEN))
        self.assertFalse(admin_http.token_ok(TOKEN, TOKEN))                # no scheme
        self.assertFalse(admin_http.token_ok(None, TOKEN))
        self.assertFalse(admin_http.token_ok(f"Bearer {TOKEN}", None))   # admin disabled


class Convert(unittest.TestCase):
    def test_types(self):
        c = admin_http.convert
        self.assertEqual((c("true", bool, "x"), c(0, bool, "x"), c("off", bool, "x")),
                         (True, False, False))
        self.assertEqual((c("42", int, "x"), c(3.0, int, "x"), c("1.5", float, "x")), (42, 3, 1.5))
        for bad, typ in (("maybe", bool), (1.5, int), (True, int), ("x", float), ({}, str)):
            with self.assertRaises(ApiError) as cm:
                c(bad, typ, "field")
            self.assertEqual(cm.exception.status, 400)


class Routing(unittest.TestCase):
    def test_typed_segments_and_errors(self):
        r = Router()
        r.get("/players/{id:int}")(lambda req: ("player", req.params))
        r.post("/players/{id:int}/items")(lambda req: "post")
        r.get("/modes/{key}/{rest:path}")(lambda req: req.params)
        fn, params, admin = r.match("GET", "/players/12")
        self.assertEqual((params, admin), ({"id": 12}, None))
        self.assertEqual(r.match("GET", "/modes/ca/match/end")[1], {"key": "ca", "rest": "match/end"})
        with self.assertRaises(ApiError) as cm:
            r.match("GET", "/players/abc")
        self.assertEqual(cm.exception.status, 404)
        with self.assertRaises(ApiError) as cm:
            r.match("DELETE", "/players/1/items")
        self.assertEqual(cm.exception.status, 405)


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = Router()
        cls.audit = []
        r.get("/open")(lambda req: {"q": req.arg("n", 1, int)})
        r.get("/secret", admin=True)(lambda req: {"secret": 1})
        r.post("/echo")(lambda req: {"name": req.need("name", str), "n": req.get("n", 0, int)})
        r.post("/created")(lambda req: (201, {"id": 7}))

        def missing(req):
            raise mbdata.NotFound("player 9")
        r.get("/missing")(missing)

        def boom(req):
            raise RuntimeError("kaput")
        r.get("/boom")(boom)
        r.get("/raw")(lambda req: admin_http.Raw(202, b'{"raw":true}'))
        cls.srv = admin_http.start_server("127.0.0.1", 0, r, TOKEN, all_admin=False,
                                          audit=cls.audit.append)
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_open_get_and_query(self):
        self.assertEqual(call(self.port, "GET", "/open?n=5"), (200, {"q": 5}))
        self.assertEqual(call(self.port, "GET", "/open/"), (200, {"q": 1}))       # trailing slash

    def test_auth(self):
        self.assertEqual(call(self.port, "GET", "/secret")[0], 401)
        self.assertEqual(call(self.port, "GET", "/secret", token=TOKEN), (200, {"secret": 1}))
        self.assertEqual(call(self.port, "POST", "/echo", {"name": "a"})[0], 401)
        self.assertEqual(call(self.port, "POST", "/echo", {"name": "a"}, token="bad")[0], 401)

    def test_bodies_and_errors(self):
        self.assertEqual(call(self.port, "POST", "/echo", {"name": "a", "n": "3"}, token=TOKEN),
                         (200, {"name": "a", "n": 3}))
        self.assertEqual(call(self.port, "POST", "/echo", {}, token=TOKEN)[0], 400)
        self.assertEqual(call(self.port, "POST", "/echo", {"name": "a", "n": "x"}, token=TOKEN)[0], 400)
        self.assertEqual(call(self.port, "POST", "/created", token=TOKEN), (201, {"id": 7}))
        self.assertEqual(call(self.port, "GET", "/missing")[0], 404)
        status, body = call(self.port, "GET", "/boom")
        self.assertEqual(status, 500)
        self.assertIn("kaput", body["error"])
        self.assertEqual(call(self.port, "GET", "/raw"), (202, {"raw": True}))
        self.assertEqual(call(self.port, "GET", "/nope")[0], 404)

    def test_audit_has_no_token(self):
        call(self.port, "POST", "/echo", {"name": "zed"}, token=TOKEN)
        self.assertTrue(any("/echo" in line and "['name']" in line for line in self.audit))
        self.assertFalse(any(TOKEN in line for line in self.audit))

    def test_forward(self):
        raw = admin_http.forward(f"http://127.0.0.1:{self.port}/echo", "POST", {"name": "fw"}, TOKEN)
        self.assertEqual((raw.status, json.loads(raw.body)), (200, {"name": "fw", "n": 0}))
        raw = admin_http.forward(f"http://127.0.0.1:{self.port}/secret")
        self.assertEqual(raw.status, 401)
        with self.assertRaises(ApiError) as cm:
            admin_http.forward("http://127.0.0.1:9/x", timeout=1)              # nothing listening
        self.assertEqual(cm.exception.status, 502)


if __name__ == "__main__":
    unittest.main()
