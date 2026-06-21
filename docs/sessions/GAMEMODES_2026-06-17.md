# Game modes — Carrier Assault & Capture the Flag (investigation)

Branch `gamemodes-carrier-ctf`. Goal: get the two MP game modes functioning.
Server-authoritative model (CLAUDE.md invariant) → **gs_stub drives all rules**;
the client only renders state it's told. This doc is the discovery pass; the
deep wire-decode steps still need the Ghidra MCP instance up (see "RE TODO").

## The engine already supports BOTH modes (and a 3rd)

From `strings mb_debug.exe.orig` + loose data in `media/roids/specs/`:

- **Carrier Assault** — `LOC0222: "<Carrier Assault> - First team to destroy the
  enemy carrier wins."` Lobby icon `ui_lobby_gametype_CA.png`.
- **Capture the Flag** — `LOC0397: "<Capture the Flag> - Team with the most flag
  captures wins."` Lobby icon `ui_lobby_gametype_CTF.png`. Full event text exists:
  - `LOC0229 %0% has taken the flag` / `LOC0231 retrieved` / `LOC0232 returned`
    / `LOC0233 captured` / `LOC0230 destroyed the flag carrier`
  - Personal-warning variants `LOC0365..0376` (your/enemy flag taken/dropped/captured)
  - HUD icons `hud_icon_flag{,_dropped,_moving}.png`
- **SaD** — `ui_lobby_gametype_SaD.png` (Search-and-Destroy / payload escort; out of
  scope but note the `payload_*` actors below belong to it AND CTF reuses the model).

C++ symbols: `roids::Flag` (`.?AVFlag@roids@@`), `AUFlagShadowState` (flag state
machine), `ScoringSpec` (`.?AUScoringSpec@@`), `_Node_capture`.

### The "flag" is the He3 payload
`LOC0257 "Capture"`, and the carried object loads from
`/roids/specs/actors/payload_%0%.json` (`%0%` = faction) →
`payload_government.json {"model":"/roids/He3_Payload_Govt.papa"}`,
`payload_pirates.json`. CTF visual aids: `ctf_pickup_ring.json` (green pickup ring)
and `ctf_dropzone_ring.json` (drop/return ring) — both just `*.papa` model + unlit
green shader. So a CTF "flag" = He3 payload actor + pickup/dropzone rings.

### Scoring specs are LOOSE JSON (already on disk, client-loaded)
`media/roids/specs/scoring/{carrier_assault,capture_the_flag,default}.json`. These
are **XP/reward tuning only** (not win conditions). Notable deltas:
- carrier_assault: `xpPerCarrierKill 3.0`, all `xpPerFlag* = 0`.
- capture_the_flag: `xpPerFlagCapture 2.0`, pickup 1.5, kill .75, retrival 1.0,
  return .25, `xpPerCarrierKill 0`.
The mode → which scoring spec is loaded (client side via `[ScoringSpec]`).

## What gs_stub has TODAY
- MCO (Match Control Object, obj_type 0, net_id 0). `repl_mco_state(state, idx,
  map_type, winner, team1, team2, timer)` → serializer `FUN_0042bfd0`, fields:
  `state→+0x11c, idx→+0x108, map→+0x114, winner(zz)→+0x130, team1→+0x124,
  team2→+0x128, timer(f32)→+0x120`. State machine driven so far: Idle → **Lobby(2)**
  → **Match(3)**. `winner` is ALWAYS -1; MCO never advances past 3 → no match end.
- `OBJ_FLAG = 7` is defined but **never used** — no flag/payload ever spawned.
- Carriers spawn (gov + pirate) but have **no server-side HP / death / win** wiring.
  Carrier spec (`carriers/carrier_government.json`) keys = `model, collision,
  dyingCue, destroyedCue` → it HAS death cues, so carriers are destructible; HP is
  not in the spec (hardcoded or match-config driven — RE TODO).

## What "functioning" requires (server-authoritative)

### Carrier Assault (closest — it's effectively the boot mode)
1. Track each carrier's HP server-side (gs_stub) — pick/confirm a max-HP value.
2. Apply damage to carriers from torpedoes + turrets (combat already adjudicates
   ship damage server-side; extend the target set to carrier net_ids 3/4).
