# The debug build's dev harness ("debug menu") — s60, 2026-09-10

Question: what debug/dev facilities does `mb_debug.exe` carry, and can we switch them
on? Answer: the big one is an **in-process server + 8 client views harness**
(`roids::RoidsStandaloneGame`) that the shipped `main()` never constructs. It is now
reachable via a one-site patch (`wdbg/patch_standalone.py` → `mb_standalone.exe`).
**GUI-tested to the main menu (same day):** after re-signing one manifest entry the harness
boots, all 8 client views connect to the in-process backend, and the first view shows the
main menu as pilot `dev-F2` with 2,000,000 Cred and the banner as MOTD. In-match behaviour
(Play → in-process RoidsServer) is still untested — see §7.

## 1. There is no argv "mode" — and no menu

`main` = `FUN_004d1b20` → arg parser `FUN_004d1e60`. The complete option set:

| argv | effect |
|---|---|
| `--version` / (2nd literal @0x91247c) | print + exit (loop at 0x4d1b49) |
| `--language LANG` | `FUN_0047d010` (once only) |
| `--no-audio` | game+0xe4 = 0 (read by `FUN_004c5a70`) |
| `-debug_steamapi` | accepted, no effect in our code |
| `--crash-tests` | game+0xe1 = 1 → `RoidsGame::onEvent FUN_004c67e0`: key **X** = NULL write, **Z** = `abort()`, **C** = throw "bugger that!" (crash-reporter test) |
| one positional | the UberNet URL (default `PTR_DAT_00927880` = "https://uberent.com") |

Anything else → "Unrecognized command line option". **`standalone-build` /
`standalone-server` are not modes.** They are internal tags the harness passes to the
UberNet service ctor `FUN_007712c0` (@0x520323/0x520345) and the client-shell ctor
(@0x520c63). That is why the s31 self-host test saw them consumed as a bogus URL.

`main` always does `new(0x258)` + `RoidsSteamClientGame::RoidsSteamClientGame(app, 1,
url, …)` (`FUN_004d2d10`, RET 0x24). Nothing else is selectable.

## 2. What the "gate" really was

`docs/sessions/SELFHOST_2026-05-31.md` read `FUN_00461070` as a singleton-init guard. It
is **`zu::strutil` string-equals** (`FUN_004610e0`: `aLen >= 0 && bLen >= 0` assert,
memcmp on `{begin,end}` views). Every `FUN_004052b0(lit); FUN_00461070(a,b)` pair in
the binary is `view(lit) == view(a,b)`. Same helper drives the argv parser above.

## 3. roids::RoidsStandaloneGame — the harness (dead code, zero callers)

RTTI vtables @0x91b154 (primary) / 0x91b140 / 0x91b134 / 0x91b128. Ctor
`FUN_0051fb00` (thiscall, **RET 0x1c**): `(app, view {begin,end} ×3)` →
`RoidsGame::RoidsGame(app)` (`FUN_004c3920`, shared with the Steam client path) then
std::strings at +0x178 / +0x198 / +0x1b8, flags +0x208 (ready) , +0x20c (server shell),
+0x210[8] (`mClientShells`, `MAX_CLIENTS` = 8), +0x230 (current view). Object ≈ 0x234 B
(< the 0x258 `main` already allocates). **`ghidra function xrefs FUN_0051fb00` → `[]`.**

Lifecycle once constructed:
1. `setup()` = `FUN_0051fe70`: `RoidsGame::setup` (`FUN_004c3ec0`) then
   `resourceMgr->loadPackage("roids_standalone")` (manifest line 973; contents =
   `/roids/standalone/catalog.json` — present, 2 free ships).
2. `onPackageLoaded(name)` = `FUN_0051ff10`: if `name == "roids_standalone"` → dyn-cast
   the catalog JsonResource ("Could not load item catalog" on fail), build
   `StandaloneUberNetBackend` (in-proc UserInfo/OrderInfo maps, no HTTP), the UberNet
   service tagged `"standalone-build"`/`"standalone-server"`, and register the ready
   callback `FUN_005205c0` (Callback1<RoidsStandaloneGame,bool>). Any other package name
   → `RoidsGame::onPackageLoaded` (`FUN_004c43d0`: roids / roids_unloadable /
   roids_headless / roids_ui / roids_splash chain). Slots `FUN_00520490` /
   `FUN_00520560` = load-failed ("Loading package … failed") / unloaded overrides.
