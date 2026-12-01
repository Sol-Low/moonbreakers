#!/usr/bin/env python3
"""Write a full /roids/standalone/catalog.json for the in-process dev harness and
re-sign its manifest entry.

The harness's fake UberNet (StandaloneUberNetBackend) serves this file as the item
catalog and seeds every view-user with CR 2,000,000 / RE 10,000 / H3 1,000
(FUN_0078ab80). Its inventories start EMPTY and it never grants IsFree items, so with
the 2-ship stub catalog that shipped in the game dir nothing shows as unlocked and
nothing can be bought (no "Prices"). Client-side schema (catalog parser FUN_00726280 →
price parser FUN_007251e0): ObjectName, DisplayName, ClassName, Description, VCAmount,
IsFree, DropDate, Expiration, ValidUsageCount, and Prices = {currencyCode: amount}.
Ship IDs/ClassNames are the ones ubernet_stub.py already proves the client accepts.

Usage: python3 tools/re/make_standalone_catalog.py   (then launch mb_standalone.exe)
"""
import json, os, subprocess, sys

HERE  = os.path.dirname(os.path.abspath(__file__))
MEDIA = os.path.join(os.environ.get("MB_GAMEDIR") or os.path.expanduser("~/.local/share/Steam/steamapps/common/Moon Breakers"), "media")
OUT   = os.path.join(MEDIA, "roids/standalone/catalog.json")

# (id, class, display name) — same 18 as ubernet_stub.py's _SHIPS (not imported:
# importing the stub starts its server threads as a side effect).
_SHIPS = [
    ("LT_FTR_1",  "mamba",      "F-3 Mamba"),
    ("LT_FTR_2",  "sidewinder", "F-3X Sidewinder"),
    ("LT_FTR_3",  "cobra",      "M3 Cobra"),
    ("LT_FTR_4",  "krait",      "M10 Krait"),
    ("LT_FTR_5",  "viper",      "V-66 Viper"),
    ("MED_FTR_1", "nighthawk",  "FM-25 Nighthawk"),
    ("MED_FTR_2", "kingfisher", "G5 Kingfisher"),
    ("MED_FTR_3", "merlin",     "X99 Merlin"),
    ("HVY_FTR_1", "stingray",   "FH-90 Stingray"),
    ("HVY_FTR_2", "hammerhead", "FH-100 Hammerhead"),
    ("HVY_FTR_3", "piranha",    "FH-200 Piranha"),
    ("HVY_FTR_4", "barracuda",  "A80 Barracuda"),
    ("HVY_FTR_5", "swordfish",  "FH-250 Swordfish"),
    ("BMR_1",     "rhino",      "B-7 Rhino"),
    ("BMR_2",     "timberwolf", "B-10T Timberwolf"),
    ("BMR_3",     "grizzly",    "B-10G Grizzly"),
    ("BMR_4",     "bison",      "H4B Bison"),
    ("BMR_5",     "panther",    "B-10X Panther"),
]

FREE = {"LT_FTR_1", "BMR_1"}    # the MOTD's starter Mamba + Rhino
PRICE = {"LT": (1000, 10), "MED": (5000, 25), "HVY": (12000, 60), "BMR": (8000, 40)}

def entry(sid, cls, dname):
    tier = sid.split("_")[0]
    cr, h3 = PRICE[tier]
    free = sid in FREE
    return {
        "ObjectName": sid, "DisplayName": dname, "ClassName": cls,
        "Description": f"{dname} ({cls})", "VCAmount": 0,
        "Prices": {} if free else {"CR": cr, "H3": h3},
        "DropDate": "", "Expiration": "", "IsFree": free,
    }

def main():
    cat = {"Catalog": [entry(*s) for s in _SHIPS]}
    with open(OUT, "w", newline="\n") as fh:
        json.dump(cat, fh, indent=1)
    print(f"wrote {OUT}: {len(cat['Catalog'])} items ({len(FREE)} free)")
    subprocess.check_call([sys.executable, os.path.join(HERE, "fix_manifest_entry.py"),
                           "/roids/standalone/catalog.json"])

if __name__ == "__main__":
    main()
