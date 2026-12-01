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
   Offsets in pre-June-2026 session docs are often **release `mb.exe`** ones, not the debug
   build the clients run (`docs/sessions/NOTES_AUDIT_2026-11-30.md`).
Avoid re-deriving from `src/gs_stub.py` wholesale (5.4k lines) — its config flags
are grouped under `# ──` banners; grep those first. Game rules that need no
socket live in small pure modules next to it (`match_stats`, `weapon_damage`,
`secondary_sim`, `turret_ballistics`, `lobby_vote`, `level_layout`, `upgrades`),
each with a `tests/test_<module>.py`. Numbers come from the game's own spec
JSONs (`media/roids/specs/`) wherever one exists — check there before tuning.

## Run / test
```sh
./mb host --bg             # backend up in the background (./mb stop; log: <data>/logs/host.log)
./mb status                # = mb admin status; ./mb admin state ca, match ca end, say, config (docs/ADMIN_API.md)
./mb play                  # client for the launcher's last server, no window (--dry-run shows the plan)
./mb play --client 2       # 2nd local client (own exe copy mb_launcher_2.exe)
./mb / ./mb host           # one window (gui_shell): PLAY / HOST / ADMIN sidebar
python3 -m unittest discover -s tests -t .   # every pure module + player DB + HTTP/admin flows, no GUI
python3 src/mbdata.py players  # inspect the player DB (rename/grant/claim/backup/export)
./tools/re/run_wdbg.sh tools/re/cmds_<x>.txt   # winedbg inside the Proton container (ONLY working way)
```
- Stub logs: `gs_stub.log` (CA), `gs_stub_ctf.log`, `gs_stub_sad.log`, `ubernet_stub.log` in the
  data folder `~/.local/share/moonbreakers` (src/mbpaths.py; server manager `data_dir` overrides). Restart one mode: `./mb admin restart ctf`.
- Game logs: `~/.config/moonbreakers/logs/game*.log`.
- Testing needs the GUI/hardware → the **user** runs the game and reports;
  don't expect to validate visually yourself. Restart gs_stub after edits
  (`./mb admin restart <mode>`; never foreground `sleep`).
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
