"""City rules: build, upgrade, move, cancel, recycle, and job completion.

Ports the logic the client's offline layer applies locally (offConstruct,
offUpgrade, offMove, offCancel, offRecycle), but against the shared server-side
city and the real balance data from the client's domain file.
"""

import logging
import os

from . import domain, eventitems
from .world import bump, bump_produced, find_building, now_ms

log = logging.getLogger("wom.city")

RES_KEYS = ("1", "2", "3", "4")


def _rect(b):
    size = domain.size_for(int(b.get("y", 0)))
    x, y = int(b.get("x", 0)), int(b.get("py", 0))
    return (x, y, x + size, y + size)


def _overlaps(city, x, y, size, ignore_instance=None):
    nx0, ny0, nx1, ny1 = x, y, x + size, y + size
    for b in city.get("buildings", []):
        if ignore_instance is not None and int(b["i"]) == int(ignore_instance):
            continue
        x0, y0, x1, y1 = _rect(b)
        if nx0 < x1 and x0 < nx1 and ny0 < y1 and y0 < ny1:
            return True
    return False


def _in_bounds(city, x, y, size):
    rows = int(city.get("grid", {}).get("rows", 200))
    cols = int(city.get("grid", {}).get("cols", 200))
    half_r, half_c = rows // 2, cols // 2
    return (-half_c <= x and x + size <= half_c and -half_r <= y and y + size <= half_r)


def can_pay(city, cost):
    res = city.get("resources", {})
    return all(int(cost.get(k, 0)) <= int(res.get(k, 0)) for k in RES_KEYS)


def pay(city, cost):
    if not can_pay(city, cost):
        return False
    res = city["resources"]
    for k in RES_KEYS:
        need = int(cost.get(k, 0))
        if need > 0:
            res[k] = int(res[k]) - need
    return True


def refund(city, cost, factor=1.0):
    res = city["resources"]
    for k in RES_KEYS:
        back = int(int(cost.get(k, 0)) * factor)
        if back > 0:
            res[k] = int(res.get(k, 0)) + back


def construct(city, type_id, x, y):
    """Returns (result_code, message). 0 means the job was scheduled."""
    if domain.building(type_id) is None:
        return 1, "This building is not available"
    size = domain.size_for(type_id)
    if not _in_bounds(city, x, y, size):
        return 1, "That spot is outside the city"
    if _overlaps(city, x, y, size):
        return 1, "That spot is already taken"
    mx = domain.max_instances(type_id)
    if mx > 0:
        have = sum(1 for b in city["buildings"] if int(b.get("y", 0)) == int(type_id))
        if have >= mx:
            return 1, "This building is already built"
    cost = domain.cost_for(type_id, 1)
    if not pay(city, cost):
        return 13, "Not enough resources"
    inst = int(city["next_instance_id"])
    city["next_instance_id"] = inst + 1
    city["buildings"].append({
        "i": inst, "y": int(type_id), "l": 0, "x": int(x), "py": int(y),
        "h": domain.health_for(type_id, 1), "f": 0, "c": False,
    })
    city["construction_jobs"].append({
        "instanceId": inst, "targetLevel": 1, "type": 0,
        "finish_at_ms": now_ms() + _duration_ms(cost["duration_s"], city),
    })
    return 0, ""


def upgrade(city, instance_id):
    b = find_building(city, instance_id)
    if b is None:
        return 1, "Unknown building"
    target = int(b.get("l", 1)) + 1
    if target > domain.max_level(int(b.get("y", 0))):
        return 1, "This building is already at its highest level"
    for j in city.get("construction_jobs", []):
        if int(j["instanceId"]) == int(instance_id):
            return 1, "This building is already being worked on"
    cost = domain.cost_for(int(b.get("y", 0)), target)
    if not pay(city, cost):
        return 13, "Not enough resources"
    city["construction_jobs"].append({
        "instanceId": int(instance_id), "targetLevel": target, "type": 1,
        "finish_at_ms": now_ms() + _duration_ms(cost["duration_s"], city),
    })
    return 0, ""


