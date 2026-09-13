"""Ship upgrades — retail rules reconstructed from the client (s70 RE, mb_debug.exe).

The upgrade definitions are compiled into the client, not server data:
  * Table: static init FUN_008e1260 fills 10 entries (0x84 bytes each) at 0xa04390 — stat bit,
    name, annotation suffix, description, UI icon (accessors FUN_0052f3f0 / FUN_0052f400).
  * A ship lists its upgrade categories in its spec (config.upgrades, parsed by FUN_004e9f10 into
    a bitmask at ShipConfig+100; names compare case-insensitively, "common" = the six hull systems).
  * Stats (FUN_00532c60): each of the 10 Ship config floats (ship+0x424..0x448) = mult(bit) × the
    spec value. mult (FUN_00532a30) starts at 1.0 and adds LEVEL_BONUS[i] (FUN_0052f410, .data
    0x9f9cd8) for every owned level i of that bit's upgrade, if the ship has the category.
  * Ownership of level n = an inventory item ObjectName "SHIPUPGRADE_n" whose Annotation is
    "<ship><suffix>_<n>" (FUN_007701e0; name built with "%s%s_%d").
  * Buying goes through the UberNet store (CreateCart_V2 -> InitiatePurchase with provider "Title",
    the in-game currency -> CompletePurchase). Levels are bought in order (LOC0049) with Cred
    (LOC0041).
Fan-site screenshot (moonbreakers.wordpress.com, 2012-01-30): "Shielding level 5 cost 15000 Cred";
a Mamba with Engine 1-3 shows Max Speed 105.0 (base 100), Shield Regen 1-3 5.25 (base 5), Magazine 1
Fire Rate 16.83 (base 16.67) — matching LEVEL_BONUS.

Pure (no gs_stub / ubernet import): tests/test_upgrades.py.
"""
import re

ITEM_PREFIX = "SHIPUPGRADE_"
MAX_LEVEL = 5
LEVEL_BONUS = (0.01, 0.02, 0.02, 0.03, 0.04)     # 0x9f9cd8: added per owned level

# (bit, spec category, annotation suffix, name) in the client's table order (= the panel rows)
UPGRADES = (
    (0x001, "engine",        "_ENG",         "Engine"),
    (0x002, "boost",         "_BOOST",       "Boost Speed"),
    (0x008, "fueltank",      "_FUELTANK",    "Fuel Tank"),
    (0x010, "fuelpump",      "_FUELPUMP",    "Fuel Pump"),
    (0x004, "shielding",     "_SHIELD",      "Shielding"),
    (0x040, "shieldregen",   "_SHIELDREGEN", "Shield Regenerator"),
    (0x020, "magazine",      "_MAG",         "Magazine"),
    (0x080, "missilefuel",   "_MISSFUEL",    "Missile Fuel"),
    (0x100, "torpedofuel",   "_TORPFUEL",    "Torpedo Fuel"),
    (0x200, "laserdistance", "_Laserbeam",   "Beam Range"),
)
COMMON = 0x001 | 0x002 | 0x004 | 0x008 | 0x010 | 0x040   # Engine, Boost, Shielding, FuelTank, FuelPump, ShieldRegen

# Ship config float (ship+0x424 + 4*i) each bit scales in FUN_00532c60: maxSpeed, afterburner
# multiplier, maxHealth, afterburner tank, afterburner recharge, gun mult, regenRate, then the
# missile / torpedo / beam weapon mults.
CONFIG_INDEX = {0x001: 0, 0x002: 1, 0x004: 2, 0x008: 3, 0x010: 4, 0x020: 5, 0x040: 6,
                0x080: 7, 0x100: 8, 0x200: 9}

# Cred per level. Only level 5 is known (15000, fan-site screenshot); the rest are placeholders.
DEFAULT_PRICES = (1000, 2500, 5000, 10000, 15000)

_BITS = {key: bit for bit, key, _, _ in UPGRADES}
_SUFFIX = {bit: suffix for bit, _, suffix, _ in UPGRADES}
_NAME = {bit: name for bit, _, _, name in UPGRADES}
_BY_SUFFIX = sorted(((suffix, bit) for bit, _, suffix, _ in UPGRADES), key=lambda s: -len(s[0]))


class PurchaseError(ValueError):
    """An upgrade that can't be bought (bad name, out of order, already owned, not on the ship)."""


def ship_mask(categories):
    """Category bitmask for a ship spec's config.upgrades list."""
    mask = 0
    for c in categories or ():
        c = str(c).lower()
        mask |= COMMON if c == "common" else _BITS.get(c, 0)
    return mask


def item_name(level):
    return f"{ITEM_PREFIX}{level}"


def item_level(object_name):
    """Level of a "SHIPUPGRADE_n" catalog item, else None."""
    m = re.fullmatch(re.escape(ITEM_PREFIX) + r"([1-5])", object_name or "")
    return int(m.group(1)) if m else None


def annotation(ship, bit, level):
    return f"{ship}{_SUFFIX[bit]}_{level}"


def parse_annotation(text):
    """"<ship><suffix>_<n>" -> (ship, bit, n), else None."""
    m = re.fullmatch(r"(.+)_([1-5])", text or "")
    if not m:
        return None
    head, level = m.group(1), int(m.group(2))
    for suffix, bit in _BY_SUFFIX:                 # longest first: _SHIELDREGEN before _SHIELD
        if head.endswith(suffix) and len(head) > len(suffix):
            return head[:-len(suffix)], bit, level
    return None


def name(bit):
    return _NAME[bit]


def ship_aliases(ship_id):
    """Spellings a client may use for a ship in an annotation: config.ID (LT_FTR_1_GOV) and the
    faction-less catalog id (LT_FTR_1)."""
    return {ship_id, re.sub(r"_(GOV|PIR)$", "", ship_id)}


def owned_levels(annotations, ship_id):
    """{bit: {levels}} owned for ship_id from a player's upgrade annotations."""
    names = ship_aliases(ship_id)
    out = {}
    for text in annotations:
        p = parse_annotation(text)
        if p and p[0] in names:
            out.setdefault(p[1], set()).add(p[2])
    return out


def multipliers(levels, mask):
    """{bit: stat multiplier} (FUN_00532a30): 1 + the bonus of every owned level of an upgrade the
    ship has; 1.0 for upgrades outside the ship's categories."""
    return {bit: 1.0 + (sum(LEVEL_BONUS[lv - 1] for lv in levels.get(bit, ())) if bit & mask else 0.0)
            for bit, _, _, _ in UPGRADES}


def apply_config(cfg, mults):
    """The 10 Ship config floats with the upgrade multipliers applied (FUN_00532c60)."""
    out = list(cfg)
    for bit, i in CONFIG_INDEX.items():
        out[i] = cfg[i] * mults.get(bit, 1.0)
    return out


def check_purchase(owned, text, mask=None):
    """Validate buying annotation `text` given the player's owned annotations.
    Returns (ship, bit, level); raises PurchaseError when it can't be bought."""
    p = parse_annotation(text)
    if p is None:
        raise PurchaseError(f"not a ship upgrade: {text!r}")
    ship, bit, level = p
    owned = set(owned)
    if text in owned:
        raise PurchaseError(f"{name(bit)} level {level} already owned")
    if mask is not None and not bit & mask:
        raise PurchaseError(f"{ship} has no {name(bit)} upgrade")
    if level > 1 and annotation(ship, bit, level - 1) not in owned:
        raise PurchaseError(f"{name(bit)} level {level} needs level {level - 1} first")
    return ship, bit, level


def price(level, prices=DEFAULT_PRICES):
    return int(prices[level - 1])
