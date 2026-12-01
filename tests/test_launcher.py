"""Launcher + server manager core (mblauncher): Steam discovery, addresses, client baking,
server process specs, the /launcher/info endpoint, and a real supervised server run.

    python3 -m unittest tests.test_launcher -v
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
from mblauncher import client, server, settings, steam, vdf  # noqa: E402
from mblauncher.client import patcher  # noqa: E402


def _write(path, text="", mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as fh:
        fh.write(text)


LOGINUSERS = ('"users"\n{\n "76561198000000001"\n {\n  "AccountName" "acc1"\n  "PersonaName" "Old Name"\n'
              '  "MostRecent" "0"\n }\n "76561198000000002"\n {\n  "AccountName" "acc2"\n'
              '  "PersonaName" "Ace Pilot"\n  "MostRecent" "1"\n }\n}\n')


class EnvPatch:
    def __init__(self, **values):
        self.values, self.saved = values, {}

    def __enter__(self):
        for k, v in self.values.items():
            self.saved[k] = os.environ.get(k)
            os.environ[k] = v
        return self

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class VdfTest(unittest.TestCase):
    def test_nested_escapes_comments_conditionals(self):
        d = vdf.loads('// header\n"Top"\n{\n  "Path"  "C:\\\\Games\\\\Steam"\n'
                      '  "sub" { "k" "v" [$WIN32] "bare" word }\n}\n')
        self.assertEqual(vdf.get(d, "top", "path"), "C:\\Games\\Steam")
        self.assertEqual(vdf.get(d, "TOP", "Sub", "k"), "v")
        self.assertEqual(vdf.get(d, "top", "sub", "bare"), "word")
        self.assertIsNone(vdf.get(d, "top", "missing", "x"))

    def test_unbalanced(self):
        with self.assertRaises(ValueError):
            vdf.loads('"a" "b" }')


class SteamDiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.root = os.path.join(t, "Steam")
        self.lib2 = os.path.join(t, "Lib2")
        _write(os.path.join(self.root, "steamapps", "libraryfolders.vdf"),
               '"libraryfolders"\n{\n "0"\n {\n  "path" "%s"\n }\n "1"\n {\n  "path" "%s"\n  "apps" { "208030" "1" }\n }\n}\n'
               % (self.root, self.lib2))
        _write(os.path.join(self.lib2, "steamapps", "appmanifest_208030.acf"),
               '"AppState"\n{\n "appid" "208030"\n "installdir" "MB Custom"\n}\n')
        self.game = os.path.join(self.lib2, "steamapps", "common", "MB Custom")
        _write(os.path.join(self.game, "mb_debug.exe"), "x")
        os.makedirs(os.path.join(self.game, "media"))
        for name in ("GE-Proton9-27", "GE-Proton10-34"):
            _write(os.path.join(self.root, "compatibilitytools.d", name, "proton"))
        _write(os.path.join(self.root, "steamapps", "common", "Proton 11.0", "proton"))
        self.env = EnvPatch(MB_STEAM_ROOTS=self.root)
        self.env.__enter__()

    def tearDown(self):
        self.env.__exit__()
        self.tmp.cleanup()

    def test_finds_game_in_secondary_library(self):
        self.assertEqual(steam.find_game_dirs(), [self.game])
        self.assertTrue(steam.is_game_dir(self.game))
        self.assertEqual(steam.compat_data_dir(self.game),
                         os.path.join(self.lib2, "steamapps", "compatdata", "208030"))

    def test_proton_choice(self):
        self.assertEqual(steam.pick_proton().name, "GE-Proton10-34")      # newest GE, natural order
        self.assertEqual(steam.pick_proton("Proton 11.0").name, "Proton 11.0")
        _write(os.path.join(self.root, "config", "config.vdf"),
               '"InstallConfigStore" { "Software" { "Valve" { "Steam" { "CompatToolMapping" {'
               ' "208030" { "name" "GE-Proton9-27" } } } } } }')
        self.assertEqual(steam.pick_proton().name, "GE-Proton9-27")       # Steam's per-game choice

    def test_steam_account(self):
        self.assertIsNone(steam.steam_account())
        _write(os.path.join(self.root, "config", "loginusers.vdf"), LOGINUSERS)
        self.assertEqual(steam.steam_account(), ("76561198000000002", "Ace Pilot"))   # MostRecent wins


class AddressTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(client.parse_address("192.168.1.5"), ("192.168.1.5", 8080))
        self.assertEqual(client.parse_address(" http://host.lan:9000/ "), ("host.lan", 9000))
        for bad in ("", "a b", "host:99999", "[::1]:8080", "host:"):
            with self.assertRaises(ValueError, msg=bad):
                client.parse_address(bad)

    def test_url_fits_the_exe_slot(self):
        self.assertEqual(client.server_url("192.168.100.200"), "http://192.168.100.200:8080/")
        with self.assertRaises(ValueError):
            client.server_url("a-very-long-hostname.example.lan")

    def test_version_check(self):
        self.assertEqual(client.version_tuple("1.0"), (1, 0, 0))
        self.assertTrue(client.needs_update({"launcher": {"min_version": "99.0"}}))
        self.assertFalse(client.needs_update({"launcher": {"min_version": "1.0"}}))
        self.assertFalse(client.needs_update({"launcher": {"min_version": None}}))
        self.assertFalse(client.needs_update(None))


def _fake_client(path, corrupt=False):
    """A zero-filled file carrying every patch site's original bytes (a stand-in mb_debug.exe)."""
    sites = (patcher.build_patches(health=True, ui_keep_focus=True)
             + patcher.build_patches(launch_countdown=False))
    data = bytearray(max(off + len(old) for off, old, _, _ in sites) + 64)
    for off, old, _, _ in sites:
        data[off:off + len(old)] = old
    if corrupt:
        off = sites[0][0]
        data[off] ^= 0xFF
    _write(path, bytes(data), "wb")


class BakeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.game = self.tmp.name
        _fake_client(os.path.join(self.game, "mb_debug.exe"))

    def tearDown(self):
        self.tmp.cleanup()

    def url_in(self, exe):
        with open(exe, "rb") as fh:
            fh.seek(patcher.URLSLOT_FILEOFF)
            return fh.read(patcher.URL_CAP).rstrip(b"\0").decode()

    def test_bakes_once_per_target(self):
        opts = client.patch_options({"send_hz": 30, "launch_countdown": True})
        exe, baked = client.ensure_client(self.game, "http://10.0.0.2:8080/", opts, log=lambda m: None)
        self.assertTrue(baked)
        self.assertEqual(exe, os.path.join(self.game, client.CLIENT_EXE))
        self.assertEqual(self.url_in(exe), "http://10.0.0.2:8080/")
        _, baked = client.ensure_client(self.game, "http://10.0.0.2:8080/", opts, log=lambda m: None)
        self.assertFalse(baked)
        _, baked = client.ensure_client(self.game, "http://10.0.0.3:8080/", opts, log=lambda m: None)
        self.assertTrue(baked)
        self.assertEqual(self.url_in(exe), "http://10.0.0.3:8080/")

    def test_modified_source_is_rejected(self):
        _fake_client(os.path.join(self.game, "mb_debug.exe"), corrupt=True)
        with self.assertRaises(client.LaunchError):
            client.ensure_client(self.game, "http://localhost:8080/", {}, log=lambda m: None)
        self.assertFalse(os.path.exists(os.path.join(self.game, client.CLIENT_EXE)))

    def test_server_sets_kill_target(self):
        opts = client.patch_options({"send_hz": 60}, {"client": {"sad_kills": 25}})
        self.assertEqual(opts, {"send_hz": 60.0, "launch_countdown": True, "view_far": 20000,
                                "ui_keep_focus": True, "sad_kills": 25})

    def test_view_distance_and_focus_options(self):
        self.assertEqual(client.patch_options({"view_far": 8000})["view_far"], 8000)
        self.assertEqual(client.patch_options({"view_far": 12345})["view_far"], 20000)
        self.assertTrue(client.patch_options({"ui_keep_focus": True})["ui_keep_focus"])
        self.assertTrue(client.patch_options({})["ui_keep_focus"])                 # on by default
        self.assertFalse(client.patch_options({"ui_keep_focus": False})["ui_keep_focus"])
        stock = {d for _, _, _, d in patcher.build_patches(view_far=8000, ui_keep_focus=False)}
        self.assertFalse(any("far plane" in d or "ui::Root" in d for d in stock))
        both = [p for p in patcher.build_patches(view_far=15000, ui_keep_focus=True)
                if "far plane" in p[3] or "ui::Root" in p[3] or "chat box" in p[3]]
        self.assertEqual(len(both), 4)
        self.assertTrue(all(len(old) == len(new) for _, old, new, _ in both))
        with self.assertRaises(ValueError):
            patcher.build_patches(view_far=9000)

    def test_steam_appid(self):
        client.ensure_steam_appid(self.game)
        with open(os.path.join(self.game, "steam_appid.txt")) as fh:
            self.assertEqual(fh.read(), "208030")