def move(city, instance_id, x, y):
    b = find_building(city, instance_id)
    if b is None:
        return 1, "Unknown building"
    size = domain.size_for(int(b.get("y", 0)))
    if not _in_bounds(city, x, y, size):
        return 1, "That spot is outside the city"
    if _overlaps(city, x, y, size, ignore_instance=instance_id):
        return 1, "That spot is already taken"
    b["x"], b["py"] = int(x), int(y)
    return 0, ""


def cancel(city, instance_id):
    for j in list(city.get("construction_jobs", [])):
        if int(j["instanceId"]) == int(instance_id):
            b = find_building(city, instance_id)
            city["construction_jobs"].remove(j)
            if b is not None and int(j.get("type", 0)) == 0:
                refund(city, domain.cost_for(int(b.get("y", 0)), 1))
                city["buildings"].remove(b)
            else:
                if b is not None:
                    refund(city, domain.cost_for(int(b.get("y", 0)), int(j["targetLevel"])))
            return 0, ""
    return 1, "Nothing is being built there"


def recycle(city, instance_id):
    b = find_building(city, instance_id)
    if b is None:
        return 1, "Unknown building"
    refund(city, domain.cost_for(int(b.get("y", 0)), max(1, int(b.get("l", 1)))), 0.5)
    city["buildings"].remove(b)
    return 0, ""


def _duration_ms(duration_s, city):
    """A job's length after event-item speed bonuses."""
    return int(round(int(duration_s) * 1000 * eventitems.build_speed(city)))


MAX_ELAPSED_MS = 7 * 24 * 3_600_000     # a week: longer than that is a bad save


def produce(city, ts=None):
    """Accrue resource production for the time since the last tick.

    The elapsed window is clamped and a nonsense timestamp is replaced: a save
    whose prod_ms is 0, in the future or from another epoch must not be read as
    "half a million hours passed", which would mint resources and gold without
    limit.
    """
    ts = ts if ts is not None else now_ms()
    last = int(city.get("prod_ms") or 0)
    if last <= 0 or last > ts or (ts - last) > 30 * 24 * 3_600_000:
        # 0, the future, or another epoch: this is not a real "away" period
        if last:
            log.warning("prod_ms looks wrong (%s, now %s): starting from now", last, ts)
        last = ts
        city["prod_ms"] = ts
    elif (ts - last) > MAX_ELAPSED_MS:
        # a real absence, but only a week of it is credited
        last = ts - MAX_ELAPSED_MS
    elapsed_ms = ts - last
    city["prod_ms"] = ts
    if elapsed_ms <= 0:
        # still stamp the City Center: gold_ms is how a live city document shows
        # that this build's production path has run at all
        _accrue_center_gold(city, 0.0)
        return {}
    hours = elapsed_ms / 3_600_000.0
    gained = {}
    cap = eventitems.total_capacity(city)
    multiplier = eventitems.production_multiplier(city)
    res = city.setdefault("resources", {})
    for b in city.get("buildings", []):
        if not b.get("c"):
            continue
        rid, rate = domain.production_rate(int(b.get("y", 0)), int(b.get("l", 0)))
        if rid is None or rate <= 0:
            continue
        key = str(rid)
        cur = int(res.get(key, 0))
        add = rate * hours * multiplier
        # never take resources away: stock above the cap simply stops growing
        new = max(cur, min(cap, cur + add))
        grown = new - cur
        gained[key] = gained.get(key, 0) + grown
        res[key] = int(new)
        if grown >= 1:
            bump_produced(city, rid, int(grown))
    _accrue_gold(city, hours)
    _accrue_center_gold(city, hours)
    return {k: int(v) for k, v in gained.items() if v >= 1}


def _accrue_center_gold(city, hours):
    """Gold waiting in the City Center for the player to collect.

    This is the game's own mechanic: the City Center pays one piece every few
    hours up to a small capacity, and the player taps it to bank the gold. Without
    this the collect button always had nothing to give, so gold never went up.
    """
    # the City Center is the player's main building: it stands from the first
    # login (the default city carries it unfinished) and pays gold while it does
    center = None
    for b in city.get("buildings", []):
        if int(b.get("y", 0)) == 10:
            center = b
            break
    if center is None:
        return 0
    amount, period_hours, capacity = domain.gold_center(int(center.get("l", 1)))
    multiplier = _gold_multiplier()
    stock = float(city.get("gold_stock", 0) or 0)
    # gold_ms is the marker that this ran: a city document whose gold_ms is still
    # null has never been through a tick of the new build
    city["gold_ms"] = now_ms()
    if stock >= capacity:
        city["gold_stock"] = capacity
        return 0
    frac = float(city.get("gold_frac_center", 0) or 0) + (hours / period_hours) * amount * multiplier
    whole = int(frac)
    city["gold_frac_center"] = frac - whole
    if whole > 0:
        stock = min(capacity, stock + whole)
        city["gold_stock"] = stock
        return int(min(capacity, whole))
    return 0