3. On carrier HP→0: send carrier death (op0/op1 like ships) + set MCO `winner` =
   surviving team + advance MCO `state` to the match-end/score state.
4. Confirm the match-end state value + that the client shows the win/lose screen.

### Capture the Flag
1. Spawn 2 Flag/He3-payload objects (one per carrier base) via `OBJ_FLAG`(7)
   create — need the Flag Deserialize layout (RE TODO).
2. Drive the flag state machine (`AUFlagShadowState`): at-base → carried(by ship
   nid) → dropped(pos) → returning → captured. Detect ship-touches-enemy-flag
   (proximity, server-side) → pickup; carrier death while carrying → drop; carrier
   reaches own dropzone with enemy flag → capture (+score).
3. Track per-team capture score; win = most captures at time limit OR score limit.
   Likely reuse MCO `team1`/`team2` bytes as score, or a Flag/MCO score field
   (RE TODO — confirm where the HUD reads CTF score from).
4. Emit the LOC event messages (taken/dropped/returned/captured) — find the wire
   path that triggers the on-screen text (probably an MCO submsg or Flag submsg).

## ★ RE RESULTS 2026-06-17 (Ghidra session — CONFIRMED structurally)

NOTE: the `FUN_*` addresses in gs_stub comments do NOT match this Ghidra DB's
function numbering (different analysis/build) — e.g. gs_stub "Player::Deserialize
FUN_0042fd40" lands mid-`FUN_0042fcd0` here. Trust RTTI-navigated finds below,
not the gs_stub-cited addresses, when they disagree.

### Mode selector = MCO field +0x12C  ← THE mode switch
`FUN_0047c8f0` (scoring-spec loader) does:
```c
mode = *(int*)( *(int*)(param_1+0x1c) + 0x12C );   // 0x12C = 300
mode==0 -> carrier_assault.json
mode==2 -> capture_the_flag.json
else    -> default.json
```
`[param_1+0x1c]` is RoidsWorld 'W'. So **W+0x12C is the gametype: 0=Carrier
Assault, 2=Capture the Flag** (else=default).

### ★★ MODE IS ALREADY SELECTABLE — it's the (mislabeled) `map_type` byte
The MCO is a thin replicated proxy (`MasterControlObject`, ctor `FUN_0046daf0`,
prints "MasterControlObject constructed"; vftable @0x902a94; `MCO+0x14`→RoidsWorld).
Created via factory case 0 `FUN_00494ee0`, stored at `RoidsWorld+0x108`. Its
**submsg handler = MCO vtable[6] `FUN_0046e4f0`** (NOT the cited 0x42c2e0; slot5
Deserialize @0x46e480 is empty). Opcode 0 read order (all → RoidsWorld W):
```
op=0 | state→W+0x134 | map→W+0x120 | GAMETYPE→W+0x12C | winner(zz)→W+0x148
     | team1→W+0x13c | team2→W+0x140 | timer f32→W+0x138
```
This matches gs_stub `repl_mco_state` wire EXACTLY — meaning the param gs_stub
called **`map_type` is really the gametype byte**, and `idx` is the map index.
gs_stub hardcoded map_type=0 in all 3 call sites → always Carrier Assault.
**FIXED s48:** renamed params (`map_idx`/`game_mode`), added `GAME_MODE` config
(`MODE_CARRIER_ASSAULT=0`/`MODE_CAPTURE_THE_FLAG=2`), wired all 3 call sites.
Set `GAME_MODE=2` → client loads CTF scoring + HUD. (CTF not yet *playable* until
flags are spawned + state machine driven, but the mode switch itself works now.)

