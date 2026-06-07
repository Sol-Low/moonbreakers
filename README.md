# Moon Breakers Reverse Engineering — Session Progress

## Goal
Revive Moon Breakers (delisted 2017 LithTech space dogfighter) for LAN multiplayer
against a local Python stack (`ubernet_stub.py` + `gs_stub.py`) — no official servers.

---

## Setup & launch (quick start)

**Prerequisites**
- A **licensed Steam install** of Moon Breakers (appid 208030) on each machine — it
  provides `media/`, the debug build `mb_debug.exe`, and every DLL the client needs
  (including the debug CRT `msvcr100d`/`msvcp100d` and `steam_appid.txt`).
- **Server box** (Linux): Python 3 and Proton (run via `protontricks-launch`). Build the
  patched client once: `python3 wdbg/patch_url_permanent.py` (copies
  `mb_debug.exe.orig` → `mb_server.exe` and points its hardcoded UberNet URL at
  localhost). On first run the launchers create `moonbreakers.conf` from the example —
  edit it for your paths (`GAMEDIR`, Proton version, etc.).

**One machine** (server + client together):
```sh
./run_server.sh        # UberNet + game-server stubs on :8080 / :9090 / :9091
./run_game.sh          # the patched client
```

**Two machines (real LAN)** — full details in "LAN play" below. Short version:
1. Server box: `MB_SERVER_IP=<server-lan-ip> ./run_server.sh --lan`, then `./run_game.sh`.
   Open ufw ports 8080/9090/9091 to your subnet (once).
2. Build the second client on the server: `./build_lan_client.sh <server-lan-ip>` →
   produces `mb_lan.exe` (the server IP is baked in).
3. On the **Windows** machine: copy `mb_lan.exe` into its Steam
   `...\steamapps\common\Moon Breakers\`, drop the committed **`mb_lan.bat`** next to it
   (it's in this repo — clone it or copy the one file), and **double-click `mb_lan.bat`**.

> Why a special exe: the UberNet base URL is a **hardcoded string literal** in the binary,
> not a launch argument, so each client must have the server's address baked in. `mb_lan.bat`
> itself is portable (it just adds the required `standalone-build` mode arg); only `mb_lan.exe`
> is server-specific. Game binaries aren't committed (they're modified copies of a commercial
> game) — build/transfer them yourself.

---

## LAN play (two machines)

The UberNet base URL is a **hardcoded string literal** in the binary — *not* an argv
launch option (the `standalone-build` arg only selects the mode). So a client on a
second machine needs the server's LAN IP baked into its own exe.

**On the server box** (also runs a local client):
```sh
sudo ufw allow from <your-subnet>/24 to any port 8080,9090,9091 proto tcp   # once
./run_server.sh --lan        # advertises this box's LAN IP (auto-detected) to clients
./run_game.sh                # local host client (uses localhost — fine)
```
`--lan` exports `MB_SERVER_IP` so matchmake hands clients the box's LAN IP for the
game server instead of `127.0.0.1`. Override the IP with `MB_SERVER_IP=<ip>`.

**Build + deploy the second client:**
```sh
./build_lan_client.sh [SERVER_IP]   # default: auto-detect; makes mb_lan.exe + mb_lan.bat
```
Copy the two generated files into the *client* machine's Steam
`common/Moon Breakers` dir (all DLLs it needs — including the debug CRT
`msvcr100d`/`msvcp100d` — already ship in the depot), then run **`mb_lan.bat`**
(it passes the required `standalone-build` mode arg). The binaries are build
artifacts and aren't committed; transfer over the LAN, e.g.
`scp '<gamedir>/mb_lan.*' user@client:'.../common/Moon Breakers/'`.

Accounts are assigned by login order (first client in → Player1). Launch the host,
then the second client; both pick Play → Matchmake.

---

## ★ CURRENT STATUS (2026-05-30) — NAVIGABLE LOBBY + SHIP-SELECT REACHED

Against the Python stubs alone, the game now goes:
**UberNet login → Main Menu → Play/Matchmake → full Carrier Assault LOBBY →
Ship-Select menu**, all interactive.

What works:
- **Auth**: `mb_server.exe standalone-build` (a patched copy of the debug build) logs
  into `ubernet_stub.py` and reaches the main menu. Permanent URL patch — see
  `wdbg/patch_url_permanent.py` / `wdbg/patch_gameplay.py`.
- **Match entry**: connects to `gs_stub.py` (:9090); the replicated MCO/Skybox/Carrier/
  Player drive the client into a real match scene (in-carrier hangar view, then lobby).
- **Lobby UI**: CARRIER ASSAULT, GOVERNMENT vs PIRATES rosters (with player name),
  Veto, chat, and Ready / Hangar / Boosts / Quit buttons — fully mouse-interactive.
- **Ship-Select**: L./M./H. Fighters + Bombers tabs, per-ship stats and descriptions.
- **Ready → match start**: gs_stub decodes the Ready packet and transitions to Match.
- The full client↔server lobby/deploy protocol is decoded (see `wdbg/NEXT_SESSION.md`).

The remaining work to a playable match: **a fully flyable, camera-attached ship.**
The Ship spawn is now *driven* — on Ready, `gs_stub` replicates a type-4 Ship owned
by the local player; the client accepts it, loads the ship model, and runs the
owner-bind (`ship+0xf8 = local-player flag`). But our **minimal `dirty=0` ship is
hollow** — it has no cockpit/render sub-object (`*(ship+0x5c)` is null), so the
in-flight HUD setup crashes. A flyable ship needs the **complete Ship `Deserialize`
format** (the dirty-gated fields that spawn those sub-objects) + a valid transform —
a multi-iteration decode. Full details + the exact addresses in `wdbg/NEXT_SESSION.md`
and the Claude memory `project_moonbreakers.md`.

> **Status: PAUSED at the ship-completeness grind.** `SHIP_SPAWN=False` in `gs_stub.py`
> keeps the lobby/ship-select demo stable (no crash on Ready). Flip it `True` to resume
> the flight work.

### How to run (current)
```sh
python3 wdbg/patch_gameplay.py                       # patch mb_server.exe (URL + crash-skips)
python3 ubernet_stub.py &                             # :8080 (HTTP) + :9091 (WS)
python3 gs_stub.py &                                  # :9090 (game server)
# from the game dir, via the Steam Linux Runtime container:
PROTON_VERSION=GE-Proton10-34 protontricks-launch --appid 208030 --no-term \
  --cwd-app "<gamedir>/mb_server.exe" standalone-build
