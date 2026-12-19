"""Game balance data, lifted from the client's own embedded domain file.

data/domain.json is the client's binary domain asset (DefineBinaryData tag 7),
which holds building definitions, per-level costs, durations and health.
"""

import json
import os

_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "domain.json")

_domain = None


def load():
    global _domain
    if _domain is None:
        with open(os.path.abspath(_PATH), "r", encoding="utf-8") as fh:
            _domain = json.load(fh)
    return _domain


def building(type_id):
    for b in load().get("buildings", []):
        if int(b.get("id", -1)) == int(type_id):
            return b
    return None


def carries_incomplete(type_id):
    """Can this building type be sent as "incomplete" without breaking the client?

    The client's incomplete walk reads the type's per-level part requirements
    (buildingSpecificInfo[1][completedCount]). A type whose domain entry has no
    part_requirements table has no such entry, so the read throws #1010 and the
    rest of the status handling dies. The City Center (10) is exempt: it takes
    the staff branch, and the client marks it incomplete itself while it is
    being upgraded.
    """
    type_id = int(type_id)
    if type_id == 10:
        return True
    b = building(type_id) or {}
    parts = b.get("part_requirements")
    return bool(parts)


def size_for(type_id):
    b = building(type_id)
    if not b:
        return 1
    for key in ("base_size", "building_space", "buildingspace", "size", "basesize"):
        if key in b:
            try:
                v = int(float(b[key]))
                if v > 0:
                    return v
            except (TypeError, ValueError):
                pass
    return 1


def cost_for(type_id, level):
    """Cost + duration for reaching `level`, in the shape the client uses:
    {"1":..,"2":..,"3":..,"4":..,"duration_s":..}"""
    out = {"1": 0, "2": 0, "3": 0, "4": 0, "duration_s": 30}
    b = building(type_id)
    if not b:
        return out
    # resource ids follow the domain's resource list order: 1..4
    for idx, rc in enumerate(b.get("resource_costs") or [], start=1):
        amounts = rc.get("amounts_per_level") or []
        if len(amounts) >= level:
            out[str(idx)] = int(float(amounts[level - 1]))
    durs = b.get("upgrade_durations_per_level_in_secs") or []
    if len(durs) >= level:
        out["duration_s"] = int(float(durs[level - 1]))
    return out


def health_for(type_id, level):
    b = building(type_id)
    if not b:
        return 1000
    hp = b.get("health_points_per_level") or []
    if len(hp) >= level:
        return int(float(hp[level - 1]))
    return int(float(hp[-1])) if hp else 1000


def max_instances(type_id):
    b = building(type_id)
    return int(b.get("max_instances", 0)) if b else 0


def unit(unit_id):
    for u in load().get("units", []):
        if int(u.get("id", -1)) == int(unit_id):
            return u
    return None


def resource_id(name):
    for r in load().get("resources", []):
        if str(r.get("name", "")).lower() == str(name).lower():
            return int(r.get("id"))
    return None


def production_rate(type_id, level):
    """(resource_id, amount_per_hour) for a producer building, else (None, 0)."""
    b = building(type_id)
    if not b:
        return None, 0
    rid = resource_id(b.get("produced_resource"))
    rates = b.get("production_amounts_per_hour_per_level") or []
    if rid is None or len(rates) < level or level < 1:
        return None, 0
    return rid, float(rates[level - 1])


def storage_capacity(type_id, level):
    b = building(type_id)
    if not b:
        return 0
    caps = b.get("storage_capacities_per_level") or []
    if len(caps) >= level and level >= 1:
        return int(float(caps[level - 1]))
    return 0


def unit_cost(unit_id, level, training=False):
    u = unit(unit_id)
    if not u:
        return None
    key = "training_costs_per_Level" if training else "hiring_costs_per_level"
    entries = u.get(key) or []
    if not entries:
        return None
    amounts = entries[0].get("amounts_per_level") or []
    idx = level - 1 if training else max(0, level - 1)
    if idx < len(amounts):
        return resource_id(entries[0].get("resource")), int(float(amounts[idx]))
    return None


def unit_duration(unit_id, level, training=False):
    u = unit(unit_id)
    if not u:
        return 30
    key = "training_durations_per_level_in_secs" if training else "hiring_durations_per_level_in_secs"
    durs = u.get(key) or []
    idx = level - 1 if training else max(0, level - 1)
    if idx < len(durs):
        return int(float(durs[idx])) or 30
    return 30


def gold_center(level):
    """(pieces per period, period in hours, capacity) for the City Center.

    From the client's own data: gold_production_amount pieces every
    gold_production_periods_in_hours[level-1] hours, up to gold_capacity held.
    Level 1 is one piece every three hours, four held.
    """
    b = building(10) or {}
    try:
        amount = float(b.get("gold_production_amount", 1) or 1)
    except (TypeError, ValueError):
        amount = 1.0
    periods = b.get("gold_production_periods_in_hours") or [3.0]
    i = max(0, min(len(periods) - 1, int(level) - 1))
    try:
        hours = float(periods[i])
    except (TypeError, ValueError, IndexError):
        hours = 3.0
    if hours <= 0:
        hours = 3.0
    try:
        capacity = float(b.get("gold_capacity", 4) or 4)
    except (TypeError, ValueError):
        capacity = 4.0
    return amount, hours, capacity


def max_level(type_id):
    b = building(type_id)
    return int(b.get("max_levels", 10)) if b else 10


def kind_of(type_id):
    """The building's kind name, e.g. "resource_producer" or "defensive_building"."""
    b = building(type_id)
    return str(b.get("kind") or "") if b else ""


def building_id_by_name(name):
    for b in load().get("buildings", []):
        if str(b.get("name", "")).strip().lower() == str(name).strip().lower():
            return int(b["id"])
    return None


def type_ids_of_kind(kind_name):
    return {int(b["id"]) for b in load().get("buildings", [])
            if str(b.get("kind") or "") == str(kind_name)}


def unit_hp(unit_id, level=1):
    """Health of one unit at a level, from the client's unit table."""
    u = unit(unit_id)
    if not u:
        return 1000
    hp = u.get("health_points_per_level") or []
    if not hp:
        return 1000
    idx = max(0, min(int(level) - 1, len(hp) - 1))
    return int(float(hp[idx]))


def unit_flying(unit_id):
    u = unit(unit_id)
    return bool(u.get("flying")) if u else False


def trap_damage(type_id):
    """A trap's damage from the client's own building table (39 and 40)."""
    b = building(type_id)
    if not b:
        return 0
    try:
        return int(float(b.get("damage") or 0))
    except (TypeError, ValueError):
        return 0


def blacksmith_slots(level):
    """How many event rewards the Blacksmith can hold at that level.

    The client's Blacksmith table lists the queue slots it unlocks per level
    (6, 7, 8, ... 12), so each level adds one slot; the first is level 1's.
    """
    b = building(44)
    if not b:
        return 0
    slots = b.get("queue_slot") or []
    if not slots:
        return 0
    idx = max(0, min(int(level) - 1, len(slots) - 1))
    return int(slots[idx]) - int(slots[0]) + 1