### Flag::Deserialize = Flag vtable A[5] @ 0x439240  ← CTF flag wire DECODED
Flag (roids::Flag, RTTI typedesc @0x9f7a68) has 2 vtables (multiple inheritance):
A @0x8fc1bc (8 slots: 439480,438e00,4397c0,438ea0,439140,**439240**,439800,4397e0),
B @0x8fc1e0 (3 slots: 568de0,4384d0,438430). Per project layout vtable[5]
(this+0x14) = Deserialize. Dirty-flag bit → field map (first varint = dirty bits):
- `0x01` pos vec3 (3 floats) → actor transform (this-0x18 subobj)
- `0x02` 7 floats → this+0x78..+0x90 (orientation/transform)
- `0x04` vel vec3 → this+0x94..+0x9c
- `0x08` 1 float → this-4
- `0x10` **carried-by object** (varint nid; <0 → this+0xa0=0; else world table
  +0x10c lookup) — the carrying ship/player
- `0x20` 2nd object ref → this+0xa4 (world table +0xc lookup) — base/dropzone/team
- `0x40` **state enum** (varint) → subobject (this-0x18) — AUFlagShadowState value
  (at-base/carried/dropped/returning/captured — exact values TBD)
- `0x80` 1 float → this+0xac
- `0x100` uint → this+0xb0
**Encodings (CONFIRMED):** `FUN_00411510` = float (ST0); **`FUN_00411450` = plain
unsigned LEB128 varint** (used for the dirty-flags word — use `vle()`); **`FUN_00411410`
= ZIGZAG** (`u>>1 ^ -(u&1)`) — so the flag's team/ref/state/uint fields are zigzag
(use `zigzag()`). Byte read = `FUN_00411390`.

**Flag ctor `FUN_00438120`** (factory case 7): obj_type=7, base RepObj ctor
`FUN_00735f00`, installs `roids::Flag::vftable`, registers into `world+0x1fc`
(flag list); default `this+0xc4 = 30.0`. No extra create-block beyond the std
header → Flag create wire = `vle(1)+vle(net_id)+vle(7)` + Deserialize payload:
`[vle dirty][fields in ascending bit order]`.

**Field re-reading (corrected):** bit `0x10` = **team/faction** (zigzag idx →
`world+0x10c[idx]`, the SAME team table turrets use → picks the He3-payload model
gov/pir) — likely REQUIRED to render; `0x20` = a RepObj ref (zigzag nid →
`world+0xc[nid]` → this+0xa4, the carried-by ship/carrier); `0x40` = state enum
(zigzag; AUFlagShadowState, values TBD).

**NEXT (write `repl_create_flag`):** mirror `repl_create_turret`. Minimal renderable
guess: `dirty=0x11` (0x01 pos + 0x10 team) → `vle(0x11) + 3×f32 pos + zigzag(team)`.
Spawn one per carrier (gov team 0 @GOV_CARRIER_POS, pir team 1 @PIRATE_CARRIER_POS),
net_id in a free range (e.g. 800+), GATED on `GAME_MODE==MODE_CAPTURE_THE_FLAG`.
Watch for a turret-style silent-spawn (create gate); if nothing renders, try adding
state(0x40)/ref(0x20). Then RE the flag state enum + pickup/capture submsg opcodes.

## ★ Mode-as-region: two game servers, picked via the region list (s48)
The client has no in-client mode toggle we can drive, but it CAN pick a server
region — and the matchmaker sends the chosen region NAME back to us. So each game
mode is surfaced as its own region:
- **Client Matchmake request includes `Region`** — decoded from request builder
  `FUN_00788070` (string `GameAcquisition/Matchmake` @0x96ad30): it serializes
  `{"BuildVersion":..., "Region": <selected region name>}`. Triggered from
  `MatchmakeScreen`; region value = the player's selected/saved region.
- **`GetGameServerRegions`** (ubernet_stub) now returns TWO regions: "Carrier
  Assault" and "Capture the Flag" (`GAME_REGIONS`, `_regions_response()`).
- **`Matchmake`** reads `Region` from the body → `_port_for_region()` → returns
  that mode's game-server port (CA→9090, CTF→9092; unknown/empty→CA).
- **Two gs_stub instances**, one per mode/port, via env: `MB_GAME_MODE` (0/2),
  `GAMESERVER_PORT`, `MB_GS_LOG`. `run_server.sh` launches both (CA→gs_stub.log,
  CTF→gs_stub_ctf.log) + one ubernet_stub. `--status`/`--kill` cover both.
