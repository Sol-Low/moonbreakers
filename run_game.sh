#!/usr/bin/env bash
# run_game.sh — launch the Moon Breakers client (evergreen / pseudo-release).
#
# Reads launch options from ./moonbreakers.conf (created from the .example on
# first run). CLI flags override the config. The backend stubs must be running
# first:  ./run_server.sh
#
# Usage:
#   ./run_game.sh                 launch the client (live output, Ctrl-C to quit)
#   ./run_game.sh --bg            launch in background, log to logs/game.log
#   ./run_game.sh --exe NAME      override the executable (e.g. mb.exe)
#   ./run_game.sh --mode MODE     override the launch mode (default standalone-build)
#   ./run_game.sh --help          show this help
#
# Server address (no separate build step): set MB_SERVER_IP in moonbreakers.conf to
# point this client at a backend on another machine. The launcher bakes that address
# into mb_server.exe automatically, and only when it changed (the UberNet URL is a
# hardcoded string literal in the exe, so it must be baked in — see docs/ARCHITECTURE.md
# §2). Leave MB_SERVER_IP empty for localhost. For a Windows second machine use
# build_lan_client.sh / mb_lan.bat instead.
#
# For development with the debugger attached, use wdbg/run_wdbg.sh instead.
set -u
SCRIPTDIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPTDIR"

# ── built-in defaults (overridden by moonbreakers.conf, then by CLI) ────────────
GAMEDIR="/home/sol/.local/share/Steam/steamapps/common/Moon Breakers"
APPID="208030"
PROTON_VERSION="GE-Proton10-34"
GAME_EXE="mb_server.exe"
GAME_MODE="standalone-build"
UBERNET_PORT="8080"
GAMESERVER_PORT="9090"
MB_SERVER_IP="${MB_SERVER_IP:-}"   # backend host this client talks to ("" = localhost)
MB_SERVER_URL=""                   # full override; wins over MB_SERVER_IP if set
MB_SEND_HZ="${MB_SEND_HZ:-30}"     # baked send-rate patch (see patch_url_permanent.py)

# ── load local config (create from template on first run) ───────────────────────
CONF="$SCRIPTDIR/moonbreakers.conf"
if [[ ! -f "$CONF" && -f "$SCRIPTDIR/moonbreakers.conf.example" ]]; then
    cp "$SCRIPTDIR/moonbreakers.conf.example" "$CONF"
    echo "Created $CONF from template — edit it to taste."
fi
# shellcheck disable=SC1090
[[ -f "$CONF" ]] && source "$CONF"

# ── parse args (override config) ────────────────────────────────────────────────
BG=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --bg)        BG=1 ;;
        --exe)       GAME_EXE="$2"; shift ;;
        --mode)      GAME_MODE="$2"; shift ;;
        --help|-h)   grep '^#' "$0" | sed '1d;s/^# \?//'; exit 0 ;;
        *) echo "Unknown option: $1  (try --help)" >&2; exit 1 ;;
    esac
    shift
done

# ── auto-bake the server address into the exe (only when it changed) ─────────────
# The UberNet base URL is a hardcoded literal in the binary, so a client pointed at a
# different backend needs that address baked in. Rather than make the user run a
# separate build step, do it here from MB_SERVER_IP/MB_SERVER_URL — but only for the
# managed mb_server.exe, and only when the target URL differs from what's baked (a
# marker file records the last bake). A custom --exe (e.g. mb.exe, mb_clientb.exe) is
# left untouched.
if [[ -n "$MB_SERVER_URL" ]]; then
    TARGET_URL="$MB_SERVER_URL"
elif [[ -n "$MB_SERVER_IP" ]]; then
    TARGET_URL="http://${MB_SERVER_IP}:${UBERNET_PORT}/"
else
    TARGET_URL="http://localhost:${UBERNET_PORT}/"
