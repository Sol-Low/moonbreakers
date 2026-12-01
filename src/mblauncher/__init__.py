"""Moon Breakers LAN launcher (s71).

Two user-facing programs share this package:
  launcher.py        player launcher — server list, game-folder detection, client patching, launch
  server_manager.py  host tool — runs ubernet_stub + one gs_stub per game mode as child processes
                     (GUI, or --headless for a dedicated box)
"""
import os

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))    # src/: every script + module
ROOT = os.path.dirname(SRC)                                          # the repo checkout (data, tools/, docs)
VERSION = "1.1"
# Oldest launcher that works with a server run by this code. Bump it (never VERSION alone) when a
# change breaks older launchers; servers advertise it and older launchers warn before playing.
MIN_LAUNCHER_VERSION = "1.0"
APPID = "208030"
