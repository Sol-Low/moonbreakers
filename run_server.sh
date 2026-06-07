#!/usr/bin/env bash
# run_server.sh — run the Moon Breakers backend (UberNet + game-server stubs).
#
# Reads ports from ./moonbreakers.conf (created from the .example on first run).
# This is the evergreen backend launcher; pair it with ./run_game.sh.
#
# Usage:
#   ./run_server.sh            start both stubs, live output (Ctrl-C stops both)
#   ./run_server.sh --bg       start both in background, print PIDs
#   ./run_server.sh --lan      advertise this box's LAN IP to clients (real LAN play)
#   ./run_server.sh --kill     stop running stubs
#   ./run_server.sh --status   show what's listening on the stub ports
#   ./run_server.sh --help     show this help
#
# LAN play: pass --lan so matchmake hands clients this machine's LAN IP for the
# game server (instead of 127.0.0.1, which a remote client reads as itself).
# Auto-detects the IP; override with MB_SERVER_IP=<ip>. See README "LAN play".
#
# Services:
#   UberNet  HTTP  :8080  + WebSocket :9091   (auth, matchmake, profile save)
#   GameSrv  TCP   :9090                       (in-match protocol)
# Each stub writes its own log: ubernet_stub.log, gs_stub.log
set -u
SCRIPTDIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPTDIR"

# ── defaults <- config ──────────────────────────────────────────────────────────
UBERNET_PORT="8080"
GAMESERVER_PORT="9090"
WEBSOCKET_PORT="9091"
CONF="$SCRIPTDIR/moonbreakers.conf"
if [[ ! -f "$CONF" && -f "$SCRIPTDIR/moonbreakers.conf.example" ]]; then
    cp "$SCRIPTDIR/moonbreakers.conf.example" "$CONF"
    echo "Created $CONF from template — edit it to taste."
fi
# shellcheck disable=SC1090
[[ -f "$CONF" ]] && source "$CONF"

BG=0; KILL=0; STATUS=0; LAN=0
for arg in "$@"; do
    case "$arg" in
        --bg)      BG=1 ;;
        --lan)     LAN=1 ;;
        --kill)    KILL=1 ;;
        --status)  STATUS=1 ;;
        --help|-h) grep '^#' "$0" | sed '1d;s/^# \?//'; exit 0 ;;
        *) echo "Unknown option: $arg  (try --help)" >&2; exit 1 ;;
    esac
done

# ── LAN mode: advertise this box's LAN IP for the game server ────────────────────
# MB_SERVER_IP is inherited by the python stubs (matchmake uses it as ServerHostname).
if [[ $LAN -eq 1 && -z "${MB_SERVER_IP:-}" ]]; then
    MB_SERVER_IP="$(ip route get 1.1.1.1 2>/dev/null | grep -oP 'src \K[0-9.]+')"
    [[ -z "$MB_SERVER_IP" ]] && { echo "ERROR: --lan could not auto-detect a LAN IP; set MB_SERVER_IP=<ip> manually." >&2; exit 1; }
fi
if [[ -n "${MB_SERVER_IP:-}" ]]; then
    export MB_SERVER_IP
    echo "LAN: advertising game server at $MB_SERVER_IP:$GAMESERVER_PORT (clients must reach this IP)"
    echo "     open the firewall once: sudo ufw allow from <subnet>/24 to any port $UBERNET_PORT,$GAMESERVER_PORT,$WEBSOCKET_PORT proto tcp"
fi

_port_line() { ss -tlnp 2>/dev/null | grep ":$1 " || echo "not listening"; }

if [[ $STATUS -eq 1 ]]; then
    echo "UberNet  :$UBERNET_PORT     $(_port_line "$UBERNET_PORT")"
    echo "GameSrv  :$GAMESERVER_PORT     $(_port_line "$GAMESERVER_PORT")"
    echo "WebSock  :$WEBSOCKET_PORT     $(_port_line "$WEBSOCKET_PORT")"
    exit 0
fi

if [[ $KILL -eq 1 ]]; then
    pkill -f "ubernet_stub.py" 2>/dev/null && echo "Stopped ubernet_stub" || echo "ubernet_stub not running"
    pkill -f "gs_stub.py"      2>/dev/null && echo "Stopped gs_stub"      || echo "gs_stub not running"
    exit 0
fi

# ── refuse to double-start ──────────────────────────────────────────────────────
for p in "$UBERNET_PORT" "$GAMESERVER_PORT"; do
    if ss -tlnp 2>/dev/null | grep -q ":$p "; then
        echo "ERROR: port $p already in use — run ./run_server.sh --kill first." >&2
        exit 1
    fi
done

if [[ $BG -eq 1 ]]; then
    python3 ubernet_stub.py > /dev/null 2>&1 &  UBER_PID=$!
    python3 gs_stub.py      > /dev/null 2>&1 &  GS_PID=$!
    sleep 1
    kill -0 "$UBER_PID" 2>/dev/null || { echo "ERROR: ubernet_stub failed to start" >&2; exit 1; }
    kill -0 "$GS_PID"   2>/dev/null || { echo "ERROR: gs_stub failed to start" >&2; exit 1; }
    echo "ubernet_stub  PID=$UBER_PID  :$UBERNET_PORT/:$WEBSOCKET_PORT  log=ubernet_stub.log"
    echo "gs_stub       PID=$GS_PID  :$GAMESERVER_PORT          log=gs_stub.log"
else
    echo "Starting stubs — Ctrl-C to stop both"
    echo "  UberNet :$UBERNET_PORT/:$WEBSOCKET_PORT  ->  ubernet_stub.log"
    echo "  GameSrv :$GAMESERVER_PORT          ->  gs_stub.log"
    python3 ubernet_stub.py &  UBER_PID=$!
    python3 gs_stub.py      &  GS_PID=$!
    trap "echo; echo 'Stopping stubs...'; kill $UBER_PID $GS_PID 2>/dev/null; wait; exit 0" INT TERM
    wait
fi
