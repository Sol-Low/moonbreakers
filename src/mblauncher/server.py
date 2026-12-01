"""Host-side core: server settings -> stub processes (ubernet_stub + one gs_stub per game mode),
and a Supervisor that runs, restarts and stops them. Used by server_manager.py (GUI and
--headless); `mb host --bg` / `mb stop` are the scripted equivalent."""
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import mbpaths  # noqa: E402  (src/ is on sys.path for every entry point)

from . import MIN_LAUNCHER_VERSION, ROOT, SRC, settings, steam

SETTINGS_FILE = "server.json"
PIDFILE = "server_manager.pids.json"
STATUS_FRESH_S = 10.0        # gs_stub rewrites its status file every 2 s
RESTART_LIMIT = 5            # crashes inside RESTART_WINDOW_S before auto-restart gives up
RESTART_WINDOW_S = 300.0
RESTART_DELAY_S = 2.0
LOG_LINES = 3000             # per-process output kept in memory for the GUI
BACKUPS_KEPT = 10            # player-DB copies kept in <data>/backups (one per server start)
UBERNET_LABEL = "UberNet (login + matchmaking)"

# Game modes = UberNet "regions" (ubernet_stub GAME_REGIONS); ids = gs_stub MB_GAME_MODE.
MODES = (
    {"key": "ca",  "mode": 0, "name": "Carrier Assault",    "port": 9090, "log": "gs_stub.log"},
    {"key": "sad", "mode": 1, "name": "Search and Destroy", "port": 9093, "log": "gs_stub_sad.log"},
    {"key": "ctf", "mode": 2, "name": "Capture the Flag",   "port": 9092, "log": "gs_stub_ctf.log"},
)

SERVER_DEFAULTS = {
    "name": "Moon Breakers server",
    "motd": "",
    "advertise_ip": "",          # "" = auto-detect this machine's LAN address
    "ubernet_port": 8080,
    "websocket_port": 9091,
    "modes": {m["key"]: {"enabled": True, "port": m["port"]} for m in MODES},
    "game_dir": "",              # ship/turret specs + collision meshes; "" = auto-detect
    "data_dir": "",              # player DB, logs, status files; "" = the per-user folder (mbpaths)
    "match_minutes": 15,         # 0 = no match clock
    "lobby_seconds": 120,
    "wave_seconds": 15,          # launch waves: seconds between tube launches, 0 = launch on pick
    "target_dummies": False,     # practice bots; off for real matches
    "rematch": True,
    "auto_restart": True,
    "admin_token": "",           # s72: admin API token; "" = the stubs generate <data>/admin.token
    "extra_env": "",             # KEY=VALUE lines: any other gs_stub / ubernet_stub knob
}


class ServerError(Exception):
    """A problem the host has to fix (message is user-facing)."""


def load_settings(path=None):
    return settings.load(SETTINGS_FILE, SERVER_DEFAULTS, path)


def save_settings(data, path=None):
    return settings.save(SETTINGS_FILE, data, path)


# ── network helpers ──────────────────────────────────────────────────────────

def detect_lan_ip():
    """The address this machine uses to reach other hosts (a UDP connect sends nothing)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def local_ipv4s():
    ips = [detect_lan_ip()]
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.append(info[4][0])
    except OSError:
        pass
    out = []
    for ip in ips:
        if ip not in out and not ip.startswith("127."):
            out.append(ip)
    return out


def port_free(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name != "nt":       # POSIX REUSEADDR only ignores TIME_WAIT, like the stubs' own bind
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


# ── settings -> processes ────────────────────────────────────────────────────

def parse_env_lines(text):
    env = {}
    for n, raw in enumerate((text or "").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key or not key.replace("_", "").isalnum():
            raise ValueError(f"Extra settings line {n}: expected KEY=VALUE, got '{line}'")
        env[key] = value.strip()
    return env


def data_dir(cfg):
    """The server's data folder: the data_dir setting, else the per-user default (mbpaths)."""
    return cfg.get("data_dir") or mbpaths.default_data_dir()


def game_dir(cfg):
    return cfg.get("game_dir") or next(iter(steam.find_game_dirs()), "")


def specs_dir(gd):
    return os.path.join(gd, "media", "roids", "specs", "ships")


def enabled_modes(cfg):
    return [m for m in MODES if (cfg.get("modes") or {}).get(m["key"], {}).get("enabled")]


def mode_port(cfg, mode):
    return int((cfg.get("modes") or {}).get(mode["key"], {}).get("port", mode["port"]))