fi
if [[ "$GAME_EXE" == "mb_server.exe" ]]; then
    ORIG="$GAMEDIR/mb_debug.exe.orig"
    MARKER="$GAMEDIR/.mb_server.exe.baked"          # "URL|SEND_HZ|COUNTDOWN|HEALTH|HEALTH_OFF|SAD_KILLS"
    MB_LAUNCH_COUNTDOWN="${MB_LAUNCH_COUNTDOWN:-1}"  # s54: 1 = show the hangar launch countdown
    MB_HEALTH="${MB_HEALTH:-0}"                      # s58: Patch 6 OFF — health now rides the
    MB_HEALTH_OFF="${MB_HEALTH_OFF:-0x74}"           #      real wire (gs_stub dirty 0x80)
    MB_SAD_KILLS="${MB_SAD_KILLS:-70}"               # s69: S&D kill target for the HUD meter
                                                     #      (= gs_stub MB_SAD_KILL_LIMIT)
    WANT="${TARGET_URL}|${MB_SEND_HZ}|${MB_LAUNCH_COUNTDOWN}|${MB_HEALTH}|${MB_HEALTH_OFF}|${MB_SAD_KILLS}"
    HAVE="$( [[ -f "$MARKER" ]] && cat "$MARKER" || true )"
    if [[ ! -f "$GAMEDIR/$GAME_EXE" || "$HAVE" != "$WANT" ]]; then
        if [[ -f "$ORIG" ]]; then
            echo "Baking server address into $GAME_EXE -> $TARGET_URL (send ${MB_SEND_HZ}Hz, countdown ${MB_LAUNCH_COUNTDOWN}, health ${MB_HEALTH}@${MB_HEALTH_OFF}, S&D kills ${MB_SAD_KILLS})"
            if MB_GAMEDIR="$GAMEDIR" MB_PATCH_OUT="$GAME_EXE" MB_PATCH_URL="$TARGET_URL" MB_SEND_HZ="$MB_SEND_HZ" \
                 MB_LAUNCH_COUNTDOWN="$MB_LAUNCH_COUNTDOWN" \
                 MB_HEALTH="$MB_HEALTH" MB_HEALTH_OFF="$MB_HEALTH_OFF" MB_SAD_KILLS="$MB_SAD_KILLS" \
                 python3 "$SCRIPTDIR/wdbg/patch_url_permanent.py"; then
                printf '%s' "$WANT" > "$MARKER"
            else
                echo "ERROR: bake failed — check wdbg/patch_url_permanent.py output above." >&2
                exit 1
            fi
        elif [[ ! -f "$GAMEDIR/$GAME_EXE" ]]; then
            echo "ERROR: $GAMEDIR/$GAME_EXE missing and $ORIG not found to build it." >&2
            exit 1
        else
            echo "WARNING: $ORIG not found — can't re-bake; launching existing $GAME_EXE as-is" >&2
            echo "         (it may point at a stale server address)." >&2
        fi
    fi
fi

# ── sanity: stubs up? game exe present? ─────────────────────────────────────────
for p in "$UBERNET_PORT" "$GAMESERVER_PORT"; do
    if ! ss -ltn 2>/dev/null | grep -q ":$p "; then
        echo "WARNING: nothing listening on :$p — start the backend with ./run_server.sh" >&2
    fi
done
if [[ ! -f "$GAMEDIR/$GAME_EXE" ]]; then
    echo "ERROR: $GAMEDIR/$GAME_EXE not found (check GAMEDIR/GAME_EXE in moonbreakers.conf)" >&2
    exit 1
fi

# ── clean any stuck wine state from a previous crashed run ──────────────────────
# Match the GAME process by "exe + mode" (its full cmdline ends "...<exe> <mode>"),
# NOT just "$GAME_EXE": for a 2nd client `./run_game.sh --exe mb_clientb.exe`, the bare
# exe name is also in THIS launcher's own argv, so `pkill -f "$GAME_EXE"` SIGTERMs itself.
pkill -f "$GAME_EXE $GAME_MODE" 2>/dev/null
sleep 1

export PROTON_VERSION DISPLAY="${DISPLAY:-:0}" WINEDEBUG="-all"
mkdir -p "$SCRIPTDIR/logs"
echo "Launching $GAME_EXE ($GAME_MODE) under Proton $PROTON_VERSION ..."

# --cwd-app sets CWD to the exe's dir (= GAMEDIR) so steam_appid.txt + media/ load.
if [[ $BG -eq 1 ]]; then
    protontricks-launch --appid "$APPID" --no-term --cwd-app \
        "$GAMEDIR/$GAME_EXE" "$GAME_MODE" > "$SCRIPTDIR/logs/game.log" 2>&1 &
    echo "PID=$!  log=logs/game.log"
else
    protontricks-launch --appid "$APPID" --no-term --cwd-app \
        "$GAMEDIR/$GAME_EXE" "$GAME_MODE"
fi
