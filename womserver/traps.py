"""Traps: the two defensive buildings that damage an attacking army.

The client simulates the battle locally and only reports building health back, so
the server never learns where a unit crossed the map. Traps are therefore
resolved against the army as a whole, once per battle, using the rules the client
itself states:

  Buried Spikes (39)  impales ground units from below. Air units are immune.
                      Damage 1000, straight out of the client's building table.
  Fire Trap (40)      burns air and ground, damage 10000, splash to nearby units.
                      The client's own tip says it "only gets triggered by Beasts,
                      Hezarfen, Rock'n Gaul, Pharaoh Warrior, Mongolian
                      Gargantuan and Gentle Healer", so an army without one of
                      those never sets it off.

A trap fires once and is spent until the player rearms it, which is also the
client's rule ("You can re-arm all triggered traps"). The armed state lives in
city["trap_state"][instanceId], so it survives a reconnect.
"""

from . import domain
from .world import bump, now_ms

SPIKES = 39
FIRE_TRAP = 40
TRAP_TYPES = (SPIKES, FIRE_TRAP)

# Units the client lists as fire-trap triggers (Beasts are handled separately).
FIRE_TRAP_TRIGGER_UNITS = {19, 20, 21, 23, 24}  # Gargantuan, Pharaoh, Gaul, Hezarfen, Healer
SPLASH_FACTOR = 0.5
SPLASH_TARGETS = 2


def is_trap(type_id) -> bool:
    try:
        return int(type_id) in TRAP_TYPES
    except (TypeError, ValueError):
        return False


def _state(city: dict) -> dict:
    state = city.get("trap_state")
    if not isinstance(state, dict):
        state = {}
        city["trap_state"] = state
    return state


def trap_rows(city: dict):
    """Every built trap with its armed state, cheapest to read and to render."""
    rows = []
    state = _state(city)
    for b in city.get("buildings", []):
        tid = int(b.get("y", 0))
        if not is_trap(tid):
            continue
        inst = int(b["i"])
        entry = state.get(str(inst)) or {}
        armed = entry.get("armed")
        if armed is None:
            # a trap is armed as soon as it is standing
            armed = True
        rows.append({
            "i": inst,
            "y": tid,
            "l": max(1, int(b.get("l", 1))),
            "armed": bool(armed),
            "fired_ms": int(entry.get("fired_ms", 0) or 0),
            "damage": domain.trap_damage(tid),
            "completed": bool(b.get("c", False)),
        })
    return rows


def armed_traps(city: dict):
    return [r for r in trap_rows(city) if r["armed"] and r["completed"]]


def rearm(city: dict, ts=None) -> int:
    """Arm every trap again. Returns how many were spent."""
    ts = int(ts if ts is not None else now_ms())
    state = _state(city)
    count = 0
    for row in trap_rows(city):
        entry = state.setdefault(str(row["i"]), {})
        if not entry.get("armed", True):
            count += 1
        entry["armed"] = True
        entry["rearmed_ms"] = ts
    return count


def _army(units: dict, unit_levels: dict = None):
    """Expand {unitId: amount} into one record per unit, most powerful first."""
    unit_levels = unit_levels or {}
    army = []
    for uid, amount in (units or {}).items():
        try:
            count = int(amount)
            unit_id = int(uid)
        except (TypeError, ValueError):
            continue
        if count <= 0:
            continue
        level = int(unit_levels.get(str(unit_id), 1) or 1)
        hp = domain.unit_hp(unit_id, level)
        for _ in range(count):
            army.append({"uid": unit_id, "hp": hp, "left": hp, "dead": False,
                         "flying": domain.unit_flying(unit_id)})
    army.sort(key=lambda u: (-u["left"], u["uid"]))
    return army


def _damage_trap(trap, army, multiplier, heavy_present):
    """Apply one trap to the army in place. Returns (damage, fired).

    The damage runs through the target list from the most powerful unit down,
    carrying what is left of it into the next one: a volley of spikes through a
    column, or a fire trap's blast through the ranks.
    """
    if trap["y"] == SPIKES:
        pool = [u for u in army if not u["flying"] and not u["dead"] and u["left"] > 0]
    else:
        if not heavy_present:
            return 0, False
        pool = [u for u in army if not u["dead"] and u["left"] > 0]
    if not pool:
        return 0, False
    pool.sort(key=lambda u: (-u["left"], u["uid"]))
    damage = int(round(int(trap["damage"]) * float(multiplier)))
    if damage <= 0:
        return 0, False
    left = damage
    for unit in pool:
        if left <= 0:
            break
        used = min(left, max(0, unit["left"]))
        unit["left"] -= used
        left -= used
    if trap["y"] == FIRE_TRAP:
        # "cause splash damage to its surroundings"
        splash = int(round(damage * SPLASH_FACTOR))
        for other in [u for u in pool if u["left"] > 0][:SPLASH_TARGETS]:
            other["left"] -= splash
    return damage, True


def resolve(defender_city: dict, units: dict, unit_levels: dict = None,
            damage_multiplier: float = 1.0, beast_present: bool = False,
            ts=None):
    """Fire the defender's armed traps at an attacking army.

    Returns {"losses": [{"id", "amount"}], "triggered": [instanceId],
             "damage": int, "kills": int}. The caller applies the losses to the
             army it passed in; this function does not mutate `units`.
    """
    result = {"losses": [], "triggered": [], "damage": 0, "kills": 0}
    traps = armed_traps(defender_city)
    if not traps:
        return result
    army = _army(units or {}, unit_levels)
    if not army:
        return result

    heavy = bool(beast_present) or any(u["uid"] in FIRE_TRAP_TRIGGER_UNITS for u in army)
    state = _state(defender_city)
    ts = int(ts if ts is not None else now_ms())

    dead = {}
    for trap in traps:
        damage, fired = _damage_trap(trap, army, damage_multiplier, heavy)
        if not fired:
            continue
        entry = state.setdefault(str(trap["i"]), {})
        entry["armed"] = False
        entry["fired_ms"] = ts
        entry["last_damage"] = damage
        result["triggered"].append(trap["i"])
        result["damage"] += damage
        for u in army:
            if u["left"] <= 0 and not u["dead"]:
                dead[u["uid"]] = dead.get(u["uid"], 0) + 1
                u["dead"] = True  # counted once, out of every later pool

    if dead:
        result["losses"] = [{"id": uid, "amount": n} for uid, n in sorted(dead.items())]
        result["kills"] = sum(dead.values())
    if result["triggered"]:
        bump(defender_city, "trap_kills", result["kills"])
    return result


def apply_losses(units: dict, losses) -> list:
    """Remove the killed units from an army dict. Returns what was removed."""
    removed = []
    for row in losses or []:
        uid = str(int(row.get("id", 0)))
        amount = int(row.get("amount", 0) or 0)
        have = int((units or {}).get(uid, 0) or 0)
        take = min(amount, have)
        if take <= 0:
            continue
        left = have - take
        if left > 0:
            units[uid] = left
        else:
            units.pop(uid, None)
        removed.append({"id": int(uid), "amount": take})
    return removed


def report_block(result) -> dict:
    """The extra keys a battle report carries for traps."""
    return {
        "trapLosses": list(result.get("losses") or []),
        "trapsTriggered": list(result.get("triggered") or []),
        "trapDamage": int(result.get("damage", 0)),
    }
