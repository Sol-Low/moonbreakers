"""Find Steam, its library folders, the Moon Breakers install, and Proton builds."""
import glob
import os
import re
import sys
from collections import namedtuple

from . import APPID, vdf

GAME_FOLDER = "Moon Breakers"
# The pristine client the launcher patches. Dev boxes keep a clean copy as .orig because
# older tooling patched mb_debug.exe in place; a fresh Steam install only has mb_debug.exe.
SOURCE_EXES = ("mb_debug.exe.orig", "mb_debug.exe")

ProtonBuild = namedtuple("ProtonBuild", "name script")
SteamAccount = namedtuple("SteamAccount", "steam_id persona")


def steam_account(roots=None):
    """The Steam account last signed in on this machine (config/loginusers.vdf), or None."""
    for root in steam_roots() if roots is None else roots:
        try:
            users = vdf.get(vdf.load(os.path.join(root, "config", "loginusers.vdf")), "users") or {}
        except (OSError, ValueError):
            continue
        accounts = [(sid, u) for sid, u in users.items() if isinstance(u, dict) and sid.isdigit()]
        if accounts:
            sid, user = next((a for a in accounts if vdf.get(a[1], "MostRecent") == "1"), accounts[0])
            return SteamAccount(sid, vdf.get(user, "PersonaName") or "")
    return None


def candidate_roots():
    """Places a Steam client install may live, most likely first. MB_STEAM_ROOTS
    (os.pathsep-separated) replaces the list — for tests and unusual installs."""
    env = os.environ.get("MB_STEAM_ROOTS")
    if env is not None:
        return [p for p in env.split(os.pathsep) if p]
    home = os.path.expanduser("~")
    roots = []
    if sys.platform == "win32":
        try:
            import winreg
            for hive, sub, name in (
                    (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                    (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath")):
                try:
                    with winreg.OpenKey(hive, sub) as key:
                        roots.append(winreg.QueryValueEx(key, name)[0])
                except OSError:
                    pass
        except ImportError:
            pass
        for var in ("ProgramFiles(x86)", "ProgramFiles"):
            if os.environ.get(var):
                roots.append(os.path.join(os.environ[var], "Steam"))
    elif sys.platform == "darwin":
        roots.append(os.path.join(home, "Library", "Application Support", "Steam"))
    else:
        data = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
        roots += [os.path.join(data, "Steam"),
                  os.path.join(home, ".steam", "steam"),
                  os.path.join(home, ".steam", "root"),
                  os.path.join(home, ".var", "app", "com.valvesoftware.Steam", ".local", "share", "Steam"),
                  os.path.join(home, "snap", "steam", "common", ".local", "share", "Steam")]
    return roots


def _dedupe(paths):
    seen, out = set(), []
    for p in paths:
        real = os.path.normcase(os.path.realpath(p))
        if real not in seen:
            seen.add(real)
            out.append(os.path.normpath(p))
    return out


def steam_roots():
    return _dedupe(r for r in candidate_roots() if os.path.isdir(os.path.join(r, "steamapps")))


def library_folders(root):
    """The root itself plus every extra library listed in steamapps/libraryfolders.vdf."""
    libs = [root]
    try:
        data = vdf.load(os.path.join(root, "steamapps", "libraryfolders.vdf"))
    except (OSError, ValueError):
        return libs
    for entry in (vdf.get(data, "libraryfolders") or {}).values():
        path = vdf.get(entry, "path") if isinstance(entry, dict) else entry   # old format: "1" "D:\\Lib"
        if isinstance(path, str) and os.path.isdir(os.path.join(path, "steamapps")):
            libs.append(path)
    return _dedupe(libs)


def is_game_dir(path):
    return bool(path) and os.path.isdir(os.path.join(path, "media")) and any(
        os.path.isfile(os.path.join(path, exe)) for exe in SOURCE_EXES)


def find_game_dirs(roots=None):
    found = []
    for root in steam_roots() if roots is None else roots:
        for lib in library_folders(root):
            try:
                acf = vdf.load(os.path.join(lib, "steamapps", f"appmanifest_{APPID}.acf"))
                installdir = vdf.get(acf, "AppState", "installdir") or GAME_FOLDER
            except (OSError, ValueError):
                installdir = GAME_FOLDER
            path = os.path.join(lib, "steamapps", "common", installdir)
            if is_game_dir(path):
                found.append(path)
    return _dedupe(found)


def library_for_game(game_dir):
    """<lib>/steamapps/common/<game> -> <lib>, or None for a folder outside a Steam library."""
    common = os.path.dirname(os.path.abspath(game_dir))
    steamapps = os.path.dirname(common)
    if os.path.basename(common).lower() == "common" and os.path.basename(steamapps).lower() == "steamapps":
        return os.path.dirname(steamapps)
    return None


def compat_data_dir(game_dir):
    """Steam's Proton prefix folder for the game (it may not exist yet)."""
    lib = library_for_game(game_dir)
    return os.path.join(lib, "steamapps", "compatdata", APPID) if lib else None


def proton_builds(roots=None):
    roots = steam_roots() if roots is None else roots
    dirs = []
    for root in roots:
        dirs += sorted(glob.glob(os.path.join(root, "compatibilitytools.d", "*")))
        for lib in library_folders(root):
            dirs += sorted(glob.glob(os.path.join(lib, "steamapps", "common", "Proton*")))
    dirs += sorted(glob.glob("/usr/share/steam/compatibilitytools.d/*"))
    builds, seen = [], set()
    for d in dirs:
        script = os.path.join(d, "proton")
        name = os.path.basename(d)
        if os.path.isfile(script) and name not in seen:
            seen.add(name)
            builds.append(ProtonBuild(name, script))
    return builds


def configured_proton(roots=None):
    """The compatibility tool the user picked for Moon Breakers in Steam, if any."""
    for root in steam_roots() if roots is None else roots:
        try:
            cfg = vdf.load(os.path.join(root, "config", "config.vdf"))
        except (OSError, ValueError):
            continue
        name = vdf.get(cfg, "InstallConfigStore", "Software", "Valve", "Steam",
                       "CompatToolMapping", APPID, "name")
        if name:
            return name
    return None


def pick_proton(preferred="", roots=None):
    """A ProtonBuild: the named one, else Steam's choice for the game, else a GE build
    (runs outside Steam's runtime container), else the first found."""
    builds = proton_builds(roots)
    if not builds:
        return None
    by_name = {b.name: b for b in builds}
    for name in (preferred, configured_proton(roots)):
        if name and name in by_name:
            return by_name[name]
    ge = sorted((b for b in builds if "ge-proton" in b.name.lower()), key=lambda b: _natural(b.name))
    return ge[-1] if ge else builds[0]


def _natural(name):
    """Sort key that orders GE-Proton9-27 before GE-Proton10-34."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]
