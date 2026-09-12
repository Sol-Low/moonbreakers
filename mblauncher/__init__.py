"""Moon Breakers LAN launcher (s71).

Two user-facing programs share this package:
  launcher.py        player launcher — server list, game-folder detection, client patching, launch
  server_manager.py  host tool — runs ubernet_stub + one gs_stub per game mode as child processes
                     (GUI, or --headless for a dedicated box)
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repo checkout
VERSION = "1.0"
APPID = "208030"
