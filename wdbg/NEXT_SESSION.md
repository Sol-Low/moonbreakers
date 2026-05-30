# Moon Breakers — handoff (2026-05-30)

## ✅ DONE THIS SESSION — UberNet auth blocker SOLVED (permanent, no winedbg)

`standalone-build` now completes the full UberNet login against the stub,
reaches the main menu, and matchmakes into gs_stub — with a **plain launch**.

**Root cause:** standalone-build reuses the argv keyword `"standalone-build"`
as the UberNet base URL → curl gets `standalone-build/GC/Authenticate_v2`
(no scheme/host) → `Could not resolve host: (nil)`. The base-URL `std::string`
lives at **service+0x14**.

**Fix:** `wdbg/patch_url_permanent.py` — code-cave detour at the auth-request
builder (`0x4d456f`) overwrites the existing heap buffer in place with
`http://localhost:8080/` and sets size=22. In-place overwrite (NOT a `.data`
cave repoint, which trips the debug-CRT `_CrtIsValidHeapPointer` assert) keeps
`_Ptr` a valid heap pointer. Auth = request #1 and `service+0x14` is the
persistent service URL → fixes every later request.

## ▶ HOW TO RUN (clean, no winedbg)
```
python3 wdbg/patch_gameplay.py        # patches mb_server.exe (URL + crash-skips)
python3 ubernet_stub.py &             # :8080 + :9091
python3 gs_stub.py &                  # :9090
# then, from the gamedir:
PROTON_VERSION=GE-Proton10-34 protontricks-launch --appid 208030 --no-term \
  --cwd-app "<gamedir>/mb_server.exe" standalone-build
```
- `mb_debug.exe.orig` stays CLEAN; patch scripts reset from it then patch.
- `patch_url_permanent.py` = URL fix only. `patch_gameplay.py` = URL + match-entry
  crash-skips (cumulative).
- Iterate WITHOUT winedbg: the game's own crash handler prints
  `uncaught SEH exception at 0xADDR` to stdout (logs/game_perm.log) + a dialog.

## ⏸ WHERE WE STOPPED — stable but BLACK match (content/viewpoint, NOT crashes)
gs_stub sends: okay → MCO → Skybox(starcube3) → Player → MCO state=Match →
Player local-assign(op0). That engages HumanUI but triggered a crash cascade;
neutering two functions cleared it:
- `FUN_004770b0` (ambient sound, null `this+0x4c`) → RET no-op (file 0x764b0).
- `FUN_0041f3c0` (HUD draw, null collection) → RET 8 (file 0x1e7c0).

**Result: NO crashes, match runs + renders, but BLACK (empty).** Remaining work
is purely content/viewpoint:
1. **Skybox** created but not shown — likely not bound as the world's ACTIVE
   skybox (real level factory sets `world->skybox`). Find how the world selects
   its skybox vs. our replicated Skybox object.
2. **No 3D objects** — need correct `Deserialize` formats for Rock (type 2,
   asteroid) / Carrier (type 3). Not yet decoded; wrong format = crash.
3. **No viewpoint (linchpin)** — no local-player **ship** → camera has no
   viewpoint (black even with content). Ship deploy = Player sub-msg opcode 2
   (`FUN_00412a70`); needs player+0x46 (set by op0) && player+0x64, format TBD.

**Strategic note:** this is the deep match-population grind the older notes
flagged. A **real server / second real client** would generate correct objects
AND a viewpoint natively — likely the cleaner route now that the engine is
proven to run a stable match. Full detail in Claude memory `project_moonbreakers.md`.

## Key addresses (debug build = mb_server.exe; VA↔file(.text)=VA−0x400c00)
- Auth req builder: `FUN_004d44b0`; base = `service+0x14` (combiner reads service+0x10).
- URL detour site: `0x4d456f` (file 0xd396f). Exec cave: VA `0x8f27a1` (file 0x4f1ba1).
- Player client sub-handler (retail mb.exe `FUN_0042ffc0`): op0=local+HumanUI[0x30],
  op2=spawn ship.
