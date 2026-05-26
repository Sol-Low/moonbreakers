#!/usr/bin/env bash
# run_stubs.sh — start Moon Breakers stub servers
#
# Usage:
#   ./run_stubs.sh            start both stubs, show live output (Ctrl-C stops both)
#   ./run_stubs.sh --bg       start both stubs in background, print PIDs
#   ./run_stubs.sh --kill     stop any running stub processes
#   ./run_stubs.sh --status   show what's listening on stub ports
#
# Ports:
#   :8080   UberNet HTTP (auth, matchmake, etc.)
#   :9090   Game server TCP (login + in-game protocol)
#   :9091   WebSocket (UberNet WS channel)
#
# Log files (written by the stubs themselves):
#   ubernet_stub.log   HTTP stub request/response log
#   gs_stub.log        Game server message log

set -euo pipefail
cd "$(dirname "$0")"

BG=0
KILL=0
STATUS=0

for arg in "$@"; do
    case "$arg" in
        --bg)     BG=1 ;;
        --kill)   KILL=1 ;;
        --status) STATUS=1 ;;
        --help|-h)
            sed -n '2,/^[^#]/p' "$0" | grep '^#' | sed 's/^# \?//'
            exit 0 ;;
        *) echo "Unknown option: $arg" >&2; exit 1 ;;
    esac
done

# ── status ────────────────────────────────────────────────────────────────────
if [[ $STATUS -eq 1 ]]; then
    echo "Port 8080 (UberNet): $(ss -tlnp 2>/dev/null | grep ':8080' || echo 'not listening')"
    echo "Port 9090 (GameSrv): $(ss -tlnp 2>/dev/null | grep ':9090' || echo 'not listening')"
    echo "Port 9091 (WebSocket): $(ss -tlnp 2>/dev/null | grep ':9091' || echo 'not listening')"
    exit 0
fi

# ── kill ──────────────────────────────────────────────────────────────────────
if [[ $KILL -eq 1 ]]; then
    pkill -f "ubernet_stub.py" 2>/dev/null && echo "Stopped ubernet_stub" || echo "ubernet_stub not running"
    pkill -f "gs_stub.py"      2>/dev/null && echo "Stopped gs_stub"      || echo "gs_stub not running"
    exit 0
fi

# ── check ports ───────────────────────────────────────────────────────────────
for port in 8080 9090; do
    if ss -tlnp 2>/dev/null | grep -q ":${port} "; then
        echo "ERROR: Port $port already in use. Run with --kill first." >&2
        exit 1
    fi
done

# ── launch ────────────────────────────────────────────────────────────────────
if [[ $BG -eq 1 ]]; then
    python3 ubernet_stub.py > /dev/null 2>&1 &
    UBER_PID=$!
    python3 gs_stub.py > /dev/null 2>&1 &
    GS_PID=$!
    sleep 1
    # Verify they're actually up
    if ! kill -0 "$UBER_PID" 2>/dev/null; then
        echo "ERROR: ubernet_stub failed to start" >&2; exit 1
    fi
    if ! kill -0 "$GS_PID" 2>/dev/null; then
        echo "ERROR: gs_stub failed to start" >&2; exit 1
    fi
    echo "ubernet_stub  PID=$UBER_PID  :8080/:9091  log=ubernet_stub.log"
    echo "gs_stub        PID=$GS_PID   :9090        log=gs_stub.log"
else
    echo "Starting stubs — Ctrl-C to stop both"
    echo "  UberNet :8080/:9091  →  ubernet_stub.log"
    echo "  GameSrv :9090        →  gs_stub.log"
    echo ""
    python3 ubernet_stub.py &
    UBER_PID=$!
    python3 gs_stub.py &
    GS_PID=$!
    trap "echo ''; echo 'Stopping stubs...'; kill $UBER_PID $GS_PID 2>/dev/null; wait; exit 0" INT TERM
    wait
fi
