# Moon Breakers RE — tooling notes (how to work fast + prompt-free)

Distilled from the 2026-06-01 session, where churn came from approval prompts,
wrong-binary decompiles, and dead query forms. Apply these to avoid re-paying.

## 0. Avoid approval prompts during STATIC analysis (the big one)
The user is happy to approve game launches / kills, but NOT a stream of analysis
prompts. Prompts were self-inflicted:
- **No `cd X; …` prefixes and no compound `;`/`&&` chains.** A command starting
  with `cd` does NOT match the `Bash(ghidra *)` allow (it starts with `cd`), so it
  always prompts — and `cd` in a compound triggers its own prompt. The Bash tool's
  working dir PERSISTS between calls; rely on it or use absolute paths. Run ONE
  bare command per call.
- **Don't pipe ghidra into `python3 -c "…"`.** The pipe defeats the allow AND
  `python3`/`$( )`/bracket-tricks look like "obfuscation" → prompt. ghidra's native
  output is fine to read directly (JSON with escaped \n; readable).
- **Use the Read / Grep / Glob TOOLS, not `cat`/`grep`/`head`/`tail`/`find` in
  Bash.** Tools don't prompt and are cleaner. Only shell out when no tool fits.
- Allowlisted read-only Bash (in ~/.claude/settings.json): `ghidra *`, `git
  status/log/diff/show/branch/rev-parse`, `ss`, `pgrep`, `ls`. These run prompt-free
  bare. Anything else (pkill, python, git commit/checkout, launches) will prompt —
  that's fine, those are rare / user-present moments.

## 1. ghidra-cli (defaults are set: project=Moonbreakers, program=mb_debug.exe)
- `default_program` is now **mb_debug.exe** (the RUNNING binary). So bare
  `ghidra decompile FUN_xxxx` targets the debug build. Set once via
  `ghidra config set default_program mb_debug.exe`.
- ⚠ `mb_debug.exe` = the running game (debug, 47389 fns). `mb.exe` = retail (logic
  reference only). For RUNTIME crash addrs / live debugging use mb_debug.exe; for
  build-independent LOGIC either works. Don't mix (cost churn 2026-06-01).
  Retail call: `ghidra decompile FUN_x --program mb.exe`.
- Useful bare forms (no --project/--program needed now):
  - `ghidra decompile FUN_xxxx`            (JSON w/ "code" field)
  - `ghidra disasm 0xADDR -n 30`
  - `ghidra function get 0xADDR`
  - `ghidra function xrefs FUN_xxxx`        (incoming refs)
  - `ghidra find string "Text"`             (ASCII matches; gives addr)
- ★ DEAD query forms (return empty / don't work — don't retry):
  - `ghidra strings list --filter "name ~ 'x'"` MISSES wide (L"…") strings and
    some ASCII. Use `ghidra find string "x"` instead.
  - `ghidra x-ref to 0xSTRINGADDR` / `ghidra strings refs "x"` → empty (data xrefs
    not indexed). To find who references a string, search for the pointer BYTES
    (`ghidra find bytes <le-addr>`) or anchor via a function you already have.
  - `ghidra function list --filter "address >= 0x.. AND .."` → not supported.

## 2. winedbg (wdbg/run_wdbg.sh — needs gs_stub+ubernet up; user drives GUI)
- `./wdbg/run_wdbg.sh wdbg/<cmds>.txt > logs/<x>.log 2>&1 &` then Monitor the log.
- ★ `x` examine syntax: `x/Nx ADDR` (count + SINGLE format letter). NO size letter:
  `x/40xw` FAILS ("No symbols found for w"); use `x/40x`. `x/s ADDR` for strings.
- Expressions work: `x/8x $ecx`, `x/40x *(int*)($esp+4)`, `set *(int*)(A)=V`,
  `set *(int*)(*(int*)($ecx+4)+N)=V`, arithmetic `$esp+8`, `bt`, `cont`, `quit`.
- At a bp BEFORE prologue: ECX = `this` (thiscall); [ESP]=ret, [ESP+4]=arg1, …
- bt may COLLAPSE frames (no frame ptr) — a missing frame ≠ not called.
- Reusable probes: cmds_flightview.txt (bp+dump fn args/obj/bt), cmds_specmap.txt
  (dump a thiscall container+key), cmds_srvprobe.txt (multi-bp socket probe).
  Copy + edit one of these rather than writing from scratch.

## 3. Workflow principle — decisive tool FIRST
Each game test costs a USER GUI round-trip (Play→Ready, minutes). When a wrong
guess costs a round-trip, do the DECISIVE observation up front (winedbg dump at the
crash / instrument) instead of guess→patch→relaunch cycles. 2026-06-01: ~4 guess
cycles all hit the same 0x52f8dc; one winedbg dump gave the root cause. Also BATCH
multiple breakpoints/dumps into ONE winedbg run so one round-trip yields many
data points.

## 4. Shell gotchas (see memory feedback_shell_gotchas)
- Foreground `sleep` → exit 144, cancels a parallel batch. Use Monitor / bg.
- `pkill -f gs_stub.py` self-matches its wrapper; the bracket trick `[g]s_stub`
  OVER-matches (kills a Monitor tailing gs_stub_run.log). Use `pkill -f
  "gs_stub\.py$"` (anchored). (pkill prompts anyway — fine.)
