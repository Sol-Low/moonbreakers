# Moon Breakers — handoff (2026-05-30)

## ★★★ LATEST (2026-05-30 night) — NAVIGABLE LOBBY + SHIP-SELECT REACHED ★★★

Against the Python stubs the game now reaches a **fully interactive Carrier Assault
lobby** and **ship-select menu**, and the **Ready** button starts the match.

**Working gs_stub replication order** (`gs_stub.py`, flags CARRIER_PROBE / CARRIER_ASSIGN /
LOBBY_FIRST = True, SEND_MATCH / OP2_DEPLOY = False, PLAYER_NAME="Pilot"):
1. `okay` → MCO(nid0) → Skybox(nid2)
2. **Carrier(nid3) FIRST** (`01 03 03 …`) — must exist before the player's carrier-assign
   (world+0xf8[0]); also spawns the hangar.
3. **Player(nid1) WITH carrier-assign** — `01 01 01 02 05 "Pilot" 00`
   = [1][nid][obj1][dirty=0x02][namelen5]"Pilot"[zz carrier_idx 0] → Player::Deserialize
   bit 0x2 sets player+0x48 = world+0xf8[0].
4. **op0 LOCAL-assign (`02 01 00`) BEFORE the state msgs** — sets HumanUI.mPlayer, else
   `lobby_ui.cpp:254` asserts `mPlayer`.
5. **MCO state = Lobby(2), and STAY there** (do NOT send Match(3) — Match tears the lobby
   down to a spectator view). Log proves "Creating lobby." + "Creating hangar."
   (showShipSelect) both fire, 0 crashes.

**Ordering rules (critical):** carrier before player; op0 before the Lobby state;
stay in Lobby.

**Client→server lobby/deploy protocol** (Player::HandleSubMsgServer = retail Player
vtable[7] @0x5a3718 = `FUN_00432b20`), client sends `[2][nid=1][op][val]`:
- `op0` = "requested ship type" = **ship spawn/deploy request** (server sets player ship spec).
- `op1` (Lobby): team/spectator select (val0→player+0x2d, val1→player+0xb5).
- **`op4` = READY** (Lobby: player+0x45=val) — the Ready button sends `02 01 04 01`.

