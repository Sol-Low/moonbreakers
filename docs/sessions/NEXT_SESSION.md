# Moon Breakers — handoff (2026-05-31 / upd 2026-06-01)

## ★★★ 2026-06-01 STRATEGY LOCKED — "MEET IN THE MIDDLE" (user decision)
Keep gs_stub as the SESSION DRIVER (login→MCO→Skybox→Carrier→Player→op0 local→
Lobby→Match + viewpoint/HumanUI — all WORKS), and use SELF-HOST to fill content
gaps the stub can't fake (specs, rocks, both carriers) by forcing the client's
own LEVEL FACTORY to run locally. Rationale: gs_stub keeps re-deriving, byte by
byte, what the factory builds for free; let the engine build content while the
stub keeps the lobby/pilot.
WHY this exact shape (other routes ruled out):
- Retail mb.exe forced-server PoC (4 patches) DID render real arena (asteroids,
  skybox, pirate carrier — user-confirmed 2026-05-30 ~3pm) BUT no HumanUI/pilot
  (forcing server-mode bypassed the lobby flow that builds HumanUI). Content ✓,
  viewpoint ✗.
- gs_stub: viewpoint ✓, content ✗ (hand-crafted; hits the ship-spec wall below).
- B2 (join the standalone's OWN server) = DEAD: ROUTE_C winedbg proof = bind/
  listen/accept 0 hits; no listening socket exists to join.
⇒ ONLY coherent unification = B1-style: force the WORLD-PHASE machine (B) to run
the level factory on the rendering client, WHILE gs_stub drives lobby→HumanUI.

### ★ WORLD CTOR ANATOMY mapped 2026-06-01 (FUN_00492090, debug) — B1 lever
`*local_14 = RoidsWorld::vftable` confirms FUN_00492090 = RoidsWorld ctor.
Key body:
- **isServer gate = FUN_00410ea0** (=*(replicator+4)). In the CTOR:
  `if(isServer==0){ for i in 0..8: FUN_00733890(i,world) }` = CLIENT registers 9
  obj classes;  `else { world[0x42]=FUN_00494ee0(-1) }` = SERVER creates the MCO
  → **MCO @ world+0x108** (local_14[0x42]; retail was +0xf4, ~+0x14 debug shift).
- ⚠ This ctor isServer gate is NOT the factory gate — it only controls MCO
  creation. DON'T force it (gs_stub already supplies the MCO via replication;
  forcing it = duplicate MCO). The level FACTORY (rocks/spec-table) runs at
  MATCH-ENTRY (phase machine), a SEPARATE gate — that's what to find/force.
- **×2 team/carrier-slot loop** runs UNCONDITIONALLY (`for local_1c in 0..1`:
  new(0x10) slot via FUN_005647e0(idx, *(world+0xb0+idx*4)); stored via
  FUN_00412320(idx)). ⇒ world+0xf8 carrier-slots EXIST client-side (why the
  carrier renders). slot input table @ world+0xb0.
- ctor tail iterates a std::map via FUN_00498130/70/50 (node+0x20=value) — generic
  map machinery, NOT the spec registry (red herring; FUN_004f0d10 uses a different
  map at FUN_004f5b30→FUN_0049d970).

### ★ GAP NARROWED 2026-06-01: only the STRING-keyed spec registry is empty
Two spec stores exist: (1) world+0x190 INDEX table (op2 deploy reads it; our op2
did NOT crash ⇒ this is OK/handles our idx), (2) the STRING-keyed registry
FUN_004f0d10 reads in Ship::Deserialize FUN_00533380 — THIS one is empty → null
spec → crash 0x52f8dc. So the gap = whatever loads store (2) (`registry[path]=
LoadSpec(path)`). Loader UNPINNED (tooling friction on string xrefs + generic-map
ambiguity). NEXT: find the LoadSpec/register fn (writes node+0x20 of the
FUN_004f0d10 map), OR find the MATCH-ENTRY factory that loads the level's ship
roster. winedbg option: break FUN_004f0d10 (0x4f0d10) in a context where it
RETURNS non-null to see who loaded it + the exact key.

### ★★ DECISIVE winedbg 2026-06-01 (cmds_specmap.txt) — gap = SHIP specs never LOADED
Broke at spec getter FUN_004f0d10 (0x4f0d10, __thiscall: ECX=spec container,
[esp+4]=key) during our deploy. Dump:
- KEY = our exact full path, WIDE string, len@key+0x14 = 0x28 = 40 chars =
  "/roids/specs/ships/mamba_government.json". So key is CORRECT + correctly
  formatted (not a key-format bug).
