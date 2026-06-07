#!/usr/bin/env bash
# build_lan_client.sh — generate the LAN client (mb_lan.exe + mb_lan.bat).
#
# The UberNet base URL is a HARDCODED string literal in the binary (not an argv
# launch option — that just selects the "standalone-build" mode), so a client
# that talks to a server on another machine needs the server's LAN IP baked in.
# This wraps wdbg/patch_url_permanent.py to produce mb_lan.exe pointed at <ip>,
# plus a double-clickable mb_lan.bat that passes the required mode arg.
#
# Usage:
#   ./build_lan_client.sh [SERVER_IP]
#     SERVER_IP   the box running ./run_server.sh --lan (default: auto-detect)
#
# Copy the two generated files (printed at the end) into the *client* machine's
# Steam "common/Moon Breakers" dir; all needed DLLs (incl. the debug CRT
# msvcr100d/msvcp100d) already ship in the depot. Then run mb_lan.bat.
set -eu
SCRIPTDIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPTDIR"

# GAMEDIR from local config (same source the launchers use).
GAMEDIR="/home/sol/.local/share/Steam/steamapps/common/Moon Breakers"
CONF="$SCRIPTDIR/moonbreakers.conf"
# shellcheck disable=SC1090
[[ -f "$CONF" ]] && source "$CONF"

IP="${1:-$(ip route get 1.1.1.1 2>/dev/null | grep -oP 'src \K[0-9.]+')}"
[[ -z "$IP" ]] && { echo "ERROR: no SERVER_IP given and auto-detect failed." >&2; exit 1; }
URL="http://${IP}:8080/"

echo "Building LAN client -> $URL"
MB_PATCH_OUT="mb_lan.exe" MB_PATCH_URL="$URL" python3 wdbg/patch_url_permanent.py

cat > "$GAMEDIR/mb_lan.bat" <<BAT
@echo off
rem Moon Breakers LAN client — points at the server at ${IP}:8080.
rem Double-click this (not mb_lan.exe directly): the "standalone-build" arg is
rem what selects the standalone/UberNet-client mode. Steam may be running or not
rem (steam_appid.txt lets it launch standalone).
cd /d "%~dp0"
mb_lan.exe standalone-build
BAT

echo
echo "Done. Copy these to the client machine's Steam 'common/Moon Breakers' dir:"
echo "  $GAMEDIR/mb_lan.exe"
echo "  $GAMEDIR/mb_lan.bat"
echo "Then run mb_lan.bat on that machine (server must be up: ./run_server.sh --lan)."