def validate(cfg):
    errors = []
    modes = enabled_modes(cfg)
    if not modes:
        errors.append("Enable at least one game mode.")
    seen = {}
    for label, port in ([("UberNet HTTP", cfg.get("ubernet_port")), ("UberNet WebSocket", cfg.get("websocket_port"))]
                        + [(m["name"], (cfg.get("modes") or {}).get(m["key"], {}).get("port")) for m in modes]):
        try:
            port = int(port)
        except (TypeError, ValueError):
            errors.append(f"{label}: the port must be a number.")
            continue
        if not 0 < port < 65536:
            errors.append(f"{label}: port {port} is out of range.")
        elif port in seen:
            errors.append(f"{label} and {seen[port]} both use port {port}.")
        seen[port] = label
    gd = game_dir(cfg)
    if not gd:
        errors.append("Game folder not found — set it in Settings (the server reads ship specs from the game files).")
    elif not os.path.isdir(specs_dir(gd)):
        errors.append(f"{gd} has no media/roids/specs/ships — pick the Moon Breakers install folder.")
    for key, label in (("match_minutes", "Match length"), ("lobby_seconds", "Lobby time"),
                       ("wave_seconds", "Launch wave")):
        try:
            if float(cfg.get(key)) < 0:
                raise ValueError
        except (TypeError, ValueError):
            errors.append(f"{label} must be a number ≥ 0.")
    try:
        parse_env_lines(cfg.get("extra_env"))
    except ValueError as e:
        errors.append(str(e))
    return errors


@dataclass
class ProcSpec:
    key: str
    label: str
    script: str
    port: int
    env: dict
    log_path: str          # the stub's own log file


def build_specs(cfg):
    data = data_dir(cfg)
    ports = {m["key"]: mode_port(cfg, m) for m in MODES}
    base = {
        "MB_DATA_DIR": data,
        "MB_SPECS_DIR": specs_dir(game_dir(cfg)),
        "MB_SERVER_IP": (cfg.get("advertise_ip") or "").strip() or detect_lan_ip(),
        "UBERNET_PORT": str(int(cfg["ubernet_port"])),
        "WEBSOCKET_PORT": str(int(cfg["websocket_port"])),
        "GAMESERVER_PORT": str(ports["ca"]),
        "GAMESERVER_PORT_SAD": str(ports["sad"]),
        "GAMESERVER_PORT_CTF": str(ports["ctf"]),
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    token = (cfg.get("admin_token") or "").strip()
    if token:
        base["MB_ADMIN_TOKEN"] = token
    gameplay = {
        "MB_MATCH_SECS": f"{float(cfg['match_minutes']) * 60:g}",
        "MB_LOBBY_SECS": f"{float(cfg['lobby_seconds']):g}",
        "MB_WAVE_SECS": f"{float(cfg.get('wave_seconds', 15)):g}",
        "MB_DUMMIES": "1" if cfg.get("target_dummies") else "0",
        "MB_REMATCH": "1" if cfg.get("rematch", True) else "0",
    }
    extra = parse_env_lines(cfg.get("extra_env"))
    modes = enabled_modes(cfg)
    specs = [ProcSpec("ubernet", UBERNET_LABEL, "ubernet_stub.py", int(cfg["ubernet_port"]),
                      {**base, **gameplay, **extra,
                       "MB_SERVER_NAME": cfg.get("name") or SERVER_DEFAULTS["name"],
                       "MB_SERVER_MOTD": cfg.get("motd") or "",
                       "MB_MIN_LAUNCHER_VERSION": MIN_LAUNCHER_VERSION,
                       "MB_ENABLED_MODES": ",".join(str(m["mode"]) for m in modes)},
                      os.path.join(data, "ubernet_stub.log"))]
    for m in modes:
        specs.append(ProcSpec(m["key"], m["name"], "gs_stub.py", ports[m["key"]],
                              {**base, **gameplay, **extra,
                               "MB_GAME_MODE": str(m["mode"]),
                               "GAMESERVER_PORT": str(ports[m["key"]]),
                               "MB_GS_LOG": os.path.join(data, m["log"])},
                              os.path.join(data, m["log"])))
    return specs


def api_url(cfg):
    """Where this host's admin / monitoring API answers (ubernet_stub /api/v1)."""
    return f"http://127.0.0.1:{int(cfg['ubernet_port'])}"


def api_client(cfg, timeout=5.0):
    """An AdminClient for the local server: the settings' admin_token, else <data>/admin.token."""
    from .admin_client import AdminClient, find_token
    token = (cfg.get("admin_token") or "").strip() or find_token(data_dir(cfg), env={})
    return AdminClient(api_url(cfg), token, timeout)


def read_status(data, ports):
    """{port: gs_stub status dict} for game servers that reported in the last few seconds."""
    out, now = {}, time.time()
    for port in ports:
        try:
            with open(os.path.join(data, "status", f"gs_{port}.json"), encoding="utf-8") as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(st, dict) and now - float(st.get("updated", 0)) <= STATUS_FRESH_S:
            out[port] = st
    return out


def backup_player_db(data):
    """Copy <data>/moonbreakers.db into <data>/backups/ with SQLite's online backup (safe while
    stubs use it), keeping the newest BACKUPS_KEPT. Returns the copy's path, or None if there's
    no database yet."""
    src_path = os.path.join(data, "moonbreakers.db")
    if not os.path.isfile(src_path):
        return None
    folder = os.path.join(data, "backups")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, time.strftime("moonbreakers-%Y%m%d-%H%M%S.db"))
    src = sqlite3.connect(src_path)
    try:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    copies = sorted(f for f in os.listdir(folder) if f.startswith("moonbreakers-") and f.endswith(".db"))
    for name in copies[:-BACKUPS_KEPT]:
        os.remove(os.path.join(folder, name))
    return dest