- CONTAINER (ECX=heap obj, this+8 = the std::map @ live ptr, surrounded by live
  heap ptrs + an inf/-inf bbox) is NOT empty — registry HAS data.
- Lookup still returns NULL → crash. ⇒ registry populated but contains NO ship
  spec under that (correctly-formatted) key.
- BACKTRACE: 0x4f0d10 ← 0x7347a0 ← 0x48d399 ← 0x4dfce4 ← 0x4c6bc4 ← 0x4a377a ←
  0x4d3057 ← 0x4d637d ← 0x60b7d3 ← 0x4d1d83 (= the REPLICATION createObject/
  addObject path, same stack as the old ambient crash). So the spec resolve fires
  WHILE processing our Ship-CREATE msg.
CONCLUSION (refined, supersedes "empty registry" framing): skybox + carrier specs
DO load (their Deserialize LOAD-by-path into this same registry — that's why the
carrier/hangar rendered). SHIP specs do NOT — Ship::Deserialize only GETS
(FUN_004f0d10 get-only), assuming the match factory pre-loaded them. Factory never
runs on client ⇒ no ship spec ⇒ null ⇒ 0x52f8dc.
⇒ NARROWED FIX: trigger a LOAD of the ship spec into this registry before the Ship
create. The engine HAS a get-or-load path (skybox uses retail FUN_00452a30
"resolves name in spec registry"; carrier Deserialize loads carrier_*.json).
NEXT: find the debug get-or-LOAD spec fn (the one skybox/carrier Deserialize use),
then either (a) make gs_stub send something that routes the ship path through it,
or (b) patch Ship::Deserialize's get-only FUN_004f0d10 call → the get-or-load
variant. Much narrower than forcing the whole factory.

### ★ SHORTCUT RULED OUT 2026-06-01: no get-or-load in createObject/Deserialize
Traced the dynamic spec-get caller: FUN_0073446d = replicator **createObject**;
at 0x73479e it does `CALL [*(this)+0x14]` = vtable[5] Deserialize (winedbg
collapsed that frame). Chain = createObject → Ship::Deserialize(FUN_00533380) →
spec-get(FUN_004f0d10)→null → crash. NEITHER createObject NOR Ship::Deserialize
loads-on-miss. ⇒ the ship-spec loader exists ONLY in the match factory. No
surgical "redirect to get-or-load" shortcut. Fix REQUIRES the factory (force it,
or extract+invoke its spec-loader). Proceed with the RE SPRINT below.

### ★ THE RE SPRINT TO DO (debug mb_debug.exe; this is the next work)
Prior sessions remapped only the phase LOGGER, not the factory. Still UNFOUND in
debug (find these):
1. The LEVEL FACTORY (retail chain was FUN_00426010←FUN_00428270←FUN_00436e80;
   spawns rocks + carrier-slots + loads the ship-spec table). Trail per
   ROUTE_B_ANCHORS: phase transition FUN_00494630 (logs "Switching to game phase
   %s" @0x8f1f3c); phase setters FUN_004901e0/FUN_00490f70/FUN_00496f30 (checked
   2026-06-01: these are just log wrappers — go UP/sideways from them to the
   Match-entry that calls the factory). Anchor instead on world+0xf8 WRITES and
   the ship-spec-table writer.
2. The SERVER-AUTHORITY GATE (retail `*(*(world+0xc)+4)`; debug isServer=
   FUN_00410ea0=*(replicator+4)) that makes CLIENTS SKIP the factory. NOP it so
   the client runs the factory. ROUTE_B1 found one such gate: world phase machine
   FUN_00493a10, JZ @VA 0x493a79 (file 0x92e79) `0f8465010000`→6×0x90.
3. Debug WORLD STRUCT OFFSETS are ~+0x18 vs retail (state @world+0x134 debug vs
   +0x11c retail) — remap world+0xf8 / world+0x190 (spec table) before patching.
4. EXPECT mIsServer asserts in the factory path (addObject FUN_00733d60 asserts
   replicator.cpp:0xc3; carrier FUN_0040f4b0; FUN_00735f70). Either keep
   replicator client (mIsServer=0) + NOP each assert (whack-a-mole, same method
   as the crash-skips), OR accept the role conflict. The role conflict (B1 snag):
   mIsServer=1 makes the replicator IGNORE gs_stub's create msgs (server-mode
   dispatch) → no MCO/Player/lobby. So PREFER mIsServer=0 + NOP factory asserts.
   Watch for net_id collisions between factory spawns and gs_stub creates.
