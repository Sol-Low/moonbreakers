#!/usr/bin/env python3
"""Patch mb_server.exe so the standalone UberNet URL points at our stub.

Root cause (confirmed via winedbg): standalone reuses the argv positional
("standalone-build") as the UberNet base URL -> curl gets
"standalone-build/GC/Authenticate_v2" (no scheme/host) -> resolve (nil) fail.

Fix (all in the arg parser FUN_004d1e60):
  A. write "http://localhost:8080\0" into a .data cave (VA 0xa036e0)
  B. repoint PUSH 0x9123d8 (default URL literal) -> the cave
  C. NOP the JZ @0x4d22c7 so the positional path is skipped; standalone now
     uses the (localhost) default URL.  Mode detection is NOT url-coupled
     (no "standalone-build" compare xrefs), so standalone mode still engages.

VA<->file: .text file = VA-0xc00 ; .data file = VA-0x401600
"""
import sys, shutil, os

GD = os.path.expanduser("~/.local/share/Steam/steamapps/common/Moon Breakers")
EXE = os.path.join(GD, "mb_server.exe")
ORIG = os.path.join(GD, "mb_debug.exe.orig")

URL = b"http://localhost:8080/\x00"  # trailing slash: base+endpoint = ".../GC/Authenticate_v2"

# (file_offset, expected_old_bytes, new_bytes, description)
PATCHES = [
    (0x6020e0, b"\x00" * len(URL), URL, "A: cave URL string @VA 0xa036e0"),
    (0xd16ca, bytes.fromhex("d8239100"), bytes.fromhex("e036a000"),
     "B: PUSH default-URL operand 0x9123d8 -> cave 0xa036e0"),
    (0xd16c7, bytes.fromhex("7423"), bytes.fromhex("9090"),
     "C: NOP JZ @0x4d22c7 (force default URL path)"),
]

def main():
    # Always start from the clean .orig so re-runs are idempotent.
    shutil.copyfile(ORIG, EXE)
    print(f"reset {EXE} from clean .orig")
    with open(EXE, "r+b") as f:
        for off, old, new, desc in PATCHES:
            f.seek(off)
            cur = f.read(len(old))
            if cur != old:
                print(f"  !! MISMATCH @0x{off:x}: expected {old.hex()} got {cur.hex()} -- ABORT")
                sys.exit(1)
            f.seek(off)
            f.write(new)
            print(f"  ok 0x{off:x}: {old.hex()} -> {new.hex()}  ({desc})")
    print("done.")

if __name__ == "__main__":
    main()
