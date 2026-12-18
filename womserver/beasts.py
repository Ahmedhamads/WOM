"""Beast state and the payload the city sends for it."""

from . import domain


def beast_def(bid):
    for b in domain.load().get("beasts", []):
        if int(b["id"]) == int(bid):
            return b
    return None


def beast_state(city, create=False):
    b = city.get("beast")
    if b is None and create:
        defs = domain.load().get("beasts", [])
        if not defs:
            return None
        b = {"id": int(defs[0]["id"]), "level": 1, "bonusStage": 0, "trainings": 0,
             "health": int(defs[0]["health_points_per_level"][0]), "frozen_until_ms": 0}
        city["beast"] = b
    return b


def beast_view(city):
    b = beast_state(city)
    if b is None:
        return None
    d = beast_def(b["id"])
    if d is None:
        return None
    lvl = max(1, min(int(b.get("level", 1)), int(d.get("max_levels", 1))))
    hp_max = d["health_points_per_level"][lvl - 1]
    return {
        "beastId": int(b["id"]),
        "level": lvl,
        "bonusStage": int(b.get("bonusStage", 0)),
        "health": int(min(b.get("health", hp_max), hp_max)),
        "maxHealth": int(hp_max),
        "damage": d["damage_points_per_level"][lvl - 1],
        "speed": d["speeds_per_level"][lvl - 1],
        "range": d["ranges_per_level"][lvl - 1],
        "trainings": int(b.get("trainings", 0)),
        "trainingsToNextLevel": int((d.get("number_of_trainings_to_level_up_per_level") or [1])[lvl - 1]),
        "frozenUntil": int(b.get("frozen_until_ms", 0)),
    }


