#!/usr/bin/env bash
# mb_wdbg.sh — launch mb.exe under winedbg with a commands file
#
# Usage:
#   ./mb_wdbg.sh [cmds_file]
#
# cmds_file defaults to mb_wdbg_cmds.txt
# See also: mb_wdbg_mapstatus_cmds.txt
#
# Tip: use run_game.sh --wdbg [file] for the same thing with less boilerplate.

GAMEDIR="/home/sol/.local/share/Steam/steamapps/common/Moon Breakers"
SCRIPTDIR="$(cd "$(dirname "$0")" && pwd)"
CMDS="${1:-$SCRIPTDIR/mb_wdbg_cmds.txt}"

export WINEPREFIX="/home/sol/.local/share/Steam/steamapps/compatdata/208030/pfx"
export DISPLAY="${DISPLAY:-:0}"
export PATH="/home/sol/.local/share/Steam/compatibilitytools.d/GE-Proton10-34/files/bin:$PATH"

echo "=== winedbg: $(date)  cmds=$CMDS ===" >&2
cd "$GAMEDIR"
timeout 90 wine winedbg "M:\\mb.exe" "http://localhost:8080" < "$CMDS"
