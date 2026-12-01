# Architecture & Protocol Reference

Canonical technical reference for the Moon Breakers LAN revival. Distilled from the
dated session notes in `docs/sessions/` — read this first; go to the session files
only when you need the blow-by-blow of how something was discovered.

Binary addresses refer to `mb_debug.exe` (== patched `mb_server.exe`), image base
0x400000, Ghidra project `Moonbreakers` (`~/Ghidra/Moonbreakers.gpr`).

---

## 1. The stack

```
┌────────────────────────────┐         ┌───────────────────────────────┐
│  Game client (per player)  │  HTTP   │  ubernet_stub.py              │
│  mb_launcher.exe           │ ───────▶│  :8080 HTTP  — auth, matchmake,│
│  (baked by ./mb)           │  WS     │     profile, economy           │
│  (patched mb_debug.exe,    │ ───────▶│  :9091 WebSocket               │
│   runs under Proton)       │         └───────────────────────────────┘
│                            │  TCP    ┌───────────────────────────────┐
│                            │ ───────▶│  gs_stub.py                   │
└────────────────────────────┘         │  :9090 — authoritative game   │
                                       │  server (replicator protocol) │
                                       └───────────────────────────────┘
```

- **UberNet** was the original online backend. `ubernet_stub.py` impersonates it:
  auth (`/GC/Authenticate_v2` → `Registered:true` skips the browser flow that dies
  under Wine), regions, matchmake (hands out `ServerHostname:ServerPort` =
  `MB_SERVER_IP`:9090), profile/currency/stats persistence.
  **Identity = SteamID64** parsed from the Steam session ticket in the Authenticate
  body (byte 12, LE u64; `mbdata.parse_steam_ticket`, no signature check). All player
  data lives in `$MB_DATA_DIR/moonbreakers.db` (SQLite WAL) behind `mbdata.py`, shared
  with every gs_stub. Authenticate mints the `SessionTicket` (echoed as
  `X-Authorization`); Matchmake mints a single-use `Ticket` that the client sends
  verbatim as its first TCP message to gs_stub → player name/id from the DB. Two
  clients on one box (same SteamID) get a shadow player `<sid>#2`. Design + schema:
  `docs/design/PLAYER_DATA.md`. CLI: `python3 src/mbdata.py players|rename|grant|…`.
- **gs_stub.py** is the in-match game server. The engine's client/server split is
  real: clients never simulate authority. gs_stub replicates the whole world
  (MCO, skybox, carriers, asteroids, players, ships, shots) and adjudicates
  combat. All tuning flags are constants near the top of the file (search the
  `# ──` section banners).
- **Both stubs bind 0.0.0.0.** LAN play = open ports 8080/9090/9091 to the subnet.
- **Layout:** all Python lives in `src/` (stubs, gameplay modules, `mblauncher/`); data files
  (`moonbreakers.db`, `admin.token`, logs, `status/`, `backups/`) live in the per-user data folder
  (`src/mbpaths.py`: `~/.local/share/moonbreakers`, `%APPDATA%\MoonBreakers`), overridden by
  `MB_DATA_DIR` / the server manager's `data_dir`. Until 2026-11-30 they sat in the repo root;
  the first server start moves an old DB + token + backups across once (`migrate_legacy`).

## 2. Why the client is patched

The UberNet base URL is a **hardcoded `.data` string literal** ("standalone-build",
reused as URL) passed to ctor `FUN_007712c0` by `FUN_0051ff10` — NOT an argv. The
`standalone-build` argv only selects the client mode. So every client exe must have
the server's address baked in.