TEST LOOP: patch → launch (gs_stub stops sending Carrier; let factory build it) →
click Play→Ready → grep logs/game_run.log for "Switching to game phase Match" +
"uncaught SEH" + whether asteroids/carriers render WITH a pilot view.

## ★★★ 2026-06-01 BREAKTHROUGH — match-entry crash 0x52f8dc ROOT-CAUSED
Sequence now reaches a STABLE in-match state: gs_stub on client READY(op4) →
MCO Match(3) (camera moves to carrier "in the void") → op2 deploy (queues a
deploy order on carrier+0x14; does NOT spawn a renderable ship — earlier "op2
builds ship+cockpit" note was WRONG) → Ship create (obj_type 4) → flight-view
init FUN_0052f840 → CRASH 0x52f8dc reading [null+0x80].
WINEDBG NAILED IT (wdbg/cmds_flightview.txt, bp *0x52f840, fixed `x/Nx` syntax —
NO size letter 'w'): crash caller = debug Ship::Deserialize FUN_00533380 (ret
0x533626). It calls FUN_0052f840(player, p2=spec, &v1, &v2) where
p2 = FUN_004f0d10(wire spec name) = a std::map lookup (FUN_004f5d60 builds key,
FUN_0049b710 tree-find; VS `xtree` ref) that RETURNS NULL ON MISS. We sent spec
name "mamba"; map is keyed by FULL PATH. NO "/roids/specs/ships/" string exists
in the binary ⇒ engine does NOT build the path; the wire must carry the full
path. Spec files on disk: media/roids/specs/ships/mamba_{government,pirates,
controls}.json. Dump confirmed wire ALIGNED: player resolved OK (p1 valid,
player+0x2c="Pilot", player+0x3c=5=ship nid, player+0x4c=carrier ptr valid),
player+0x5c=0 (so the OTHER caller FUN_004774f0 is NOT the crasher), player+0x60/
0x64 self-ref = empty ship CArray.
FIX IN FLIGHT: gs_stub.py SHIP_SPEC = "/roids/specs/ships/mamba_government.json"
(was "mamba"). SHIP_SPAWN=True, OP2_AFTER_MATCH=True (op2 first, then ship
create). TESTING: click Play→Ready; if spec resolves, flight-view should init
w/o the 0x52f8dc crash → next domino or FLIGHT. If it still nulls, faction may
need pirates/controls, or spec must be pre-loaded (hangar load) before deploy.

## ★ DECISION: committed to Route B2 (gs_stub replication grind)
Routes C and B1 are closed (see below). B2 = keep gs_stub impersonating the game
server; hand-drive replication to a flyable ship. Use winedbg for live info when
stuck (probe infra proven this session).

## ★ IMMEDIATE NEXT STEP (2026-06-01) — FIND THE SPEC-LOADER (file-open trace)
The ENTIRE remaining blocker = get a ship spec LOADED into the registry before the
Ship-CREATE (see the "DECISIVE winedbg" + "GAP NARROWED" sections above). All spec
resolvers are GET-ONLY; the loader runs only in the match factory; static RE can't
pin it (Ghidra xref friction). Catch it DYNAMICALLY in our own binary:
- The carrier spec (carrier_government.json) DOES load on our client (carrier
  renders). So break on the file-open, wait for ANY spec `.json`, backtrace = the
  generic spec-loader function.
- File-open import = CreateFileW (also fopen/_open present). CreateFileW is noisy
  (fires on every file). Better: find the engine's spec-file wrapper, OR set a
  winedbg conditional/filtered break and grep backtraces for the carrier/ship json.
- Once the loader is found: either (a) make gs_stub send something that routes the
  ship path through it before the Ship-CREATE, or (b) patch Ship::Deserialize's
  get-only FUN_004f0d10 call (site 0x533432) → the get-or-LOAD variant.
ALT (bigger, fills everything) = force the level factory (the RE SPRINT section
below): specs + rocks + both carriers at once = the full "meet in the middle".

### HOW TO RUN STUBS + GAME (each its OWN Bash call; see shell gotchas below)
1. `python3 ubernet_stub.py >> logs/ubernet_run.log 2>&1 & disown`   (:8080/:9091)
2. `python3 gs_stub.py >> logs/gs_stub_run.log 2>&1 & disown`        (:9090)
3. `python3 wdbg/patch_gameplay.py`  (resets mb_server.exe from .orig, applies URL+ambient)
4. From gamedir: `PROTON_VERSION=GE-Proton10-34 protontricks-launch --appid 208030
   --no-term --cwd-app "<gamedir>/mb_server.exe" standalone-build`  (background)
   OR under debugger: `./wdbg/run_wdbg.sh wdbg/<cmds>.txt > logs/<x>.log 2>&1 &`
5. User: click Play → Ready. gs_stub auto-deploys (OP2_AFTER_MATCH + SHIP_SPAWN).
   Crash 0x52f8dc to game_run.log (grep "uncaught SEH") until spec-load is fixed.
gs_stub flags now: SHIP_SPAWN=True, OP2_AFTER_MATCH=True, OP2_ON_REQUEST=True,
SHIP_SPEC="/roids/specs/ships/mamba_government.json", conn timeout=300s.

## Shell gotchas (cost churn this session — see memory feedback_shell_gotchas)
- NO foreground `sleep` → exit 144 cancels the whole parallel batch. Use the
  Monitor tool to wait on a log marker instead.
- `pkill -f gs_stub.py` SELF-MATCHES its own wrapper → exit 144. AND beware:
  `pkill -f "[g]s_stub"` ALSO kills a running Monitor whose tail cmd contains
  "gs_stub_run.log" (bit me 2026-06-01). Use a PRECISE pattern: `pkill -f
  "gs_stub\.py$"` (anchors on the .py, won't match the log tail).
- Run start-stub + relaunch as SEPARATE single Bash calls (a failing pkill in a
  chained/parallel batch cancels the rest).

## Why C and B1 are closed (don't reopen)
- ROUTE C dead (winedbg proof, wdbg/ROUTE_C_2026-05-31.md): bps on bind 0x0077cd50
  / listen 0x0077d1f0 / accept 0x0077d260 over full boot + Play = 0 hits; socket
  factory 0x0077dfd0 = 1 hit at boot (client init). On Play the game did outbound
  connect() to matchmake's :9090. standalone-build is a PURE OUTBOUND CLIENT;
  RoidsServer/bind/listen code exists but no path reaches it. No server argv (parser
  fully enumerated: --language/--no-audio/-debug_steamapi/--crash-tests + URL).
- ROUTE B1 rejected (wdbg/ROUTE_B1_2026-05-31.md): forcing the client to host =
  3-4 coupled patches. World phase machine FUN_00493a10 top-gates on isServer
  (JZ @VA 0x493a79 `0f8465010000`); case 5 spawns Carrier=factory. But the factory's
  addObject FUN_00733d60 HARD-ASSERTS mIsServer (replicator+4), so you must also
  flip replicator+4=1, which flips the replicator's whole ROLE (dispatch FUN_004eb7c0
  switch gated on +4: create=client-only, ack=server-only) AND the client still
  connects out / never binds. Coherent only as a full forced server-conversion
  (kill connect-out + set isServer + keep HumanUI) — comparable depth to B2 with
  more offset risk. Parked.

## Stable baseline (already works, don't regress)
gs_stub reaches: login okay → MCO → Skybox → Carrier(nid3) → Player+carrier(nid1,
"Pilot") → op0 local → MCO Lobby(2). Renders full Carrier Assault lobby + Hangar
ship-select, fully interactive, 0 crashes. patch_gameplay.py = URL detour + cave +
ambient-sound RET (file 0x764b0). HUD_SKIP + FLIGHT_HUD_SKIP both correctly DISABLED.

## Key addrs (debug mb_debug.exe; VA-0x400c00=file .text)
- op2 deploy parse: retail FUN_00412a70 → FUN_00412a00(spec=world+0x190[A], pos,
  player=replLookup(E), carrier=world+0xf8[F], flag).
- world accessor (debug) FUN_0048eda0; world phase update FUN_00493a10 (state @+0x134).
- isServer = FUN_00410ea0 = *(char*)(replicator+4); addObject(asserts) FUN_00733d60.
- Ship ctor FUN_0046a000, vtable 0x5a763c, [5]Deserialize FUN_0046c410; cockpit
  ship+0x5c built lazily client-side (NOT a wire field) — why raw create can't fly.
