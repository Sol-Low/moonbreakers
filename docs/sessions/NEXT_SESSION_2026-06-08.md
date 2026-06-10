# ✅✅✅ RESOLVED s38 (2026-06-08) — this freeze is FIXED. Doc kept for the method trail only.
#
# ROOT CAUSE: clock-domain mismatch. The CREATE packet's movement-block interp scalar = 0.0
# seeded the remote playback clock ship+0x294 into the wrong domain (0.0 + client wall-clock);
# it then free-ran ~0.47s AHEAD of the sender-off3 sample stream (winedbg clockwatch bp
# 0x533845: HIT3 clock=10.60 vs sample_t=10.13) -> no future sample -> forward dead-reckon
# = frozen rotation / "extremely delayed". FIX (gs_stub, no patch): create interp 0.0 -> -1.0
# so the first real update re-seeds the clock in-domain. + MP_INTERP_BUFFER=0.12. LAN-verified.
# The winedbg-on-client plan below WORKED — see wdbg/cmds_bindwatch.txt + cmds_clockwatch.txt
# and project memory s38. winedbg x/1x prints dword MSB-first -> decode floats big-endian.
# ----------------------------------------------------------------------------------------
# (historical) NEXT SESSION — remote-ship sync freeze (start here)

## One-line status
Remote ships intermittently freeze: **rotation static + position drifts forward, occasional snap.**
Fully localized to the **CLIENT consume path**. Server is provably correct. Next tool = **winedbg on a client**.

## The bug, precisely
- Server `[emit]` telemetry shows it relays BOTH ships' rotation+position correctly EVERY run
  (e.g. failing run: P2 emit 0.5–1.9°/emit, inbound 2.4–12.3°/samp) — yet the user sees no
  rotation and wrong position on both sides. So the client RECEIVES correct updates and does
  not apply them.
- The remote ship OBJECT exists on the client (it renders + dead-reckons forward), so its
  CREATE landed. But its playback clock `ship+0x294` never seeds positive, so the engine
  keeps dead-reckoning forward (drift) and never consumes our samples (frozen rotation).
- **Intermittent**: the exact same setup worked at 14:31 on 2026-06-07, fails after. Confirmed
  by `git diff HEAD gs_stub.py` — current gs_stub is functionally identical to the committed
  hardware-verified s35 (`bfff3a6`); only diffs are carrier pos / telemetry / diagnostics / ids.

## Ruled out THIS session (do NOT re-investigate — evidence in project memory s36/s37/s37b/s37c)
- ❌ self-sim / `+0x4a`: replication factory `FUN_00494ad0` case1 → Player ctor `FUN_004765e0`
     which ZEROES `+0x4a` → remote ships interpolate, not self-sim. (`MP_REMOTE_SHIP_OWNERLESS`
     makes the ship INVISIBLE — not viable. Patch 2 is redundant but harmless.)
- ❌ timestamp "crawl" (ts0=off3 vs ts0=INTERP_LAG): no change.
- ❌ TCP buffer bloat from 60Hz emit.
- ❌ client send rate (`MB_SEND_HZ`): failed identically at 15Hz and 60Hz. Patch 4 exonerated.
- ❌ net_id size/routing: small ids (rship=11/13) — no change.

## DO FIRST next session: winedbg on a CLIENT during a frozen run
Infra: `wdbg/run_wdbg.sh` (container path; plain wine `run_game.sh --debug` does NOT work).
Goal: see why `ship+0x294` of a remote ship never seeds.

Key addresses / constants (module base 0x400000, program `mb_debug.exe`):
- `FUN_00533380` Ship::Deserialize (type-1 apply). 0x7e block reads interp float (local_190),
  applies pos/orient, then commits: `ship+0x294 >= _DAT_008f7410(0.0)` ? queue `FUN_00538190`
  : seed `FUN_00536580`.
- `FUN_00531590` per-ship tick: playback gate `0.0 <= ship+0x294`; consume loop
  `while sample.time <= target: FUN_00536580; FUN_005380e0`; else dead-reckon `FUN_00531350`.
- `FUN_00536580` = consume/seed (raw field copy). `FUN_0052f840` = bind: sets
  `ship+0x110 = is_local_player(owner)` and `ship+0x294 = _DAT_008f9830 (= -1.0)`.
- Constants: `_DAT_008f9830 = 0xbf800000 = -1.0` (ship+0x294 init); `_DAT_008f7410 = 0.0`.

Breakpoints to set (on a client, while a remote ship is frozen):
1. `FUN_00533380` (0x533380) — does it fire for the remote ship's net_id when we send
   `[1][rship][dirty=0x170][...]`? (Confirms our UPDATES reach the ship's Deserialize.)
   - If NOT firing → update routing/dispatch problem (replicator not finding the obj for update).
2. The commit branch inside FUN_00533380 — does it hit seed `FUN_00536580` or queue
   `FUN_00538190`? Inspect `ship+0x294` (expect -1.0 → should take SEED on first update).
3. If seed fires, read `ship+0x294` after — is it set positive? Then check FUN_00531590
   playback gate / consume loop for that ship.
4. Also dump `ship+0x110` (should be 0 = remote/interpolate) to double-confirm self-sim is out.

Compare a WORKING run vs FROZEN run (the bug is intermittent) — the divergence point is the answer.

## Current gs_stub state (s35-equivalent + test leftovers)
upsampler 60Hz ON, INTERP_DELAY=0.15, INTERP_LAG=0.05, off3 anchor (ts0=st["interp"]),
MP_POS_FIELD="interp", owned ships, carriers 1000 apart, remote ids small (10/12,11/13),
MP_TELEMETRY=True (rot metric fixed/normalized), MP_DIAG=False.
To restore exact committed s35: `git checkout gs_stub.py` (reverts carriers/telemetry/ids/diag).
Run backend: `./run_server.sh --lan --bg` (LAN) — open ufw 8080/9090/9091.

## Open meta-question
Is "14:31 worked" reproducible at all, or was it a lucky/limited run? winedbg on a good vs
bad run answers it — and tells us whether the fix is deterministic init or a timing/race.