`src/patch_url_permanent.py` rebuilds from `mb_debug.exe.orig`:
| # | Patch | Detail |
|---|-------|--------|
| 1 | UberNet URL | detour + end-of-`.text` cave → `http://<ip>:8080/` (default localhost) |
| 2 | is_local normalize | owner `+0x4a` init (s38 proved engine already zeroes it — redundant, harmless) |
| 3 | "Launching in 0…" overlay suppressed | cosmetic; cleaner fix TBD (ROADMAP Track D) |
| 4 | `MB_SEND_HZ` env (default 30) | client state-send period `.rdata` @0x91cd7c (stock 15 Hz) |
| 7 | `MB_SAD_KILLS` env (default 70) | S&D kill target `MOV EAX,1000` @0x493513 (`FUN_00493510`) → 70, the HUD kill meter's denominator (= gs_stub `MB_SAD_KILL_LIMIT`) |
| 8 | view distance (launcher *View distance*, `MB_VIEW_FAR`, default 20000) | both 3D cameras (`FUN_0041b0d0`, `FUN_0052b310` → Camera ctor `FUN_0040a640(rect, fov, near 5, far)`, far → cam+0x118) load far from the 8000.0 @0x8f9730, which the Broadsides factory shares → the two FLDs (0x41b1b7, 0x52b40d) are repointed at the existing 15000.0 @0x91c79c / 20000.0 @0x91c798 |
| 9 | HUD keeps running unfocused (launcher checkbox, `MB_UI_KEEP_FOCUS`, on by default; GUI-confirmed 2026-12-01) | window activation event (type 8) → `RoidsGame` `FUN_004c67e0` (input capture only) and `ui::Root` `FUN_00577220` (+0x74, forwards to every widget via `FUN_00576b60`); the patch makes `ui::Root` return early on "deactivated" (0x577254, 17 B in place) |
| 10 | HUD messages while typing / in the Esc menu (same option as 9; GUI-confirmed 2026-12-01) | incoming HUD lines (`FUN_00421200`; chat from 0x47a9a7) are DROPPED when the gate vtable+0x58 fails: `FUN_0044f890` Esc menu (+0x234), base `FUN_00421d10` chat box open (+0x17c), root inactive (+0x74), no ship (+0x94), popup (+0xd8). 34 B in place @0x42123b: call the base directly with +0x17c zeroed around it; root/ship/popup tests kept |

VA→file offsets: `.text` = VA − 0x400c00; `.rdata` = VA − 0x401400.
**Do not revert** the Wine-compat NOP at 0x47e705 (`_CrtSetCheckCount` skip).

**Patch 1 cave is fixed-width (s43):** the URL is a **32-byte NUL-padded slot** at the
end of the cave, copied into the heap `std::string` (`*(service+0x14)`, cap 31) by
`REP MOVSD`. Because the slot is a constant size, the cave length — and thus the file
offsets of the URL bytes (`URLSLOT_FILEOFF`) and the size immediate (`URLSIZE_FILEOFF`) —
don't depend on the URL. So the server address can be **re-pointed by overwriting just
those bytes**, no full re-patch. The launcher (`./mb`, §8) re-runs the full patcher into its own `mb_launcher.exe` whenever the
target server or options change (cached in `.mb_launcher.exe.baked.json`). The old
`run_game.sh` / `build_lan_client.sh` + `mb_setip.ps1` offset-poke route was removed 2026-11-30.

## 3. Replicator wire protocol (TCP :9090)

Client dispatcher `FUN_00734400`. Messages are `[type varint]...`:

| Type | Meaning | Wire |
|------|---------|------|
| 1 | CREATE | `[1][nid][objtype][deserialize-payload]` |
| 1 | UPDATE (nid already known) | `[1][nid][deserialize-payload]` — **NO objtype byte** |
| 2 | SUBMSG | `[2][nid][opcode][payload]` → object's processMessage |
| 0 | time sync (the 9-byte heartbeat) | `[0][f32][f32]` |
| 3 | DESTROY | `[3][nid]` (client-only branch) |
| 4 | shot lifetime / server-side branch | client→server `[4][shotNid]`; lifetime only, never a hit report |

Routing of submsgs: on a pure client, `[2][nid][op]` goes to the object's
**clientProcessMessage** (Ship vtable slot 6 @0x533ab0). gs_stub *receives* the
client's serverProcessMessage traffic (slot 7 @0x5339f0) on the same channel.

**Net-id allocation (gs_stub):** MCO 0, local Player 1, Skybox 2 (a rebuilt level's Skybox: 900–999, s69), Carriers 3/4,
local Ship 5; remote players 10/12 (2000+slot scheme in places — check
`gs_stub.py`), remote ships 11/13; shots 100+, rocks 200+, tracer ring 600+.
Own ship is always nid 5 *from that client's perspective*; each client sees the
other's ship as an `rship` nid.

### Ship submsg opcodes
Client → server (serverProcessMessage): `0` state update, `1` **damage records** (`FUN_0042fbb0`:
`[2][target nid][01][count][DamageInfo×count]` → takeDamage each; nid is the **target**), `2` shot
event (secondary). Primary gunfire = records with a real weaponSpecIdx and dmg 1.0 (server rates
it). **Collisions** (2026-12-01): the owning client's collision handler `FUN_005353e0` (local ship
only) sends records with weaponSpecIdx 0xFFFFFFFF, instigator/team −1 and the real damage =
impact speed × closing factor × 4.0 (rock/carrier) or × 1.0 (ship, which also sends a record at the
other ship) — to its OWN ship nid 5 for self damage. gs_stub applies them (`MB_COLLISION_DAMAGE`).
Player submsg `[2][1][07]` op7 = secondary fire (server-authoritative).

