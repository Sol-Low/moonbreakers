#!/bin/bash
# Run mb.exe with +seh exception tracing — quick throw-address capture
# Output goes to stdout; also tee to mb_seh_run.log

export WINEPREFIX=/home/sol/.local/share/Steam/steamapps/compatdata/208030/pfx
export DISPLAY=:0
export PATH=/home/sol/.local/share/Steam/compatibilitytools.d/GE-Proton10-34/files/bin:$PATH
export WINEDEBUG=+seh

GAMEDIR="/home/sol/.local/share/Steam/steamapps/common/Moon Breakers"
SCRIPTDIR="$(cd "$(dirname "$0")" && pwd)"

cd "$GAMEDIR"
echo "=== mb.exe +seh run: $(date) ===" | tee "$SCRIPTDIR/mb_seh_run.log"
timeout 30 wine mb.exe "http://localhost:8080" 2>&1 | tee -a "$SCRIPTDIR/mb_seh_run.log"
