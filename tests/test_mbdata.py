"""Unit tests for mbdata.py — run with:  python3 -m unittest discover -s tests -v"""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import mbdata  # noqa: E402
from mbdata import Store, InsufficientFunds, NotFound, MbDataError  # noqa: E402

# Two real tickets from logs/ (same dev box, different launches). Truncated after
# the ownership header — enough for the fields we parse.
TICKET_A = ("1400000020433c32e01de7f420f8230701001001d5521c6a1800000001000000020000006aa38997"
            "fdb82285fa3ec10204000000b2000000320000000400000020f82307010010019e2c0300")
TICKET_B = ("140000001357120045d2b6d920f8230701001001ff9e306a180000000100000002000000af91ddec"
            "2e6650e062b7880604000000b2000000320000000400000020f82307010010019e2c0300")
SID = "76561198080063520"


class FakeClock:
    def __init__(self, t=1_800_000_000):
        self.t = t

    def __call__(self):
        return self.t

    def tick(self, s):
        self.t += s


_OPEN = []


def mem_store(**kw):
    clock = kw.pop("clock", FakeClock())
    s = Store(":memory:", clock=clock, **kw)
    s.clock_obj = clock
    _OPEN.append(s)
    return s


def tearDownModule():
    for s in _OPEN:
        s.close()


class TicketParse(unittest.TestCase):
    def test_real_tickets(self):
        for hx in (TICKET_A, TICKET_B):
            t = mbdata.parse_steam_ticket(hx)
            self.assertIsNotNone(t)
            self.assertEqual(t.steam_id, SID)
            self.assertEqual(t.app_id, 208030)
        self.assertEqual(mbdata.parse_steam_ticket(TICKET_A).gen_time, 1780241109)

    def test_gc_token_only(self):
        # Ownership section missing → still get the SteamID, app_id None.
        t = mbdata.parse_steam_ticket(TICKET_A[:48])
        self.assertEqual(t.steam_id, SID)
        self.assertIsNone(t.app_id)

    def test_garbage(self):
        self.assertIsNone(mbdata.parse_steam_ticket("zz"))
        self.assertIsNone(mbdata.parse_steam_ticket(""))
        self.assertIsNone(mbdata.parse_steam_ticket(None))
        self.assertIsNone(mbdata.parse_steam_ticket("00" * 30))          # gc_len != 20
        self.assertIsNone(mbdata.parse_steam_ticket("14000000" + "00" * 20))  # universe 0


class Players(unittest.TestCase):
    def setUp(self):
        self.s = mem_store()

    def test_create_defaults(self):
        p = self.s.player_for_steam(SID, "10.0.0.2")
        self.assertEqual(p.id, 1)
        self.assertEqual(p.display_name, "Player1")
        self.assertEqual(p.name_source, "default")
        self.assertEqual(self.s.balances(p.id), {"CR": 50000, "H3": 5000})
        self.assertEqual([l["reason"] for l in self.s.ledger(p.id)], ["starting", "starting"])
        prof = self.s.profile(p.id)
        self.assertEqual(prof["CustomizationData"]["HELPID_Hangar_First_Time"], "1")
        self.assertEqual(prof["KeyBindings"], [])
        self.assertEqual(prof["ProfileItems"], [])

    def test_get_is_stable_across_logins(self):
        a = self.s.player_for_steam(SID, "10.0.0.2")
        self.s.player_for_steam("76561198000000001", "10.0.0.3")
        self.s.clock_obj.tick(3600)
        b = self.s.player_for_steam(SID, "10.0.0.2")
        self.assertEqual(a.id, b.id)
        self.assertEqual(len(self.s.players()), 2)

    def test_custom_starting_balances(self):
        s = mem_store(starting={"CR": 0, "H3": 10})
        p = s.player_for_steam(SID)
        self.assertEqual(s.balances(p.id), {"CR": 0, "H3": 10})
        self.assertEqual([l["reason"] for l in s.ledger(p.id)], ["starting"])

    def test_display_name(self):
        p = self.s.player_for_steam(SID)
        p2 = self.s.set_display_name(p.id, "  Sol ")
        self.assertEqual((p2.display_name, p2.name_source), ("Sol", "manual"))
        with self.assertRaises(MbDataError):
            self.s.set_display_name(p.id, "")
        with self.assertRaises(MbDataError):
            self.s.set_display_name(p.id, "x" * 33)
        with self.assertRaises(NotFound):
            self.s.set_display_name(999, "nope")

    def test_steam_persona_respects_manual(self):
        p = self.s.player_for_steam(SID)
        self.s.record_steam_persona(p.id, "SteamName")
        self.assertEqual(self.s.player(p.id).display_name, "SteamName")
        self.assertEqual(self.s.player(p.id).name_source, "steam")
        self.s.set_display_name(p.id, "Manual")
        self.s.record_steam_persona(p.id, "SteamName2")
        self.assertEqual(self.s.player(p.id).display_name, "Manual")

    def test_create_player_dup(self):
        self.s.create_player(SID, "X")
        with self.assertRaises(MbDataError):
            self.s.create_player(SID)

    def test_flags_and_ban(self):
        p = self.s.player_for_steam(SID)
        tok = self.s.new_session(p.id, "game", 60)
        self.s.set_flags(p.id, is_banned=True, notes="rude")
        self.assertTrue(self.s.player(p.id).is_banned)
        self.assertIsNone(self.s.session(tok, "game"))