Server → client (clientProcessMessage):
- Ship op **3** = damage (DamageInfo wire below) — FX only (sparks, floating numbers,
  resets the regen timer `ship+0x3dc`); it never changes health.
- **Health value = Ship UPDATE dirty `0x80` → f32 → `ship+0x3d8`** (s58). This is the
  wire the real server used: its dirty-mask builder (0x536cc5) sets 0x80 whenever
  `ship+0x3d8` differs from the last-sent snapshot. Applies to the local ship too
  (Deserialize is not is-local gated for this bit). `repl_update_ship_health()`;
  sent on every hit and at `MB_HEALTH_SYNC_HZ` while regenerating. Max health =
  create config float `0x42c` (see below); HUD fraction `FUN_00426ef0` = 0x3d8/0x42c
  drives BOTH the cockpit 12-image damage bar (via `FUN_0044a290` → HumanUI+0xec)
  and the `ClientUI::roids::HealthBar` under remote ships.
- Ship op **1** = death/explosion (no payload).
- Ship op **0** = **launched** (no payload) → `client_ui->vtable[0x44]`
  `FUN_004514d0`: prints the team launch line and unparents the "Launching in N"
  widget (`HumanUI+0x224`). The widget is (re)created by *every* Ship CREATE the
  client sees for its **own** ship (`Ship::Ship FUN_0052f840` → `client_ui->vtable[0x3c]`,
  gated at 0x530182 on `*(byte*)(ship+0x110)` = is-local-ship, so remote ships never
  build it). Send op 0 **exactly once per spawn**: a second one removes an already-NULL
  child and trips the `ui.cpp:332` assert, killing the client (s56b, seen on hardware).
- Player op **3** = close hangar → spectator/lost-ship UI. NB this is the DEATH
  path (`FUN_00478160` clears mShip + `vtable[0x40]` "lost ship"); to only clear the
  launch overlay use Ship op 0, not this (`OP3_LAUNCH` stays off).
- Player op **0** = team-assign → opens ship-select (used for respawn).

### DamageInfo wire (Ship op3, parse `FUN_0042f330`)
`uvarint weaponSpecIdx` · `f32×3 impact pos` · `svle instigator player nid` ·
`svle instigator team idx (−1 = none; Team list)` · `f32 damage`. Implemented as `repl_damage()` in gs_stub.

### Ship create / launch state
Create payload: `[dirty][speclen][spec][owner+1][40B config floats][pos][vel]...`
Config floats (`ship+0x424..0x448`; real server fills them in `FUN_00532c60` =
upgradeMult × spec field): `0x424` maxSpeed · `0x428` afterBurnerMultiplier ·
**`0x42c` maxHealth** (ctor copies it to `ship+0x3d8` = health) · `0x430` AB tank ·
`0x434` AB recharge · `0x438` gun mult · **`0x43c` regenRate** (client tick regens
0x3d8 toward 0x42c after shipConfig+0x94 regenDelay) · `0x440/444/448` weapon mults.
(0x42c/0x43c carried AB values until s58 → every client ship had 30 HP.)
Spec key = ship JSON `config.ID` (e.g. `LT_FTR_1_GOV`), registry @ShipSpec+0x80,
lookup `FUN_004f0d10`. `ship+0xf8` launch-state enum: 0 inert, 2 SPAWN(tube),
3 LAUNCHING, 1 FLYING (controls live, asserts CS_Freefly). Replicated via dirty
bit 0x1. **Create movement-block interp scalar must be −1.0** (not 0.0) so the
remote playback clock seeds from the first real transform update (s38 clock-domain
fix); 0.0 seeds the wrong domain → the infamous frozen-rotation bug.

## 4. Remote-ship motion sync (solved, s35–s38)

Client sends state @~15 Hz (raised via `MB_SEND_HZ=30`); between samples the
client dead-reckons **forward only along a frozen facing** (`FUN_00531350`) and
snaps orientation when its interp ring consumes a sample. Client-side
interpolation does not exist — so the server must feed it a sample every frame:

- gs_stub buffers each client's samples (deque) and a **60 Hz emitter thread**
  broadcasts interpolated transforms (pos lerp + quat nlerp) at
  `now − INTERP_DELAY` (0.15). `MP_INTERP_UPSAMPLE` is **required**, not optional.
- `MP_INTERP_BUFFER=0.12` first-emit offset absorbs TCP burst jitter.
- Position source = `vecC` (off32). off74 is NOT world pos. Velocity field unused.
- Known-good flag set lives in `gs_stub.py` (s35/s36 section banners).

## 5. Combat (Track A, v1 working)

