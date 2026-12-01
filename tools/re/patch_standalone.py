#!/usr/bin/env python3
"""Build mb_standalone.exe: the DEBUG BUILD'S IN-PROCESS SERVER+CLIENTS HARNESS.

The debug binary links a complete dev harness that the shipped main() never
constructs (s60, 2026-09-10 — see docs/sessions/STANDALONE_HARNESS_2026-09-10.md):

  roids::RoidsStandaloneGame  (ctor FUN_0051fb00, ZERO callers in the binary)
     setup()            FUN_0051fe70  -> RoidsGame::setup + loadPackage("roids_standalone")
     onPackageLoaded()  FUN_0051ff10  -> on "roids_standalone": builds the in-process
                                         StandaloneUberNetBackend (fake UberNet, no HTTP),
                                         loads /roids/standalone/catalog.json, tags the
                                         service "standalone-build"/"standalone-server"
     ready callback     FUN_005205c0  -> FUN_00520660: 1x roids::RoidsServerShell (a REAL
                                         roids::RoidsServer, vtable 0x908d08, + ServerUI)
                                         and 8x RoidsStandaloneShell client views named
                                         "<prefix>-F<n>" (mClientShells[8], MAX_CLIENTS)
     onEvent()          FUN_005207c0  -> key 0x102..0x108 (F3..F9) = client view 0..6,
                                         key 0x109 (F10) = server view   [keycodes.cpp:
                                         F1=0x100]. The banner text says F1/F2-F9 — it is
                                         off by one vs the code.

main() (FUN_004d1e60) only ever does  new(0x258) RoidsSteamClientGame(app, 1, url, ...).
"standalone-build"/"standalone-server" are NOT argv modes: they are internal tags, and
the only positional argv is the UberNet URL (that is why passing them as argv just
became a bogus URL in the s31 self-host test). The harness is reachable ONLY by patch.

Patch (one site, in place, no cave):
  main @0x4d22fe..0x4d2353 (86 B) originally builds the client ctor's 9 dword args and
  calls FUN_004d2d10 (RET 0x24). We replace it with the 7-dword-arg call
      RoidsStandaloneGame::RoidsStandaloneGame(app, viewPrefix, clientStr, serverDir)
  = FUN_0051fb00 (thiscall, RET 0x1c; this = the 0x258 alloc, which is >= the 0x234
  the harness object needs). Strings are the engine's {begin,end} views (FUN_004052b0)
  pointing at literals stored in the leftover bytes of the same site. After the call
  we JMP to 0x4d2354 where main stores EAX (game*) and continues unchanged — the three
  post-ctor setters it calls (+0xe1/+0xe3/+0xe4) are RoidsGame base fields.
  Sizes: the site is 0x56 B; code is 49 B; literals fit in the remaining 37 B.

  ctor arg -> member -> use:
    viewPrefix -> game+0x178 -> "%s-F%d" names of the 8 client views (= fake-UberNet
                               user names via StandaloneUberNetConnector)
    clientStr  -> game+0x198 -> each RoidsStandaloneShell -> RoidsClientShell+0x7c ->
                               looked up in a std::map at shell+0x2c (FUN_005b0940),
                               result stored at shell+0x18 (miss = NULL). Semantics
                               not pinned down yet; default "" (MB_SA_CLIENT to override).
    serverDir  -> game+0x1b8 -> RoidsServerShell+0x5c -> roids::RoidsServer+0x48 =
                               OUTPUT DIRECTORY: at match end it writes
                               <dir>+<literal 0x9085d4> and <dir>+"/replay.mb-replay"
                               (FUN_0048dff0). Default "." (MB_SA_SERVERDIR).

Input defaults to mb_server.exe so every permanent patch (send-rate, launch throw,
Wine NOP...) carries over; the UberNet URL patch is simply never reached (no HTTP).
Usage:
  python3 tools/re/patch_standalone.py                      # mb_server.exe -> mb_standalone.exe
  MB_SA_PREFIX=dev MB_SA_SERVERDIR=. python3 tools/re/patch_standalone.py
  MB_SA_IN=mb_debug.exe.orig MB_SA_OUT=mb_sa_clean.exe python3 tools/re/patch_standalone.py
Run:  protontricks-launch --appid 208030 --cwd-app <game>/mb_standalone.exe standalone-build   (stubs not needed)
"""
import os, shutil, struct, sys

GD  = os.environ.get("MB_GAMEDIR") or os.path.expanduser("~/.local/share/Steam/steamapps/common/Moon Breakers")
IN  = os.path.join(GD, os.environ.get("MB_SA_IN",  "mb_server.exe"))
OUT = os.path.join(GD, os.environ.get("MB_SA_OUT", "mb_standalone.exe"))

