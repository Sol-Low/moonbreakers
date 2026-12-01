#!/usr/bin/env python3
"""Re-sign a media file's entry in media/manifest.txt (size + md5) so the engine's
package loader accepts a modified file.

The resource system verifies every package file against manifest.txt
("<path>: <type> <size> <md5>"); a mismatch logs "<path>: checksum mismatch", the
package finishes with "(1 failed)" and the consumer bails. First hit (s60):
/roids/standalone/catalog.json was edited to a 2-ship catalog during the project, so
the standalone harness died with "Could not load item catalog".

Usage:  python3 tools/re/fix_manifest_entry.py /roids/standalone/catalog.json [more paths]
Backs up manifest.txt to manifest.txt.orig once.
"""
import hashlib, os, re, shutil, sys

MEDIA = os.path.join(os.environ.get("MB_GAMEDIR") or os.path.expanduser("~/.local/share/Steam/steamapps/common/Moon Breakers"), "media")
MAN   = os.path.join(MEDIA, "manifest.txt")

def main(paths):
    if not os.path.exists(MAN + ".orig"):
        shutil.copyfile(MAN, MAN + ".orig")
    lines = open(MAN, encoding="utf-8").read().split("\n")
    for vp in paths:
        fp = os.path.join(MEDIA, vp.lstrip("/"))
        data = open(fp, "rb").read()
        size, md5 = len(data), hashlib.md5(data).hexdigest()
        pat = re.compile(r"^" + re.escape(vp) + r": (\S+) (\d+) ([0-9a-f]{32})$")
        hit = False
        for i, l in enumerate(lines):
            m = pat.match(l)
            if m:
                new = f"{vp}: {m.group(1)} {size} {md5}"
                print(("same " if new == l else "fix  ") + l + ("" if new == l else f"\n  -> {new}"))
                lines[i] = new; hit = True
        if not hit:
            print(f"!! no manifest entry for {vp}"); sys.exit(1)
    open(MAN, "w", encoding="utf-8", newline="\n").write("\n".join(lines))

if __name__ == "__main__":
    main(sys.argv[1:] or ["/roids/standalone/catalog.json"])
