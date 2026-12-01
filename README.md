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
| `src/patch_url_permanent.py` | Patches the client exe — the backend URL is hardcoded in the binary, so the launcher bakes the server address into its own copy |
| `mb` / `mb.bat` → `src/mb.py` | The one command: launcher, server manager, headless host, admin CLI |

Technical deep-dive: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Prerequisites

- A licensed **Steam install of Moon Breakers** (appid 208030) on each machine —
  provides `media/`, the debug build `mb_debug.exe`, and all DLLs.
- **Server box (Linux):** Python 3, [protontricks](https://github.com/Matoking/protontricks),
  and a Proton build (tested: GE-Proton10-34).
- A second machine (Windows or Linux+Proton) for real LAN play — optional;
  everything also runs on one box.

## Quick start: the `mb` command

Everything runs through one command in the repo root: `./mb` on Linux, `mb.bat` on Windows.

```sh
./mb                     # the window, on PLAY: pick a server, it patches the client and starts the game
./mb host                # the same window, on HOST: runs + supervises the backend; ADMIN = players/match
./mb host --headless     # dedicated box: run the backend in this terminal until Ctrl-C
./mb host --bg           # backend in the background (log in the data folder's logs/); ./mb stop ends it
./mb play [ADDRESS]      # start the game for a server without the window
./mb play --client 2     # a second game on the same machine (its own exe copy) for two-client tests
./mb status              # who is playing what; ./mb admin … for the full admin CLI (docs/ADMIN_API.md)
./mb help
```

Players only ever need `./mb` (or `mb.bat`): it finds the game in your Steam libraries, keeps a
server list with live status, patches its own copy of the client (`mb_launcher.exe`) for the
server you pick, and starts the game. Whoever hosts runs `./mb host` and shares the address it
shows. In game: **Play → Matchmake → Ready → pick a ship → fly**. Guides:
[docs/PLAYING.md](docs/PLAYING.md) (players) and [docs/LAUNCHER.md](docs/LAUNCHER.md) (details,
hosting).

## Backend in Docker (optional)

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
For LAN play set `MB_SERVER_IP` in `.env` to this machine's LAN address first (remote
clients must dial the host, not `127.0.0.1`).

## LAN play — two machines

1. **Host:** `./mb host` (or `--headless`). Open the ports once, e.g.
   `sudo ufw allow from <subnet>/24 to any port 8080,9090:9093 proto tcp`. Never port-forward;
   use a VPN for friends over the internet (docs/PLAYING.md).
2. **Every player, Windows or Linux:** `./mb` / `mb.bat`, add the host's address, Play.
   The launcher re-patches its client copy whenever the server changes — no build step.

Each player is their Steam account: progress is stored per SteamID in the host's
`moonbreakers.db`, whatever order people log in.

## Repo layout

```
src/gs_stub.py        game server (tuning flags documented inline at the top)
src/ubernet_stub.py   UberNet backend stub
src/mbdata.py         player database (SQLite) + CLI
src/*.py              gameplay rules gs_stub imports (ballistics, lobby vote, upgrades, …)
mb, mb.bat            the one command (src/mb.py): ./mb help
src/launcher.py       player launcher: server list, client patching, game launch (./mb)
src/server_manager.py host tool: runs + supervises the stubs (./mb host)
src/mbadmin.py        admin CLI (./mb admin)
src/patch_url_permanent.py  client exe patcher the launcher uses
src/mblauncher/       shared code for those (docs/LAUNCHER.md)
tests/                unit + integration tests: python3 -m unittest discover -s tests -t .
docker-compose.yml    backend stubs (UberNet + game server) — primary deployment
tools/re/             reverse-engineering toolkit: run_wdbg.sh (winedbg in the Proton
                      container), cmds_*.txt probe scripts, standalone-harness patchers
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
  `./mb status`.
- **Second machine logs in but never joins a match** — firewall: 9090/9091 must
  be open, and the server must advertise its LAN address (server manager setting
  `advertise_ip`; auto-detected by default).
- **Port already in use** — `./mb stop` then start again.
- **Crash on ship select / mid-match** — check `gs_stub.log`; combat is v1
  (see ROADMAP Track A known issues).
