# Moon Breakers — LAN Revival

[Moon Breakers](https://store.steampowered.com/app/208030/) is a delisted (2017)
free-to-play LithTech space dogfighter whose official "UberNet" servers are gone.
This project brings it back for **LAN multiplayer** by reverse engineering the
client and replacing the entire backend with two small Python servers — no
official infrastructure, no internet.

**Current state:** two players on two physical machines log in with persistent
accounts, vote on the next mode and level in the lobby, and play Carrier Assault,
Capture the Flag or Search and Destroy — carrier turrets, torpedoes, missiles,
scoring, Cred, ship upgrades, rematches. A launcher gets players in; the host runs
a server manager with a live admin API. More than two players and Windows clients
are still untested: see [ROADMAP.md](ROADMAP.md).

> Game binaries are **not** committed (modified copies of a commercial game).
> You need your own licensed Steam install; the repo only ships tooling, the
> Python backend, and docs.

---

## How it works

| Piece | Role |
|-------|------|
| `src/ubernet_stub.py` | Fake UberNet backend — auth, matchmake, player profiles, currency. HTTP :8080 + WebSocket :9091 |
| `src/gs_stub.py` | Authoritative game server — world replication, ship sync, combat. TCP :9090 |
| `wdbg/patch_url_permanent.py` | Builds the patched client (`mb_server.exe` / `mb_lan.exe`) from `mb_debug.exe.orig` — the backend URL is hardcoded in the binary, so each client gets the server address baked in |
| `run_server.sh` / `run_game.sh` | Launchers (config in `moonbreakers.conf`, created from the `.example` on first run) |

Technical deep-dive: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Prerequisites

- A licensed **Steam install of Moon Breakers** (appid 208030) on each machine —
  provides `media/`, the debug build `mb_debug.exe`, and all DLLs.
- **Server box (Linux):** Python 3, [protontricks](https://github.com/Matoking/protontricks),
  and a Proton build (tested: GE-Proton10-34).
- A second machine (Windows or Linux+Proton) for real LAN play — optional;
  everything also runs on one box.

## Easiest: the launcher

Players run **`python3 src/launcher.py`**: it finds the game in your Steam libraries, keeps a server
list with live status (who's playing which mode), patches its own copy of the client for the
server you pick, and starts the game. Whoever hosts runs **`python3 src/server_manager.py`** — a
window, or `--headless` on a dedicated box — which runs and supervises the backend, then shares
the address it shows. Guides: [docs/PLAYING.md](docs/PLAYING.md) (for players) and
[docs/LAUNCHER.md](docs/LAUNCHER.md) (details, hosting).

The rest of this README is the manual / developer route.

## Quick start — one machine

### Backend (Docker)

```sh
cp .env.example .env    # set MB_MEDIA_DIR to your Steam install's media/ folder
# Linux (recommended — stubs bind on the host, no port-forward surprises):
docker compose -f docker-compose.yml -f docker-compose.linux.yml up -d --build
# Docker Desktop / cloud VM (bridge + published ports):
# docker compose up -d --build
curl -s http://127.0.0.1:8080/ping   # must return {"result":"Success"}
docker compose logs -f
```

Rebuild after stub changes: `docker compose up -d --build`. Stop: `docker compose down`.

For **LAN play**, set `MB_SERVER_IP` in `.env` to this machine's LAN address before
`docker compose up` (remote clients must dial the host, not `127.0.0.1`).

### Client

```sh
# one-time: build the patched client into your game dir
#   (keeps mb_debug.exe.orig as pristine source; output = mb_server.exe)
python3 wdbg/patch_url_permanent.py

./run_game.sh          # the client, via protontricks
```

### Backend (shell scripts — local dev)

```sh
./run_server.sh        # backend stubs on :8080 / :9090 / :9091  (--bg, --kill, --status)
```

First run creates `moonbreakers.conf` from the example — edit `GAMEDIR` /
`PROTON_VERSION` for your machine. In game: **Play → Matchmake → Ready → pick a
ship → fly**. Stub logs: `ubernet_stub.log`, `gs_stub.log`.

> **Pointing a client at another machine's backend:** set `MB_SERVER_IP` in
> `moonbreakers.conf` (or run `MB_SERVER_IP=<ip> ./run_game.sh`). The launcher bakes
> that address into `mb_server.exe` automatically, only when it changed — no separate
> build step. Empty = localhost. (The UberNet URL is a hardcoded string literal in the
> exe, so it has to be baked in; see docs/ARCHITECTURE.md §2.)

## LAN play — two machines

A Linux second machine just sets `MB_SERVER_IP` in its own `moonbreakers.conf` and
runs `./run_game.sh` (see the note above). For a **Windows** second machine, build a
client bundle on the server box:

**On the server box:**
```sh
sudo ufw allow from <subnet>/24 to any port 8080,9090,9091 proto tcp   # once
# Docker: set MB_SERVER_IP=<lan-ip> in .env, then:
docker compose up -d --build
# Or without Docker:
./run_server.sh --lan          # advertises this box's LAN IP (override: MB_SERVER_IP=<ip>)
./run_game.sh                  # local client (localhost is fine here)
./build_lan_client.sh          # → mb_lan.exe + mb_lan.bat + mb_setip.ps1 (IP prefilled)
```

**On the second machine:** copy the three generated files (`mb_lan.exe`,
`mb_lan.bat`, `mb_setip.ps1`) into its Steam `...\steamapps\common\Moon Breakers\`
and run **`mb_lan.bat`**. It prompts for the server IP (Enter keeps the last one),
re-points the exe, and launches — so you can change the server later without
rebuilding on Linux. All needed DLLs (including the debug CRT) ship in the depot.

Each player is their Steam account: progress is stored per SteamID in the server's
`moonbreakers.db`, whatever order people log in. Both players Play → Matchmake.

## Repo layout

```
src/gs_stub.py        game server (tuning flags documented inline at the top)
src/ubernet_stub.py   UberNet backend stub
src/mbdata.py         player database (SQLite) + CLI
src/*.py              gameplay rules gs_stub imports (ballistics, lobby vote, upgrades, …)
src/launcher.py       player launcher: server list, client patching, game launch
src/server_manager.py host tool: runs + supervises the stubs (window or --headless)
src/mblauncher/       shared code for those two (docs/LAUNCHER.md)
tests/                unit + integration tests: python3 -m unittest discover -s tests -t .
docker-compose.yml    backend stubs (UberNet + game server) — primary deployment
run_server.sh         start/stop/status without Docker (--lan for LAN play)
run_game.sh           client launcher (protontricks)
build_lan_client.sh   bake a server IP into mb_lan.exe for a second machine
wdbg/                 live-debugging toolkit: run_wdbg.sh (winedbg in the Proton
                      container), cmds_*.txt probe scripts, binary patch scripts
docs/ARCHITECTURE.md  how everything fits: protocol, patches, binary anchors
docs/sessions/        dated reverse-engineering session notes (historical)
ROADMAP.md            what works / what's next, by track
legacy/               superseded early tooling
CLAUDE.md             orientation for AI-assisted sessions
```

## Troubleshooting

- **Auth fails / "Could not resolve host" / stuck at login** — client not patched,
  or stubs not reachable on the host. With Docker: `curl -s http://127.0.0.1:8080/ping`
  must succeed; if connection refused, `docker compose down && docker compose up -d --build`
  (on Linux add `-f docker-compose.linux.yml`). Check `docker inspect moonbreakers-server
  --format '{{json .NetworkSettings.Networks}}'` is non-empty. Without Docker:
  `./run_server.sh --status`.
- **Second machine logs in but never joins a match** — firewall: 9090/9091 must
  be open, and the server must run with `--lan` (else clients get `127.0.0.1`).
- **Port already in use** — `./run_server.sh --kill` then restart.
- **Crash on ship select / mid-match** — check `gs_stub.log`; combat is v1
  (see ROADMAP Track A known issues).
