"""Where the server keeps its data: the player DB, admin token, logs, status files, backups.

Default = a per-user folder, so the accounts survive deleting / re-cloning the repo:
  Linux   $XDG_DATA_HOME/moonbreakers  (~/.local/share/moonbreakers)
  Windows %APPDATA%\\MoonBreakers
  macOS   ~/Library/Application Support/MoonBreakers
MB_DATA_DIR (env) or the server manager's `data_dir` setting override it (Docker sets
MB_DATA_DIR=/data/state).

Until 2026-11-30 the default was the repo root; migrate_legacy() moves an existing DB + token
+ profile + backups from there into the new folder once, the first time a server starts.
"""
import os
import shutil
import sqlite3
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_FILE = "moonbreakers.db"
# Things worth keeping from the old repo-root layout. Logs and status files are regenerated.
LEGACY_FILES = (DB_FILE, "admin.token", "ubernet_profile.json")
LEGACY_DIRS = ("backups",)


def default_data_dir():
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        return os.path.join(os.environ.get("APPDATA") or home, "MoonBreakers")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Application Support", "MoonBreakers")
    return os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"),
                        "moonbreakers")


def data_dir():
    """MB_DATA_DIR, else the per-user default. No side effects."""
    return os.environ.get("MB_DATA_DIR") or default_data_dir()


def game_dir():
    """The Moon Breakers install: MB_GAMEDIR, else the first Steam library that has it, else
    the default Steam path (which may not exist)."""
    env = os.environ.get("MB_GAMEDIR")
    if env:
        return env
    try:
        from mblauncher import steam
        found = steam.find_game_dirs()
        if found:
            return found[0]
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), ".local", "share", "Steam", "steamapps",
                        "common", "Moon Breakers")


def _manager_alive(legacy):
    """A server manager recorded in the old folder's pidfile and still running."""
    import json
    try:
        with open(os.path.join(legacy, "server_manager.pids.json"), encoding="utf-8") as fh:
            pid = int(json.load(fh).get("manager") or 0)
    except (OSError, ValueError, TypeError):
        return False
    if pid <= 0 or pid == os.getpid() or sys.platform == "win32":   # os.kill(pid, 0) = Ctrl-C there
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _db_in_use(path):
    """True when another process holds a write lock on the DB (a server still running on it)."""
    if _manager_alive(os.path.dirname(path)):
        return True
    try:
        con = sqlite3.connect(path, timeout=0.2)
        try:
            con.execute("BEGIN EXCLUSIVE")
            con.execute("ROLLBACK")
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")   # fold the -wal into the main file
        finally:
            con.close()
        return False
    except sqlite3.OperationalError:
        return True


def migrate_legacy(dest, legacy=REPO_ROOT, log=print):
    """Move the old repo-root data into `dest`, once: only when `dest` has no DB yet and the
    repo root has one. Returns the names moved ([] when there was nothing to do)."""
    if os.path.abspath(dest) == os.path.abspath(legacy):
        return []
    old_db, new_db = os.path.join(legacy, DB_FILE), os.path.join(dest, DB_FILE)
    if os.path.exists(new_db) or not os.path.isfile(old_db):
        return []
    if _db_in_use(old_db):
        log(f"[data] not moving {old_db}: a server still has it open — stop it and start again")
        return []
    os.makedirs(dest, exist_ok=True)
    moved = []
    for name in LEGACY_FILES:
        src = os.path.join(legacy, name)
        if os.path.isfile(src) and not os.path.exists(os.path.join(dest, name)):
            shutil.move(src, os.path.join(dest, name))
            moved.append(name)
    for suffix in ("-wal", "-shm"):                  # empty after the checkpoint above
        try:
            os.remove(old_db + suffix)
        except OSError:
            pass
    for name in LEGACY_DIRS:
        src = os.path.join(legacy, name)
        if os.path.isdir(src) and not os.path.exists(os.path.join(dest, name)):
            shutil.move(src, os.path.join(dest, name))
            moved.append(name + "/")
    if moved:
        log(f"[data] moved {', '.join(moved)} from {legacy} to {dest}")
    return moved


def resolve_data_dir(log=print):
    """For a server process starting up: MB_DATA_DIR if set, else the per-user default with the
    one-time legacy move applied. Creates the folder."""
    env = os.environ.get("MB_DATA_DIR")
    if env:
        os.makedirs(env, exist_ok=True)
        return env
    dest = default_data_dir()
    migrate_legacy(dest, log=log)
    os.makedirs(dest, exist_ok=True)
    return dest
