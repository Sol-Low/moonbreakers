# tools/re — reverse-engineering toolkit (was wdbg/)

- `run_wdbg.sh <cmds_file> [mode] [exe_winpath]` — runs **winedbg inside the
  Proton/SLR container** against the game, feeding it a command script on stdin.
  This is the only winedbg setup that works (plain wine does not). Requires
  `winedbg.exe` copied into the game dir once.
- `cmds_*.txt` — winedbg probe scripts, named by what they probe (breakpoints,
  watchpoints, memory dumps). Each has a header comment explaining its purpose
  and how to drive the game while it runs. Reusable as templates.
- The client patcher `patch_url_permanent.py` now lives in `src/` (the launcher imports it);
  CLI: `MB_GAMEDIR=… python3 src/patch_url_permanent.py` (env: `MB_PATCH_URL`, `MB_PATCH_OUT`,
  `MB_SEND_HZ`).
- `patch_gameplay.py` — older variant with extra crash-skips (superseded for
  normal use by patch_url_permanent.py).

Gotcha: winedbg `x/1x` prints dwords MSB-first — decode floats as big-endian.
More in `docs/ARCHITECTURE.md` §7.
