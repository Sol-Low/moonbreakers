# Launcher & Server Manager

LAN play is point-and-click, Minecraft style: **everyone** uses the launcher, **one person** (or a
spare box) also runs the Server Manager.

Since 2026-11-30 both live in **one window** (`src/mblauncher/gui_shell.py`) with a sidebar:
**PLAY** (server list, Settings, Log, the PLAY button), **HOST** (Start/Stop, Overview, Settings, Logs)
and **ADMIN** (Players, Live match, Live settings); a status bar shows the server state, players online
and the join address. `./mb` opens it on PLAY, `./mb host` on HOST. A server started from HOST keeps
running while you play from PLAY; closing the window stops it (it asks first), and "close the
launcher when the game starts" just minimizes the window while you're hosting. `./mb host --headless`
/ `--bg` are unchanged for dedicated boxes.

| Program | Who | What it does |
|---|---|---|
| `src/launcher.py` | players | finds Moon Breakers in your Steam libraries, keeps a list of servers with live status, patches a private copy of the client for the server you pick, starts the game |
| `src/server_manager.py` | the host | runs the backend (`ubernet_stub.py` + one `gs_stub.py` per game mode) as child processes, restarts them if they crash, shows who's online, edits settings; `--headless` for a dedicated box |

Both are plain Python 3 + tkinter (standard library only) and work on Linux and Windows.
Both start from the one command in the repo root: `./mb` (launcher) and `./mb host` (server
manager); `mb.bat` on Windows. `./mb help` lists the scripted forms (`mb play`, `mb host --bg`,
`mb stop`, `mb admin`). The old `run_server.sh` / `run_game.sh` / `build_lan_client.sh` were
removed 2026-11-30.

## Players

Needs: Moon Breakers installed through Steam, Python 3 with tkinter (Windows: python.org
installer; Debian/Ubuntu: `sudo apt install python3-tk`), and on Linux one of Proton (install any
Proton build in Steam), protontricks, or Wine. Copy this repo folder to your machine.

```sh
./mb          # Windows: mb.bat (double-click it)
```