class SettingsTest(unittest.TestCase):
    def test_roundtrip_defaults_and_corrupt_file(self):
        with tempfile.TemporaryDirectory() as t, EnvPatch(MB_LAUNCHER_HOME=t):
            data = client.load_settings()
            self.assertEqual(data["servers"][0]["address"], "localhost")
            data["servers"].append({"name": "LAN", "address": "10.0.0.9"})
            client.save_settings(data)
            self.assertEqual(client.load_settings()["servers"][1]["address"], "10.0.0.9")
            _write(os.path.join(t, "server.json"), '{"modes": {"ctf": {"enabled": false}}}')
            cfg = server.load_settings()
            self.assertFalse(cfg["modes"]["ctf"]["enabled"])
            self.assertEqual(cfg["modes"]["ctf"]["port"], 9092)                # merged default
            _write(os.path.join(t, "server.json"), "{not json")
            self.assertEqual(server.load_settings(), server.SERVER_DEFAULTS)
            self.assertTrue(os.path.exists(os.path.join(t, "server.json.bad")))


class ServerSpecTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.game = os.path.join(self.tmp.name, "game")
        os.makedirs(server.specs_dir(self.game))
        self.data = os.path.join(self.tmp.name, "data")
        self.cfg = settings.merge(server.SERVER_DEFAULTS, {
            "game_dir": self.game, "data_dir": self.data, "advertise_ip": "10.0.0.5",
            "modes": {"ctf": {"enabled": False}}, "extra_env": "# tuning\nMB_WAVE=0\n"})

    def tearDown(self):
        self.tmp.cleanup()

    def test_specs(self):
        self.assertEqual(server.validate(self.cfg), [])
        specs = {s.key: s for s in server.build_specs(self.cfg)}
        self.assertEqual(list(specs), ["ubernet", "ca", "sad"])
        ub, sad = specs["ubernet"].env, specs["sad"].env
        self.assertEqual(ub["MB_ENABLED_MODES"], "0,1")
        self.assertEqual(ub["MB_SERVER_IP"], "10.0.0.5")
        self.assertEqual(ub["MB_DATA_DIR"], self.data)
        self.assertEqual((sad["MB_GAME_MODE"], sad["GAMESERVER_PORT"]), ("1", "9093"))
        self.assertEqual(sad["MB_GS_LOG"], os.path.join(self.data, "gs_stub_sad.log"))
        self.assertEqual(sad["MB_SPECS_DIR"], server.specs_dir(self.game))
        self.assertEqual((sad["MB_MATCH_SECS"], sad["MB_WAVE"]), ("900", "0"))
        self.assertEqual(sad["MB_DUMMIES"], "0")                                 # off unless the host ticks it
        self.assertEqual(sad["MB_WAVE_SECS"], "15")                              # launch wave default
        waves = {s.key: s.env for s in server.build_specs(settings.merge(self.cfg, {"wave_seconds": 0}))}
        self.assertEqual(waves["ca"]["MB_WAVE_SECS"], "0")
        self.assertTrue(any("Launch wave" in e for e in server.validate(settings.merge(self.cfg, {"wave_seconds": -1}))))
        self.assertEqual(ub["MB_MIN_LAUNCHER_VERSION"], server.MIN_LAUNCHER_VERSION)
        self.assertNotIn("MB_ADMIN_TOKEN", sad)                                  # s72: stubs make admin.token
        pinned = {s.key: s.env for s in server.build_specs(settings.merge(self.cfg, {"admin_token": " t0k "}))}
        self.assertEqual({env["MB_ADMIN_TOKEN"] for env in pinned.values()}, {"t0k"})
        self.assertEqual(server.api_client(settings.merge(self.cfg, {"admin_token": "t0k"})).token, "t0k")
        self.assertEqual(server.api_url(self.cfg), "http://127.0.0.1:8080")

    def test_backup_keeps_newest(self):
        os.makedirs(self.data)
        self.assertIsNone(server.backup_player_db(self.data))                    # no DB yet
        import sqlite3
        db = sqlite3.connect(os.path.join(self.data, "moonbreakers.db"))
        db.execute("CREATE TABLE t (x)")
        db.execute("INSERT INTO t VALUES (42)")
        db.commit()
        db.close()
        for i in range(12):
            _write(os.path.join(self.data, "backups", f"moonbreakers-2020010{i:02d}-000000.db"), "old")
        path = server.backup_player_db(self.data)
        copies = sorted(os.listdir(os.path.join(self.data, "backups")))
        self.assertEqual(len(copies), server.BACKUPS_KEPT)
        self.assertEqual(copies[-1], os.path.basename(path))
        check = sqlite3.connect(path)
        self.assertEqual(check.execute("SELECT x FROM t").fetchone(), (42,))
        check.close()

    def test_validation(self):
        bad = settings.merge(self.cfg, {"modes": {"sad": {"port": 9090}}, "extra_env": "oops",
                                        "match_minutes": "x", "game_dir": self.tmp.name})
        text = "\n".join(server.validate(bad))
        for needle in ("both use port 9090", "KEY=VALUE", "Match length", "specs/ships"):
            self.assertIn(needle, text)
        none = settings.merge(self.cfg, {"modes": {m["key"]: {"enabled": False} for m in server.MODES}})
        self.assertIn("at least one game mode", "\n".join(server.validate(none)))

    def test_read_status_ignores_stale(self):
        _write(os.path.join(self.data, "status", "gs_9090.json"), json.dumps({"updated": time.time(), "players": ["a"]}))
        _write(os.path.join(self.data, "status", "gs_9093.json"), json.dumps({"updated": time.time() - 60}))
        self.assertEqual(list(server.read_status(self.data, [9090, 9093, 9092])), [9090])