gs_stub now responds to READY → sends MCO state=Match(3). **But Match(3) → spectator,
no in-match deploy menu** (the lobby's ship-select came from createLobby, not op0; op0
re-fire does NOT show it in Match; client doesn't auto-send op0).

**HumanUI vtable (debug mb_server.exe), base 0x8feef8:** [0x28]=FUN_004516a0 (createLobby
trigger) [0x2c]=FUN_0041fd30 (state-change; MCO calls it) [0x30]=FUN_00450af0
(localPlayerTeamAssigned) [0x34]=FUN_004510e0 (localPlayerSelectShip → FUN_00451e20
showShipSelect when mShipSelect==0). createLobby=FUN_00450b60 ("Creating lobby",
asserts !mLobby). ShipSelect class = roids::ShipSelect (shipselect.cpp); tabs
"L./M./H. Fighters" @0x8f4cac.

**Ship (type 4) spawn — DRIVEN; hit the flight-HUD wall (← RESUME HERE):**
ctor FUN_0046a000 (0x43c), vtable@0x5a763c [5]Deserialize=FUN_0046c410.
Deserialize first-time format (decoded): `[VLE dirty][VLE spec_len][spec_name]
[VLE owner_nid+1][10×4B transform → ship+0x3fc..0x420]`, then dirty-gated
`&0x10`→vec3, `&0x40`→quat (default identity if absent), `&1`→byte, `&0x7e`→state block.
Owner: `FUN_004e9540(owner_nid)`→Player→bind `FUN_0046b710` copies `ship+0xf8 =
owner.player+0x46` (local flag) → an owner = the LOCAL player makes the camera follow.
`gs_stub.repl_create_ship(NID_SHIP=5, SHIP_SPEC="mamba", owner_nid=1)` sends
`01 05 04 00 05 "mamba" 02` + 40 zero bytes (dirty=0 minimal).

RESULT (tested): client ACCEPTS it (loads ship_mamba_government.papa), owner-bind runs,
but the **minimal ship is hollow** — `*(ship+0x5c)` (cockpit/render sub-object) is null,
so the flight-HUD setup crashes:
- `0x52f8dc` FUN_0052f840 (ship.cpp:241, flight cockpit/HUD, called from MFC HUD-ribbon
  FUN_004774f0) derefs the null `*(ship+0x5c)`.
- Do NOT neuter FUN_0052f840 — it CREATES the flight screen obj @humanui+0x118; skipping
  it just moves the crash to FUN_00422f90 @0x422fa7 (a +0x118-null accessor). (Tried +
  reverted; see patch_gameplay.py note.)
- Camera did NOT visibly attach either (still carrier-void view).

**RESUME: send a COMPLETE Ship** — decode the dirty-gated `Deserialize` blocks (`&0x7e`
state block esp.) + supply a valid transform so the ship spawns its cockpit/render
sub-objects (`*(ship+0x5c)` etc). The Ship SERIALIZER (server-side writer) would give
the exact wire layout unambiguously — find it (Ship vtable slot near [4]/[7]) to avoid
byte-count guessing. Iterate `SHIP_SPAWN=True` → Ready → read logs/game_perm.log SEH addr.

(Alt routes considered + parked: in-match deploy-menu trigger — client never auto-sends
op0; forced-server-on-standalone — does NOT compose, our world is a gs_stub client.)

---

## ✅ EARLIER THIS SESSION — UberNet auth blocker SOLVED (permanent, no winedbg)

`standalone-build` now completes the full UberNet login against the stub,
reaches the main menu, and matchmakes into gs_stub — with a **plain launch**.

**Root cause:** standalone-build reuses the argv keyword `"standalone-build"`
as the UberNet base URL → curl gets `standalone-build/GC/Authenticate_v2`
(no scheme/host) → `Could not resolve host: (nil)`. The base-URL `std::string`
lives at **service+0x14**.

**Fix:** `wdbg/patch_url_permanent.py` — code-cave detour at the auth-request
builder (`0x4d456f`) overwrites the existing heap buffer in place with
`http://localhost:8080/` and sets size=22. In-place overwrite (NOT a `.data`
cave repoint, which trips the debug-CRT `_CrtIsValidHeapPointer` assert) keeps
`_Ptr` a valid heap pointer. Auth = request #1 and `service+0x14` is the
persistent service URL → fixes every later request.

## ▶ HOW TO RUN (clean, no winedbg)
```
python3 wdbg/patch_gameplay.py        # patches mb_server.exe (URL + crash-skips)
python3 ubernet_stub.py &             # :8080 + :9091
python3 gs_stub.py &                  # :9090
# then, from the gamedir:
PROTON_VERSION=GE-Proton10-34 protontricks-launch --appid 208030 --no-term \
  --cwd-app "<gamedir>/mb_server.exe" standalone-build
```
- `mb_debug.exe.orig` stays CLEAN; patch scripts reset from it then patch.
- `patch_url_permanent.py` = URL fix only. `patch_gameplay.py` = URL + match-entry
  crash-skips (cumulative).
- Iterate WITHOUT winedbg: the game's own crash handler prints
  `uncaught SEH exception at 0xADDR` to stdout (logs/game_perm.log) + a dialog.

## ⏸ WHERE WE STOPPED — stable but BLACK match (content/viewpoint, NOT crashes)
gs_stub sends: okay → MCO → Skybox(starcube3) → Player → MCO state=Match →
Player local-assign(op0). That engages HumanUI but triggered a crash cascade;
neutering two functions cleared it:
- `FUN_004770b0` (ambient sound, null `this+0x4c`) → RET no-op (file 0x764b0).
- `FUN_0041f3c0` (HUD draw, null collection) → RET 8 (file 0x1e7c0).

**Result: NO crashes, match runs + renders, but BLACK (empty).** Remaining work
is purely content/viewpoint:
1. **Skybox** created but not shown — likely not bound as the world's ACTIVE
   skybox (real level factory sets `world->skybox`). Find how the world selects
   its skybox vs. our replicated Skybox object.
2. **No 3D objects** — need correct `Deserialize` formats for Rock (type 2,
   asteroid) / Carrier (type 3). Not yet decoded; wrong format = crash.
3. **No viewpoint (linchpin)** — no local-player **ship** → camera has no
   viewpoint (black even with content). Ship deploy = Player sub-msg opcode 2.
   **op2 wire format DECODED 2026-05-30** (retail Player::HandleSubMsgClient
   FUN_0042ffc0 case 2 → ship-data parse FUN_00412a70):
   `[VLE A][4B B][4B C][4B D][zigzag E][zigzag F][4B G]` →
   `FUN_00412a00(spec, {B,C,D}, player, carrier, G)` where:
   - **A** = index into `world+0x190` array (ship-spec/loadout registry); reads `elem[A]+8`.
   - **{B,C,D}** = 3×4B = spawn transform (vec3).
   - **E** = owner player **net_id** → `FUN_004e9540(E)` (replicator lookup) + `dynamic_cast<Player>`.
   - **F** = index into `world+0xf8` array (carrier / spawn-point list).
   - **G** = 4B flag.
   Deploy only runs if `player+0x46` (local, set by op0) **&&** `player+0x64 != 0`
   (the `(*(player+0x64)+0x18)+0xc)(buf)` deploy call in case 2).
   **BLOCKER:** A indexes `world+0x190` (ship-spec table) and F indexes `world+0xf8`
   (see KEYSTONE below) — empty on the gs_stub world.

### ★ KEYSTONE (2026-05-30): `world+0xf8` = shared team/spawn array, must be populated FIRST
`world+0xf8` holds a ptr to an array of pointers (`*(*(world+0xf8) + idx*4)`),
indexed by a small zigzag id (team 0/1). EVERY match object indexes it:
- **op2 ship-deploy** (F → `world+0xf8[F]`).
- **Player::Deserialize bit 0x2** (`FUN_0042fd40`): reads a zigzag idx →
  `world+0xf8[idx]` = the player's team/carrier assignment.
- **Carrier::Deserialize** indexes it too (see format below).
- **Player op3** (`FUN_0042fcd0`) UNLINKS `player+0x64` (undeploy) — so `player+0x64`
  is a linked-list node set when the player is assigned/deployed, NOT a raw field;
  what SETS it is still unpinned (likely the carrier-board / team-assign path that
  reads `world+0xf8`).
Because Carrier::Deserialize itself indexes `world+0xf8` on create (the
`carrier+0x88==0` block), you CANNOT even safely replicate a carrier until
`world+0xf8` exists → **populating `world+0xf8` client-side is the true first step.**
**WHAT world+0xf8 IS (resolved 2026-05-30):** a `std::vector` (begin ptr @+0xf8) of
**carrier-slot / spawn-config objects** (NOT teams — no Team class in binary; NOT the
carriers themselves). Each slot: `+4` = index into the spec table at `*(world+4)+0xc0`,
`+0xa8` = carrier spec. Carrier::Deserialize binds a carrier to its slot via
`FUN_00405650(this_carrier, slot=world+0xf8[teamIdx], &pos, &orient)` →
writes `carrier+0x84=slot.spec`, `carrier+0x88=slot`. Slots PRE-EXIST before any
carrier deserialize (carrier idx 0 reads `world+0xf8[0]`), so slots are created first.

**★ ARCHITECTURE CONSTRAINT PROVEN (2026-05-30):** the match-content build is
**SERVER-ONLY**. Call chain: carrier-slot + asteroid spawn `FUN_00426010`
(broken-moon) ← level dispatch `FUN_00428270` ← Match factory `FUN_00436e80`
← Lobby-tick `FUN_00437460` ← **Tick `FUN_004374b0` state-machine, which is gated on
the server flag `*(*(world+0xc)+4)` — CLIENTS SKIP IT.** A client therefore NEVER
runs the factory; it gets match content (rocks, carriers, and a populated
`world+0xf8`) via **replication / state-driven client paths**, not local build.
Level JSON (`broken-moon.json`) has NO carrier/team config — only `factory:"broken-moon"`
(the server code path). Rocks (type2) and Carriers (type3) reach the client as
replicated RepObjects; the `world+0xf8` slots must be set up by a client-side path
triggered BEFORE the carriers arrive.

**CLIENT-PATH TRACE RESULTS (2026-05-30, ruled out the easy suspects):**
- **Replicator create has NO "onAdd" hook.** Replicator dispatch `FUN_004eb7c0`
  case 1 (client create): lookup class → createObject → `FUN_004ead90` (register by
  net_id) → then calls ONLY `vtable[5]` (`+0x14`, Deserialize). No per-type world
  registration. ⇒ **replicating a Carrier object does NOT populate `world+0xf8`.**
- **MCO state→Match callback `vtable[0x2c]` is a UI-screen switch, NOT world+0xf8.**
  Resolved the debug HumanUI vtable: localPlayerTeamAssigned=`FUN_00450af0` is
  `vtable[0x30]` (data ref @0x8fef28) → base 0x8feef8 → **`vtable[0x2c]` = `FUN_0041fd30`**.
  `FUN_0041fd30` → `FUN_0042d6f0(HumanUI, newScreenObj)` = a state setter
  (`HumanUI+8` = current screen; if changed: teardown old `FUN_00415bf0` + setup new),
  then loops a per-item handler (`FUN_00428b30`). = client UI/camera screen machine,
  does not build `world+0xf8`.
- Also ruled out: world ctor `FUN_00437c10`, Idle→Lobby `FUN_00436dc0`, `FUN_00435600`,
  `FUN_00435ed0` (Flags), MCO ctor `FUN_00435440` (+0xf4 only).
- Also note: MCO state handler itself READS `world+0xf8[idx]` for the winner field
  (→ world+0x130) — reconfirms world+0xf8 = the team/carrier list; our gs_stub sends
  winner=-1 so that read is skipped (why no crash today).

**⇒ NO ordinary client path populates `world+0xf8`.** It is built ONLY by the
server factory (`FUN_00425e00`/`FUN_00425170` under `FUN_00426010`), behind the
server-gated Tick. A pure gs_stub client cannot get it without replaying the entire
server match-setup — confirming the grind is effectively reimplementing the server.

### ★★ STRATEGIC SYNTHESIS — best route = FORCE the standalone-build client to SERVER mode
The standalone-build process (`mb_server.exe`, the debug build that actually runs)
uniquely has **BOTH**: (a) the level-factory code AND (b) a live **HumanUI**
(`world+0xf0` non-null — proven: op0 engaged it, heartbeat reset). The two prior
partial wins each had only one half:
- Retail forced-server PoC: factory content (asteroids+carrier+skybox render) but
  HumanUI null (lobby-skip bypassed it) → no viewpoint/control.
- gs_stub standalone client: HumanUI present but no content (world+0xf8 empty).
**Combine them:** flip the standalone-build world's server flag `*(*(world+0xc)+4)→1`
(the debug-build equivalent of the retail Tick-gate patch at file 0x36904) so its
OWN world runs the factory locally → populates `world+0xf8` + spawns rocks/carriers,
WHILE its HumanUI engages the local player → **content + viewpoint in one process.**
gs_stub then only needs to drive login + minimal state (it already reaches a stable
match).

**★ DEBUG-BUILD COMPLICATION (2026-05-30) — debug ≠ retail layout, patch needs remap:**
The forced-server patch CANNOT reuse retail offsets/the retail JZ. Findings on the
debug build (`mb_server.exe` = the build that actually runs):
- Debug match-loop / state machine = **`FUN_0048dff0`** (found via "Switching to game
  phase" `FUN_00494630` ← transition fns ← `0x908cxx` **state-handler TABLE**; debug
  dispatches states via a table, NOT retail's inline `switch`). Phase-name logger =
  `FUN_00491f80` ("Unknown game phase"). Transition fns: `FUN_00493a10`(Idle→Lobby),
  `FUN_004949c0`, `FUN_004946d0`, `FUN_00494790`, `FUN_00494820`, `FUN_004949c0`.
- **STRUCT OFFSETS ARE SHIFTED:** in `FUN_0048dff0` the world STATE is read at
  `world+0x134` (compared ==1/==3) vs retail `world+0x11c` → a **+0x18 shift**. So
  retail world offsets (`+0xf8` slots, `+0xf0` HumanUI, `+0xc` net-ctx/server-flag)
  do NOT map 1:1 to the debug build — they likely shift by ~0x18 and MUST be re-pinned
  per-field before patching. (Wire formats stay build-independent; only struct
  offsets for in-memory patches differ.) World accessor in debug = `FUN_0048eda0`.
- Standalone-build has a real **server-side match loop** here ("Idle with no players,
  requesting exit." printed from `FUN_0048dff0`) that exits when no players join —
  suggests the standalone server CAN run the state machine; current behavior connects
  the client view out to gs_stub instead.

**NEXT (forced-server on debug):** (a) re-pin the debug world struct offsets (state,
net-ctx/server-flag, HumanUI, world+0xf8) — they're ~+0x18 off retail; (b) find the
debug server-flag gate (inside `FUN_0048dff0`/`FUN_0048eda0`/the per-state handlers,
or activate the standalone server loop directly); (c) patch to force the rendering
client's world to run the factory locally. This is more involved than the retail
1-byte JZ flip (table dispatch + offset remap), but still far smaller than
hand-replicating the whole server protocol. **Cheapest disambiguation = EMPIRICAL:**
once a candidate gate is patched, plain `protontricks-launch ... mb_server.exe
standalone-build` + click Play, read logs/game_perm.log for "Switching to game phase
Lobby/Match" + render output.

**STRATEGIC IMPLICATION:** because ALL match content is replication-driven from a
server the gs_stub is impersonating, a full op2 viewpoint requires gs_stub to
reproduce the server's match-setup replication stream (slot setup + carriers +
rocks + deploy), i.e. reimplement the server factory's output. Re-confirms (with
hard call-graph evidence) that a real server / 2nd real client is the structurally
cleaner route; the gs_stub grind is viable but is effectively re-deriving the
server's replication protocol message-by-message.

### Carrier::Deserialize DECODED 2026-05-30 (vtable `0x5a0dd0`, slot5 = `FUN_00405bc0`)
Carrier vtable @ **0x5a0dd0**: [5]Deserialize=`0x00405bc0` [6]HandleSubMsgClient=`0x00405ec0`.
Create/Deserialize wire format:
`[1 byte dirty][VLE-zigzag teamIdx][7×4B floats = pos vec3 + orient/vel (4 floats)]`
then if `carrier+0x88==0`: `FUN_00405650(world+0xf8[teamIdx], &posVec3, &orient4)`
(positions the carrier relative to its team's spawn @ `world+0xf8[teamIdx]`).
Then if `dirty&1`: `[VLE-zigzag]` → `carrier+0xc0` (float). `carrier+0x7c` = world.

### Ordered grind plan (op2 viewpoint)
1. **KEYSTONE** — populate `world+0xf8` (teams) client-side. Pin its creator +
   the S→C message that triggers team creation. (blocks everything below)
2. Confirm `world+0x190` (ship-spec table) is client-loaded statically (game data)
   vs server-replicated. If static → index A works once specs load.
3. Replicate Carrier(s) (format above) → they bind to `world+0xf8[team]`.
4. Assign local Player to a team/carrier (Player::Deserialize bit 0x2, or the
   sub-msg that sets `player+0x64`).
5. Send op2 ship-deploy (format above) with valid A/F/E → viewpoint + camera.

**Strategic note:** this is the deep match-population grind the older notes
flagged. A **real server / second real client** would generate correct objects
AND a viewpoint natively — likely the cleaner route now that the engine is
proven to run a stable match. Full detail in Claude memory `project_moonbreakers.md`.

## Key addresses (debug build = mb_server.exe; VA↔file(.text)=VA−0x400c00)
- Auth req builder: `FUN_004d44b0`; base = `service+0x14` (combiner reads service+0x10).
- URL detour site: `0x4d456f` (file 0xd396f). Exec cave: VA `0x8f27a1` (file 0x4f1ba1).
- Player client sub-handler (retail mb.exe `FUN_0042ffc0`): op0=local+HumanUI[0x30],
  op2=spawn ship.
