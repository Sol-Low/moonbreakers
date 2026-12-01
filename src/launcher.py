#!/usr/bin/env python3
"""Moon Breakers LAN launcher — for players.

    python3 src/launcher.py                          open the launcher window
    python3 src/launcher.py --play 192.168.1.50      patch + start the game for that server, no window
    python3 src/launcher.py --play localhost --dry-run   show what --play would do

Settings live in the per-user config folder (~/.config/moonbreakers/launcher.json,
%APPDATA%\\MoonBreakers on Windows). Hosting is server_manager.py. See docs/LAUNCHER.md.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def play_headless(address, dry_run, exe_name=None):
    from mblauncher import VERSION, client, steam
    prefs = client.load_settings()
    game_dir = prefs.get("game_dir") if steam.is_game_dir(prefs.get("game_dir")) else next(iter(steam.find_game_dirs()), "")
    try:
        if not game_dir:
            raise client.LaunchError("Moon Breakers not found — set the game folder in the launcher's Settings.")
        prefs["game_dir"] = game_dir
        url = client.server_url(address)
        st = client.query_server(address)
        state = "offline (" + st.error + ")" if not st.online else (
            f"online, {st.info['players_online']} playing" if st.info else "online (no launcher info)")
        options = client.patch_options(prefs, st.info)
        src, sha = client.find_source(game_dir)
        print(f"game folder : {game_dir}")
        print(f"source exe  : {os.path.basename(src)} ({'Steam build' if sha == client.PRISTINE_SHA256 else 'unknown build ' + sha[:12]})")
        print(f"server      : {url} — {state}")
        print(f"patching    : {options}")
        ident = client.player_name(prefs)
        print(f"player name : {f'{ident[1]} (Steam {ident[0]})' if ident else 'unknown (no Steam login found)'}")
        if client.needs_update(st.info):
            print(f"warning     : this server wants launcher {st.info['launcher']['min_version']}+ (this is {VERSION})")
        exe_name = exe_name or client.CLIENT_EXE
        exe = os.path.join(game_dir, exe_name)
        argv, env, desc = client.build_launch(prefs, game_dir, exe)
        print(f"launch      : {desc}: {' '.join(argv)}")
        print(f"  env       : {' '.join(f'{k}={v}' for k, v in env.items())}")
        if dry_run:
            return 0
        shown = client.announce_name(address, prefs, st.info)
        if shown:
            print(f"server shows you as {shown}")
        client.ensure_steam_appid(game_dir)
        exe, _ = client.ensure_client(game_dir, url, options, exe_name=exe_name)
        log_name = "game.log" if exe_name == client.CLIENT_EXE else f"game_{os.path.splitext(exe_name)[0]}.log"
        log_path = os.path.join(client.settings.config_dir(), "logs", log_name)
        proc, _ = client.launch(prefs, game_dir, exe, log_path)
        print(f"log         : {log_path}")
        print(f"started pid {proc.pid}")
        return 0
    except (client.LaunchError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def main():
    ap = argparse.ArgumentParser(description="Moon Breakers LAN launcher")
    ap.add_argument("--play", metavar="ADDRESS", help="start the game for this server without opening the window")
    ap.add_argument("--dry-run", action="store_true", help="with --play: print the plan, change nothing")
    args = ap.parse_args()
    if args.play:
        return play_headless(args.play, args.dry_run)
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("The launcher window needs tkinter (Debian/Ubuntu: sudo apt install python3-tk). "
              "Or use --play ADDRESS.", file=sys.stderr)
        return 2
    from mblauncher.gui_shell import run
    run(page="play")
    return 0


if __name__ == "__main__":
    sys.exit(main())
