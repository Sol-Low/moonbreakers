# Route B (force-server) — debug-build re-anchoring, 2026-05-31

## ⚠ CORRECTION to prior handoff
- The Ghidra project `/home/sol/Ghidra/Moonbreakers.gpr` has **two programs**:
  `mb.exe` (retail, 11849 fns) and `mb_debug.exe` (debug, 47389 fns = the build that
  actually runs as `mb_server.exe`).
- **Switch programs with `ghidra-cli program open mb_debug.exe`** (NOT `program set-current`,
  which does not exist — silently leaves `mb.exe` current and yields garbage decompiles
  at debug addresses). This bit me early today.
- **The handoff's debug addresses (`FUN_0048dff0`, `FUN_00493a10`, `FUN_00491f80`, etc.)
  do NOT correspond to function entries in the current `mb_debug.exe` DB** — they land
  mid-function / on different functions. They were from a different/stale analysis.
  ⇒ **Re-anchor via STRINGS + x-ref, not stored addresses.** (Wire formats are still
  build-independent and remain valid.)

## Two DISTINCT state machines (don't conflate)
### (A) Standalone SERVER lifecycle  ← anchored on "Idle with no players, requesting exit." @ 0x008f1ecc
- Idle handler = **`FUN_004963c0`**: iterates players; if player-count fn
  **`FUN_00496160`** == 0 → logs "Idle with no players, requesting exit." and requests
  exit (`FUN_004045c0(this+5)`).
- Active handler = **`FUN_004966b0`** (sibling): processes players; key callees
  `FUN_004963f0`, `FUN_004907e0`.
- Both registered by **`FUN_0049a1c0`** into a vector of **0x1c-stride** state records
  (handler ptr @ rec+0; rec+0x10 init 0). Only these 2 states in that vector.
- ⇒ This is the SERVER's connection/player loop. **It exits because no player joins the
  standalone-build's OWN server** (the client connects out to gs_stub instead).

### (B) WORLD phase machine (Idle→Lobby→Match) — gates the level factory  ← anchored on "Switching to game phase %s" @ 0x008f1f3c
- Phase logger = **`FUN_004946d0`** ("Switching to game phase %s"; also handles
  "Unknown game phase").
- Phase transition = **`FUN_00494630`** (calls the logger).
- Phase setters (callers of FUN_00494630): **`FUN_004901e0`, `FUN_00490f70`,
  `FUN_00496f30`**. (← RESUME: trace these to the Match-entry that runs the factory.)
- NOT yet found in debug: the level factory (retail `FUN_00426010` chain), the
  `world+0xf8` carrier-slot writer, and the **server-authority gate** (retail
  `*(*(world+0xc)+4)`). Level names ("broken-moon", "asteroid", "factory") are NOT in
  the binary (data-file driven) — cannot anchor on them; anchor on phase machine (B) and
  on `world+0xf8` writes instead.

## Two viable Route-B sub-paths (decide before more drilling)
- **B1 — flag-flip (original plan):** find the world-phase server-authority gate in
  machine (B), patch the rendering client's world so it runs the factory locally.
  Needs: gate location + debug world struct-offset remap (~+0x18 vs retail, per state@
  +0x134). Substantial RE.
- **B2 — join the standalone's own server (loopback / 2nd client):** the standalone-build
  ALREADY runs server machine (A); it only quits for lack of players. If a player joins
  its own server (loopback connection, or a 2nd standalone-build client), the engine runs
  the full NATIVE match (factory + HumanUI + render) in-process — no gate-hunt/offset-remap.
  Likely cheaper; leverages native code. Cost: understand the standalone server listen
  port + redirect the client connection (currently → gs_stub:9090) to localhost server,
  and/or launch a 2nd client. `FUN_00496160` (player check) gates server progression.

## RESUME options
1. (B2-leaning) Find the standalone server's listen socket + the client's server-address
   selection (where it dials gs_stub :9090) — can we point the standalone client at its
   own server? Check ubernet_stub matchmaking reply (it hands the client the gs host:port).
2. (B1) Decompile FUN_004901e0 / FUN_00490f70 / FUN_00496f30 → find Match-entry → factory
   → the authority gate; then remap debug world offsets and patch.
