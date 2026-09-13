# Playing Moon Breakers on our LAN server

Moon Breakers' official servers shut down years ago. This project brings the game back with a
server one of us runs; you join it with a small launcher. Your progress (Cred, upgrades, stats)
is kept on that server, tied to your Steam account.

## What you need

- **Moon Breakers installed through Steam** (it's still in your library if you ever had it).
- **Python 3** — Windows: install from python.org (keep "tcl/tk" ticked). Linux: `python3` plus
  `python3-tk` (Debian/Ubuntu: `sudo apt install python3-tk`).
- **Linux only:** Proton installed through Steam (Steam → Settings → Compatibility), or
  protontricks, or Wine.
- **The launcher files:** a copy of this project folder, from whoever runs the server.
- **Steam running and signed in** — the server knows you by your Steam account.

## First time

1. Open the launcher: `python3 src/launcher.py` (Windows: double-click `src\launcher.py`, or `py src\launcher.py`).
2. **Settings:** the game folder should already be filled in. If it isn't, click *Find in Steam*, or
   *Browse…* to `…/steamapps/common/Moon Breakers`. You can set a player name; blank uses your
   Steam name.
3. **Play → Add server:** a name you like, and the address the host gave you (e.g. `192.168.1.50`).
4. Wait for **● Online**, select the server, press **PLAY**.
5. In the game: **Play → pick a region → Matchmake**. Each region is a game mode (Carrier Assault,
   Search and Destroy, Capture the Flag); after a match the lobby vote picks the next one.

The launcher never changes your game files. It writes its own patched copy, `mb_launcher.exe`,
next to them (plus `steam_appid.txt` if it was missing), and rebuilds it by itself when needed.

## When something goes wrong

| Symptom | Try |
|---|---|
| Server shows ○ Offline | Check the address with the host; the host's Server Manager must say *Running*; the host's firewall must allow TCP 8080 and 9090–9093. |
| "Moon Breakers isn't set up yet" | Settings → *Find in Steam* / *Browse…* to the install folder. |
| Game closes right away | Launcher → **Log** tab shows the last lines; on Linux try another *Launch with* option. |
| Stuck at login / can't matchmake | Tell the host — their Server Manager **Logs** tab shows what the server saw. |
| "Launcher update recommended" | Get the current project folder from the host. |

When you report a problem, send the host: what you did, the launcher's **Log** tab, and `game.log`
(launcher → *Log* → *Open game log*).

## Playing over the internet

Only on a LAN, or over a VPN like Tailscale or ZeroTier where the host shares their VPN address.
The server has no passwords or encryption — hosts should never open these ports to the internet.
