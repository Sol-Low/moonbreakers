"""Per-weapon-class damage against ships.

Retail Ship takeDamage (FUN_00533fd0) applies max(damage, current health × the shot spec's
bonusDamagePercent) per hit. Machine guns carry no bonus (flat damage); cannons (0.35), beams and
rockets / missiles do, so they hit harder the more health the target has left — the community
guide's "cannons and rockets scale with the target".

Pure (no gs_stub import): tests/test_weapon_damage.py.
"""


def ship_hit(amount, hp, bonus=0.0):
    """Damage one hit of `amount` does to a ship that has `hp` health left."""
    return max(amount, hp * bonus) if hp > 0.0 else amount


def burst_damage(bullets, hp, scale=1.0):
    """Total damage of a gun burst [(damage, bonus), ...] against a ship with `hp` health: each
    bullet is one takeDamage against the health the earlier bullets left. `scale` is the server's
    balance multiplier on every bullet."""
    total = 0.0
    for amount, bonus in bullets:
        dmg = ship_hit(amount, hp - total, bonus) * scale
        total += dmg
    return total
