#!/usr/bin/env bash
# run_game.sh — launch Moon Breakers under Wine
#
# Usage:
#   ./run_game.sh                   launch retail mb.exe, live output
#   ./run_game.sh --bg              launch in background, log to logs/game.log
#   ./run_game.sh --seh             enable SEH/exception tracing (adds to wine log)
#   ./run_game.sh --relay           enable relay tracing (very verbose, use with --bg)
#   ./run_game.sh --debug           launch mb_debug.exe (needs debug MSVC DLLs in Wine)
#   ./run_game.sh --wdbg [FILE]     launch under winedbg with commands file
#                                     default file: mb_wdbg_cmds.txt
#   ./run_game.sh --timeout N       kill after N seconds (for automated runs, implies --bg)
#   ./run_game.sh --url URL         UberNet stub URL  (default: http://localhost:8080)
#
# Stubs must be running first:
#   ./run_stubs.sh --bg
#
# Wine log (stderr) goes to logs/game.log (--bg) or stdout (foreground).
# The game itself logs to ubernet_stub.log and gs_stub.log via the stubs.

set -euo pipefail
SCRIPTDIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPTDIR"

# ── config ────────────────────────────────────────────────────────────────────
GAMEDIR="/home/sol/.local/share/Steam/steamapps/common/Moon Breakers"
WINEPREFIX="/home/sol/.local/share/Steam/steamapps/compatdata/208030/pfx"
WINE="/home/sol/.local/share/Steam/compatibilitytools.d/GE-Proton10-34/files/bin/wine"
EXE="mb.exe"
UBERNET_URL="http://localhost:8080"
LOG="$SCRIPTDIR/logs/game.log"

# ── parse args ────────────────────────────────────────────────────────────────
BG=0
SEH=0
RELAY=0
WDBG=0
WDBG_CMDS="$SCRIPTDIR/mb_wdbg_cmds.txt"
TIMEOUT=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --bg)      BG=1 ;;
        --seh)     SEH=1 ;;
        --relay)   RELAY=1 ;;
        --debug)   EXE="mb_debug.exe" ;;
        --wdbg)
            WDBG=1
            if [[ ${2:-} && ! "${2:-}" =~ ^-- ]]; then WDBG_CMDS="$2"; shift; fi ;;
        --timeout)
            TIMEOUT="$2"; shift; BG=1 ;;
        --url)
            UBERNET_URL="$2"; shift ;;
        --help|-h)
            sed -n '2,/^[^#]/p' "$0" | grep '^#' | sed 's/^# \?//'
            exit 0 ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
    shift
done

# ── build WINEDEBUG ───────────────────────────────────────────────────────────
WINEDEBUG_FLAGS="-all"
if [[ $SEH -eq 1 ]];   then WINEDEBUG_FLAGS="+seh,+exception"; fi
if [[ $RELAY -eq 1 ]]; then WINEDEBUG_FLAGS="+relay"; fi

# ── winedbg mode ─────────────────────────────────────────────────────────────
if [[ $WDBG -eq 1 ]]; then
    echo "=== winedbg: $(date)  cmds=$WDBG_CMDS ==="
    export WINEPREFIX DISPLAY="${DISPLAY:-:0}"
    export PATH="$(dirname "$WINE"):$PATH"
    cd "$GAMEDIR"
    exec timeout 90 wine winedbg "M:\\${EXE}" "$UBERNET_URL" < "$WDBG_CMDS"
fi

# ── normal launch ─────────────────────────────────────────────────────────────
mkdir -p "$SCRIPTDIR/logs"

LAUNCH_CMD=(
    env
    WINEPREFIX="$WINEPREFIX"
    WINEDEBUG="$WINEDEBUG_FLAGS"
    DISPLAY="${DISPLAY:-:0}"
    "$WINE" "$EXE" "$UBERNET_URL"
)

echo "=== $(date) ===" >> "$LOG"
echo "Launching: $EXE  url=$UBERNET_URL  debug=$WINEDEBUG_FLAGS" | tee -a "$LOG"

cd "$GAMEDIR"

if [[ $BG -eq 1 ]]; then
    if [[ $TIMEOUT -gt 0 ]]; then
        timeout "$TIMEOUT" "${LAUNCH_CMD[@]}" >> "$LOG" 2>&1 &
    else
        "${LAUNCH_CMD[@]}" >> "$LOG" 2>&1 &
    fi
    PID=$!
    echo "PID=$PID  log=$LOG"
else
    "${LAUNCH_CMD[@]}" 2>&1 | tee -a "$LOG"
fi
