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
MB_GAMEDIR="$GAMEDIR" MB_PATCH_OUT="mb_lan.exe" MB_PATCH_URL="$URL" python3 wdbg/patch_url_permanent.py

# Fixed file offsets of the swappable URL slot (from the patcher — fixed-width cave, so
# these are build-independent). The Windows side re-points the exe by overwriting just
# these bytes, so it needs no Python (proven byte-identical to a full re-bake).
read -r SLOT_OFF SIZE_OFF CAP < <(python3 -c '
import importlib.util, os
os.environ.setdefault("MB_PATCH_URL", "http://localhost:8080/")
s = importlib.util.spec_from_file_location("p", "wdbg/patch_url_permanent.py")
m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
print(m.URLSLOT_FILEOFF, m.URLSIZE_FILEOFF, m.URL_CAP)')
echo "  url slot @ 0x$(printf %x "$SLOT_OFF"), size @ 0x$(printf %x "$SIZE_OFF"), cap $CAP"

# Remember the baked IP so mb_lan.bat shows it as the current default.
printf '%s' "$IP" > "$GAMEDIR/mb_server_ip.txt"

# --- mb_setip.ps1: re-point mb_lan.exe at a given IP (no Python on the client) ------
cat > "$GAMEDIR/mb_setip.ps1" <<PS1
# Re-point mb_lan.exe at a server IP by overwriting the fixed-width URL slot.
# Byte-for-byte equivalent to rebuilding the exe (validated on the build host).
param([Parameter(Mandatory=\$true)][string]\$Ip)
\$ErrorActionPreference = 'Stop'
\$dir  = Split-Path -Parent \$MyInvocation.MyCommand.Path
\$exe  = Join-Path \$dir 'mb_lan.exe'
\$SLOT = ${SLOT_OFF}; \$SIZEOFF = ${SIZE_OFF}; \$CAP = ${CAP}
\$url  = "http://\${Ip}:8080/"
\$ub   = [System.Text.Encoding]::ASCII.GetBytes(\$url)
if (\$ub.Length -gt (\$CAP - 1)) { throw "server URL too long (\$(\$ub.Length) > \$(\$CAP-1)): \$url" }
\$slot = New-Object byte[] \$CAP                      # zero-filled = NUL padding
[Array]::Copy(\$ub, \$slot, \$ub.Length)
\$fs = [System.IO.File]::Open(\$exe, 'Open', 'ReadWrite')
try {
  \$fs.Seek(\$SLOT,    'Begin') | Out-Null; \$fs.Write(\$slot, 0, \$CAP)
  \$fs.Seek(\$SIZEOFF, 'Begin') | Out-Null; \$fs.Write([BitConverter]::GetBytes([uint32]\$ub.Length), 0, 4)
} finally { \$fs.Close() }
Set-Content -Path (Join-Path \$dir 'mb_server_ip.txt') -Value \$Ip -NoNewline
Write-Host "mb_lan.exe now points at \$url"
PS1

# --- mb_lan.bat: prompt for the server IP (remembers last), then launch ------------
cat > "$GAMEDIR/mb_lan.bat" <<'BAT'
@echo off
rem Moon Breakers LAN client. Double-click this (not mb_lan.exe directly).
rem It asks for the server's IP — press Enter to keep the last one — then re-points
rem mb_lan.exe and launches. The backend must be up on the server: ./run_server.sh --lan
cd /d "%~dp0"
set "CUR="
if exist "%~dp0mb_server_ip.txt" set /p CUR=<"%~dp0mb_server_ip.txt"
if defined CUR (
  set /p "NEWIP=Server IP [%CUR%]: "
) else (
  set /p "NEWIP=Enter server IP (e.g. 192.168.1.50): "
)
if not defined NEWIP set "NEWIP=%CUR%"
if not defined NEWIP echo No IP entered. & pause & exit /b 1
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0mb_setip.ps1" -Ip "%NEWIP%"
if errorlevel 1 echo Could not set server IP. & pause & exit /b 1
mb_lan.exe standalone-build
BAT

echo
echo "Done. Copy these THREE files to the client machine's Steam 'common/Moon Breakers' dir:"
echo "  $GAMEDIR/mb_lan.exe"
echo "  $GAMEDIR/mb_lan.bat"
echo "  $GAMEDIR/mb_setip.ps1"
echo "Then run mb_lan.bat — it prompts for the server IP (default $IP) and remembers it."
echo "Server must be up: ./run_server.sh --lan"