class SameBoxShadow(unittest.TestCase):
    """Two clients on one machine share a SteamID (dev). Second Authenticate within
    dup_window from the same IP → shadow player; a relaunch later → same player."""

    def setUp(self):
        self.s = mem_store(dup_window_s=120)

    def login(self, ip="10.0.0.2", allow_dup=True):
        p = self.s.player_for_steam(SID, ip, allow_dup=allow_dup)
        self.s.new_session(p.id, "game", 86400, ip)
        return p

    def test_second_client_gets_shadow(self):
        a = self.login()
        self.s.clock_obj.tick(5)
        b = self.login()
        self.assertNotEqual(a.id, b.id)
        self.assertEqual(b.steam_id, SID + "#2")
        self.assertTrue(b.is_shadow)
        self.assertEqual(b.base_steam_id, SID)
        self.assertEqual(b.display_name, "Player2")
        self.s.clock_obj.tick(5)
        c = self.login()
        self.assertEqual(c.steam_id, SID + "#3")

    def test_relaunch_outside_window_is_same_player(self):
        a = self.login()
        self.s.clock_obj.tick(121)
        b = self.login()
        self.assertEqual(a.id, b.id)
        self.assertEqual(len(self.s.players()), 1)

    def test_shadow_is_reused_next_time(self):
        self.login(); self.s.clock_obj.tick(5); sh = self.login()
        self.s.clock_obj.tick(3600)
        self.login(); self.s.clock_obj.tick(5); sh2 = self.login()
        self.assertEqual(sh.id, sh2.id)
        self.assertEqual(len(self.s.players()), 2)

    def test_different_ip_is_not_a_dup(self):
        a = self.login("10.0.0.2")
        self.s.clock_obj.tick(5)
        b = self.login("10.0.0.3")
        self.assertEqual(a.id, b.id)

    def test_allow_dup_false(self):
        a = self.login()
        self.s.clock_obj.tick(5)
        b = self.login(allow_dup=False)
        self.assertEqual(a.id, b.id)


class Sessions(unittest.TestCase):
    def setUp(self):
        self.s = mem_store()
        self.p = self.s.player_for_steam(SID, "10.0.0.2")

    def test_game_session_roundtrip(self):
        tok = self.s.new_session(self.p.id, "game", 3600, "10.0.0.2")
        self.assertGreaterEqual(len(tok), 24)
        self.assertEqual(self.s.session(tok, "game").id, self.p.id)
        self.assertIsNone(self.s.session(tok, "match"))         # wrong kind
        self.assertIsNone(self.s.session("nope", "game"))
        self.assertIsNone(self.s.session(None, "game"))
        self.s.clock_obj.tick(3601)
        self.assertIsNone(self.s.session(tok, "game"))          # expired

    def test_token_not_stored_raw(self):
        tok = self.s.new_session(self.p.id, "game", 3600)
        rows = self.s._q("SELECT token_hash FROM session")
        self.assertNotIn(tok, [r[0] for r in rows])

    def test_match_ticket_single_use(self):
        tok = self.s.new_session(self.p.id, "match", 300)
        self.assertEqual(self.s.consume_match_ticket(tok).id, self.p.id)
        self.assertIsNone(self.s.consume_match_ticket(tok))
        tok2 = self.s.new_session(self.p.id, "match", 300)
        self.s.clock_obj.tick(301)
        self.assertIsNone(self.s.consume_match_ticket(tok2))

    def test_revoke(self):
        t1 = self.s.new_session(self.p.id, "game", 3600)
        t2 = self.s.new_session(self.p.id, "game", 3600, revoke_same_kind=True)
        self.assertIsNone(self.s.session(t1, "game"))
        self.assertIsNotNone(self.s.session(t2, "game"))
        self.assertTrue(self.s.revoke(t2))
        self.assertFalse(self.s.revoke(t2))
        self.s.new_session(self.p.id, "game", 1); self.s.new_session(self.p.id, "match", 1)
        self.s.clock_obj.tick(2)
        self.assertEqual(self.s.purge_expired_sessions(), 2)

    def test_bad_kind_and_missing_player(self):
        with self.assertRaises(MbDataError):
            self.s.new_session(self.p.id, "web", 10)
        with self.assertRaises(NotFound):
            self.s.new_session(999, "game", 10)