class LauncherInfoHttpTest(unittest.TestCase):
    """GET /launcher/info from a real ubernet_stub with two modes enabled."""
    PORT, WS_PORT = 18181, 19191

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        now = time.time()
        _write(os.path.join(cls.tmp.name, "status", "gs_9090.json"),
               json.dumps({"updated": now, "players": ["Ace"], "phase": "Match", "mode_name": "Carrier Assault",
                           "level": "rock-field"}))
        _write(os.path.join(cls.tmp.name, "status", "gs_9092.json"), json.dumps({"updated": now - 120, "players": ["Old"]}))
        cls.steam_root = os.path.join(cls.tmp.name, "Steam")
        os.makedirs(os.path.join(cls.steam_root, "steamapps"))
        _write(os.path.join(cls.steam_root, "config", "loginusers.vdf"), LOGINUSERS)
        env = dict(os.environ, UBERNET_PORT=str(cls.PORT), WEBSOCKET_PORT=str(cls.WS_PORT), MB_DATA_DIR=cls.tmp.name,
                   MB_SERVER_NAME="Test Server", MB_SERVER_MOTD="hi", MB_ENABLED_MODES="0,2",
                   MB_MIN_LAUNCHER_VERSION="1.0")
        cls.proc = subprocess.Popen([sys.executable, os.path.join(SRC, "ubernet_stub.py")], cwd=ROOT, env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.status = None
        deadline = time.time() + 10
        while time.time() < deadline:
            st = client.query_server(f"127.0.0.1:{cls.PORT}", timeout=1)
            if st.online:
                cls.status = st
                break
            time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(5)
        cls.tmp.cleanup()

    def test_info(self):
        self.assertIsNotNone(self.status, "ubernet_stub did not come up")
        info = self.status.info
        self.assertEqual((info["name"], info["motd"], info["players_online"]), ("Test Server", "hi", 1))
        modes = {m["name"]: m for m in info["modes"]}
        self.assertEqual(list(modes), ["Carrier Assault", "Capture the Flag"])
        self.assertTrue(modes["Carrier Assault"]["online"])
        self.assertEqual(modes["Carrier Assault"]["players"], ["Ace"])
        self.assertFalse(modes["Capture the Flag"]["online"])
        self.assertEqual(info["client"]["sad_kills"], 70)
        with urllib.request.urlopen(f"http://127.0.0.1:{self.PORT}/GC/GetGameServerRegions", timeout=3) as r:
            regions = json.loads(r.read())["Regions"]
        self.assertEqual([r["Name"] for r in regions], ["Carrier Assault", "Capture the Flag"])
        with open(os.path.join(self.tmp.name, "ubernet_stub.log")) as fh:
            self.assertNotIn("/launcher/info", fh.read())                 # polling isn't logged

    def test_names(self):
        info = self.status.info
        self.assertIn("names", info["features"])
        self.assertEqual(info["launcher"]["min_version"], "1.0")
        self.assertFalse(client.needs_update(info))
        address = f"127.0.0.1:{self.PORT}"
        with EnvPatch(MB_STEAM_ROOTS=self.steam_root):
            self.assertEqual(client.announce_name(address, {}, info), "Ace Pilot")          # Steam persona
            self.assertEqual(client.announce_name(address, {"player_name": "  Mav  erick "}, info), "Mav erick")
            import mbdata
            store = mbdata.Store(os.path.join(self.tmp.name, "moonbreakers.db"))
            try:
                pid = store.player_by_steam("76561198000000002").id
                store.set_display_name(pid, "HostPick")                                    # host rename wins
            finally:
                store.close()
            self.assertEqual(client.announce_name(address, {}, info), "HostPick")
            self.assertIsNone(client.announce_name(address, {}, {"features": []}))         # older server
        req = urllib.request.Request(f"http://{address}/launcher/name", data=b'{"steam_id": "abc", "name": "x"}',
                                     method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=3)
        self.assertEqual(cm.exception.code, 400)
        cm.exception.close()

    def test_offline_server(self):
        st = client.query_server("127.0.0.1:1", timeout=1)
        self.assertFalse(st.online)


GAME_DIR = next(iter(steam.find_game_dirs()), None)


@unittest.skipUnless(GAME_DIR and os.path.isdir(server.specs_dir(GAME_DIR or "")), "needs a Moon Breakers install")
class SupervisorTest(unittest.TestCase):
    """Real ubernet_stub + CA gs_stub under the Supervisor, on spare ports."""

    def test_start_status_stop(self):
        with tempfile.TemporaryDirectory() as data:
            cfg = settings.merge(server.SERVER_DEFAULTS, {
                "game_dir": GAME_DIR, "data_dir": data, "advertise_ip": "127.0.0.1", "name": "Sup",
                "ubernet_port": 18282, "websocket_port": 19292,
                "modes": {"ca": {"port": 19393}, "sad": {"enabled": False}, "ctf": {"enabled": False}}})
            sup = server.Supervisor(cfg)
            sup.start()
            try:
                self.assertEqual([r["state"] for r in sup.rows()], ["running", "running"])
                deadline, info = time.time() + 30, None
                while time.time() < deadline:
                    st = client.query_server("127.0.0.1:18282", timeout=1)
                    if st.online and st.info and st.info["modes"][0]["online"]:
                        info = st.info
                        break
                    time.sleep(0.25)
                self.assertIsNotNone(info, "gs_stub never reported in:\n" + "\n".join(sup.process("ca").lines))
                self.assertEqual(info["name"], "Sup")
                self.assertEqual(info["modes"][0]["players"], [])              # target dummies aren't players
                self.assertIn(19393, sup.game_status())
                with self.assertRaises(server.ServerError):                     # same ports: refused, first one untouched
                    server.Supervisor(cfg).start()
                self.assertEqual([r["state"] for r in sup.rows()], ["running", "running"])
            finally:
                sup.stop()
            self.assertEqual([r["state"] for r in sup.rows()], ["stopped", "stopped"])
            self.assertTrue(server.port_free(18282) and server.port_free(19393))


if __name__ == "__main__":
    unittest.main()