Unit-tested (routing + region list). **★ GUI-CONFIRMED 2026-06-17:** client shows
both regions and loaded into CTF via the "Capture the Flag" region (after the old
main-worktree stub on :8080 was killed; client caches the region list at login, so
re-enter the region screen / re-login to refresh). Mode switch fully works.

## RE TODO (Ghidra dropped mid-session — resume when `:8192` back up)
- **Where MCO+0x12C (gametype) is written** — trace Flag ctor (xref Flag vtable
  0x8fc1e0) → object factory → MCO ctor/Deserialize; find the create/submsg field
  that carries gametype so gs_stub can send 2 for CTF.
- **MCO state enum** — which +0x11c value = match-END / results screen (current
  known: 2=Lobby, 3=Match). Needed for BOTH modes' win condition + `winner` (+0x130).
- **Flag state enum values** (the 0x40 field) + the pickup/drop/return/capture
  submsg opcodes + which message fires the LOC event text.

1. **MCO full decode** — `FUN_0042bfd0` (serializer) + `FUN_0042c2e0`
   (MCO::HandleSubMsgClient). Is there a **game-mode/gametype field** beyond the 7
   known? Or does mode come purely from the loaded ScoringSpec + which objects
   exist? Find what selects CA vs CTF vs SaD and where the win screen reads `winner`.
2. **Flag object** — `roids::Flag` ctor + Deserialize (factory `FUN_004363a0`
   case 7) + `AUFlagShadowState`: the create payload layout and the submsg opcodes
   for pickup/drop/return/capture + which fields carry "carried-by nid" and "score".
3. **Carrier HP/death** — where carrier health lives + how death is adjudicated
   (mirror the ship op0/op1 death path; confirm carrier net_ids are valid targets).
4. **Score/HUD** — where the CTF capture counter + CA carrier-HP bar read from
   (so gs_stub feeds the right field).

## Anchors
- **Mode**: MCO+0x12C (0=CA,2=CTF); selector `FUN_0047c8f0`; scoring strings
  @0x905240/26c/298. **Flag::Deserialize @0x439240** (vtable A[5]); Flag RTTI
  typedesc @0x9f7a68, vtables @0x8fc1bc (A) /0x8fc1e0 (B).
- MCO obj_type 0 nid 0; Flag obj_type 7; factory `FUN_004363a0` (gs_stub-cited,
  likely stale in this DB — re-find via Flag ctor xref).
- Faction strings @0x915810/1c (gov=0, pirate=1). Teams via `world+0xf8[idx]`.
- gs_stub MCO call sites: ~L1666 (create), L1849 Lobby(2), L1859 Match(3), L2206.
- Lobby gametype art: `ui_lobby_gametype_{CA,CTF,SaD}.png`; `LOC0382 Show Gametype Info`.

## s51 (2026-06-20/21) — CTF flags SPAWN + CARRY STATE MACHINE working

Branch `gamemodes-carrier-ctf`, all server-authoritative in gs_stub.

### Flag wire (Flag::Deserialize FUN_00439240) — VERIFIED in Ghidra
No create block; handler starts at the dirty mask. dirty = plain LEB128
(FUN_00411450); floats FUN_00411510; team/ref/state = ZIGZAG (FUN_00411410).
Fields read in ASCENDING bit order:
- 0x01  3f pos            -> obj+0x08   (free/dropped position)
- 0x02  7f = quat4 + pos3 -> quat obj+0x90, pos obj+0xa0  (the at-base position)
- 0x04  3f vel            -> obj+0xac
- 0x08  1f               -> obj+0x14
- 0x10  zz team          -> world+0x10c[team] picks He3 gov/pir model (same team
                            table carriers/turrets use; 0=gov 1=pir)
- 0x20  zz nid           -> world+0xc[nid] -> obj+0x11c (carried-by/base ref; UNUSED)
- 0x40  zz state         -> obj+0xc0 (FUN_00438670 just stores it) = state enum
- 0x80  1f -> obj+0x124 ; 0x100 zz uint -> obj+0x128

