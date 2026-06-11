# HUD health bar — investigation (s46, WIP) — 2026-06-10

**Status: OPEN.** Tried a binary patch, hit the wrong field, reverted. This file has the
hard-won facts so the next attempt doesn't repeat the offset mistakes.

## Goal
The victim's HUD "health bar" never moves when they take damage. Make it reflect the
server-authoritative HP (gs_stub owns HP).

## What the bar actually is
- 12 discrete images selected by a health fraction. Format string (constructed at runtime,
  reached via the manifest/registry — no direct pointer xref):
  **`"hud_dashboard_damage_%0%.png"`** @ VA 0x9153db (`%0%` = the engine's index placeholder).
  Confirmed in the asset manifest: `hud_dashboard_damage_1.png … _12.png`.
- So it's a **data-bound** element, not a code-drawn meter — the engine fills `%0%` from a
  bound value that comes from ship health.

## Why it's stuck (root cause)
Health is **never replicated to the client as a number**. The authoritative HP lives only
in gs_stub (Python). The op3 damage message client handler `FUN_00534ca0` is **FX-only**
(hit sparks + floating damage-number markers via `FUN_004200a0`); it does **not** write any
health field. No Ship::Deserialize dirty bit carries health, and it's not in the state
stream. So on a pure client the health field is set once at spawn and never changes → bar
frozen full. This is the same class of gap as the projectile-collision finding
(COLLISION_2026-06-10.md): the real server wrote these fields in-process; there's no wire.

## THE OFFSET TRAP (this burned two build attempts — read carefully)
Multiple ship objects + multiple base pointers make `+0xNNN` ambiguous:
- **`ship_base + 0x3d8` = AFTERBURNER FUEL** (winedbg `cmds_fuel.txt`; also Ship::Deserialize
  dirty 0x80). NOT health.
- **`ship_base + 0x74` = the damage-responsive HEALTH** (winedbg `cmds_healthwatch3.txt`,
  observed = 500.0 = `0x43fa0000`, watched changing while ramming an asteroid + firing a
  torpedo). This is the strongest empirical lead for "health that responds to damage".
- `ship_base + 0x3c0` was an earlier guess for `mHealth` (COMBAT_2026-06-08.md) — writing it
  did NOT move the bar, so the dashboard does NOT read it.
- In `FUN_00534ca0`, `this` (= `[EBP-0x10]`) is the **Damageable subobject = ship+0x18** (the
  `SUB ECX,0x18` before the is-local call recovers the ship base; the call site in
  `FUN_00533ab0` sets ECX = `[EBP-0x10]+0x18` before invoking the vtable+0xc handler). So a
  naive `[this+0x3c0]` write = `ship+0x18+0x3c0` = **ship+0x3d8 = afterburner fuel**. That is
  exactly what the reverted patch did → one −22 hit "cratered the bar" because it was
  draining the small afterburner tank, and the visible "bar" was the AB gauge, not health.

## Second problem even with the right field
`FUN_00534ca0` is the **shared** Damageable-FX vtable slot (single DATA xref = the ship
vtable @0x91e12c; all calls indirect). It fires for client-LOCAL damage (e.g. collisions)
too, which the server never adjudicates. So ANY `mHealth -= dmg` there desyncs the bar from
the authoritative HP (observed: server HP 3955/4000 while the AB "bar" read ~2/12). The bar
must be driven from the **network-only** path so only gs_stub op3 moves it.

## DamageInfo layout (confirmed, for whatever patch comes next)
Built by `FUN_0042f2d0`; parsed by `FUN_0042f330` (op3 wire = repl_damage):
`DamageInfo+0` = **damage** (f32), `+8` = impact vec3, others = ids. So the per-hit damage is
`*(float*)DamageInfo`.

## Plan for next attempt
1. **winedbg watchpoint** to pin the exact field the dashboard `%0%` index reads AND its
   scale/max (is it `ship+0x74`? a 0–1 fraction? 0–500?). Don't patch until this is certain.
2. Drive it **server-authoritatively**: patch the **network op3 path** (`FUN_00533ab0`
   clientProcessMessage type-3 branch), not the shared FX handler, so local collisions don't
   touch it. Bonus: gs_stub broadcasts op3 to other clients on the victim's *remote* ship, so
   subtracting there also updates the **enemy-ship health indicator** (a separate ask).
3. Prefer **absolute set** over subtract if the field is a fraction (immune to drift /
   double-calls / the client's local regen, which was observed refilling the value).
4. Cave budget: the only safe .text cave is the URL-cave leftover (~21 B); the two 26 B
   zero-runs at 0x85250c/0x85252c are a DATA table (00/01 bytes), NOT padding — do not use.
   A network-path subtract needs ~23 B → either tighten the URL cave by a couple bytes or add
   a PE section. Also: client-local **health regen** runs and refills the field, so a pure
   subtract drifts from server HP over time → another reason to prefer absolute set.

## Smoke VFX
Low-health smoke is **client-side only** (doesn't replicate to the other player). Replicating
it will need the same remote-state approach as the gun-fire relay (s44) — deferred.

---
## Side note: LAN/VPN play (this session)
Remote client logged in (UberNet :8080) but couldn't join the game server. Cause: the
matchmake response advertised `ServerHostname` = **127.0.0.1** (the default when
`MB_SERVER_IP` is unset), so the remote client dialed *itself* on :9090. Fix: start the
backend with **`./run_server.sh --lan`** (sets `MB_SERVER_IP` to this box's IP, advertised in
the matchmake response). Worked over a VPN that bridges the local subnet (friend reached the
host at its LAN IP 192.168.86.25, same IP they used to log in). Cross-internet (non-bridged)
play is untested — would also need :9090 + :9091 reachable (firewall) and the advertised IP
to be the one the remote actually routes to. `ip route get 1.1.1.1` auto-detect returns the
internet-facing source IP, which is NOT necessarily the VPN IP — set `MB_SERVER_IP` explicitly
for non-bridged VPNs.