def _gold_multiplier():
    """WOM_GOLD_MULTIPLIER speeds up the City Center, for testing a slow rate."""
    try:
        value = float(os.environ.get("WOM_GOLD_MULTIPLIER") or 1)
    except (TypeError, ValueError):
        return 1.0
    return value if value > 0 else 1.0


def _accrue_gold(city, hours):
    """Gold an event item pays out per hour, in whole pieces."""
    rate = eventitems.gold_per_hour(city)
    if rate <= 0:
        return 0
    frac = float(city.get("gold_frac", 0) or 0) + rate * hours
    whole = int(frac)
    city["gold_frac"] = frac - whole
    if whole > 0:
        city["gold"] = int(city.get("gold", 0)) + whole
    return whole


def start_unit_job(city, kind, instance_id, unit_id, amount=1):
    """Queue training/recruitment. Returns (code, message, queued_count)."""
    u = domain.unit(unit_id)
    if u is None:
        return 1, "Unknown unit", 0
    training = kind == "trainUnit"
    level = int((city.get("unit_levels") or {}).get(str(unit_id), 1))
    cost = domain.unit_cost(unit_id, level, training=training)
    dur_s = domain.unit_duration(unit_id, level, training=training)
    queued = 0
    for _ in range(max(1, int(amount))):
        if cost is not None:
            rid, need = cost
            if need > 0:
                res = city.setdefault("resources", {})
                key = str(rid)
                if int(res.get(key, 0)) < need:
                    if queued == 0:
                        return 13, "Not enough resources", 0
                    break
                res[key] = int(res.get(key, 0)) - need
        start = now_ms()
        for j in city.setdefault("train_jobs", []):
            if int(j.get("instanceId", 0)) == int(instance_id) and int(j.get("finish_at_ms", 0)) > start:
                start = int(j["finish_at_ms"])
        length = int(round(dur_s * 1000 * eventitems.train_speed(city)))
        city["train_jobs"].append({
            "unitTypeId": int(unit_id), "instanceId": int(instance_id), "kind": kind,
            "level": level, "start_at_ms": start, "finish_at_ms": start + length,
        })
        queued += 1
    return 0, "", queued


def complete_unit_jobs(city):
    """Finish training/recruitment jobs whose timer has run out."""
    ts = now_ms()
    done = []
    for j in list(city.get("train_jobs", [])):
        if int(j.get("finish_at_ms", 0)) > ts:
            continue
        uid = str(int(j["unitTypeId"]))
        if j.get("kind") == "trainUnit":
            levels = city.setdefault("unit_levels", {})
            levels[uid] = int(j.get("level", 1)) + 1
        else:
            units = city.setdefault("units", {})
            units[uid] = int(units.get(uid, 0)) + 1
            bump(city, "units_hired", 1)
        city["train_jobs"].remove(j)
        done.append(j)
    return done


def cancel_unit_job(city, instance_id=None, unit_id=None):
    for j in list(city.get("train_jobs", [])):
        if instance_id is not None and int(j.get("instanceId", 0)) != int(instance_id):
            continue
        if unit_id is not None and int(j.get("unitTypeId", 0)) != int(unit_id):
            continue
        city["train_jobs"].remove(j)
        return 0, ""
    return 1, "Nothing is being trained there"


# The save repairs can be turned off without an upload: WOM_REPAIR=0 in the
# environment, or /admin/repair?on=0 while the server runs. That makes the
# repair a single switch when a build has to be bisected.
REPAIR_ENABLED = [os.environ.get("WOM_REPAIR", "1").strip() != "0"]


def repair_enabled():
    return REPAIR_ENABLED[0]


