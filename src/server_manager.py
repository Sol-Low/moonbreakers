#!/usr/bin/env python3
"""Moon Breakers server manager — for whoever hosts.

Runs the backend as child processes (ubernet_stub.py + one gs_stub.py per enabled game mode),
restarts them if they crash, and stops them on exit.

    python3 src/server_manager.py                    open the manager window
    python3 src/server_manager.py --headless         dedicated server: run until Ctrl-C / SIGTERM
    python3 src/server_manager.py --headless --config /srv/mb/server.json

Settings: ~/.config/moonbreakers/server.json (%APPDATA%\\MoonBreakers on Windows), created
with defaults on first run; --config uses another file. See docs/LAUNCHER.md.
"""
import argparse
import os
import signal
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def run_headless(args):
    from mblauncher import server, settings
    path = args.config or os.path.join(settings.config_dir(), server.SETTINGS_FILE)
    cfg = server.load_settings(path)
    if not os.path.exists(path):
        server.save_settings(cfg, path)
        print(f"wrote default settings to {path}")
    print_lock = threading.Lock()

    def echo(key, line):
        if not args.quiet or line.startswith("[manager]"):
            with print_lock:
                print(f"[{key}] {line}", flush=True)

    sup = server.Supervisor(cfg, on_output=echo)
    try:
        sup.start()
    except server.ServerError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    ip = cfg.get("advertise_ip") or server.detect_lan_ip()
    port = int(cfg["ubernet_port"])
    address = ip if port == 8080 else f"{ip}:{port}"
    modes = ", ".join(m["name"] for m in server.enabled_modes(cfg))
    with print_lock:
        print(f"'{cfg['name']}' is up ({modes}). Players connect to {address}. Ctrl-C stops.", flush=True)
        token_at = ("the admin_token setting" if (cfg.get("admin_token") or "").strip()
                    else os.path.join(server.data_dir(cfg), "admin.token"))
        print(f"Admin API: {server.api_url(cfg)}/api/v1/ (token in {token_at}); "
              f"try: python3 src/mbadmin.py --server {ip}:{port} status", flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        while not stop.wait(1.0):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        print("stopping…", flush=True)
        sup.stop()
    return 0


def main():
    ap = argparse.ArgumentParser(description="Moon Breakers server manager")
    ap.add_argument("--headless", action="store_true", help="run without a window until Ctrl-C / SIGTERM")
    ap.add_argument("--config", help="settings file (default: per-user server.json)")
    ap.add_argument("--quiet", action="store_true", help="headless: only print manager messages, not stub output")
    args = ap.parse_args()
    if args.headless:
        return run_headless(args)
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("The manager window needs tkinter (Debian/Ubuntu: sudo apt install python3-tk). "
              "Or run with --headless.", file=sys.stderr)
        return 2
    from mblauncher.gui_shell import run
    run(page="host", cfg_path=args.config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