def open_player_store(cfg):
    if SRC not in sys.path:
        sys.path.insert(0, SRC)
    import mbdata
    return mbdata.Store(os.path.join(data_dir(cfg), "moonbreakers.db"))


# ── stale processes from a previous manager run (Linux: /proc) ────────────────

def _cmdline(pid):
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as fh:
            return fh.read()
    except (OSError, ValueError):
        return None


def _is_stub(pid):
    cmd = _cmdline(pid)
    return cmd is not None and (b"ubernet_stub.py" in cmd or b"gs_stub.py" in cmd)


def stop_stale(data):
    """Stop stubs a crashed/killed manager left behind (recorded in the pidfile). Refuses if
    that manager is still alive. Returns the pids stopped."""
    path = os.path.join(data, PIDFILE)
    try:
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
    except (OSError, ValueError):
        return []
    manager = record.get("manager")
    if manager == os.getpid():
        return []                                   # our own live Supervisor's children
    if manager and _cmdline(manager) is not None:
        raise ServerError(f"Another server manager (pid {manager}) is already running this server.")
    stopped = []
    for pid in (record.get("children") or {}).values():
        if _is_stub(pid):
            try:
                os.kill(int(pid), signal.SIGTERM)
                stopped.append(int(pid))
            except OSError:
                pass
    deadline = time.time() + 3.0
    while any(_is_stub(p) for p in stopped) and time.time() < deadline:
        time.sleep(0.1)
    try:
        os.remove(path)
    except OSError:
        pass
    return stopped


# ── supervisor ───────────────────────────────────────────────────────────────

@dataclass
class ManagedProcess:
    spec: ProcSpec
    popen: object = None
    state: str = "stopped"          # running | restarting | crashed | stopped
    exit_code: object = None
    started_at: float = 0.0
    restarts: int = 0
    restart_at: float = 0.0
    crashes: deque = field(default_factory=deque)
    lines: deque = field(default_factory=lambda: deque(maxlen=LOG_LINES))


