#!/usr/bin/env bash
# run_selfhost.sh — launch the Moon Breakers standalone build (PROVEN recipe).
#
# Based on the known-good invocation that reaches the main menu:
#   patched mb_server.exe + argv "standalone-build" via protontricks-launch.
#
# The debug build contains a SELF-HOSTING harness (FUN_0051ff10: in-process
# StandaloneUberNetBackend + server + F1 server-view / F2-F9 client-views).
# Hypothesis under test: the BLACK match came from wiring the game out to the
# external gs_stub game server instead of letting it self-host. So this script
# defaults to AUTH-ONLY (ubernet_stub on :8080) and does NOT start gs_stub.
#
# Usage: ./run_selfhost.sh [options]
#   (default)        patch mb_server.exe, start ubernet_stub only, launch
#   --with-gs        also start gs_stub (:9090) — the old external-server path
#   --no-stubs       start nothing; for pure in-process backend attempts
#   --no-patch       skip patch_gameplay.py (use mb_server.exe as-is)
#   --kill           stop stubs + any running game, then exit
#   --help
#
set -uo pipefail
SCRIPTDIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPTDIR"
GAMEDIR="/home/sol/.local/share/Steam/steamapps/common/Moon Breakers"
LOG="$SCRIPTDIR/logs/selfhost.log"

WITH_GS=0
NO_STUBS=0
NO_PATCH=0
KILL=0
MODE="standalone-build"   # client role (default); --server = host role
while [[ $# -gt 0 ]]; do
    case "$1" in
        --server)   MODE="standalone-server" ;;
        --with-gs)  WITH_GS=1 ;;
        --no-stubs) NO_STUBS=1 ;;
        --no-patch) NO_PATCH=1 ;;
        --kill)     KILL=1 ;;
        --help|-h)  sed -n '2,/^set /p' "$0" | grep '^#' | sed 's/^# \?//'; exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
    shift
done

if [[ $KILL -eq 1 ]]; then
    pkill -f ubernet_stub.py 2>/dev/null
    pkill -f gs_stub.py 2>/dev/null
    pkill -f mb_server.exe 2>/dev/null
    pkill -f "protontricks.*208030" 2>/dev/null
    echo "killed stubs + game"
    exit 0
fi

mkdir -p "$SCRIPTDIR/logs"

if [[ $NO_PATCH -eq 0 ]]; then
    echo ">> patching mb_server.exe (URL + crash-skips)"
    python3 wdbg/patch_gameplay.py || { echo "patch failed" >&2; exit 1; }
fi

if [[ $NO_STUBS -eq 0 ]]; then
    pkill -f ubernet_stub.py 2>/dev/null; sleep 0.3
    echo ">> starting ubernet_stub (:8080 auth)"
    python3 ubernet_stub.py >> "$SCRIPTDIR/logs/ubernet_run.log" 2>&1 &
    echo "   ubernet_stub PID $!"
    if [[ $WITH_GS -eq 1 ]]; then
        pkill -f gs_stub.py 2>/dev/null; sleep 0.3
        echo ">> starting gs_stub (:9090 external game server)"
        python3 gs_stub.py >> "$SCRIPTDIR/logs/gs_stub_run.log" 2>&1 &
        echo "   gs_stub PID $!"
    else
        echo ">> gs_stub NOT started (testing in-process self-host)"
    fi
    sleep 0.5
fi

[[ -f "$LOG" ]] && cp -f "$LOG" "$LOG.prev"
: > "$LOG"
echo "=== $(date) ===" | tee -a "$LOG"
echo ">> launching mb_server.exe $MODE (protontricks)" | tee -a "$LOG"

cd "$GAMEDIR"
PROTON_VERSION=GE-Proton10-34 protontricks-launch --appid 208030 --no-term \
    --cwd-app "$GAMEDIR/mb_server.exe" "$MODE" >> "$LOG" 2>&1 &
echo "PID $!  (log: $LOG)  mode=$MODE"
echo "Watch:  tail -f $LOG   and   tail -f $SCRIPTDIR/logs/game_perm.log"
echo "In-game: try F1 (server view), F2-F9 (client views)"