1. **Settings** — the game folder is filled in automatically from your Steam libraries (Browse… if
   it isn't). On Linux pick how to run the game; *Automatic* is fine.
2. **Play** — *Add server*, enter the host's IP (e.g. `192.168.1.50`; `IP:port` if they changed
   UberNet's port from 8080). The list shows each server's status, ping, and who's playing which mode.
3. Select a server, press **PLAY**. In game: **Play → pick a region (= game mode) → Matchmake**.

What PLAY does:
- asks the server for `/launcher/info` (offline → it asks whether to start anyway);
- writes `mb_launcher.exe` next to the Steam files: `mb_debug.exe` (or a `.orig` copy) + the
  patches from `src/patch_url_permanent.py` with the server's URL baked in. It is re-built only when
  the server, your client options, the source exe or the patcher change
  (`.mb_launcher.exe.baked.json` records the last build). The Steam files themselves are never
  modified; `steam_appid.txt` is added if missing so the exe runs outside Steam;
- the S&D kill target the HUD meter divides by comes from the server (`client.sad_kills`), so it
  always matches the server's win limit;
- tells the server your name — the Steam persona of the account signed in on this machine
  (`config/loginusers.vdf`), or *Player name* from Settings; a name the host set by hand wins;
- warns if the server wants a newer launcher than yours;
- starts the game detached (the launcher can close) with output in `game.log` in the settings folder.

No window? `./mb play 192.168.1.50` does the same from a terminal;
add `--dry-run` to only print the plan (game folder, source build, server state, command).

Limits: the address must fit the client's 31-character URL slot (`http://host:port/`) — use IPs,
not long hostnames. IPv4 only. Internet play needs a VPN (Tailscale, ZeroTier…).

## Hosts

```sh
./mb host                  # window
./mb host --headless       # dedicated: runs until Ctrl-C / SIGTERM
./mb host --headless --quiet --config /srv/mb/server.json
```

**PLAY → Settings → Client options** also has *View distance* (8 km = the original, 15 km, 20 km
default — the camera's far plane) and an experimental *keep the HUD updating when unfocused*
checkbox (for two local clients side by side). Both re-patch the client on the next Play.

**HOST → Settings tab** → name + message of the day (shown in players' server lists), address to
advertise (Automatic = this machine's LAN IP), ports, which game modes run, match length, lobby
time, launch wave (seconds between tube launches, 15 = retail, 0 = launch as soon as you pick a ship;
ADMIN → Live settings `WAVE_INTERVAL` changes it mid-session), target dummies (off by default), rematch, auto-restart, the game folder (ship specs and collision meshes are
read from `media/`), the data folder (player DB, admin token, logs, backups; default = the per-user folder
`~/.local/share/moonbreakers`, `%APPDATA%\MoonBreakers` on Windows — see `src/mbpaths.py`), and *Advanced*: extra `KEY=VALUE` lines for any `MB_*` knob in `gs_stub.py` /
`ubernet_stub.py`. **Start** → share the address shown on the Overview tab. Open the ports
(TCP 8080, 9090–9093 by default) in the firewall — Linux/ufw: `sudo ufw allow 8080,9090:9093/tcp`.

**ADMIN → Players** lists who's online per game server and everyone in the player DB, with
Rename and Give Cred (same operations as `mbdata.py rename|grant`). **Logs** shows each
service's live output; stderr is also kept in `<data>/logs/<service>.stderr.log`, and each stub
still writes its usual log (`ubernet_stub.log`, `gs_stub*.log`).

Closing the window stops the server (it asks first). A manager that was killed leaves its stubs
behind; the next Start stops them (recorded in `<data>/server_manager.pids.json`, Linux) and
refuses if that other manager is still alive. Crashing services are restarted after 2 s, up to 5
times in 5 minutes. Every Start first copies the player database to `<data>/backups/` (newest 10
kept; restore by stopping the server and copying one back over `moonbreakers.db`).

Dedicated box with systemd:

```ini
[Unit]
Description=Moon Breakers server
After=network-online.target

[Service]
User=moonbreakers
ExecStart=/usr/bin/python3 /opt/moonbreakers/src/server_manager.py --headless --quiet
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Run `./mb host --headless` once by hand first: it writes the default settings file and
prints where; edit `game_dir` if the game isn't in a Steam library on that box.

## How the pieces fit

```
launcher ──GET /launcher/info──▶ ubernet_stub ──reads──▶ <data>/status/gs_<port>.json
    │                                  ▲                        ▲ rewritten every 2 s
    └─ bakes http://host:port/ ────────┘ (game client)     gs_stub (one per mode)
server_manager ── spawns + env ─▶ ubernet_stub, gs_stub×N ; reads the same status files
server_manager / mbadmin ──/api/v1──▶ ubernet_stub ──proxy──▶ gs_stub control port (docs/ADMIN_API.md)
```

- **`GET /launcher/info`** (ubernet_stub, not logged): `{name, motd, players_online,
  modes: [{name, mode, port, online, players, phase, now_playing, level}], client: {sad_kills}}`.
  A mode is online when its gs_stub's status file is < 10 s old. Older stubs answer the route with
  `{"result":"Success"}`; the launcher shows them as online without details.
- **`POST /launcher/name`** `{steam_id, name}` → display name via `mbdata.record_steam_persona`
  (kept if the host renamed the player by hand); advertised in `/launcher/info` as
  `features: ["names"]`. `launcher.min_version` (`MB_MIN_LAUNCHER_VERSION`, which the Server Manager
  sets from `mblauncher.MIN_LAUNCHER_VERSION`) makes older launchers warn — bump it only for changes
  that break old launchers.
- **Status file** (gs_stub, `MB_STATUS_FILE`, `0` = off): `{port, mode, mode_name, level, phase,
  players, player_ids, pid, control_port, updated}`; target dummies aren't listed.
- **Admin API** (s72, `docs/ADMIN_API.md`):
  - The Server Manager's **Players** tab edits go through `/api/v1` while the server runs, so renames
    and bans reach live game servers.
  - The **Live match** tab (match control, players, dummies) and **Live settings** tab (whitelisted
    settings, restart one game server) drive each gs_stub's control API.
  - Token: the `admin_token` setting (→ `MB_ADMIN_TOKEN`), else the stubs' `<data>/admin.token`.
- **Settings → environment** (`mblauncher/server.py build_specs`): data folder → `MB_DATA_DIR`,
  game folder → `MB_SPECS_DIR`, address → `MB_SERVER_IP`, ports → `UBERNET_PORT`, `WEBSOCKET_PORT`,
  `GAMESERVER_PORT[_SAD|_CTF]`, enabled modes → one gs_stub each (`MB_GAME_MODE`, `MB_GS_LOG`) +
  `MB_ENABLED_MODES` (ubernet_stub only offers those regions), name/MOTD → `MB_SERVER_NAME` /
  `MB_SERVER_MOTD`, match/lobby → `MB_MATCH_SECS` / `MB_LOBBY_SECS`, dummies → `MB_DUMMIES`,
  rematch → `MB_REMATCH`; Advanced lines are applied on top.
- **Settings files**: `~/.config/moonbreakers/{launcher,server}.json` (`%APPDATA%\MoonBreakers`
  on Windows; `MB_LAUNCHER_HOME` overrides). A corrupt file is moved to `*.bad` and defaults are used.
- Code: `src/mblauncher/` — `steam.py` (Steam roots, `libraryfolders.vdf`, app manifest, Proton builds,
  Steam's per-game compat tool), `client.py` (addresses, status query, bake, launch commands),
  `server.py` (settings → process specs, Supervisor), `gui_*.py` (tkinter). Tests:
  `tests/test_launcher.py`.

## Linux launch methods

| Method | Command |
|---|---|
| protontricks | `protontricks-launch --appid 208030 --no-term --cwd-app mb_launcher.exe standalone-build` with `PROTON_VERSION` = the chosen build (what `run_game.sh` does) |
| Proton | `<proton dir>/proton run mb_launcher.exe standalone-build` with `STEAM_COMPAT_DATA_PATH` = the library's `compatdata/208030` and `STEAM_COMPAT_CLIENT_INSTALL_PATH` = the Steam root |
| Wine | `wine mb_launcher.exe standalone-build` (default prefix) |

*Automatic* = protontricks when it's installed and Steam already created the game's prefix,
else Proton, else Wine. Proton version *Automatic* = the tool Steam is set to use for Moon Breakers,
else the newest GE-Proton, else the first build found.

## Windows exe (optional, join-only)

A player without Python can use a frozen build (made on Windows; untested so far):

```bat
py -m pip install pyinstaller
py -m PyInstaller --onefile --windowed --name MoonBreakersLauncher --paths src src\launcher.py
```

The frozen launcher can join servers but can't host — the Server Manager runs the stubs with a
Python interpreter.