3. Ready (`+0x208 = 1`) → `FUN_00520660`: **one `roids::RoidsServerShell`**
   (`FUN_004df430`, vtable 0x913c5c; args (game, backend, gsProvider=`FUN_00521ae0(1)`,
   1, serverDir)) stored at +0x20c, then **8 × `RoidsStandaloneShell`** via
   `FUN_005208f0(i)` (asserts `mClientShells[index] == NULL`,
   roids_standalone_game.cpp:0x163), each named `"%s-F%d"` (prefix = +0x178, n = i+2) and
   built by `FUN_00520bd0(provider, i>0, +0x198, &name, game)` = a `RoidsClientShell`
   (`FUN_004a9330`) over a `StandaloneUberNetClientProvider` whose user name is the view
   name (`StandaloneUberNetConnector` ctor `FUN_00520d20`). First view is activated
   (`FUN_004c6660`).
4. `onEvent()` = `FUN_005207c0`: key events (type 4, no modifier): keycode
   **0x102..0x108 → client view 0..6**, **0x109 → server view**. Per
   `crom/keycodes.cpp` (`FUN_005fbc90`): F1 = 0x100, F2 = 0x101, … F12 = 0x10b. So the
   real bindings are **F3..F9 = client views 1..7, F10 = server view**; the banner
   "Use F1 for server view and F2-F9 for client views" (0x91aec0) is off by one, and
   client view 8 is unreachable by key.

### The server side is real
`roids::RoidsServer` (vtable 0x908d08, ctor `FUN_0048db70`, created by
`RoidsServerShell::start FUN_004df4e0`) is the authoritative game server: its update
`FUN_0048dff0` logs "Idle with no players, requesting exit.", and at world phase 3 writes
`<dir>+<0x9085d4>` and `<dir>+"/replay.mb-replay"` (a **replay recorder**). It builds a
`ServerUI` (`FUN_0052ae00`, vtable 0x91c768) = the F10 view. The in-proc GS provider tick
`FUN_00521190` prints `server: got ticket <id>` and creates the GS-side player via
`FUN_00771b70`. ⇒ the earlier "no hidden native server" conclusion was about *argv
reachability*, not about the code: the server is linked in, just never constructed.

### Ctor string semantics (what to pass)
| arg | member | used as |
|---|---|---|
| 1 | game+0x178 | `%s` in the view names (→ fake-UberNet user names) |
| 2 | game+0x198 → `RoidsClientShell+0x7c` | key looked up in a string-table scope map at shell+0x2c (`FUN_005b0940`), result → shell+0x18; consumers (`FUN_005b0540`) fall back to defaults when NULL ⇒ `""` is safe |
| 3 | game+0x1b8 → `RoidsServerShell+0x5c` → `RoidsServer+0x48` | output **directory** for the replay/log files above ⇒ `"."` |

## 4. The patch (`wdbg/patch_standalone.py`)

