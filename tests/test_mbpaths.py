"""mbpaths: per-user data folder + the one-time move from the old repo-root layout."""
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import mbpaths  # noqa: E402


def make_db(path, rows=3):
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (x INTEGER)")
    con.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)])
    con.commit()
    return con          # left open: its rows are still in the -wal file


class MigrateLegacy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.path.join(self.tmp.name, "repo")
        self.new = os.path.join(self.tmp.name, "data")
        os.makedirs(os.path.join(self.old, "backups"))
        with open(os.path.join(self.old, "admin.token"), "w") as fh:
            fh.write("tok")
        with open(os.path.join(self.old, "backups", "b1.db"), "w") as fh:
            fh.write("x")

    def tearDown(self):
        self.tmp.cleanup()

    def test_moves_db_with_wal_rows_token_and_backups(self):
        con = make_db(os.path.join(self.old, mbpaths.DB_FILE), rows=5)
        con.close()
        moved = mbpaths.migrate_legacy(self.new, legacy=self.old, log=lambda m: None)
        self.assertEqual(moved, [mbpaths.DB_FILE, "admin.token", "backups/"])
        con = sqlite3.connect(os.path.join(self.new, mbpaths.DB_FILE))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM t").fetchone()[0], 5)
        con.close()
        self.assertFalse(os.path.exists(os.path.join(self.old, mbpaths.DB_FILE)))
        self.assertFalse(os.path.exists(os.path.join(self.old, mbpaths.DB_FILE + "-wal")))
        self.assertTrue(os.path.isfile(os.path.join(self.new, "backups", "b1.db")))

    def test_never_overwrites_an_existing_db(self):
        make_db(os.path.join(self.old, mbpaths.DB_FILE)).close()
        os.makedirs(self.new)
        make_db(os.path.join(self.new, mbpaths.DB_FILE), rows=1).close()
        self.assertEqual(mbpaths.migrate_legacy(self.new, legacy=self.old, log=lambda m: None), [])
        self.assertTrue(os.path.exists(os.path.join(self.old, mbpaths.DB_FILE)))

    def test_nothing_to_move(self):
        self.assertEqual(mbpaths.migrate_legacy(self.new, legacy=self.old, log=lambda m: None), [])
        self.assertFalse(os.path.exists(self.new))

    def test_skips_while_db_is_locked(self):
        path = os.path.join(self.old, mbpaths.DB_FILE)
        make_db(path).close()
        holder = sqlite3.connect(path)
        holder.execute("BEGIN EXCLUSIVE")
        try:
            msgs = []
            self.assertEqual(mbpaths.migrate_legacy(self.new, legacy=self.old, log=msgs.append), [])
            self.assertTrue(msgs and "still has it open" in msgs[0])
        finally:
            holder.rollback()
            holder.close()

    def test_env_overrides_default(self):
        old = os.environ.get("MB_DATA_DIR")
        os.environ["MB_DATA_DIR"] = self.new
        try:
            self.assertEqual(mbpaths.data_dir(), self.new)
            self.assertEqual(mbpaths.resolve_data_dir(log=lambda m: None), self.new)
            self.assertTrue(os.path.isdir(self.new))
        finally:
            if old is None:
                os.environ.pop("MB_DATA_DIR")
            else:
                os.environ["MB_DATA_DIR"] = old


if __name__ == "__main__":
    unittest.main()
