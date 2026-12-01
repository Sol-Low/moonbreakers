#!/usr/bin/env python3
"""mb — the one command for Moon Breakers (repo root: ./mb on Linux/macOS, mb.bat on Windows).

    mb                          open the Moon Breakers window on PLAY (join + start the game)
    mb play [ADDRESS]           patch + start the game for a server, no window (default: last server)
    mb play --client 2          a SECOND game on this machine (its own exe copy) for two-client tests
    mb play --dry-run           show what play would do, change nothing
    mb host                     the same window on HOST (run a server; ADMIN = players + live match)
    mb host --headless          run the server in this terminal until Ctrl-C (dedicated box)
    mb host --bg                run the server headless in the background (log in the data folder)
    mb stop                     stop a server started by `mb host`, in any form
    mb status                   server + every mode at a glance (= mb admin status)
    mb admin ...                the admin command line (docs/ADMIN_API.md), e.g. mb admin say ca hi

Everything else (settings, data folder, game folder) comes from the launcher / server manager
settings; see docs/LAUNCHER.md.
"""
import json
import os
import signal
import subprocess
import sys
import time

SRC = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SRC)

USAGE = __doc__.split("\n\n")[1]


def _host_cfg(config=None):
    from mblauncher import server, settings
    path = config or os.path.join(settings.config_dir(), server.SETTINGS_FILE)
    return server, server.load_settings(path)


def cmd_play(argv):
    import argparse
    import launcher
    from mblauncher import client
    ap = argparse.ArgumentParser(prog="mb play", description="start the game for a server, no window")
    ap.add_argument("address", nargs="?", help="server address (default: the launcher's last server)")
    ap.add_argument("--client", type=int, default=1, metavar="N",
                    help="which local game copy: 1 = the normal one, 2+ = extra copies for testing")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    a = ap.parse_args(argv)
    address = a.address or client.load_settings().get("last_server") or "localhost"
    exe = client.CLIENT_EXE if a.client <= 1 else f"mb_launcher_{a.client}.exe"
    return launcher.play_headless(address, a.dry_run, exe_name=exe)


def cmd_host(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="mb host", description="run the server")
    ap.add_argument("--headless", action="store_true", help="no window; run until Ctrl-C / SIGTERM")
    ap.add_argument("--bg", action="store_true", help="headless in the background; `mb stop` ends it")
    ap.add_argument("--config", help="settings file (default: per-user server.json)")
    ap.add_argument("--quiet", action="store_true", help="headless: only manager messages, not stub output")
    a = ap.parse_args(argv)
    if a.bg:
        server, cfg = _host_cfg(a.config)
        data = server.data_dir(cfg)
        log_path = os.path.join(data, "logs", "host.log")
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        args = [sys.executable, os.path.join(SRC, "server_manager.py"), "--headless"]
        if a.config:
            args += ["--config", a.config]
        kwargs = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                  else {"start_new_session": True})
        with open(log_path, "w", encoding="utf-8") as logf:
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=logf,
                                    stderr=subprocess.STDOUT, **kwargs)
        for _ in range(50):                       # wait for the "is up" line (or an early exit)
            time.sleep(0.2)
            with open(log_path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            if "is up" in text or proc.poll() is not None:
                break
        if proc.poll() is not None:
            print(text, end="")
            print(f"error: the server exited (code {proc.returncode}); log: {log_path}", file=sys.stderr)
            return 1
        print(next((l for l in text.splitlines() if "is up" in l), "starting…"))
        print(f"running in the background (pid {proc.pid}); log: {log_path}; `mb stop` ends it")
        return 0
    import server_manager
    sys.argv = ["mb host"] + argv
    return server_manager.main()


def cmd_stop(argv):
    """Stop the server manager recorded in the data folder (it stops its stubs), or leftover stubs."""
    import argparse
    ap = argparse.ArgumentParser(prog="mb stop", description="stop a running server")
    ap.add_argument("--config", help="settings file (default: per-user server.json)")
    a = ap.parse_args(argv)
    server, cfg = _host_cfg(a.config)
    data = server.data_dir(cfg)
    try:
        with open(os.path.join(data, server.PIDFILE), encoding="utf-8") as fh:
            manager = json.load(fh).get("manager")
    except (OSError, ValueError):
        manager = None
    if manager and server._cmdline(manager) is not None:
        os.kill(int(manager), signal.SIGTERM)
        for _ in range(100):
            if server._cmdline(manager) is None:
                break
            time.sleep(0.1)
        print(f"stopped the server (manager pid {manager})")
        return 0
    stopped = server.stop_stale(data)
    print(f"stopped leftover servers: pids {stopped}" if stopped else "no server running")
    return 0


def cmd_admin(argv):
    import mbadmin
    return mbadmin.main(argv)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    if cmd in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    if cmd == "":
        import launcher
        sys.argv = ["mb"]
        return launcher.main()
    if cmd == "play":
        return cmd_play(rest)
    if cmd == "host":
        return cmd_host(rest)
    if cmd == "stop":
        return cmd_stop(rest)
    if cmd == "status":
        return cmd_admin(["status"] + rest)
    if cmd == "admin":
        return cmd_admin(rest)
    print(f"mb: unknown command '{cmd}'\n\n{USAGE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