Server-authoritative; gs_stub owns HP in Python (`SHIP_HP` from the 36 ship spec
JSONs `*_government.json` + `*_pirates.json`; `startingHealth`/`maxHealth`).
- Primary: client reports target — `[2][rship_nid][01]` → `apply_damage(victim)`. Damage per
  message = Σ over the burst's bullets of `POOL_DMG[weaponSpecIdx]` × `COMBAT_PRIMARY_SCALE`; against
  ships each bullet is max(damage, health left × `bonusDamagePercent`) like retail takeDamage
  (s73, `weapon_damage.py`: machine guns flat, cannons 0.35; `MB_PRIMARY_BONUS_DMG=0` = flat).
  Gun range is the client's: guns are `Simulated` shots it flies itself (speed × `shotLifetime`).
- Secondary: shot-event `[2][ship][02]` → spawn `NetPersistentShot` (straight line from create
  pos/vel on every client; client `[4][nid]` = lifetime expiry only). s62: gs_stub flies it
  (`secondary_sim.SecondarySim`, 30 Hz swept vs ship hull + shot collision radius, enemy
  carrier mesh, live turrets) → armed (age ≥ `armingTime`) = shot op1 detonation; unarmed =
  `[3]` fizzle. Retail damage (collision `FUN_00557710` → blast `FUN_00556700`; Ship
  takeDamage `FUN_00533fd0`): the thing hit takes spec `damage` (torpedo 2,000,000), then
  every enemy centre within R = `explosionRadius` takes `damage × explosionDamageMultiplier ×
  (R−d)/R` unless a hull blocks the ray; each ship hit = `max(amount, hp ×
  bonusDamagePercent)`; armed torpedo on a carrier hull = raw damage. Homing (shot tick
  `FUN_00557a00`, **server-only** branch): turn ≤ `rotationRate` rad per server tick toward
  the target, vel = heading × `desiredSpeed`; gs_stub steers and pushes shot UPDATEs
  (create payload minus objtype; Deserialize re-applies pos/orient/vel/target). Shot spec
  offsets: damage +0x08, rotationRate +0x90, desiredSpeed +0x94, explosionDamageMultiplier
  +0x9c, explosionRadius +0xa0, bonusDamagePercent +0xa8; weapon spec requiresLockOn +0x31,
  lockOnDelay +0x34, lockOnRange +0x38. Knobs: `MB_SECONDARY_SIM=0` (old fire-time ray),
  `MB_MISSILE_TURN_HZ` (assumed 60), `MB_MISSILE_UPDATE_HZ`, `MB_SECONDARY_DIRECT_CAP`.
- Turrets (s61): the client fires the turret's own `Simulated` rounds while `turret+0x170`
  is set (`FUN_005693c0`: along the streamed barrel orient `+0x10c`, ±0.01 rad pitch/yaw
  jitter `DAT_00925f8c`, spec `desiredSpeed`/`shotLifetime`/`shotPeriod`) and never reports
  hits. gs_stub re-fires the same rounds (`turret_ballistics.RoundSim`, 30 Hz swept-sphere vs
  ship collision-hull radius ×2.0 + pad, clipped at carrier hulls) and damages on contact;
  aim leads linearly (t = dist / shot speed, like retail). `MB_TURRET_PROJECTILES=0` = old
  s50 dps×accuracy roll. Aim/fire origin = barrel pivot `turret+0x164` = mount pos + mount
  quat × (0, 0, 26.12) (base model `Link` point ×2 scene scale), not the mount pos (s61b).
- Stats (s63): per-player counters on `ClientState.stats` (mbdata.SCORING_EVENTS names +
  deaths); kill credit via `match_stats.DamageLog`. Tab table = each Player's stats block:
  UPDATE `[1][player][0x04][12 varints]` → player+0x70..0x9c = kills, assists, carrier kills,
  turret kills, torpedo kills, torpedo hits, (unused +0x88), flag pickups, flag kills, flag
  retrievals, flag returns, flag captures (UI `FUN_00526d30`; client Score = Σ slot × spec
  weight, `FUN_0047b220`). Pushed on every event and on join, both modes. MCO op1 text =
  centre-screen toast only (`MB_SCOREBOARD_TOAST=1`). Match score = Cred = `mbdata.match_score`
  over the mode's `scoring/<mode>.json` (per-event weights × `xpBase`, play / win bonuses,
  `xpBonusPerMinuteRemaining` for the winners). Bounty (s73, `match_stats.bounty`, `MB_BOUNTIES`):
  killing a player who scored `highValueTargetList[i].xpThreshold × xpBase` in one life adds
  `xpBounty × xpBase` to the killer's `bounty` counter — server score, match record and Cred
  only; the client's own Score and HUD don't show it.
