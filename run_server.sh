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
# Game modes as regions: two game servers run, one per mode. The client picks a
# region ("Carrier Assault" / "Search and Destroy" / "Capture the Flag") and ubernet_stub's Matchmake
# routes it to that mode's game server. See ubernet_stub GAME_REGIONS.
#
# Services:
#   UberNet  HTTP  :8080  + WebSocket :9091   (auth, matchmake, profile save)
#   GameSrv  TCP   :9090   Carrier Assault    (gs_stub MB_GAME_MODE=0)
#   GameSrv  TCP   :9092   Capture the Flag   (gs_stub MB_GAME_MODE=2)
#   GameSrv  TCP   :9093   Search and Destroy (gs_stub MB_GAME_MODE=1)
# Logs: ubernet_stub.log, gs_stub.log (CA), gs_stub_ctf.log (CTF), gs_stub_sad.log (S&D)
set -u
SCRIPTDIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPTDIR"

# ── defaults <- config ──────────────────────────────────────────────────────────
UBERNET_PORT="8080"
GAMESERVER_PORT="9090"          # Carrier Assault game server (MB_GAME_MODE=0)
GAMESERVER_PORT_CTF="9092"     # Capture the Flag game server (MB_GAME_MODE=2)
GAMESERVER_PORT_SAD="9093"     # Search and Destroy game server (MB_GAME_MODE=1)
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
    echo "     open the firewall once: sudo ufw allow from <subnet>/24 to any port $UBERNET_PORT,$GAMESERVER_PORT,$GAMESERVER_PORT_CTF,$GAMESERVER_PORT_SAD,$WEBSOCKET_PORT proto tcp"
fi

_port_line() { ss -tlnp 2>/dev/null | grep ":$1 " || echo "not listening"; }

if [[ $STATUS -eq 1 ]]; then
    echo "UberNet  :$UBERNET_PORT     $(_port_line "$UBERNET_PORT")"
    echo "GameSrv  :$GAMESERVER_PORT  CA   $(_port_line "$GAMESERVER_PORT")"
    echo "GameSrv  :$GAMESERVER_PORT_CTF  CTF  $(_port_line "$GAMESERVER_PORT_CTF")"
    echo "GameSrv  :$GAMESERVER_PORT_SAD  S&D  $(_port_line "$GAMESERVER_PORT_SAD")"
    echo "WebSock  :$WEBSOCKET_PORT     $(_port_line "$WEBSOCKET_PORT")"
    exit 0
fi

if [[ $KILL -eq 1 ]]; then
    pkill -f "ubernet_stub.py" 2>/dev/null && echo "Stopped ubernet_stub" || echo "ubernet_stub not running"
    pkill -f "gs_stub.py"      2>/dev/null && echo "Stopped gs_stub"      || echo "gs_stub not running"
    exit 0
fi

# ── refuse to double-start ──────────────────────────────────────────────────────
for p in "$UBERNET_PORT" "$GAMESERVER_PORT" "$GAMESERVER_PORT_CTF" "$GAMESERVER_PORT_SAD"; do
    if ss -tlnp 2>/dev/null | grep -q ":$p "; then
        echo "ERROR: port $p already in use — run ./run_server.sh --kill first." >&2
        exit 1
    fi
done

# ubernet_stub needs every game-server port to build its region list + route Matchmake.
export UBERNET_PORT GAMESERVER_PORT GAMESERVER_PORT_CTF GAMESERVER_PORT_SAD WEBSOCKET_PORT

if [[ $BG -eq 1 ]]; then
    python3 src/ubernet_stub.py > /dev/null 2>&1 &  UBER_PID=$!
    MB_GAME_MODE=0 GAMESERVER_PORT="$GAMESERVER_PORT" \
        python3 src/gs_stub.py > /dev/null 2>&1 &  GS_PID=$!
    MB_GAME_MODE=2 GAMESERVER_PORT="$GAMESERVER_PORT_CTF" MB_GS_LOG="$SCRIPTDIR/gs_stub_ctf.log" \
        python3 src/gs_stub.py > /dev/null 2>&1 &  GS_CTF_PID=$!
    MB_GAME_MODE=1 GAMESERVER_PORT="$GAMESERVER_PORT_SAD" MB_GS_LOG="$SCRIPTDIR/gs_stub_sad.log" \
        python3 src/gs_stub.py > /dev/null 2>&1 &  GS_SAD_PID=$!
    sleep 1
    kill -0 "$UBER_PID"   2>/dev/null || { echo "ERROR: ubernet_stub failed to start" >&2; exit 1; }
    kill -0 "$GS_PID"     2>/dev/null || { echo "ERROR: gs_stub (CA) failed to start" >&2; exit 1; }
    kill -0 "$GS_CTF_PID" 2>/dev/null || { echo "ERROR: gs_stub (CTF) failed to start" >&2; exit 1; }
    kill -0 "$GS_SAD_PID" 2>/dev/null || { echo "ERROR: gs_stub (S&D) failed to start" >&2; exit 1; }
    echo "ubernet_stub  PID=$UBER_PID  :$UBERNET_PORT/:$WEBSOCKET_PORT  log=ubernet_stub.log"
    echo "gs_stub CA    PID=$GS_PID  :$GAMESERVER_PORT          log=gs_stub.log"
    echo "gs_stub CTF   PID=$GS_CTF_PID  :$GAMESERVER_PORT_CTF          log=gs_stub_ctf.log"
    echo "gs_stub S&D   PID=$GS_SAD_PID  :$GAMESERVER_PORT_SAD          log=gs_stub_sad.log"
    echo "admin API     http://127.0.0.1:$UBERNET_PORT/api/v1/  (python3 src/mbadmin.py status; docs/ADMIN_API.md)"
else
    echo "Starting stubs — Ctrl-C to stop all"
    echo "  UberNet :$UBERNET_PORT/:$WEBSOCKET_PORT  ->  ubernet_stub.log"
    echo "  GameSrv :$GAMESERVER_PORT  CA            ->  gs_stub.log"
    echo "  GameSrv :$GAMESERVER_PORT_CTF  CTF           ->  gs_stub_ctf.log"
    echo "  GameSrv :$GAMESERVER_PORT_SAD  S&D           ->  gs_stub_sad.log"
    echo "  Admin API http://127.0.0.1:$UBERNET_PORT/api/v1/  ->  python3 src/mbadmin.py status"
    python3 src/ubernet_stub.py &  UBER_PID=$!
    MB_GAME_MODE=0 GAMESERVER_PORT="$GAMESERVER_PORT" \
        python3 src/gs_stub.py &  GS_PID=$!
    MB_GAME_MODE=2 GAMESERVER_PORT="$GAMESERVER_PORT_CTF" MB_GS_LOG="$SCRIPTDIR/gs_stub_ctf.log" \
        python3 src/gs_stub.py &  GS_CTF_PID=$!
    MB_GAME_MODE=1 GAMESERVER_PORT="$GAMESERVER_PORT_SAD" MB_GS_LOG="$SCRIPTDIR/gs_stub_sad.log" \
        python3 src/gs_stub.py &  GS_SAD_PID=$!
    trap "echo; echo 'Stopping stubs...'; kill $UBER_PID $GS_PID $GS_CTF_PID $GS_SAD_PID 2>/dev/null; wait; exit 0" INT TERM
    wait
fi
