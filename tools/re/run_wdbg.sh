#!/usr/bin/env bash
# run_wdbg.sh — run winedbg INSIDE the protontricks/SLR container against a
# Moon Breakers exe, driven by a command script on stdin.
#
# Usage: ./run_wdbg.sh <cmds_file> [mode] [exe_winpath]
#   cmds_file   : winedbg command script (fed via stdin)
#   mode        : positional arg to the game (default: standalone-build)
#   exe_winpath : windows path to debug target (default: m:\mb_server.exe)
set -u

GAMEDIR="/home/sol/.local/share/Steam/steamapps/common/Moon Breakers"
PFX="/home/sol/.local/share/Steam/steamapps/compatdata/208030/pfx"
# winedbg.exe is copied INTO the gamedir so --cwd-app makes CWD=gamedir
# (needed for steam_appid.txt + media/ asset loading relative to CWD).
WINEDBG_EXE="$GAMEDIR/winedbg.exe"

CMDS="${1:?need cmds file}"
MODE="${2:-standalone-build}"
EXE="${3:-m:\\mb_server.exe}"

export PROTON_VERSION="GE-Proton10-34"
export DISPLAY="${DISPLAY:-:0}"
export WINEDEBUG="-all"

echo "=== run_wdbg: $(date) ===" >&2
echo "    target=$EXE mode=$MODE cmds=$CMDS" >&2

# Clean up any stuck game/wineserver from a previous crashed run (they jam
# wineserver state -> "server_init_process_done: Assertion !status failed").
pkill -f "mb_server.exe" 2>/dev/null
pkill -f "protontricks.App208030" 2>/dev/null
pkill -f "GE-Proton10-34/files/bin/wineserver" 2>/dev/null
sleep 1

# --cwd-app sets CWD = gamedir (winedbg.exe lives there).
# winedbg.exe <target> <target-args...> ; commands fed on stdin
protontricks-launch --appid 208030 --no-term --cwd-app "$WINEDBG_EXE" "$EXE" "$MODE" < "$CMDS" 2>&1
echo "=== winedbg exited: $? ===" >&2