- Quaternions (s67): zu::Quatf = (x,y,z,w); an object's nose = local **−Y** (forward =
  `FUN_0042cf00` negate ∘ `FUN_007a62c0` rotated +Y; turret barrels, ship guns, shots). Use
  `engine_quat.forward/retarget/facing` — the old `quat_forward` (w,x,y,z)/+Z guess was wrong.
- Target dummies (s66): `DummyClient` = ClientState with a null socket, fixed slots 40+ (rplayer
  90+ / rship 91+), samples from `target_dummies.pose()` → normal relay emitter, joiner intro,
  damage, health, respawn. Ownerless ships are invisible, so each dummy owns a remote Player.
- Chat (s65): client → server Player msg type 2/3 `[len][text]` (serverProcessMessage
  `0x479e90` → relay `FUN_0047a3c0`, 0.5 s rate limit, one type team-only); server → client
  SMT_Chat = Player msg type 4 `[len][text]` on the recipient's player (lobby chat panel in
  phase 2, HUD line otherwise). gs_stub relays with a `name:` prefix (`MB_CHAT_TEAM_TYPE`).
  The lobby panel's send (`FUN_00466fb0`, type 3) needs the local player's **connected** flag
  (player+0x48 = Player dirty 0x01, a byte read between the name and the 0x02 team); gs_stub sends
  it in every player create since 2026-12-01 (before that every player read as "disconnected").
- Match lifecycle (s64): phases 1 Idle · 2 Lobby · 3 Match · 4 Post-match (8 s) · 5 Match over
  (1 s) · 6 Results submit; server-only (`RoidsWorld_Update 0x493a10`, SetPhase `FUN_00494630`
  writes W+0x134/0x138 and dirties the MCO). Client UI reacts to edges only (HumanUI
  `FUN_004516a0`): enter 4 = results screen, leave 5 = hide it, enter 2 = build lobby. gs_stub
  rematch = 4 → 5 → world reset → shared lobby 2 → 3 + op0/op1 (`MB_REMATCH`).
- Lobby veto (s68): the lobby's two panels = `Lobby::VetoDetailPanel` `FUN_00468ce0` ("The next
  match/level is going to be … n/m of players needed to Veto"). MCO world-state bytes
  W+0x13c / W+0x140 are the **match / level veto counts** — not faction ids (only the panel and
  the tally read them); map byte = level index **+ 1** (0 = no level → magenta image, no name).
  Veto button → Player msg type 1 `[kind]` (0 match, 1 level; `FUN_00477b90`). Retail server:
  sets player+0xb8/+0xb9 in phase 2 only; a count ≥ needed (`FUN_00495800`: n < 3 → n, else
  ⌈n/2⌉, the client computes the same from its player list) rerolls — mode `FUN_00495400`, level
  `FUN_00495370`, random ≠ current — and clears the flags; lobby start `FUN_00494710` rerolls both;
  the match starts on ready share > 0.59 or the 120 s timer, then the world is built from the
  level recipe + mode (`FUN_00495470`). Mode 1 = Search and Destroy (s69). gs_stub:
  `lobby_vote.py` rules + a shared lobby (`_lobby_check`); the voted mode/level is applied at
  match start (CTF flags created/destroyed, Skybox destroy + create under a fresh net_id, rock field swap) and a
  joiner mid-rebuild gets the diff (`_world_diff_msgs`). Skybox swap (s69): destroying Skybox nid 2
  and re-creating nid 2 in the same burst left every client that went through it with a black sky.
  Retail gives each level's Skybox a fresh net_id (`FUN_0045ccf0` → `FUN_0055b140`, id −1) and
  destroys the old level at lobby start; gs_stub now creates the new Skybox as nid 900, 901, … last,
  `MB_SKYBOX_GAP` (1 s) after the destroy.
- Match clock + win check (s69, `FUN_00493120`, server-only): Match(3) = SetPhase(3, 0), so the MCO
  timer is phase start − now (W+0x138 = W+0x130 + timer) and the HUD clock (`FUN_0044a290`) shows
  `FUN_00494a70` − elapsed = 900 s − elapsed in every mode. Timeout → the leader wins (CA carrier
  health, S&D team kills, CTF captures; a tie picks a random team). CA also ends on a carrier kill,
  CTF at 10 captures, S&D once the kill totals differ and one reaches `FUN_00493510` (1000 in this
  build, 70 in the shipped game; patch 7 bakes 70 — the HUD meter `FUN_004959e0` = team kills /
  that target). S&D scores with `scoring/default.json`
  (`FUN_0047c8f0`). gs_stub: `_match_clock_check` (`MB_MATCH_SECS`, 0 = off), `MB_SAD_KILL_LIMIT`;
  one gs_stub per region — CA :9090, S&D :9093, CTF :9092.