# then in-game: Play → Matchmake → lobby → Hangar (pick ship) → Back → Ready
```

> Older sections below are historical (the early "never sends Matchmake" investigation
> is long since superseded — the game now reaches the lobby).

---

## Environment
- Ghidra project: `/home/sol/Ghidra/Moonbreakers.gpr`
- Default program: `mb.exe`
- Ghidra CLI: `~/.local/bin/ghidra` (patched v0.1.10)
- Stub server: `/home/sol/Downloads/ubernet_stub3.py` (HTTP port 8080, WebSocket port 9091)
- Game runs under Wine on CachyOS Linux

### Known patch — DO NOT REVERT
**0x47e705 — NOP patch skipping `_CrtSetCheckCount` (Wine compatibility)**

---

## Key Architecture

### Object Layout
- `RoidsSteamClientGame` shell: 0x220 bytes, allocated in `FUN_0044d8c0`
- Primary vtable for RoidsSteamClientGame: **0x5a55bc** (set at `[ESI+0]`)
- UberNet handler sub-object vptr: **0x5a55b4** (set at `[ESI+0x4c]`)
- UberNet payment sub-object vptr: **0x5a55ac** (set at `[ESI+0x50]`)
- HTTP client (`CurlHttpLoaderImpl`): stored at **shell+0x218**

### Critical Shell Offsets
| Offset | Size | Purpose |
|--------|------|---------|
| `+0x4c` | 4 | vptr of UberNet handler sub-object |
| `+0x50` | 4 | vptr of UberNet payment sub-object |
| `+0x70` | 4 | Pointer to some config/state sub-object |
| `+0x74` | 1 | **Boolean**: 0 = direct matchmake, 1 = show region UI |
| `+0x78` | 1 | **Gate**: must != 0 for FUN_0043b1d0 to proceed to matchmake |
| `+0x94` | 4 | **Gate**: must == 1 for UberNet status callbacks to fire |
| `+0x9c` | 4 | Object stored by FUN_00441ad0 (`param_1[0x27]`) |
| `+0xa0` | 4 | Object stored by FUN_00441ad0 (`param_1[0x28]`) |
| `+0xdc` | 4 | UberNet connector 1 (`param_1[0x37]`) |
| `+0xe4` | 4 | UberNet connector 2 (`param_1[0x39]`) |
| `+0xec` | 4 | UberNet connector 3 (`param_1[0x3b]`) |
| `+0x218` | 4 | `CurlHttpLoaderImpl*` (HTTP client) |

---

## Key Functions

| Address | Name / Role |
|---------|------------|
| `0x0044d8c0` | Engine factory — allocates shell, runs LithTech |
| `0x0044b450` | `RoidsSteamClientGame` constructor |
| `0x0044b590` | `RoidsSteamClientGame` base init — installs vtables at shell+0x4c/+0x50 |
| `0x0043b5d0` | `roids::RoidsClientShell` constructor — sets shell+0x74 from arg, shell+0x94 = 0 |
| `0x00448380` | `Init()` — vtable slot 3 |
| `0x0044b500` | `Update()` — vtable slot 5; calls HTTP client Update() at shell+0x218 |
| `0x0044af40` | Base init: creates HTTP client via `FUN_004f83a0()` → shell+0x218 |
| `0x00446b10` | UberNet status changed callback (vtable[0] of UberNet handler) |
| `0x00441ad0` | **UberNet connection initiator** — slot 9 of PRIMARY vtable 0x5a55bc |
| `0x00441890` | `ConnectingToUberNetScreen` factory |
| `0x00442b80` | Reads saved "region" config key; creates MatchmakeScreen or RegionSelectScreen |
| `0x00442aa0` | Creates `MatchmakeScreen` object; calls `FUN_004428d0` |
| `0x004428d0` | Initiates matchmake — creates `zu::Callback1<MatchmakeResult>` and fires POST |
| `0x00440ed0` | Region results callback — branches on region count and shell+0x74 flag |
| `0x0043b1d0` | Direct matchmake path: looks up "region" config, checks shell+0x78 |
| `0x004462b0` | Reconnect/cancel path (called when shell+0x78 == 0 or on reconnect) |
| `0x004fa9c0` | **TARGET**: sends `POST /GameAcquisition/Matchmake` |
| `0x004f83a0` | HTTP client factory — always returns non-null `CurlHttpLoaderImpl` |
| `0x004ee3c0` | Matchmake response parser: reads Ticket, ServerHostname, ServerPort, WebSocketPort |
| `0x004f09d0` | GetGameServerRegions response parser: reads "Regions" array, stride 0x44 bytes/region |
| `0x004e5c20` | Per-region parser: reads Name, Available, PingUrl, GameCount, GamePlayersCount |
| `0x0044bf10` | Auth HTTP response handler (vtable 0x5a56bc slot 16) |
| `0x0044b9d0` | Auth completion dispatcher — calls listener vtable[2] with result |
| `0x0044d370` | GC/Authenticate_v2 sender (vtable 0x5a56bc slot 21) |
| `0x00442290` | MatchmakeResult callback handler |

---

## UberNet Status Callback: `FUN_00446b10`

```c
void __thiscall FUN_00446b10(int param_1, int param_2) {
    // param_1 = UberNet sub-object pointer = shell+0x4c
    // param_1+0x48 = shell+0x94 (the gate)
    if (*(int *)(param_1 + 0x48) == 1) {
        if (param_2 == 2) { /* "Connection to <UberNet> failed!" */ }
        else if (param_2 == 3) { /* "Connection to <UberNet> refused!" */ }
        else if (param_2 == 4) {          // STATUS 4 = connected!
            if (*(char *)(param_1 + 0x28) != '\0') {  // shell+0x74
                FUN_004462b0();   // reconnect path
            } else {
                FUN_00442b80();   // new connection → check saved region → matchmake
            }
        }
    }
}
```

**The gate at shell+0x94 must equal 1 before any status callback does anything.**

---

## UberNet Connection Initiator: `FUN_00441ad0`

Located at slot 9 (+0x24 offset) of the **primary vtable** (0x5a55bc).

Key actions:
1. Creates `ConnectingToUberNetScreen` via `FUN_00441890`
2. Sets `param_1[0x25] = 1` → **shell+0x94 = 1** (opens the callback gate)
3. Creates 3 `UberNetConnector` objects via `FUN_0043b2d0`, stored at shell+0xDC/+0xE4/+0xEC

**This function is what enables the UberNet status callback (`FUN_00446b10`) to work.**

---

## Full Flow Diagram

```
Player clicks "Play Online"
    → ??? (unknown trigger, through primary vtable slot 9)
        → FUN_00441ad0 called with full shell ptr
            → ConnectingToUberNetScreen shown
            → shell+0x94 = 1  (gate opened)
            → 3 UberNetConnectors created (make HTTP connections to UberNet)
                → Auth: POST /GC/Authenticate_v2
                    → stub returns Registered=true, SessionTicket=stubtoken123
                        → WindowsUberNetClientProvider created (vtable 0x5a56bc)
                        → FUN_0044b9d0 → listener vtable[2] called
                            → ??? → eventually status=4 sent to FUN_00446b10
                                → FUN_00446b10(param_1, 4)
                                    → gate==1, shell+0x74==0 → FUN_00442b80()
                                        → reads saved "region" config key
                                        → if empty: FUN_00442aa0 → MatchmakeScreen
                                            → FUN_004428d0
                                                → POST /GameAcquisition/Matchmake
                                        → if set: FUN_00441790 → RegionSelectScreen

