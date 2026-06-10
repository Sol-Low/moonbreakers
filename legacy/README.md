# Legacy / superseded tools

Kept for archaeology; nothing here is part of the current workflow. Paths inside
these scripts may be stale (they were written when they lived in the repo root).

| File | Was | Superseded by |
|------|-----|---------------|
| `mb_direct_run.sh`, `mb_seh_run.sh` | early direct-wine launchers | `run_game.sh` (protontricks) |
| `mb_wdbg.sh` + `mb_wdbg_*.txt` | early winedbg launcher (plain wine — doesn't work) | `wdbg/run_wdbg.sh` (in-container) |
| `run_selfhost.sh` | self-host experiment launcher | hypothesis disproven (`docs/sessions/SELFHOST_2026-05-31.md`) |
| `patch2.py`, `patch_mbdebug.py`, `patch_url.py` | early patch attempts | `wdbg/patch_url_permanent.py` |
| `scan_service.py` | live process memory scanner (URL hunt) | URL patch made it moot |
| `gs_probe.py` | first :9090 protocol probe | `gs_stub.py` |