- Ship upgrades + store (s70, `upgrades.py`): the upgrade table is client-side (`FUN_008e1260` →
  10 × 0x84 at 0xa04390: stat bit, name, suffix `_ENG _BOOST _FUELTANK _FUELPUMP _SHIELD
  _SHIELDREGEN _MAG _MISSFUEL _TORPFUEL _Laserbeam`, UI icon). A ship's categories = spec
  `config.upgrades` (`FUN_004e9f10`, case-insensitive; `common` = bits 0x5F). Config float i =
  mult(bit) × spec (`FUN_00532c60`); mult = 1 + Σ bonus over owned levels (.data 0x9f9cd8 =
  .01 .02 .02 .03 .04). Owned = inventory `{ObjectName: SHIPUPGRADE_n, Annotation:
  <ship><suffix>_<n>}` (`FUN_007701e0`). Store wire: CreateCart_V2 `{Items:[{Name,Quantity,
  Annotation}],CatalogVersion}` → `{OrderId, Contents:[catalog items], PaymentOptions:[{Currency,
  ProviderName,Price}], VirtualCurrency}` (`FUN_00753350`; `Title2` is renamed `Title`, unknown
  providers are dropped) → InitiatePurchase `{OrderId,ProviderName,Currency}` → `{Purchase}`
  (`FUN_007543f0`) → CompletePurchase `{OrderId}` → `{VirtualCurrency, Items:[inventory items]}`
  (`FUN_00754af0`). Catalog item: ObjectName, DisplayName, ClassName, Description, DropDate,
  Expiration, VCAmount / Prices (`{currency: amount}`), IsFree, ValidUsageCount (`FUN_00726280`).
- Death: HP≤0 → Ship op1 (explosion, broadcast) + Player op3 (close hangar) +
  Player op0 after `RESPAWN_DELAY` (re-open ship-select).
- **Gotcha:** shot pools are split `Simulated` (client-only — server-spawning one
  **asserts/crashes the client**, e.g. machine-gun poolID 0) vs `networked`
  (rocket 20/21, torpedoes — safe). Tracers disabled for this reason.
- Retail rules decoded s74 (docs/sessions/RETAIL_RULES_2026-11-12.md): rocket trigger = Player msg
  type 7 → newest armed `useTrigger` shot blasts in place; any hit destroys a torpedo / missile,
  bullets pass through rockets (`ignoreBullets`); turrets take the nearest enemy Targetable (ships
  and shots); Player dirty 0x80 = bounty on head, 0x100 = bounties collected, 0x200 = has flag
  (the client slows a flag carrier itself); MCO op1 = any retail `!LOCnnnn:` event line + args
  (`repl_mco_toast`); level factories → `level_layout.RETAIL_RECIPES`.
- Open: damage balance, per-level carrier placement. See ROADMAP.

## 6. Key binary anchors (most-reused)

| Address / offset | What |
|---|---|
| `FUN_00734400` | replicator client dispatcher (msg-type switch) |
| `FUN_00533380` | Ship::Deserialize (runs for the local ship too: dirty 0x1 state, 0x80 health land on it) |
| `ship+0x3d8` / `+0x42c` / `+0x43c` / `+0x3dc` | health / maxHealth / regenRate / seconds since last damage (s58) |
| `FUN_00426ef0` (`FUN_00426f60`/`FUN_00426f40`) | health fraction = 0x3d8/0x42c (getters); feeds HUD damage bar, enemy HealthBar, low-health smoke |
| `FUN_00533fd0` | Ship::takeDamage (server; Damageable vtable 0x91e120 slot 2; `this`=ship+0x18) — `+0x3c0 -= dmg` → ship+0x3d8, death via `FUN_00534230` |
| `0x536cc5` | server dirty-mask builder: `snapshot+0x4c != ship+0x3d8` → dirty 0x80 |
| shipConfig `+0x88..+0x9c` | startingHealth · maxHealth · regenRate · regenDelay · heatCapacity · coolingFactor (loader `FUN_004e9f10`) |
| `0x533ab0` / `0x5339f0` | Ship clientProcessMessage / serverProcessMessage (vtable 0x91e13c slots 6/7) |
| `FUN_0052f840` | Ship bind/init (ECX=ship; builds cockpit, binds player+0x60) |
| `FUN_00531590` → `FUN_00531350` | per-ship tick → forward dead-reckon integrator |
| `ship+0xf8` | launch-state enum (see §3) |
| `ship+0x110` | is_local flag (= owner `+0x4a`) |
| `ship+0x294` | remote playback clock (seed gate @0x533845/0x533868) |
| `ship+0x428` | spec max speed (dead-reckon speed) |
| `world+0x10c` | the world's `vector<Team*>` (`FUN_00412320`). Player dirty 0x2 → `player+0x4c`, carrier create and turret faction all index it. (`world+0xf8` / `player+0x48` in older notes are **release mb.exe** offsets.) |
| RoidsWorld lists | ships `+0x1ac`, carriers `+0x1d4`, turrets `+0x1e8` (server world clear `FUN_004950c0`) |
| `FUN_004ef740` / `FUN_004c4a20` | ship-spec master preloader / content gate |
| `0x91cd7c` (.rdata) | client state-send period (MB_SEND_HZ patch target) |
| `FUN_0042f330` | DamageInfo wire parse |
| `FUN_00494ad0` | replication object factory (switch on objtype: 0 MCO·1 Player·2 Rock·3 Carrier·4 Ship·5 Shot·6 Turret·7 Flag·8 Skybox) |
| `0x925f6c` | `roids::Turret::vftable`; Deserialize = slot5 `FUN_0056a970`, ctor `FUN_0056a070`, server damage apply `FUN_0056ade0` |
| wire readers | `FUN_00411390` byte · `FUN_00411510` f32(LE) · `FUN_00411450` unsigned LEB128 varint |

