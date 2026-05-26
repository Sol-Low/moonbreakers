#!/bin/bash
# winedbg launcher — M: drive workaround for space in "Moon Breakers" path
# Usage: mb_wdbg.sh [cmds_file]
#   cmds_file defaults to mb_wdbg_cmds.txt (break 0x4e7f2c, print service+0x48 type)

export WINEPREFIX=/home/sol/.local/share/Steam/steamapps/compatdata/208030/pfx
export DISPLAY=:0
export PATH=/home/sol/.local/share/Steam/compatibilitytools.d/GE-Proton10-34/files/bin:$PATH

GAMEDIR="/home/sol/.local/share/Steam/steamapps/common/Moon Breakers"
SCRIPTDIR="$(cd "$(dirname "$0")" && pwd)"
CMDS="${1:-$SCRIPTDIR/mb_wdbg_cmds.txt}"

cd "$GAMEDIR"
echo "=== winedbg: $(date) cmds=$CMDS ===" >&2

timeout 90 wine winedbg "M:\mb.exe" "http://localhost:8080" < "$CMDS"
