# CLAUDE.md — session orientation

RE project: revive delisted game Moon Breakers (Steam 208030) for LAN play.
Python stubs replace the dead backend; client binary is patched. 2-machine MP
works: three game modes, turrets, accounts + Cred, launcher and admin API.
**This file is stable orientation — what's next lives in `ROADMAP.md`;
what's-true-now tech detail lives in `docs/ARCHITECTURE.md` (read it before
touching protocol/binary work).**

## Read order (token-cheap → deep)
1. `docs/ARCHITECTURE.md` — canonical: stack, wire protocol, patches, binary
   anchors, debug workflow. Almost always sufficient.
2. `ROADMAP.md` — what works / what's next per track.
3. `docs/sessions/<topic>.md` — dated discovery logs; only when you need the
   how/why behind a conclusion (may contain superseded hypotheses).
Avoid re-deriving from `src/gs_stub.py` wholesale (5.4k lines) — its config flags
are grouped under `# ──` banners; grep those first. Game rules that need no
socket live in small pure modules next to it (`match_stats`, `weapon_damage`,
`secondary_sim`, `turret_ballistics`, `lobby_vote`, `level_layout`, `upgrades`),
each with a `tests/test_<module>.py`. Numbers come from the game's own spec
JSONs (`media/roids/specs/`) wherever one exists — check there before tuning.

## Run / test
```sh
./run_server.sh            # stubs up (--bg, --kill, --status); logs: gs_stub.log, ubernet_stub.log
python3 -m unittest discover -s tests -t .   # every pure module + player DB + HTTP/admin flows, no GUI
python3 src/mbdata.py players  # inspect the player DB (rename/grant/claim/backup/export)
python3 src/mbadmin.py status  # live admin/monitoring API: state ca, match ca end, dummies, config (docs/ADMIN_API.md)
./run_game.sh              # client via protontricks (--bg → logs/game.log)
./run_game.sh --exe mb_clientb.exe   # 2nd local client (byte-copy dodges pkill self-match)
./wdbg/run_wdbg.sh wdbg/cmds_<x>.txt # winedbg inside the Proton container (ONLY working way)
python3 wdbg/patch_url_permanent.py  # rebuild mb_server.exe from .orig
./build_lan_client.sh [ip]           # bake LAN IP → mb_lan.exe
python3 src/launcher.py [--play ADDR --dry-run]  # player launcher GUI (docs/LAUNCHER.md)
python3 src/server_manager.py [--headless]       # host GUI / dedicated box: supervises the stubs
```
- Testing needs the GUI/hardware → the **user** runs the game and reports;
  don't expect to validate visually yourself. Restart gs_stub after edits
  (run_in_background; never foreground `sleep`).
- Ghidra CLI: project `Moonbreakers`; switch binaries with
  `ghidra program open --program mb_debug.exe` (not set-current).

## Hard-won invariants (do not re-litigate)
- Both exe modes are pure UberNet **clients**; there is no hidden native server.
  gs_stub IS the server. (Self-host disproven: `docs/sessions/SELFHOST_2026-05-31.md`.)
- Client never simulates authority: health, hits, death, respawn = server sends
  the wire (Ship op3/op1, Player op3/op0). HUD follows server messages. The health
  VALUE rides Ship UPDATE dirty 0x80 → `ship+0x3d8` (s58); op3 is FX only.
- UPDATE wire has **no objtype byte**; CREATE does. Create interp scalar must be
  **−1.0** or remote clocks seed wrong (frozen-rotation bug, s38).
- The 60 Hz server upsampler is REQUIRED (client dead-reckons forward-only
  between samples). Don't "simplify" it away.
- Server-spawning a `Simulated`-type shot (e.g. machine-gun pool 0) **crashes
  clients** (isServer assert). Only `networked` shot specs are safe.
- Don't revert binary patches (incl. the 0x47e705 Wine NOP).

## Gotchas
- winedbg `x/1x` prints dwords MSB-first → decode floats big-endian (`'>f'`).
- pkill: bracket-trick (`pkill -f '[g]s_stub'`) to avoid self-match.
- Only `Bash(ghidra *)` is pre-approved; avoid pipelines that trigger prompts.
- Game binaries never committed (copyright) — transfer via scp.
- VA→file: `.text` −0x400c00, `.rdata` −0x401400.