### Turret create wire (obj_type 6, parse `FUN_0056a970`) — s47
`[1B dirty][f32×4 orient][1B type][1B faction]` (create block; read while fresh,
i.e. `turret+0xf0 == -1`) then dirty-gated: `&1` f32→+0xf8 · `&2` pos f32×3→+0x158
· `&4` orient f32×4→+0x10c · `&8` 1B→+0x170 · `&0x10` varint targetNid→+0x14c.
**Position is not in the create block** (ctor receives (0,0,0)) — it must come via
`dirty&0x02`. `type` indexes `speclib->turrets[faction]`; `faction` indexes the
team array `world+0x10c` (the same list the carrier's team_idx and Player dirty 0x2 use). Implemented
as `repl_create_turret()` in gs_stub.
**Turret health (s59)** = `turret+0xf8`, init from `turretSpec+4` = json `startingHealth`
(heavy 10000 / hangar 20000); replicated by **dirty `0x01` f32**; HUD bar under the
turret = `FUN_00427140` = 0xf8/spec+4. `repl_update_turret_health()` (sent on the spec
scale, gs_stub balance stays `TURRET_HP`).

### Carrier wire (obj_type 3, parse `FUN_0040fe10`) — s59
Create block `[1B dirty][zz team_idx][3f pos][4f orient]` (read while `carrier+0x9c == 0`),
then `dirty&1` → **zigzag INT** → `carrier+0xd4` = health (stored as float). Max =
hardcoded **30,000,000** (`0x8f73b8` → `carrierSpec+0xc4`; the json has no health).
HUD bar = `FUN_004270c0` = 0xd4/spec+0xc4. Ops (`clientProcessMessage FUN_0040ffe0`):
op0 = DamageInfo FX (same wire as ship op3), op1 = death explosion `FUN_00410890`.
gs_stub: `repl_update_carrier_health()`, `repl_carrier_damage()`, `repl_carrier_death()`;
CA damage model `_combat_hit_carrier`: torpedo path vs the **real collision mesh**
(`collision_mesh.py` parses `media/roids/ship_carrier_collision.papa`; client renders
every model at **2.0×** papa units; carriers at identity orientation), armed iff
time-to-hull ≥ spec `armingTime`, damage/detonation on an ETA timer (the client's
`[4][shotNid]` is lifetime-only, never a collision report). Turret AI uses the same
mesh for line-of-sight (`TURRET_LOS_MESH`).

## 6b. The debug build's in-process dev harness (s60 — boots to main menu; in-match untested)

`mb_debug.exe` links `roids::RoidsStandaloneGame` (ctor `FUN_0051fb00`, **zero callers**):
one process = a real `roids::RoidsServer` (+`ServerUI`) + 8 `RoidsClientShell` views over an
in-process fake UberNet (`StandaloneUberNetBackend`, no HTTP/TCP). `main` (`FUN_004d1e60`)
only ever builds `RoidsSteamClientGame`; there is **no argv mode** — `standalone-build` /
`standalone-server` are internal tags, and the only positional argv is the UberNet URL.
`tools/re/patch_standalone.py` rewrites the ctor call in `main` (@0x4d22fe) →
`mb_standalone.exe`; run with `./mb play --exe mb_standalone.exe` (stubs not needed). The manifest entry for
`/roids/standalone/catalog.json` must match the on-disk file (`tools/re/fix_manifest_entry.py`).
Keys: **F3..F9 = client views, F10 = server view** (keycodes F1=0x100; the banner text is
off by one). `FUN_00461070` is string-equals, not an init guard (s31 note was wrong).
Full map + catalog of other debug bits: `docs/sessions/STANDALONE_HARNESS_2026-09-10.md`.

## 7. Debugging workflow

- **winedbg in the SLR container**: `./tools/re/run_wdbg.sh tools/re/cmds_<x>.txt` — feeds a
  command script on stdin; this is the only way that works (plain wine doesn't).
  Probe scripts live in `tools/re/cmds_*.txt` (named by what they probe).
- **winedbg gotcha:** `x/1x` prints a dword MSB-first — decode floats as
  big-endian (`struct '>f'`); little-endian gives garbage.
- **Ghidra CLI** (`ghidra` ...): project `Moonbreakers`; switch binaries with
  `program open --program mb_debug.exe` (not set-current).
- Two local clients: `mb_clientb.exe` = byte-copy of `mb_server.exe` (dodges the
  launcher's `pkill -f $GAME_EXE` self-match).
- Game runs without Steam thanks to `steam_appid.txt` (208030) in the game dir.
- Shell gotchas: no foreground `sleep` in batches; bracket-trick pkill
  (`pkill -f '[u]bernet_stub'`) to avoid self-match.

## 8. Launcher + server manager (s71)

User-facing front ends over the same stubs; guide in `docs/LAUNCHER.md`.
- `launcher.py` (players) bakes `mb_launcher.exe` into the game dir with
  `patch_url_permanent.bake()` — the library form of the CLI, byte-identical output — for the
  chosen server. Marker `.mb_launcher.exe.baked.json` = URL + options + source/patcher sha256.
  Source = `mb_debug.exe.orig`, else `mb_debug.exe` (Steam build sha256 `ebcb5137…`); a wrong byte
  at any patch site raises `PatchError` and writes nothing. `mb_server.exe`/`mb_lan.exe` untouched.
- `server_manager.py` (host): `mblauncher.server.Supervisor` spawns ubernet_stub + one gs_stub per
  enabled mode with env from its settings (`build_specs`), restarts crashes, and records pids in
  `$MB_DATA_DIR/server_manager.pids.json` for stale cleanup.
- Discovery: gs_stub rewrites `$MB_DATA_DIR/status/gs_<port>.json` every 2 s (`MB_STATUS_FILE`,
  `0` = off); ubernet_stub serves them at `GET /launcher/info` (not logged) with `MB_SERVER_NAME`,
  `MB_SERVER_MOTD` and `client.sad_kills` (= `MB_SAD_KILL_LIMIT`, which the launcher bakes as
  patch 7). `MB_ENABLED_MODES` limits the regions ubernet_stub offers.
- Names: the ticket carries no persona, so before launching the launcher sends
  `POST /launcher/name {steam_id, name}` (Steam's `config/loginusers.vdf` MostRecent account, or its
  Settings override) → `record_steam_persona` (a manual rename wins). Player-DB backup to
  `<data>/backups/` on every Server Manager start.
- gs_stub's per-packet hex log is off since s71 (it wrote ~1 GB per server in 18 min);
  `MB_LOG_PACKETS=1` restores it for protocol work.
- Admin + monitoring API (s72, guide `docs/ADMIN_API.md`):
  - **Gateway:** ubernet_stub `/api/v1` (`admin_api.py`) is dispatched on exact paths ahead of the
    substring game routes and never header-logged. GETs are open; writes need `MB_ADMIN_TOKEN` or
    `<data>/admin.token`.
  - **Game servers:** each gs_stub serves a token-only control API on `127.0.0.1:GAMESERVER_PORT+1000`
    (`gs_admin.py`, `MB_CONTROL_PORT`). Its port is published as `control_port` in the status file,
    and the gateway proxies `/api/v1/modes/<ca|sad|ctf>/…` to it. Handlers get the live `__main__`
    module (importing gs_stub would load a second copy).
  - **Live config:** whitelisted module globals that gs_stub reads at call time. Boot-only ones apply
    through `/restart` (`os.execve`: same pid, `MB_CONFIG_OVERRIDES`, log appended).
  - **Front ends:** CLI `src/mbadmin.py`; Server Manager Players + Live match tabs.
- Match records (schema v3):
  - The row is opened at lobby → match (`_open_match_record`, with level and region `gs:<port>`) and
    closed by `_record_match` with `end_reason` win | timeout | admin | abandoned.
  - Leavers are kept (`extra.left_early`, no Cred, no W/L). An emptied server, an admin lobby or a
    restart records `abandoned`, and a crashed server's open rows are closed at boot.
  - `_declare_winner` latches once (`_winner_lock`).