class Profile(unittest.TestCase):
    def setUp(self):
        self.s = mem_store()
        self.p = self.s.player_for_steam(SID)

    def test_custom_upsert_is_partial(self):
        n0 = len(self.s.profile(self.p.id)["CustomizationData"])
        self.s.update_profile(self.p.id, custom={"SMARTUI_LastGroupSelected": "1"})
        self.s.update_profile(self.p.id, custom={"SMARTUI_LastGroupSelected": "3",
                                                 "HELPID_New": None})
        cd = self.s.profile(self.p.id)["CustomizationData"]
        self.assertEqual(len(cd), n0 + 2)
        self.assertEqual(cd["SMARTUI_LastGroupSelected"], "3")
        self.assertEqual(cd["HELPID_New"], "")
        self.assertEqual(cd["HELPID_Hangar_First_Time"], "1")   # untouched

    def test_blobs_replace_whole(self):
        kb = [{"Action": "fire", "Key": "MOUSE1"}, {"Action": "boost", "Key": "SHIFT"}]
        self.s.update_profile(self.p.id, keybindings=kb, items=[{"ObjectName": "LT_FTR_1"}])
        self.s.update_profile(self.p.id, keybindings=[kb[0]])           # items untouched
        prof = self.s.profile(self.p.id)
        self.assertEqual(prof["KeyBindings"], [kb[0]])
        self.assertEqual(prof["ProfileItems"], [{"ObjectName": "LT_FTR_1"}])
        self.s.update_profile(self.p.id, items=[])                       # explicit clear
        self.assertEqual(self.s.profile(self.p.id)["ProfileItems"], [])

    def test_missing_player(self):
        with self.assertRaises(NotFound):
            self.s.profile(42)
        with self.assertRaises(NotFound):
            self.s.update_profile(42, custom={"a": "b"})