Note: FUN_0043b1d0 is a SEPARATE path called from FUN_00440ed0 (GetGameServerRegions callback):
    GetGameServerRegions callback (FUN_00440ed0):
        → case 0 (success), region count > 0, shell+0x74 == 0:
            → FUN_0043b1d0
                → looks up "region" config key
                → if shell+0x78 != 0: FUN_00442b80 (region check / matchmake)
                → if shell+0x78 == 0: FUN_004462b0 (reconnect path)
```

---

## HTTP Response Formats (confirmed by static analysis)

### POST /GC/Authenticate_v2
```json
{
    "Registered":    true,
    "SessionTicket": "stubtoken123",
    "Data":          "",
    "Provider":      "Steam",
    "Canceled":      false
}
```
**CRITICAL**: `Registered: true` skips browser/ShellExecuteA flow that fails under Wine.

### GET/POST /GetGameServerRegions
```json
{
    "result": "Success",
    "Regions": [
        {
            "Name":           "local",
            "Available":      true,
            "PingUrl":        "http://127.0.0.1:8080/ping",
            "GameCount":      0,
            "GamePlayersCount": 0
        }
    ]
}
```
**IMPORTANT**: Must return ≥1 region. If 0 regions, matchmake path is silently skipped.
Fields confirmed from `FUN_004e5c20` disasm: string_view pairs at:
- 0x5ace48/0x5ace4c → "Name" (gets lowercased by game)
- 0x5ace3c/0x5ace45 → "Available" (bool stored at region+0x1c)
- 0x5ace34/0x5ace3b → "PingUrl" (string)
- 0x5ace28/0x5ace31 → "GameCount" (uint at region+0x3c)
- 0x5ace14/0x5ace24 → "GamePlayersCount" (uint at region+0x40)

### POST /GameAcquisition/Matchmake
Game sends: `BuildVersion` (from 0x5ad958), `Region` (from 0x5ad950)
```json
{
    "Ticket":         "gameticket123",
    "ServerHostname": "127.0.0.1",
    "ServerPort":     9090,
    "WebSocketPort":  9091
}
```
Fields confirmed by `FUN_004ee3c0` disasm: Ticket (string), ServerHostname (string),
ServerPort (uint16 at result+0x3c), WebSocketPort (uint16 at result+0x3e).

---

## Stub Server Status

`ubernet_stub3.py` currently:
- ✅ HTTP on port 8080 — handles all known endpoints
- ✅ WebSocket on port 9091 — accepts connections
- ✅ Auth returns `Registered: true` → bypasses browser/poll loop
- ✅ GetGameServerRegions returns correct fields (Name, Available, PingUrl, GameCount, GamePlayersCount)
- ✅ Matchmake response has correct fields (Ticket, ServerHostname, ServerPort, WebSocketPort)
- ❓ Unknown: does the UberNet connector HTTP flow actually produce status=4?
- ❓ Unknown: what sets shell+0x78 (needed for FUN_0043b1d0 to reach matchmake)

---

## Outstanding Questions / Next Steps

### Priority 1: Test with live game
Run the game with the updated stub and capture actual HTTP traffic to observe what requests are actually made. Use `tcpdump` or just watch the stub's stdout output.

```bash
cd /home/sol/Downloads
python3 ubernet_stub3.py &
# launch game via Steam/Wine pointing to http://localhost:8080
```

Watch for:
- Does `/GC/Authenticate_v2` get called? (expect yes)
- Does `/GetGameServerRegions` get called? (expect yes after auth)
- Does `/GameAcquisition/Matchmake` get called? (the goal)
- Any unknown endpoints → log them

### Priority 2: Understand FUN_00441ad0 call trigger
Still unknown: what calls FUN_00441ad0 (slot 9 of primary vtable 0x5a55bc).
No `CALL [reg+0x24]` patterns found in code. Likely a thunk or engine-level dispatch.

### Priority 3: Understand shell+0x78
FUN_0043b1d0 checks shell+0x78:
- If 0 → FUN_004462b0 (cancel path)
- If non-zero → FUN_00442b80 (matchmake/region path)
What sets shell+0x78? Check FUN_0043b5d0 constructor.

### Priority 4: Trace FUN_0044b9d0 → status=4 path
After auth completes (Registered=true), FUN_0044b9d0 calls listener vtable[2].
What is the listener? It must eventually trigger status=4 sent to FUN_00446b10.
Decompile FUN_0044b9d0 and the WindowsUberNetClientProvider to find this chain.

### Priority 5: Understand "region" config key
FUN_0043b1d0 and FUN_00442b80 both look up config key "region" via:
```
*(int *)(shell + 0x70) + 0xac → config registry object
config_obj->vtable[21]("region") → config entry
entry->vtable[5]("region", ...) → value
```
If "region" config is set, FUN_00442b80 shows region select UI (FUN_00441790) instead of 
going straight to matchmake (FUN_00442aa0). A fresh install should have it unset → direct matchmake.

---

## Vtable Reference

### RoidsSteamClientGame Primary Vtable (0x5a55bc)
| Slot | Offset | Address | Name |
|------|--------|---------|------|
| 0 | +0x00 | 0x00447230 | destructor? |
| 1 | +0x04 | 0x0044b220 | |
| 2 | +0x08 | 0x004380a0 | |
| 3 | +0x0C | 0x00448380 | Init() |
| 4 | +0x10 | 0x00446e00 | framerate cap |
| 5 | +0x14 | 0x0044b500 | Update() |
| 6 | +0x18 | 0x004a6ec0 | Present() |
| 9 | +0x24 | 0x00441ad0 | **UberNet connect/initiate** |
| 13 | +0x34 | 0x0044e760 | RoidsSteamClientShell factory |

### UberNet Handler Vtable (0x5a55b4, stored at shell+0x4c)
| Slot | Offset | Address | Name |
|------|--------|---------|------|
| 0 | +0x00 | 0x00446b10 | StatusChanged callback |
| 1 | +0x04 | 0x005be1c8 | destructor? |

### WindowsUberNetClientProvider Vtable (0x5a56bc)
| Slot | Offset | Address | Name |
|------|--------|---------|------|
| 10 | +0x28 | ? | GetGameServerRegions |
| 11 | +0x2C | ? | Matchmake |
| 16 | +0x40 | 0x0044bf10 | Auth HTTP response handler |
| 21 | +0x54 | 0x0044d370 | GC/Authenticate_v2 sender |
| 23 | +0x5C | ? | (called from FUN_004428d0 to fire matchmake) |

---

## Useful Ghidra Commands

```bash
# Decompile key unknown functions
ghidra decompile 0x0043b2d0          # UberNetConnector constructor (HTTP or WS?)
ghidra decompile 0x0043b5d0          # RoidsClientShell constructor (verify +0x74, +0x78 init)
ghidra decompile 0x00442290          # MatchmakeResult callback handler
ghidra decompile 0x00441790          # RegionSelectScreen factory
ghidra decompile 0x0044b9d0          # Auth completion dispatcher

# Find what calls FUN_00441ad0
ghidra x-ref to 0x00441ad0
ghidra find bytes "83E94C"           # SUB ECX,0x4C (adjustor thunk)

# Find what sets shell+0x78
ghidra decompile 0x0043b5d0          # constructor

# Check x-refs to ConnectingToUberNet screen factory
ghidra x-ref to 0x00441890

# Find multiplayer button/screen handler
ghidra find string "Multiplayer"
ghidra find string "ONLINE"
```
