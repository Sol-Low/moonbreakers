# Notes audit — 2026-11-30

Older claims re-checked against `mb_debug.exe` (= the 6.4 MB build every client runs) in Ghidra.

## Wrong (fixed in code comments / ARCHITECTURE / ROADMAP)
| Old claim | Truth (debug build) | Where it came from |
|---|---|---|
| Player dirty 0x2 → `player+0x48` = carrier pointer `world+0xf8[idx]` | `player+0x4c` = `Team*` from the world's `vector<Team*>` at `world+0x10c` (`FUN_00479c50` → `FUN_00412320`). `player+0x48` is a bool (dirty 0x1). Players never hold a carrier. | May 2026 work on **release `mb.exe`** (e.g. "retail vtable[5]=FUN_00405bc0"); NEXT_SESSION.md:102 already said "remap world+0xf8 before patching", never done |
| Carrier team = `world+0xf8`, distinct from the turret's `world+0x10c` | Carrier create (`FUN_0040fe10`), turret faction (`FUN_0056a970`) and Player bit 0x2 all index the same `world+0x10c` list | same |
| "Carriers can't be destroyed under connected players" | Retail's lobby entry destroys every ship/carrier/turret (`FUN_004950c0`) and match start builds a new level with fresh nids; the client's carrier destroy (`FUN_004100e0` → `FUN_00410160`) unregisters cleanly | inferred from the wrong +0x48 claim |
| Replicator type 9 = heartbeat | Dispatcher `FUN_00734400` has types 0–4 only. The "9" was the 9-byte length of a type-0 time sync `[0][f32][f32]`; type 3 = destroy, type 4 = server-side shot lifetime | ARCHITECTURE §3 table |
| DamageInfo `idx2` unknown | instigator **team** index (`FUN_00412320`), −1 = none | ARCHITECTURE §3 |

Still in older session docs (left as history, don't trust their offsets): LAUNCH_2026-06-02
(`player+0x48` launch gate), NEXT_SESSION, ROUTE_B*, SELFHOST, GAMEMODES_2026-06-17 (`world+0xf8`).
Rule: an offset from a pre-June session doc is release-build unless it says otherwise.

## Confirmed
- Retail carrier table (factories `FUN_0045ce80` broken-moon, `FUN_0045f6e0` rock-field,
  `FUN_0045fb20` broadsides; picked by key in `FUN_0045ccf0`): positions and yaws as in
  RETAIL_RULES §6, read from the pushed constants; each call passes an explicit team index (first =
  team 0 = gov). Yaw = constant × a startup-set global (deg→rad).
- Rock-field's medium batch yaw −75 is really radians (no ×deg→rad) — RETAIL_RULES right.
- `FUN_0045f980` (a ring + carriers at (0, ±4000)) has no callers: unused test layout.
- Carrier wire (create block while `+0x9c == 0`, dirty 1 zigzag → `+0xd4`; ops 0 FX / 1 death),
  turret wire offsets, Ship dirty 0x1 → `+0xf8` / 0x80 → `+0x3d8`, object factory types 0–8,
  Player dirty 0x8/0x20/0x40/0x80 bounty/0x100 collected/0x200 has-flag, HUD bar getters,
  DamageInfo field order.
- RoidsWorld lists: ships `+0x1ac`, carriers `+0x1d4`, turrets `+0x1e8`.

## Not re-checked
GUI-proven behaviour (flag attach, op0/op3 flows, health wires) — the game confirmed those.
