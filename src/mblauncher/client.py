"""Player-side core: server addresses + status, patching the client exe, launching the game.

The game's UberNet URL is a string baked into the exe (docs/ARCHITECTURE.md §2), so the
launcher keeps its own patched copy, mb_launcher.exe, next to the Steam files and re-bakes
it whenever the target server or client options change. Older hand-built copies (mb_server.exe,
mb_lan.exe) are left alone.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional

from . import APPID, ROOT, SRC, VERSION, settings, steam

sys.path.insert(0, SRC)                               # src/patch_url_permanent.py
import patch_url_permanent as patcher  # noqa: E402

SETTINGS_FILE = "launcher.json"
CLIENT_EXE = "mb_launcher.exe"
GAME_MODE_ARG = "standalone-build"
DEFAULT_UBERNET_PORT = 8080
# sha256 of mb_debug.exe as shipped by Steam (depot 208031, build 8958).
PRISTINE_SHA256 = "ebcb5137762faadd40ec4243d7f0844d9947d101de3a2c72e930c8a20cb89569"

LAUNCH_METHODS = {
    "auto": "Automatic",
    "proton": "Proton (Steam's, direct)",
    "protontricks": "protontricks-launch",
    "wine": "Wine",
    "native": "Native (Windows)",
}

CLIENT_DEFAULTS = {
    "game_dir": "",                                 # "" = auto-detect from Steam libraries
    "servers": [{"name": "This computer", "address": "localhost"}],
    "last_server": "localhost",
    "launch_method": "auto",
    "proton": "",                                   # "" = Steam's choice for the game / newest GE
    "send_hz": 30,                                  # patch 4: ship state-send rate
    "launch_countdown": True,                       # patch 3 off = real "Launching in N"
    "close_on_launch": False,
    "view_far": 20000,                              # patch 8: camera far plane (stock 8000)
    "ui_keep_focus": True,                          # patch 9: HUD keeps running unfocused
    "player_name": "",                              # "" = the Steam persona name
}


class LaunchError(Exception):
    """Something the player has to fix before the game can start (message is user-facing)."""


def load_settings():
    return settings.load(SETTINGS_FILE, CLIENT_DEFAULTS)


def save_settings(data):
    return settings.save(SETTINGS_FILE, data)


# ── server addresses ──────────────────────────────────────────────────────────

def parse_address(address, default_port=DEFAULT_UBERNET_PORT):
    """'host', 'host:port' or 'http://host:port/' -> (host, port)."""
    text = (address or "").strip()
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.strip("/")
    if not text:
        raise ValueError("Enter a server address, e.g. 192.168.1.50")
    if text.startswith("["):
        raise ValueError("IPv6 addresses aren't supported by the game client")
    host, sep, port = text.rpartition(":")
    if not sep:
        host, port = text, str(default_port)
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"Bad port in '{address}'")
    if not host or any(c.isspace() or c in "/?#@:" for c in host):
        raise ValueError(f"Bad host in '{address}'")
    return host, int(port)


def server_url(address):
    host, port = parse_address(address)
    url = f"http://{host}:{port}/"
    if len(url) > patcher.URL_CAP - 1:
        raise ValueError(f"'{address}' is too long: the game stores the server URL in "
                         f"{patcher.URL_CAP - 1} characters and {url} has {len(url)}. "
                         f"Use the server's IP address instead.")
    return url


@dataclass
class ServerStatus:
    online: bool
    info: Optional[dict] = None       # GET /launcher/info; None for an older server without it
    ping_ms: Optional[float] = None
    error: str = ""


_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # LAN addresses: skip proxies


def query_server(address, timeout=2.5):
    try:
        base = server_url(address)
    except ValueError as e:
        return ServerStatus(False, error=str(e))
    t0 = time.monotonic()
    try:
        with _NO_PROXY.open(base + "launcher/info", timeout=timeout) as resp:
            info = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError:
        return ServerStatus(True, None, (time.monotonic() - t0) * 1000.0)
    except urllib.error.URLError as e:
        return ServerStatus(False, error=str(getattr(e, "reason", e)))
    except (OSError, ValueError) as e:
        return ServerStatus(False, error=str(e))
    ms = (time.monotonic() - t0) * 1000.0
    if not isinstance(info, dict) or not isinstance(info.get("modes"), list):
        info = None          # an older ubernet_stub answers unknown GETs with {"result":"Success"}
    return ServerStatus(True, info, ms)


def version_tuple(text):
    nums = [int(n) for n in re.findall(r"\d+", str(text or ""))][:3]
    return tuple(nums + [0] * (3 - len(nums)))


def needs_update(info):
    """True when the server asks for a newer launcher than this one."""
    want = ((info or {}).get("launcher") or {}).get("min_version")
    return bool(want) and version_tuple(VERSION) < version_tuple(want)


def player_name(prefs):
    """(steam_id, name) this machine's player should appear as, or None: the Settings name,
    else the Steam persona of the account last signed in to Steam."""
    account = steam.steam_account()
    if account is None:
        return None
    name = " ".join((prefs.get("player_name") or account.persona or "").split())[:32]
    return (account.steam_id, name) if name else None


def announce_name(address, prefs, info, timeout=2.5):
    """Tell a server that supports it which name to show for this Steam account (the game's
    login carries no name). Returns the name the server will use, or None."""
    if "names" not in ((info or {}).get("features") or []):
        return None
    ident = player_name(prefs)
    if ident is None:
        return None
    req = urllib.request.Request(server_url(address) + "launcher/name", method="POST",
                                 data=json.dumps({"steam_id": ident[0], "name": ident[1]}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with _NO_PROXY.open(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}").get("display_name")
    except (urllib.error.URLError, OSError, ValueError):
        return None


# ── client exe ────────────────────────────────────────────────────────────────

def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_source(game_dir):
    """(path, sha256) of the unpatched client: the known Steam build if present, else the
    first candidate (bake() still verifies every byte it changes)."""
    candidates = [os.path.join(game_dir, n) for n in steam.SOURCE_EXES
                  if os.path.isfile(os.path.join(game_dir, n))]
    if not candidates:
        raise LaunchError(f"mb_debug.exe not found in {game_dir} — pick the Moon Breakers "
                          f"install folder in Settings.")
    hashes = [(p, file_sha256(p)) for p in candidates]
    return next((ph for ph in hashes if ph[1] == PRISTINE_SHA256), hashes[0])


def patch_options(prefs, info=None):
    """Patch options for bake(): the player's client prefs plus what the server dictates
    (the S&D kill target the HUD meter divides by must equal the server's win limit)."""
    opts = {"send_hz": float(prefs.get("send_hz") or 30),
            "launch_countdown": bool(prefs.get("launch_countdown", True))}
    view_far = prefs.get("view_far", 20000)
    opts["view_far"] = view_far if view_far in (8000, 15000, 20000) else 20000
    opts["ui_keep_focus"] = bool(prefs.get("ui_keep_focus", True))
    kills = ((info or {}).get("client") or {}).get("sad_kills")
    if isinstance(kills, int) and kills > 0:
        opts["sad_kills"] = kills
    return opts


# Hash of the patcher AS LOADED: hashing the file at bake time let a launcher that was opened before
# a patcher update record the new hash for a bake done with the old code (2026-12-01: the chat-gate
# patch was missing, but the marker said "current").
PATCHER_SHA256 = file_sha256(patcher.__file__)


def ensure_client(game_dir, url, options, exe_name=CLIENT_EXE, log=print):
    """Bake <game_dir>/<exe_name> for url unless the marker says it's already current.
    Returns (exe path, whether it was rebuilt)."""
    out = os.path.join(game_dir, exe_name)
    marker = os.path.join(game_dir, f".{exe_name}.baked.json")
    src, sha = find_source(game_dir)
    want = {"url": url, "options": options, "source_sha256": sha,
            "patcher_sha256": PATCHER_SHA256}
    try:
        with open(marker, encoding="utf-8") as fh:
            have = json.load(fh)
    except (OSError, ValueError):
        have = None
    if have == want and os.path.isfile(out):
        return out, False
    log(f"Patching {os.path.basename(src)} -> {exe_name} for {url}")
    try:
        patcher.bake(src, out, url, **options)
    except patcher.PatchError as e:
        raise LaunchError(f"{os.path.basename(src)} isn't the Steam build the patches expect ({e}). "
                          f"Verify the game files in Steam and try again.") from e
    except PermissionError as e:
        raise LaunchError(f"Couldn't write {out} — close the game if it's running ({e}).") from e
    with open(marker, "w", encoding="utf-8") as fh:
        json.dump(want, fh, indent=2)
    return out, True


def ensure_steam_appid(game_dir):
    """steam_appid.txt lets the exe start outside Steam (otherwise steam_api relaunches it
    through Steam, i.e. the unpatched game)."""
    path = os.path.join(game_dir, "steam_appid.txt")
    if not os.path.isfile(path):
        with open(path, "w", encoding="ascii") as fh:
            fh.write(APPID)


# ── launching ─────────────────────────────────────────────────────────────────

def _flatpak_protontricks():
    for base in (os.path.expanduser("~/.local/share/flatpak"), "/var/lib/flatpak"):
        if os.path.isdir(os.path.join(base, "app", "com.github.Matoking.protontricks")) and shutil.which("flatpak"):
            return ["flatpak", "run", "--command=protontricks-launch", "com.github.Matoking.protontricks"]
    return None


def available_methods(game_dir=None):
    """Usable launch methods, best first. protontricks leads when Steam already created the
    game's Proton prefix (the path the old run_game.sh always used); direct Proton creates one."""
    if sys.platform == "win32":
        return ["native"]
    protontricks = bool(shutil.which("protontricks-launch") or _flatpak_protontricks())
    compat = steam.compat_data_dir(game_dir) if game_dir else None
    prefix_ready = bool(compat and os.path.isdir(os.path.join(compat, "pfx")))
    methods = []
    if protontricks and prefix_ready:
        methods.append("protontricks")
    if steam.proton_builds():
        methods.append("proton")
    if protontricks and not prefix_ready:
        methods.append("protontricks")
    if shutil.which("wine"):
        methods.append("wine")
    return methods


def resolve_method(prefs):
    if sys.platform == "win32":
        return "native"
    method = prefs.get("launch_method") or "auto"
    if method != "auto":
        return method
    methods = available_methods(prefs.get("game_dir"))
    if not methods:
        raise LaunchError("Nothing found that can run the Windows game: install Proton through Steam "
                          "(Steam > Settings > Compatibility), protontricks, or Wine.")
    return methods[0]


def build_launch(prefs, game_dir, exe):
    """(argv, env overrides, description) for the chosen launch method."""
    method = resolve_method(prefs)
    env = {"WINEDEBUG": "-all", "SteamAppId": APPID, "SteamGameId": APPID}
    if method == "native":
        return [exe, GAME_MODE_ARG], {}, "native"
    if method == "proton":
        build = steam.pick_proton(prefs.get("proton", ""))
        if build is None:
            raise LaunchError("No Proton build found. Install one in Steam (Settings > Compatibility) "
                              "or pick another launch method.")
        compat = steam.compat_data_dir(game_dir) or os.path.join(settings.config_dir(), "prefix")
        os.makedirs(compat, exist_ok=True)
        roots = steam.steam_roots()
        env.update(STEAM_COMPAT_DATA_PATH=compat,
                   STEAM_COMPAT_CLIENT_INSTALL_PATH=roots[0] if roots else os.path.expanduser("~/.steam/steam"))
        return [build.script, "run", exe, GAME_MODE_ARG], env, f"Proton {build.name}"
    if method == "protontricks":
        cmd = ["protontricks-launch"] if shutil.which("protontricks-launch") else _flatpak_protontricks()
        if not cmd:
            raise LaunchError("protontricks-launch isn't installed.")
        build = steam.pick_proton(prefs.get("proton", ""))
        if build:
            env["PROTON_VERSION"] = build.name
        return (cmd + ["--appid", APPID, "--no-term", "--cwd-app", exe, GAME_MODE_ARG], env,
                f"protontricks ({build.name})" if build else "protontricks")
    if method == "wine":
        if not shutil.which("wine"):
            raise LaunchError("wine isn't installed.")
        return ["wine", exe, GAME_MODE_ARG], env, "Wine"
    raise LaunchError(f"Unknown launch method '{method}'.")


def launch(prefs, game_dir, exe, log_path):
    """Start the game detached from the launcher; output goes to log_path."""
    argv, env_over, desc = build_launch(prefs, game_dir, exe)
    env = dict(os.environ, **env_over)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    with open(log_path, "w", encoding="utf-8") as logf:
        logf.write(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} {desc}: {' '.join(argv)}\n")
        logf.flush()
        proc = subprocess.Popen(argv, cwd=game_dir, env=env, stdin=subprocess.DEVNULL,
                                stdout=logf, stderr=subprocess.STDOUT, **kwargs)
    return proc, desc
