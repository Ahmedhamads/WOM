"""Event items: the event rewards the Blacksmith prepares.

The client's own catalogue is not recoverable from the binary (only the screens
that use it are), so the server defines the catalogue in data/event_items.json and
applies the effects itself. The rules around it come from the client:

  * the Blacksmith's description is "You can prepare unlocked Event Rewards in this
    building", and its table unlocks one queue slot per level, so the number of
    prepared items is capped by the Blacksmith's level;
  * an item has to be unlocked first (unlockEventItem), then prepared
    (buildEventItem), and preparing takes time (finishEventItemBuild speeds it up).

An item's effect is live while it is prepared and its timer has run out.
"""

import json
import os

from . import domain
from .world import bump, now_ms

_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "event_items.json")

_catalogue = None


def load():
    global _catalogue
    if _catalogue is None:
        with open(os.path.abspath(_PATH), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        _catalogue = {int(item["id"]): item for item in data.get("items", [])}
    return _catalogue


def catalogue():
    return load()


def item(type_id):
    try:
        return load().get(int(type_id))
    except (TypeError, ValueError):
        return None


def blacksmith_level(city):
    levels = [int(b.get("l", 1)) for b in city.get("buildings", [])
              if int(b.get("y", 0)) == 44 and b.get("c")]
    return max(levels) if levels else 0


def slots(city):
    level = blacksmith_level(city)
    if level <= 0:
        return 0
    return domain.blacksmith_slots(level)


def jobs(city):
    rows = city.get("event_item_jobs")
    if not isinstance(rows, list):
        rows = []
        city["event_item_jobs"] = rows
    return rows


def prepared(city):
    """Every prepared item, finished or still on its timer."""
    out = []
    for job in jobs(city):
        entry = item(job.get("typeId"))
        if entry is None:
            continue
        out.append({"job": job, "item": entry,
                    "active": int(job.get("finish_at_ms", 0)) <= now_ms()})
    return out


def active(city):
    return [row["item"] for row in prepared(city) if row["active"]]


def used_slots(city):
    return len(jobs(city))


def free_slots(city):
    return max(0, slots(city) - used_slots(city))


def complete_jobs(city, ts=None):
    """Nothing to move: a job is active the moment its timer is up. Kept so the
    dispatch tick has one call per subsystem, and returns the newly finished."""
    ts = int(ts if ts is not None else now_ms())
    done = []
    for row in prepared(city):
        if int(row["job"].get("finish_at_ms", 0)) <= ts and not row["job"].get("done"):
            row["job"]["done"] = True
            done.append(row["job"])
    return done


def _sum(city, effect, percent=False):
    total = 0.0
    for entry in active(city):
        if str(entry.get("effect")) == effect:
            total += float(entry.get("value", 0) or 0)
    return total


def production_multiplier(city):
    return 1.0 + _sum(city, "production")


def capacity_bonus(city):
    return int(round(_sum(city, "capacity")))


def build_speed(city):
    """Multiplier applied to build/upgrade durations (0.8 = 20% faster)."""
    return max(0.25, 1.0 - _sum(city, "build_speed"))


def train_speed(city):
    return max(0.25, 1.0 - _sum(city, "train_speed"))


def trap_damage_multiplier(city):
    return 1.0 + _sum(city, "trap_damage")


def loot_multiplier(city):
    return 1.0 + _sum(city, "loot")


def gold_per_hour(city):
    return _sum(city, "gold")


def bare_capacity(city):
    """The city's resource capacity before store boosts.

    Taken from the client's own offline rule (MobileConnectionService.offCapacity):
    every finished building that carries a flat resource_storage_capacity adds
    it (only the City Center does, 10000), and every Stock Pile adds its
    storage_capacities_per_level for its current level. The floor is 10000.

    The Stock Pile is the building that grants capacity, so upgrading it has to
    move this number. It used to be a constant, which is why the pile did
    nothing.
    """
    from . import domain
    cap = 0
    for b in city.get("buildings", []) or []:
        try:
            level = int(b.get("l", 1) or 1)
            btype = int(b.get("y", 0))
        except (TypeError, ValueError):
            continue
        if level < 1:
            continue
        entry = domain.building(btype) or {}
        flat = entry.get("resource_storage_capacity")
        if flat is not None:
            try:
                value = float(flat)
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                cap += value
        if btype == 15:
            per = entry.get("storage_capacities_per_level") or []
            if len(per) >= level:
                try:
                    cap += float(per[level - 1])
                except (TypeError, ValueError):
                    pass
    if cap < 10000:
        cap = 10000
    return int(round(cap))


# A server-wide balance knob: the pile curve times this. It exists because the
# pile alone tops out at 962,500 per resource, which is short of the late City
# Center levels unless a player builds several piles.
CAPACITY_MULTIPLIER = [None]


def capacity_multiplier():
    """How much the computed capacity is multiplied by, from the environment.

    WOM_CAPACITY_MULTIPLIER (or CAPACITY_MULTIPLIER) wins; the default is 10.
    """
    if CAPACITY_MULTIPLIER[0] is None:
        raw = (os.environ.get("WOM_CAPACITY_MULTIPLIER")
               or os.environ.get("CAPACITY_MULTIPLIER") or "10").strip()
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 10.0
        if value <= 0:
            value = 1.0
        CAPACITY_MULTIPLIER[0] = value
    return CAPACITY_MULTIPLIER[0]


def set_capacity_multiplier(value):
    """Change it at runtime, so a restart is not needed to try another number."""
    CAPACITY_MULTIPLIER[0] = max(0.1, float(value))
    return CAPACITY_MULTIPLIER[0]


def apply_capacity(city):
    """Recompute the stored capacity after a building or a boost changed."""
    bare = bare_capacity(city)
    count = int(city.get("stockpile_boost_count", 0) or 0)
    total = int(round(bare * capacity_multiplier() * (1 + 0.1 * count)))
    changed = int(city.get("total_resource_capacity", 0) or 0) != total
    city["capacity_bare"] = bare
    city["total_resource_capacity"] = total
    return changed, total


def total_capacity(city):
    return int(city.get("total_resource_capacity", 10000)) + capacity_bonus(city)


# ------------------------------------------------------------------ actions
def unlock(city, type_id):
    """Mark an event item as unlocked. Returns (code, message)."""
    entry = item(type_id)
    if entry is None:
        return 1, "That event item does not exist"
    unlocked = city.setdefault("unlocked_event_items", [])
    if int(type_id) not in [int(x) for x in unlocked]:
        unlocked.append(int(type_id))
    return 0, ""


def start(city, type_id):
    """Prepare an unlocked event item. Returns (code, message)."""
    entry = item(type_id)
    if entry is None:
        return 1, "That event item does not exist"
    if int(type_id) not in [int(x) for x in city.get("unlocked_event_items", [])]:
        return 1, "That event item is not unlocked yet"
    if blacksmith_level(city) <= 0:
        return 1, "Build a Blacksmith to prepare event items"
    if free_slots(city) <= 0:
        return 1, "The Blacksmith has no free slot"
    price = int(entry.get("gold", 0) or 0)
    if price and int(city.get("gold", 0)) < price:
        return 13, "Not enough gold"
    if price:
        city["gold"] = int(city.get("gold", 0)) - price
    ts = now_ms()
    jobs(city).append({
        "typeId": int(type_id),
        "started_ms": ts,
        "finish_at_ms": ts + int(entry.get("duration_s", 60)) * 1000,
        "done": False,
    })
    return 0, ""


def cancel(city, type_id=None, index=None):
    """Cancel a prepared (or preparing) item and refund half its gold."""
    rows = jobs(city)
    for job in list(rows):
        if index is not None and rows.index(job) != int(index):
            continue
        if type_id is not None and int(job.get("typeId", 0)) != int(type_id):
            continue
        rows.remove(job)
        entry = item(job.get("typeId")) or {}
        refund = int(int(entry.get("gold", 0) or 0) * 0.5)
        if refund:
            city["gold"] = int(city.get("gold", 0)) + refund
        return 0, ""
    return 1, "That event item is not being prepared"


def finish(city, type_id=None, index=None):
    """Finish a preparation immediately."""
    rows = jobs(city)
    for job in rows:
        if index is not None and rows.index(job) != int(index):
            continue
        if type_id is not None and int(job.get("typeId", 0)) != int(type_id):
            continue
        job["finish_at_ms"] = 0
        job["done"] = True
        return 0, ""
    return 1, "That event item is not being prepared"


def payload(city):
    """The list the client can render next to the Blacksmith."""
    out = []
    for row in prepared(city):
        entry = row["item"]
        out.append({
            "typeId": int(entry["id"]),
            "name": entry.get("name", ""),
            "effect": entry.get("effect", ""),
            "value": entry.get("value", 0),
            "remaining": max(0, int(row["job"].get("finish_at_ms", 0)) - now_ms()),
            "active": bool(row["active"]),
        })
    return out