class Supervisor:
    def __init__(self, cfg, on_output=None, python=None):
        self.cfg = cfg
        self.on_output = on_output          # callback(key, line), called from reader threads
        self.python = python or sys.executable
        self.procs = []
        self.running = False
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()

    # public ------------------------------------------------------------------
    def start(self):
        with self._lock:
            if self.running:
                return
            errors = validate(self.cfg)
            if errors:
                raise ServerError("\n".join(errors))
            specs = build_specs(self.cfg)
            data = data_dir(self.cfg)
            moved_notes = []
            if not self.cfg.get("data_dir"):            # one-time move from the old repo-root layout
                mbpaths.migrate_legacy(data, log=lambda m: moved_notes.append(m.replace("[data]", "[manager]")))
            os.makedirs(os.path.join(data, "logs"), exist_ok=True)
            stop_stale(data)
            busy = [f"{s.label} ({s.port})" for s in specs if not port_free(s.port)]
            if not port_free(self.cfg["websocket_port"]):
                busy.append(f"UberNet WebSocket ({self.cfg['websocket_port']})")
            if busy:
                raise ServerError("Ports already in use: " + ", ".join(busy) +
                                  ". Stop the other server (e.g. ./mb stop) or change the ports.")
            try:
                backup = backup_player_db(data)
                note = f"[manager] player database backed up to {backup}" if backup else None
            except (OSError, sqlite3.Error) as e:
                note = f"[manager] WARNING: player database backup failed: {e}"
            self.procs = [ManagedProcess(s) for s in specs]
            for p in self.procs:
                self._spawn(p)
            for line in moved_notes + ([note] if note else []):
                self._emit(self.procs[0], line)
            self.running = True
            self._write_pidfile()
            self._stop_evt.clear()
            threading.Thread(target=self._monitor, daemon=True).start()

    def stop(self, timeout=5.0):
        with self._lock:
            if not self.running:
                return
            self.running = False
            self._stop_evt.set()
            procs = list(self.procs)
        for p in procs:
            if p.popen is not None and p.popen.poll() is None:
                p.popen.terminate()
        deadline = time.time() + timeout
        for p in procs:
            if p.popen is None:
                continue
            try:
                p.popen.wait(max(0.1, deadline - time.time()))
            except subprocess.TimeoutExpired:
                p.popen.kill()
                p.popen.wait()
            p.exit_code, p.state = p.popen.returncode, "stopped"
            self._emit(p, "[manager] stopped")
        try:
            os.remove(os.path.join(data_dir(self.cfg), PIDFILE))
        except OSError:
            pass

    def rows(self):
        now = time.time()
        with self._lock:
            return [{"key": p.spec.key, "label": p.spec.label, "port": p.spec.port, "state": p.state,
                     "pid": p.popen.pid if p.popen is not None and p.state == "running" else None,
                     "uptime": now - p.started_at if p.state == "running" else 0.0,
                     "restarts": p.restarts, "exit_code": p.exit_code} for p in self.procs]

    def process(self, key):
        return next((p for p in self.procs if p.spec.key == key), None)

    def game_status(self):
        return read_status(data_dir(self.cfg), [p.spec.port for p in self.procs if p.spec.script == "gs_stub.py"])

    # internals ---------------------------------------------------------------
    def _spawn(self, p):
        env = dict(os.environ)
        env.update(p.spec.env)
        kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        p.popen = subprocess.Popen([self.python, "-u", os.path.join(SRC, p.spec.script)], cwd=ROOT, env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
        p.state, p.exit_code, p.started_at = "running", None, time.time()
        errlog = open(os.path.join(data_dir(self.cfg), "logs", f"{p.spec.key}.stderr.log"), "a",
                      encoding="utf-8", errors="replace")
        errlog.write(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} started pid {p.popen.pid}\n")
        errlog.flush()
        threading.Thread(target=self._pump, args=(p, p.popen.stdout, None), daemon=True).start()
        threading.Thread(target=self._pump, args=(p, p.popen.stderr, errlog), daemon=True).start()
        self._emit(p, f"[manager] started {p.spec.script} (pid {p.popen.pid}, port {p.spec.port})")

    def _pump(self, p, stream, sink):
        try:
            for raw in iter(stream.readline, b""):
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if sink is not None:
                    sink.write(line + "\n")
                    sink.flush()
                self._emit(p, line)
        except (OSError, ValueError):
            pass
        finally:
            stream.close()
            if sink is not None:
                sink.close()

    def _emit(self, p, line):
        p.lines.append(line)
        if self.on_output is not None:
            self.on_output(p.spec.key, line)

    def _monitor(self):
        while not self._stop_evt.wait(1.0):
            with self._lock:
                if not self.running:
                    return
                now = time.time()
                for p in self.procs:
                    if p.state == "running" and p.popen.poll() is not None:
                        p.exit_code, p.state = p.popen.returncode, "crashed"
                        p.crashes.append(now)
                        while p.crashes and now - p.crashes[0] > RESTART_WINDOW_S:
                            p.crashes.popleft()
                        self._emit(p, f"[manager] {p.spec.label} exited with code {p.exit_code}")
                        if not self.cfg.get("auto_restart", True):
                            continue
                        if len(p.crashes) >= RESTART_LIMIT:
                            self._emit(p, f"[manager] not restarting: {len(p.crashes)} crashes in "
                                          f"{RESTART_WINDOW_S / 60:g} min — see logs/{p.spec.key}.stderr.log")
                        else:
                            p.state, p.restart_at = "restarting", now + RESTART_DELAY_S
                    elif p.state == "restarting" and now >= p.restart_at:
                        if port_free(p.spec.port):
                            p.restarts += 1
                            self._spawn(p)
                            self._write_pidfile()
                        else:
                            p.restart_at = now + RESTART_DELAY_S

    def _write_pidfile(self):
        record = {"manager": os.getpid(),
                  "children": {p.spec.key: p.popen.pid for p in self.procs if p.popen is not None}}
        with open(os.path.join(data_dir(self.cfg), PIDFILE), "w", encoding="utf-8") as fh:
            json.dump(record, fh)
