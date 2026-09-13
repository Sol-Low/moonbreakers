#!/bin/sh
# Run both backend stubs; forward SIGINT/SIGTERM to child processes.
set -eu

ubernet_pid=""
gs_pid=""

shutdown() {
    if [ -n "$ubernet_pid" ]; then kill "$ubernet_pid" 2>/dev/null || true; fi
    if [ -n "$gs_pid" ]; then kill "$gs_pid" 2>/dev/null || true; fi
    wait 2>/dev/null || true
    exit 0
}

trap shutdown INT TERM

# This image runs a single gs_stub (Carrier Assault), so ubernet_stub should only offer that
# region; picking another mode would route to a port nobody listens on.
export MB_ENABLED_MODES="${MB_ENABLED_MODES:-0}"

python3 src/ubernet_stub.py &
ubernet_pid=$!
python3 src/gs_stub.py &
gs_pid=$!

while kill -0 "$ubernet_pid" 2>/dev/null && kill -0 "$gs_pid" 2>/dev/null; do
    sleep 1
done

shutdown