class Economy(unittest.TestCase):
    def setUp(self):
        self.s = mem_store(starting={"CR": 100, "H3": 0})
        self.p = self.s.player_for_steam(SID)

    def test_earn_spend_ledger(self):
        self.assertEqual(self.s.grant(self.p.id, "CR", 50, "match_win"), 150)
        self.assertEqual(self.s.grant(self.p.id, "CR", -120, "purchase:Magazine2"), 30)
        with self.assertRaises(InsufficientFunds):
            self.s.grant(self.p.id, "CR", -31, "purchase:x")
        self.assertEqual(self.s.balances(self.p.id)["CR"], 30)     # untouched by failure
        led = self.s.ledger(self.p.id)
        self.assertEqual([l["delta"] for l in led], [-120, 50, 100])
        self.assertEqual(sum(l["delta"] for l in led), 30)         # ledger == balance

    def test_bad_currency_and_player(self):
        with self.assertRaises(MbDataError):
            self.s.grant(self.p.id, "UN", 1, "x")
        with self.assertRaises(NotFound):
            self.s.grant(99, "CR", 1, "x")
        with self.assertRaises(NotFound):
            self.s.balances(99)

    def test_concurrent_spends_never_overdraw(self):
        # 40 threads each try to spend 10 from 100 → exactly 10 succeed.
        ok, fail = [], []

        def spend():
            try:
                self.s.grant(self.p.id, "CR", -10, "race"); ok.append(1)
            except InsufficientFunds:
                fail.append(1)
        ts = [threading.Thread(target=spend) for _ in range(40)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual((len(ok), len(fail)), (10, 30))
        self.assertEqual(self.s.balances(self.p.id)["CR"], 0)


class Items(unittest.TestCase):
    def setUp(self):
        self.s = mem_store(starting={"CR": 3000, "H3": 0})
        self.p = self.s.player_for_steam(SID)

    def test_buy_charges_and_grants(self):
        it = self.s.buy_item(self.p.id, "SHIPUPGRADE_1", "LT_FTR_1_ENG_1", price=1000)
        self.assertEqual((it["ObjectName"], it["Annotation"]), ("SHIPUPGRADE_1", "LT_FTR_1_ENG_1"))
        self.assertEqual(self.s.balances(self.p.id)["CR"], 2000)
        self.assertEqual([i["Annotation"] for i in self.s.items(self.p.id)], ["LT_FTR_1_ENG_1"])
        self.assertEqual(self.s.ledger(self.p.id)[0]["reason"], "purchase:LT_FTR_1_ENG_1")

    def test_failures_change_nothing(self):
        self.s.buy_item(self.p.id, "SHIPUPGRADE_1", "X_ENG_1", price=1000)
        with self.assertRaises(MbDataError):
            self.s.buy_item(self.p.id, "SHIPUPGRADE_1", "X_ENG_1", price=1000)       # owned
        with self.assertRaises(MbDataError):
            self.s.buy_item(self.p.id, "SHIPUPGRADE_3", "X_ENG_3", price=10,
                            requires=("SHIPUPGRADE_2", "X_ENG_2"))                    # out of order
        with self.assertRaises(InsufficientFunds):
            self.s.buy_item(self.p.id, "SHIPUPGRADE_2", "X_ENG_2", price=2500,
                            requires=("SHIPUPGRADE_1", "X_ENG_1"))
        with self.assertRaises(MbDataError):
            self.s.buy_item(self.p.id, "SHIPUPGRADE_2", "X_ENG_2", currency="UN")
        self.assertEqual(self.s.balances(self.p.id)["CR"], 2000)
        self.assertEqual(len(self.s.items(self.p.id)), 1)

    def test_per_player_and_free(self):
        other = self.s.player_for_steam("76561198000000001")
        self.s.buy_item(other.id, "SHIPUPGRADE_1", "X_MAG_1")
        self.assertEqual(self.s.items(self.p.id), [])
        self.assertEqual(self.s.balances(other.id)["CR"], 3000)
        with self.assertRaises(NotFound):
            self.s.buy_item(99, "SHIPUPGRADE_1", "X_MAG_1")


class Matches(unittest.TestCase):
    def setUp(self):
        self.s = mem_store(starting={"CR": 0, "H3": 0})
        self.a = self.s.player_for_steam("76561198000000001")
        self.b = self.s.player_for_steam("76561198000000002")

    def end(self, winner=1):
        mid = self.s.match_start("CTF", "local")
        self.s.match_end(mid, winner, players=[
            {"player_id": self.a.id, "team": 1, "ship_id": "LT_FTR_1_GOV", "kills": 3,
             "deaths": 1, "score": 300, "extra": {"flag_caps": 2}},
            {"player_id": self.b.id, "team": 2, "kills": 1, "deaths": 3, "assists": 1},
        ], rewards=[
            {"player_id": self.a.id, "currency": "CR", "delta": 500, "reason": "match_win"},
            {"player_id": self.b.id, "currency": "CR", "delta": 200, "reason": "match_play"},
        ])
        return mid

    def test_rollup_and_rewards(self):
        mid = self.end()
        self.assertEqual(self.s.stats(self.a.id),
                         {"flag_caps": 2, "kills": 3, "deaths": 1, "matches": 1, "score": 300,
                          "wins": 1})
        self.assertEqual(self.s.stats(self.b.id),
                         {"assists": 1, "deaths": 3, "kills": 1, "losses": 1, "matches": 1})
        self.assertEqual(self.s.balances(self.a.id)["CR"], 500)
        led = self.s.ledger(self.a.id)[0]
        self.assertEqual((led["reason"], led["match_id"]), ("match_win", mid))
        self.end(winner=2)
        self.assertEqual(self.s.stats(self.a.id)["kills"], 6)
        self.assertEqual(self.s.stats(self.a.id)["losses"], 1)
        lb = self.s.leaderboard("kills")
        self.assertEqual([(p.id, v) for p, v in lb], [(self.a.id, 6), (self.b.id, 2)])

    def test_draw_and_double_end(self):
        mid = self.s.match_start("CA")
        self.s.match_end(mid, None, players=[{"player_id": self.a.id, "team": 1}])
        self.assertEqual(self.s.stats(self.a.id), {"matches": 1})
        with self.assertRaises(MbDataError):
            self.s.match_end(mid, None)
        with self.assertRaises(NotFound):
            self.s.match_end(999, None)

    def test_rebuild_stats(self):
        self.end(); self.end(winner=2)
        self.s.stat_add(self.a.id, "kills", 100)          # corrupt the cache
        self.s.stat_add(self.a.id, "time_played_s", 42)   # non-match stat survives
        st = self.s.rebuild_stats(self.a.id)
        self.assertEqual(st["kills"], 6)
        self.assertEqual(st["time_played_s"], 42)
        self.assertEqual(st["flag_caps"], 4)

    def test_match_end_is_atomic(self):
        mid = self.s.match_start("CA")
        with self.assertRaises(InsufficientFunds):
            self.s.match_end(mid, 1, players=[{"player_id": self.a.id, "team": 1, "kills": 9}],
                             rewards=[{"player_id": self.a.id, "currency": "CR", "delta": -1}])
        self.assertEqual(self.s.stats(self.a.id), {})          # rolled back
        self.assertIsNone(self.s._one("SELECT ended_at FROM match WHERE id=?", (mid,))[0])


class MatchScore(unittest.TestCase):
    # Verbatim from media/roids/specs/scoring/capture_the_flag.json
    CTF = {"xpBase": 100.0, "xpPerShipKill": 0.5, "xpPerShipKillAssist": 0.5,
           "xpPerTurretKill": 0.25, "xpPerFlagPickup": 1.5, "xpPerFlagKill": 0.75,
           "xpPerFlagRetrivial": 1.0, "xpPerFlagReturn": 0.25, "xpPerFlagCapture": 2.0,
           "xpBonusForPlaying": 5.0, "xpBonusForWinning": 5.0, "xpBonusPerMinuteRemaining": 0.0}
    CA = {"xpBase": 100.0, "xpPerShipKill": 0.25, "xpPerCarrierKill": 3.0,
          "xpPerTurretKill": 1.5, "xpPerTorpedoKill": 1.0, "xpPerTorpedoSuccess": 2.0,
          "xpBonusForPlaying": 5.0, "xpBonusForWinning": 5.0, "xpBonusPerMinuteRemaining": 1.0}

    def test_ctf_one_capture_win(self):
        self.assertEqual(mbdata.match_score(self.CTF, {"flag_caps": 1}, won=True), 1200)

    def test_ctf_loss_with_events(self):
        s = mbdata.match_score(self.CTF, {"kills": 2, "flag_returns": 4, "bogus": 9}, won=False)
        self.assertEqual(s, 100 * (5 + 2 * 0.5 + 4 * 0.25))

    def test_ca_win_with_time_bonus(self):
        s = mbdata.match_score(self.CA, {"carrier_kills": 1, "torpedo_hits": 3}, won=True,
                               minutes_remaining=2.5)
        self.assertEqual(s, 100 * (5 + 5 + 2.5 + 3 + 6))
        # Losers get no time bonus; missing keys count as 0.
        self.assertEqual(mbdata.match_score(self.CA, {}, won=False, minutes_remaining=9), 500)

    def test_empty_spec(self):
        self.assertEqual(mbdata.match_score({}, {"kills": 5}, won=True), 0)


class ShipProgress(unittest.TestCase):
    def test_roundtrip(self):
        s = mem_store(); p = s.player_for_steam(SID)
        self.assertEqual(s.ship_progress(p.id), {})
        s.set_ship_progress(p.id, "LT_FTR_1_GOV", xp_delta=10)
        s.set_ship_progress(p.id, "LT_FTR_1_GOV", xp_delta=5, upgrades={"Magazine": 2})
        s.set_ship_progress(p.id, "BMR_1", unlocked=False)
        self.assertEqual(s.ship_progress(p.id), {
            "LT_FTR_1_GOV": {"unlocked": True, "xp": 15, "upgrades": {"Magazine": 2}},
            "BMR_1": {"unlocked": False, "xp": 0, "upgrades": {}}})


class MigrationAndOps(unittest.TestCase):
    LEGACY = {
        "1": {"CustomizationData": {"HELPID_Main_Menu_First_Time": "1", "SMARTUI_LastGroupSelected": "2"},
              "KeyBindings": [], "ProfileItems": [], "VirtualCurrency": {"CR": 51000, "H3": 4990}},
        "3": {"CustomizationData": {}, "KeyBindings": [{"k": "v"}], "ProfileItems": [],
              "VirtualCurrency": {"CR": 0, "H3": 5000}},
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.jpath = os.path.join(self.tmp.name, "ubernet_profile.json")
        with open(self.jpath, "w") as f:
            json.dump(self.LEGACY, f)

    def tearDown(self):
        self.tmp.cleanup()

    def test_migrate_json(self):
        s = mem_store()
        got = s.migrate_json(self.jpath)
        self.assertEqual([p.id for p in got], [1, 3])
        self.assertEqual(got[0].steam_id, "legacy:1")
        self.assertEqual(s.balances(1), {"CR": 51000, "H3": 4990})
        self.assertEqual(s.profile(1)["CustomizationData"]["SMARTUI_LastGroupSelected"], "2")
        self.assertEqual(s.profile(3)["KeyBindings"], [{"k": "v"}])
        self.assertEqual(s.migrate_json(self.jpath), [])            # idempotent
        # A new Steam login skips the legacy id and does not collide.
        p = s.player_for_steam(SID)
        self.assertEqual(p.id, 4)

    def test_claim_legacy(self):
        s = mem_store(); s.migrate_json(self.jpath)
        fresh = s.player_for_steam(SID)                              # auto-created, no history
        claimed = s.claim(1, SID)
        self.assertEqual(claimed.steam_id, SID)
        self.assertIsNone(s.player_by_steam("legacy:1"))
        self.assertEqual(s.player_for_steam(SID).id, 1)             # now resolves to legacy row
        with self.assertRaises(NotFound):
            s.player(fresh.id)
        # Refuses when the fresh row has match history.
        p2 = s.player_for_steam("76561198000000009")
        mid = s.match_start("CA"); s.match_end(mid, 1, players=[{"player_id": p2.id, "team": 1}])
        with self.assertRaises(MbDataError):
            s.claim(3, "76561198000000009")

    def test_file_db_wal_two_processes_and_backup(self):
        path = os.path.join(self.tmp.name, "mb.db")
        s1 = Store(path)
        self.assertEqual(s1._one("PRAGMA journal_mode")[0], "wal")
        p = s1.player_for_steam(SID)
        s2 = Store(path)                                             # second "process"
        self.assertEqual(s2.player(p.id).steam_id, SID)
        s2.grant(p.id, "CR", -100, "spend")
        self.assertEqual(s1.balances(p.id)["CR"], 49900)
        self.assertEqual(s1.schema_version, mbdata.SCHEMA_VERSION)
        bak = s1.backup(os.path.join(self.tmp.name, "mb.bak"))
        c = sqlite3.connect(bak)
        self.assertEqual(c.execute("SELECT count(*) FROM player").fetchone()[0], 1)
        c.close()
        exp = s1.export()
        self.assertEqual(exp["player"][0]["steam_id"], SID)
        self.assertEqual(len(exp["ledger"]), 3)
        s1.close(); s2.close()

    def test_newer_schema_refused(self):
        path = os.path.join(self.tmp.name, "future.db")
        c = sqlite3.connect(path); c.execute("PRAGMA user_version=99"); c.close()
        with self.assertRaises(MbDataError):
            Store(path)

    def test_cli_smoke(self):
        path = os.path.join(self.tmp.name, "cli.db")
        import io, contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mbdata._cli(["--db", path, "migrate-json", self.jpath])
            mbdata._cli(["--db", path, "rename", "1", "Sol"])
            mbdata._cli(["--db", path, "grant", "1", "CR", "-1000", "test"])
            mbdata._cli(["--db", path, "players"])
        text = out.getvalue()
        self.assertIn("Sol", text)
        self.assertIn("CR=50000", text)


if __name__ == "__main__":
    unittest.main()
