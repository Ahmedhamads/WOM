"""The server-side world model.

Field names mirror the offline simulation that ships inside the client
(wom/service/mobile/MobileConnectionService.as, offDefault()/offStatus()), so the
same payloads the client already accepts can be produced from real server state.
"""

import time

TOWN_CENTER = 10
GRID_ROWS = 200
GRID_COLS = 200

# Counters the quest objectives are evaluated against. They live on the city so
# they survive a reconnect, and every mutation that matters bumps one.
STATS_DEFAULT = {
    "produced": {},          # resource id -> total ever produced
    "attacks": 0,            # attacks the player launched
    "wins": 0,               # attacks that earned at least one star
    "city_centers": 0,       # enemy City Centers destroyed
    "buildings_destroyed": 0,
    "towers_destroyed": 0,
    "best_loot": 0,          # most resources looted in one battle
    "loot_total": 0,
    "units_hired": 0,        # every unit that joined the army
    "units_lost": 0,
    "trap_kills": 0,         # attackers killed by this player's traps
    "defenses": 0,           # NPC raids survived
    "decorations_bought": 0,
    "catapult_uses": 0,
    "buildings_built": 0,
    "upgrades_done": 0,
}

CITY_DEFAULT = {
    "stats": STATS_DEFAULT,
    "skipped_quests": [],
    "unlocked_event_items": [],
    "event_item_jobs": [],
    "event_items": [],
    "trap_state": {},
}


def now_ms() -> int:
    return int(time.time() * 1000)


def new_city() -> dict:
    """A fresh player's city, matching the offline default world."""
    return {
        "version": 4,
        "next_instance_id": 2,
        "gold": 2000,
        "gold_stock": 0,
        "gold_ms": None,
        "resources": {"1": 1000, "2": 1000, "3": 1000, "4": 1000},
        "total_resource_capacity": 10000,
        "prod_ms": now_ms(),
        "prod_frac": {},
        "number_of_workers": 1,
        "max_city_plan_slots": 3,
        "city_plans": {},
        "owner_level": 1,
        "experience": 0,
        "battle_points": 0,
        "recon_points": 0,
        "grid": {"rows": GRID_ROWS, "cols": GRID_COLS},
        "buildings": [
            {"i": 1, "y": TOWN_CENTER, "l": 1, "x": -16, "py": -16, "h": 1000, "f": 0, "c": True}
        ],
        "construction_jobs": [],
        "units": {},
        "unit_levels": {},
        "train_jobs": [],
        "stockpile_boost_count": 0,
        "stocks": {},
        "parts": {},
        "recruited_units": [],
        "attack_logs": [],
        "next_attack_log_id": 1,
        "pending_attack": None,
        "quests": [],
        "claimed_quests": [],
        "inventory": {},
        "hiring": {},
        "recruitment_job": None,
        "tavern_cards": [False] * 6,
        "tavern_next_spin_ms": 0,
        "avatar_id": 0,
        "decorations": [],
        "stats": {k: (dict(v) if isinstance(v, dict) else v) for k, v in STATS_DEFAULT.items()},
        "skipped_quests": [],
        "unlocked_event_items": [],
        "event_item_jobs": [],
        "event_items": [],
        "trap_state": {},
    }


def ensure(city: dict) -> dict:
    """Backfill fields a newer build needs, so old saves keep working."""
    if not isinstance(city, dict):
        return new_city()
    for key, value in CITY_DEFAULT.items():
        if key not in city or city[key] is None:
            city[key] = {k: (dict(v) if isinstance(v, dict) else v) for k, v in value.items()} \
                if isinstance(value, dict) else list(value) if isinstance(value, list) else value
    stats = city.setdefault("stats", {})
    if not isinstance(stats, dict):
        stats = {}
        city["stats"] = stats
    for key, value in STATS_DEFAULT.items():
        stats.setdefault(key, dict(value) if isinstance(value, dict) else value)
    if not isinstance(stats.get("produced"), dict):
        stats["produced"] = {}
    for key in ("buildings", "construction_jobs", "train_jobs", "decorations",
                "claimed_quests", "skipped_quests", "unlocked_event_items",
                "event_item_jobs", "event_items"):
        if not isinstance(city.get(key), list):
            city[key] = []
    for key in ("resources", "units", "unit_levels", "trap_state", "parts", "stocks"):
        if not isinstance(city.get(key), dict):
            city[key] = {}
    city.setdefault("total_resource_capacity", 10000)
    city.setdefault("owner_level", 1)
    city.setdefault("number_of_workers", 1)
    _finish_standing_city_center(city)
    return city


def _finish_standing_city_center(city: dict) -> None:
    """A City Center with no job on it is a finished building.

    Older saves carried it with c=False, which the client draws as a
    construction site: tapping it opens that window, whose only action is "ask
    friends for help", instead of the building's own options.
    """
    jobs = {int(j.get("instanceId", -1)) for j in (city.get("construction_jobs") or [])}
    for b in city.get("buildings") or []:
        if int(b.get("y", 0)) != TOWN_CENTER:
            continue
        if b.get("c"):
            continue
        if int(b.get("i", -1)) in jobs:
            continue
        b["c"] = True


def bump(city: dict, name: str, amount=1) -> int:
    """Increment a quest counter and return the new value."""
    stats = city.setdefault("stats", {})
    stats[name] = int(stats.get(name, 0) or 0) + amount
    return int(stats[name])


def bump_produced(city: dict, resource_id, amount: int) -> None:
    if amount <= 0:
        return
    produced = city.setdefault("stats", {}).setdefault("produced", {})
    key = str(resource_id)
    produced[key] = int(produced.get(key, 0) or 0) + int(amount)


def record_max(city: dict, name: str, value) -> None:
    stats = city.setdefault("stats", {})
    if int(value) > int(stats.get(name, 0) or 0):
        stats[name] = int(value)


def tick(city: dict, ts_ms=None) -> dict:
    """Advance time-based state. Called before every status render.

    This is where the city actually earns: resource production from finished
    buildings, gold from event items, and any construction or training whose
    timer ran out while nobody was looking. Without it the numbers never move.
    """
    ensure(city)
    ts = ts_ms if ts_ms is not None else now_ms()
    from . import city as cityrules
    # finish first, then earn: a building that completes during this tick
    # starts producing from the same tick onward
    cityrules.complete_jobs(city)
    cityrules.complete_unit_jobs(city)
    cityrules.produce(city, ts)
    city["prod_ms"] = ts
    return city


def place_building(city: dict, type_id: int, x: int, y: int, level: int = 1) -> dict:
    inst = city["next_instance_id"]
    city["next_instance_id"] = inst + 1
    b = {"i": inst, "y": type_id, "l": level, "x": x, "py": y, "h": 1000, "f": 0, "c": False}
    city["buildings"].append(b)
    return b


def find_building(city: dict, instance_id: int):
    for b in city["buildings"]:
        if int(b["i"]) == int(instance_id):
            return b
    return None