PREFIX    = os.environ.get("MB_SA_PREFIX",    "dev")   # client view name prefix
CLIENTSTR = os.environ.get("MB_SA_CLIENT",    "")      # RoidsClientShell+0x7c map key
SERVERDIR = os.environ.get("MB_SA_SERVERDIR", ".")     # RoidsServer output dir

TXT_BASE = 0x400c00                  # .text: file = VA - TXT_BASE
def f(va): return va - TXT_BASE

SITE_VA   = 0x4d22fe                 # first byte we overwrite (SUB ESP,8 of the url temp)
RESUME_VA = 0x4d2354                 # MOV [EBP-0x13c],EAX ; original continues here
SITE_LEN  = RESUME_VA - SITE_VA      # 0x56 = 86 bytes
CTOR_VA   = 0x0051fb00               # roids::RoidsStandaloneGame::RoidsStandaloneGame

# The exact original bytes of the site (so we refuse to patch anything unexpected).
SITE_OLD = bytes.fromhex(
    "83ec08" "8bcc" "89a5f8feffff" "8b1580789200" "52" "e89b2ff3ff"      # url temp string
    "8b85ecfeffff" "50" "8b8de8feffff" "51" "8d8d5cffffff" "e862670000"  # FUN_004d8a90
    "50" "83ec08" "8bcc" "89a5e4feffff" "8d559c" "52" "e8cd2ff3ff"      # copy local_68
    "6a01" "8b4508" "50" "8b8dfcfeffff" "e8bc090000")                   # push 1,app; call ctor
assert len(SITE_OLD) == SITE_LEN, len(SITE_OLD)

# ---- literals live in the tail of the site ----
lits = (PREFIX.encode() + b"\0", CLIENTSTR.encode() + b"\0", SERVERDIR.encode() + b"\0")
CODE_LEN = 30 + 3 + 6 + 5 + 5        # 6x PUSH imm32, PUSH [EBP+8], MOV ECX, CALL, JMP
LIT_VA   = SITE_VA + CODE_LEN
lit_blob = b"".join(lits)
assert CODE_LEN + len(lit_blob) <= SITE_LEN, \
    f"strings too long for the site: {CODE_LEN + len(lit_blob)} > {SITE_LEN}"
views = []                            # (begin, end) per literal, end excludes the NUL
va = LIT_VA
for l in lits:
    views.append((va, va + len(l) - 1)); va += len(l)

# ---- code: args pushed right-to-left; each string is {begin,end} so push end, begin ----
code = b""
for begin, end in reversed(views):    # serverDir, clientStr, viewPrefix
    code += b"\x68" + struct.pack("<I", end)     # PUSH end
    code += b"\x68" + struct.pack("<I", begin)   # PUSH begin
code += b"\xff\x75\x08"                          # PUSH dword [EBP+8]      ; app
code += b"\x8b\x8d\xfc\xfe\xff\xff"              # MOV ECX,[EBP-0x104]     ; this (new 0x258)
code += b"\xe8" + struct.pack("<i", CTOR_VA - (SITE_VA + len(code) + 5))   # CALL ctor
code += b"\xe9" + struct.pack("<i", RESUME_VA - (SITE_VA + len(code) + 5)) # JMP resume
assert len(code) == CODE_LEN, len(code)
site_new = code + lit_blob
site_new += b"\xcc" * (SITE_LEN - len(site_new))
assert len(site_new) == SITE_LEN

def main():
    if not os.path.exists(IN):
        print(f"input {IN} missing"); sys.exit(1)
    shutil.copyfile(IN, OUT)
    with open(OUT, "r+b") as fh:
        fh.seek(f(SITE_VA)); cur = fh.read(SITE_LEN)
        if cur != SITE_OLD:
            print(f"!! main() site @0x{SITE_VA:x} does not match the expected bytes -- ABORT\n"
                  f"   exp {SITE_OLD.hex()}\n   got {cur.hex()}")
            os.remove(OUT); sys.exit(1)
        fh.seek(f(SITE_VA)); fh.write(site_new)
    print(f"ok {os.path.basename(IN)} -> {os.path.basename(OUT)}")
    print(f"   main @0x{SITE_VA:x}: new RoidsStandaloneGame(app, "
          f"prefix={PREFIX!r}, client={CLIENTSTR!r}, serverdir={SERVERDIR!r})")
    print(f"   {len(code)}B code + {len(lit_blob)}B literals in the {SITE_LEN}B site; "
          f"literals @0x{LIT_VA:x}")
    print("   views: F3..F9 = client views 1..7, F10 = server view (keycodes F1=0x100)")

if __name__ == "__main__":
    main()
