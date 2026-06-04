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
pkill -f "$GAME_EXE" 2>/dev/null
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