def set_repair(on):
    REPAIR_ENABLED[0] = bool(on)
    log.info("save repairs %s", "on" if REPAIR_ENABLED[0] else "off")
    return REPAIR_ENABLED[0]


def repair_incomplete(city, completed=None):
    """Leave no building in a state the client cannot draw.

    A building is incomplete (our c False, the client's c true) only while a job
    is running for it. Anything else that is flagged unfinished with no job would
    be drawn as a construction site with no timer, and its tap would take the
    client's part-requirements path, which throws for every type whose domain
    entry has no part table.

    Each building is repaired inside its own try/except: a type we do not know
    must never take the login down with it.
    """
    if not repair_enabled():
        return 0
    active = set()
    for j in city.get("construction_jobs") or []:
        try:
            active.add(int(j.get("instanceId", -1)))
        except (TypeError, ValueError):
            pass
    changed = 0
    for b in city.get("buildings", []) or []:
        try:
            inst = int(b.get("i", -1))
        except (TypeError, ValueError):
            continue
        try:
            if inst in active:
                # a real construction site: level 0 and unfinished is correct
                continue
            if not b.get("c"):
                b["c"] = True
                changed += 1
            if int(b.get("l", 0) or 0) < 1:
                b["l"] = 1
                changed += 1
            if not b.get("h"):
                b["h"] = domain.health_for(int(b.get("y", 0)), int(b.get("l", 1)))
                changed += 1
        except Exception:
            log.exception("could not repair building %s (type %s)", inst, b.get("y"))
    # a job whose building is gone would keep the client's construction state
    # alive forever, so it goes too
    known = set()
    for b in city.get("buildings", []) or []:
        try:
            known.add(int(b.get("i", -1)))
        except (TypeError, ValueError):
            pass
    for j in list(city.get("construction_jobs") or []):
        try:
            jid = int(j.get("instanceId", -1))
        except (TypeError, ValueError):
            jid = -1
        if jid not in known:
            city["construction_jobs"].remove(j)
            log.info("dropped a job for a building that does not exist: %s", jid)
            changed += 1
    if changed:
        log.info("repaired %d building state(s) the client cannot draw", changed)
    return changed


def complete_jobs(city):
    """Finish any construction/upgrade whose timer has run out."""
    ts = now_ms()
    done = []
    for j in list(city.get("construction_jobs", [])):
        if int(j.get("finish_at_ms", 0)) > ts:
            continue
        b = find_building(city, int(j["instanceId"]))
        if b is not None:
            b["l"] = int(j["targetLevel"])
            b["c"] = True
            b["h"] = domain.health_for(int(b.get("y", 0)), b["l"])
            bump(city, "buildings_built" if int(j.get("type", 0)) == 0 else "upgrades_done", 1)
        city["construction_jobs"].remove(j)
        done.append(j)
    return done


def grant_starter_army(city, unit=10, wanted=10):
    """One-time army so a new player can attack. The client refuses to send
    startAttack with no units, and it can only house them in a finished
    Mercenary Barracks (type 19), so without one nothing is granted."""
    if city.get("starter_army") or any(int(v) > 0 for v in (city.get("units") or {}).values()):
        return 0
    from . import domain
    rooms = [b for b in city.get("buildings", [])
             if int(b.get("y", 0)) == 19 and b.get("c") and int(b.get("l", 0)) > 0]
    if not rooms:
        return 0
    data = domain.load()
    space = next(u for u in data["units"] if u["id"] == unit)
    space = (space.get("spaces_per_level") or space.get("spaces") or [10])
    space = int(space[0] if isinstance(space, list) else space)
    camp = next(b for b in data["buildings"] if b["id"] == 19)
    capacity = camp.get("mercenary_capacities_per_level") or [wanted * space] 
    total = sum(int(capacity[min(int(b["l"]), len(capacity)) - 1]) for b in rooms)
    count = min(wanted, total // max(space, 1))
    if count > 0:
        city["units"] = {str(unit): count}
        city.setdefault("unit_levels", {}).setdefault(str(unit), 1)
        if int(city["unit_levels"][str(unit)]) < 1:
            city["unit_levels"][str(unit)] = 1
        city["starter_army"] = True
    return count
