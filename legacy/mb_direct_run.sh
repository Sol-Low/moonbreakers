#!/bin/bash
# Direct launch of mb.exe (retail) under GE-Proton wine — no Steam needed
# Redirects stderr to log; game stays alive showing "Connection failed" dialog.
export WINEPREFIX=/home/sol/.local/share/Steam/steamapps/compatdata/208030/pfx
export DISPLAY=:0
export PATH=/home/sol/.local/share/Steam/compatibilitytools.d/GE-Proton10-34/files/bin:$PATH

GAMEDIR="/home/sol/.local/share/Steam/steamapps/common/Moon Breakers"
SCRIPTDIR="$(cd "$(dirname "$0")" && pwd)"
LOG="$SCRIPTDIR/mb_direct_run.log"

cd "$GAMEDIR"
echo "=== launch: $(date) ===" > "$LOG"
wine mb.exe "http://localhost:8080" 2>>"$LOG" &
echo $!