### ★ POSITION MODEL (getter FUN_00438430, branches on state obj+0xc0)
- state==0 (AT BASE)      -> render pos = obj+0xa0 (the 0x02 transform's pos half)
- state==1 + obj+0xbc set -> render pos = the attached object's pos (UNUSED by us)
- else (>=2)              -> render pos = obj+0x08 (the streamed 0x01 field)
Ctor (FUN_00438120) defaults state=0 and obj+0xa0=0, so a flag sent with ONLY
0x01 pos renders at ORIGIN (s51 first bug: both flags piled at world centre).
Spawn fix: send 0x02 with the base position (dirty 0x13 = 0x01+0x02+0x10).

### Driving the flag (gs_stub)
- SPAWN  = `repl_create_flag` (CREATE, has objtype): dirty 0x13, state 0 @ base.
- CARRY/DROP = `repl_flag_streamed`: state=2 + 0x01 pos, streamed each frame.
- RETURN = `repl_flag_at_base`: state=0 + 0x02 base pos.
- ★ UPDATES HAVE **NO OBJTYPE BYTE** (`[1][nid][dirty][fields]`), only CREATE does
  (s51 second bug: leaving objtype in the update made the client read 7 as the
  dirty mask and misparse → flag never moved though server-side pickup fired).
  Mirrors `repl_update_ship_*`. type-1 to an existing nid = update (Deserialize).

### State machine (_flag_tick, runs in the 60Hz _interp_emitter)
base → carried (enemy ship within FLAG_PICKUP_RADIUS of the flag) →
{capture: carrier within FLAG_CAPTURE_RADIUS of its OWN base AND own flag home →
 score++ + flag home} OR {carrier dies/leaves → dropped} ; dropped → {FLAG_DROP_GRACE
 float window} → {owning-team touch OR FLAG_RETURN_SECS timer → home} OR {enemy touch
 → carried}. Proximity uses `_ship_pos` = last_render_pos (vecC HULL pos), NOT
last_pos (=off74 aim point, diverges hundreds of units). Carried flag hung at
FLAG_CARRY_OFFSET below the hull so the He3 model doesn't block the chase cam.
`_flags_rt` shared across clients (like turrets); `_reset_flags()` on match-empty.

### Also fixed: 2-client relay-before-create crash (not flag-specific)
A client was alive+in _clients on connect, so the upsampler relayed an existing
ship's UPDATE before the joiner got that ship's CREATE → crash. Added per-client
`synced` (set after MP-sync) gating _broadcast_others/_broadcast_all.

### TESTED (2 clients): pickup, carry, deposit/capture, drop-on-death, return — all
work. Score does NOT yet show on the scoreboard (server tracks `_ctf_score` + logs).

### NEXT — Milestone 2: scoreboard + win
RE which MCO fields carry the per-team CTF capture score + the match-END state
value, then wire `_ctf_score`/`CTF_CAPTURE_LIMIT` into `repl_mco_state` (team1/
team2 = W+0x13c/0x140 are currently faction ids — confirm vs score). This also
unblocks the CA win condition and should clean up the dropzone-ring indicators.

---

## s52 (2026-06-21) — CTF SCOREBOARD + WIN CONDITION (Milestone 2) — implemented

RE settled the surprise: **the CTF score is NOT in the MCO state.** team1/team2
(W+0x13c/0x140) really are just faction ids. The whole CTF scoreboard rides on the
**flag objects** — one int field per flag.

### Score field = flag+0xC8 (dirty bit 0x100)
- Flag::Deserialize FUN_00439240: dirty `0x100` reads a zigzag svarint into
  `this+0xb0`. The deserialize `this` is the vtable-A subobject = `real_flag+0x18`
  (factory case 7 returns `flag+0x18`), so the real field is **real_flag+0xC8**.
  (gs_stub's old comment "obj+0x128" was 8 bytes stale — corrected.)
- Getter `FUN_00495ce0(flag) = *(flag+0xC8)` = that flag's capture count.
- Owner getter `FUN_00423030(flag) = *(flag+0xB8)` = the team obj set by create 0x10.

### How a team's score is read (FUN_004935f0(world, teamIdx))
Flags live in `world+0x1fc` (factory case 7 → FUN_00497370). For team T:
`score(T) = count on the flag whose owner != team[T]` — i.e. **the score lives on
the flag you CAPTURE (the enemy's), not your own.** So when team `own` deposits the
enemy flag `fr`, bump **`fr`'s** +0xC8; team `own`'s displayed score == `fr.captures`.

### Where it's displayed / used (all read flag+0xC8 live, server-gated machine NOT run by client)
- HUD team-progress meter `FUN_004959e0` (gametype 2): returns `FUN_004935f0(world,T)/10.0`.
  → **win target is 10 captures** and the bar is hard-calibrated to /10.
- Win logic `RoidsWorld_MatchStep` CTF branch (world+0x12C==2): winner = higher
  score; match ends when winner's score `> 9`.
- **★ The entire phase machine in RoidsWorld_Update is gated by `Replicator_IsServer`**
  → a pure client never computes winner/phase; both arrive over the wire via the MCO
  submsg (MCO_HandleSubmsg writes phase→W+0x134, winner→W+0x148). On win the original
  server does `SetPhase(4, 8.0)` = **Post-match wrapup** with winner preset.

### Phase enum (GamePhase_ToString FUN_00491f80)
1 Idle · 2 Lobby · 3 Match · 4 Post-match wrapup · 5 Match over · 6 Match Results Submit.

### Implemented in gs_stub (CTF stub, MB_GAME_MODE=2)
- `repl_flag_score(nid, captures)` = `[1][nid][0x100][zz captures]` (NO objtype; 0x100→`80 02`).
- `FlagRuntime.captures`; on capture `fr.captures+=1`, broadcast `repl_flag_score(fr.nid,…)`
  (alongside the at-base transition msg). `_ctf_score` kept as the log mirror.
- `_declare_winner(team)` → `repl_mco_state(state=4, winner=team)` once any flag hits
  `CTF_CAPTURE_LIMIT` (latched via `_match_over`; reset in `_reset_flags`).
- Mid-match joiner: spawn hook now also sends `repl_flag_score` for any flag with a
  nonzero count so a late client's meter matches.
- `CTF_CAPTURE_LIMIT=3` for quick testing (meter only fills ~30% at 3 since it's /10;
  set 10 to top the bar out exactly at the win).

### NEEDS GUI TEST (2 clients): capture → HUD meter advances; reach the limit → both
clients show the match-over/post-match result with the correct winner. Then: confirm
phase 4 shows the victory UI (vs trying 5/6), check whether dropzone-ring indicators
clean up, and decide final CTF_CAPTURE_LIMIT (10 to match the meter).

### Unblocks CA win: same mechanism — CA branch of MatchStep compares carrier HP
(FUN_00410f30) and ends on carrier death (FUN_00410ee0); winner→MCO state=4. Once CA
carriers take server HP/death, reuse `_declare_winner`.

### s52 GUI-TEST RESULTS (2 clients) — display map clarified
- **Win condition works** — match ended at the capture limit, both clients got the
  win/lose result screen with the correct winner + cred rewards.
- **Always-visible score = the bars UNDER the corner team banners** (GOVERNMENT TL /
  PIRATES TR). Driven by flag+0xC8 (FUN_004214f0/FUN_004959e0). Confirmed working — and
  the SAME widget renders CARRIER HEALTH in CA, so CA win reuses it once carriers get HP.
- **MCO opcode 1 = event/toast feed, NOT the Tab table.** Pushing it shows a centre-screen
  message that fades (the LOC "flag taken/captured/returned" announcement system). gs_stub
  now has `repl_mco_scoreboard`/`_broadcast_scoreboard` on this path — useful for proper
  event notifications, but it is NOT a persistent scoreboard.
- **Persistent Tab/stat table = per-player fields on roids::Player** (unresolved; old
  "Player::Deserialize 0x42fd40" note is STALE = Damageable_PerFrameDrain). Future RE.
- Set CTF_CAPTURE_LIMIT=10 to match the original + the /10 bar calibration (3 = fast test).
- Deferred: magenta box on the lobby client (missing flag/dropzone HUD texture; tied to the
  not-yet-complete match lifecycle).