Single in-place rewrite of `main` @0x4d22fe..0x4d2353 (86 B, the url-temp + 9-arg
setup + `call FUN_004d2d10`): push the three `{begin,end}` views (literals stored in the
site's own tail), push `[ebp+8]` (app), `mov ecx,[ebp-0x104]` (the 0x258 alloc), `call
FUN_0051fb00`, `jmp 0x4d2354`. The resume point stores EAX and continues; the three
post-ctor setters (+0xe1/+0xe3/+0xe4) are RoidsGame base fields. Stack is balanced (ctor
RET 0x1c pops exactly the 7 dwords pushed). Input = `mb_server.exe` (keeps every
permanent patch; the URL detour is simply never executed). Strings via `MB_SA_PREFIX`,
`MB_SA_CLIENT`, `MB_SA_SERVERDIR`. Verified with objdump (see script header).

Run: `./run_game.sh --exe mb_standalone.exe` (stubs not required; the "nothing listening"
warnings are harmless). Watch `logs/game.log` for the banner, "Loading package …",
"Could not load item catalog", "server: got ticket".

## 5. Other debug facilities found (catalog)

| thing | status |
|---|---|
| `ShipEditorScreen` / `roids::ShipEditor` (vtables 0x90d9c8 / 0x91fda0, built in `FUN_004acee0`, opener `FUN_004aaa20`) | **dead** — the opener has no callers; `media/roids/ship_builder/Mamba_Parts.papa` is its asset |
| `DebugCanvas` (vtable 0x8fada8) | **dead** — vtable never installed by any code |
| `crom::CanvasDebugDraw` (0x9355ec) + `btIDebugDraw` | Bullet physics debug-draw hook (engine); trigger not traced |
| `crom::ConsoleController` (0x93bd38, factory `FUN_006118b0`) | **not a debug console** — it's the Xbox *game-console* controller (keycodes 0x1001.. `XboxAButton`…) |
| FPS text `"%5.1ffps, "` (`FUN_00602420`) | called every frame from RoidsGame vtable slot 5 `FUN_004c6a70` (overlay/stats); gating not checked |
| Profiler dump `"Profiling: %s (total running time: %.3f ms)"` (`FUN_0080f0c0`) | engine profiler tree printer; trigger `FUN_0080f3e0` |
| `ShadowMapDebug` | shader technique name inside the 14 KB renderer fn `FUN_006f1070` |
| `--crash-tests` X/Z/C keys | see §1 |

## 6. Runtime risks to watch on the first GUI run
- 9 shells each build a full ClientUI/world; expect a heavy first load.
- `FUN_00520660` also gates on `FUN_00520ba0() != 0` (RoidsGame+? via `FUN_004c84c0`) —
  if the shells never appear, that gate or the ready callback ("Something went wrong
  initializing the UberNet GameServer service") is the first suspect.
- SteamAPI_Init still runs first (unchanged; steam_appid.txt covers it).
- If the string-scope lookup ever asserts on an empty key, set `MB_SA_CLIENT`.

## 7. First run (same day) — result

1. Background launch needs the desktop's X credentials: `DISPLAY=:0`,
   `XAUTHORITY=/run/user/1000/xauth_XUNRsy` (KDE Wayland + Xwayland), else
   "CreateWindow failed" right after "loading resource package metadata".
2. `/roids/standalone/catalog.json: checksum mismatch` → "Could not load item catalog" →
   exit. The on-disk catalog is a 410-byte 2-ship file (edited 2026-05-16; the original
   15463-byte one is gone from both installs). Manifest entries are `path: type size md5`;
   `wdbg/fix_manifest_entry.py` re-signs the line (backs up `manifest.txt.orig`).
3. With that: package loads (0 failed), `MasterControlObject constructed`, game phase
   "Idle", 8× "Connecting to <UberNet>…" (the 8 views), main menu on view 1 (`dev-F2`),
   banner text delivered as the fake backend's `motd`. No "server: got ticket" until
   someone presses Play. Note the on-screen banner (F1/F2-F9) vs the code (F3-F9/F10).
Next: press Play on a client view; check log for `server: got ticket`, then F10.

## 8. Second hands-on pass — profile / unlock (stopped early on request)

Observed by the user: the region picker lists 3 regions, every client view is a
different user, nothing is unlocked, and unlocking fails.

- **Regions = the fake backend's own list** (`USEast`, `EUWest`, `Australia` @0x96e214..
  next to its "localhost"/"DirectPort"/"WebSocketPort" literals). No HTTP left the
  process: ubernet_stub.log shows no requests during the harness run.
- **Each view is its own user by design**: `StandaloneUberNetConnector` logs each shell
  in as its view name (`dev-F2` … `dev-F9`).
- **Balances**: `FUN_0078ab80` seeds every user with CR 2,000,000 / RE 10,000 / H3 1,000
  (literals @0x96b57c). Inventories start EMPTY and the backend never grants `IsFree`
  items — "unlocked" is decided by the inventory, so a fresh user owns nothing.
- **Unlock path exists in the backend**: client provider vtable @0x96e2ac; slots
  `FUN_0079b030` profile (VirtualCurrency/UberName/DisplayName/UserTitleData),
  `FUN_0079b860` catalog passthrough, `FUN_0079b9b0` inventory, `FUN_0079c360` start
  purchase (OrderId/ProviderName/Currency → order state +0x24), `FUN_0079cb00` confirm
  (Items → inventory, VirtualCurrency debit).
- **Catalog item schema** (client parser `FUN_00726280`, price parser `FUN_007251e0`):
  ObjectName, DisplayName, ClassName, Description, VCAmount, `Prices` = JSON **object**
  {currencyCode: number} (object-begin `FUN_007a9df0` asserts type 5; empty/missing is
  skipped), DropDate, Expiration, IsFree, ValidUsageCount (null-checked).
- **BLOCKER (unresolved)**: every catalog I generated is rejected at package load with
  `Invalid item in catalog: Json value isn't an object` (catch @0x726ed8). Runs:
  18 items, 2 free w/ `{}` + 16 priced → 16 rejected; diagnostic 18 items (6 not-free
  `{}`, 6 not-free priced, 6 free priced) → **all 18 rejected**. So the throw is not
  simply the price map or IsFree; something about the *item* as parsed from the file
  differs from the two originally-accepted entries (only remaining differences: item
  order/description text, `json.dump(indent=1)` formatting, or an object-typed field I
  haven't identified — the 5 "isn't an object" copies @0x96f008.. belong to 5 different
  throw sites, and I only traced two). Next cheap probe: write the ORIGINAL 2-item
  file back verbatim with only `"Prices": {"CR": 1000}` added to one item and diff the
  log; then bisect formatting. `wdbg/make_standalone_catalog.py` keeps the 18-item
  generator (currently produces 2 accepted items); the game dir was restored to the
  original 410-byte 2-ship catalog + re-signed manifest.
- Untested alternative that avoids the catalog entirely: patch the backend's user
  creation (`FUN_0078ab80`) to pre-fill the inventory, or seed via the confirm path.
