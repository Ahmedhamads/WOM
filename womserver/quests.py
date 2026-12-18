"""Quests: objectives evaluated from real city state, rewards defined here.

The client ships the quest and task *names* (data/lang-en.bin: 79 quest titles,
179 task titles with hints) but no objectives and no reward table, so:

  * every task id and title below is the client's own, copied from its language
    file, so the quest screen shows the words the player expects;
  * the objective of each task is a server-side rule evaluated against the city
    (buildings, levels, units, production counters, battle counters);
  * grouping tasks into quests, the order of the chain, and the rewards are
    server-defined, which docs/coverage.md states plainly.

A quest is visible once every quest before it is claimed or skipped. Claiming
pays the reward once; skipping closes the quest without paying.
"""

from . import domain

# Building ids used below, straight out of the client's domain table.
LUMBER_BLADE = 11
STONE_GRINDER = 12
STATUE_OF_MIGHT = 13
IRON_SMELTER = 14
STOCK_PILE = 15
RECRUITMENT_CHAMBER = 17
CATAPULT = 23
WATCH_POST = 37
BOMBARD_TOWER = 32
BEDOUIN_BRUTE = 10
JANISSARY = 11
WALL = 41

VISIBLE_LIMIT = 5


def _t(task_id, title, **objective):
    spec = {"id": int(task_id), "title": title}
    spec.update(objective)
    return spec


QUESTS = [
    {
        "id": 10, "title": "First things first",
        "reward": {"gold": 50, "resources": {"1": 200, "2": 200}, "experience": 10},
        "tasks": [
            _t(1001, "Build a Stone Grinder", kind="count", type=STONE_GRINDER, need=1),
            _t(1002, "Upgrade a Stone Grinder to level 2", kind="level", type=STONE_GRINDER, need=2),
        ],
    },
    {
        "id": 100, "title": "Humble Beginnings",
        "reward": {"gold": 75, "resources": {"1": 400, "2": 400}, "experience": 15},
        "tasks": [
            _t(10001, "Build a second Lumber Blade", kind="count", type=LUMBER_BLADE, need=2),
            _t(10002, "Have two Stone Grinders", kind="count", type=STONE_GRINDER, need=2),
            _t(10003, "Have 2 Lumber Blades upgraded to level 2",
               kind="count_level", type=LUMBER_BLADE, level=2, need=2),
        ],
    },
    {
        "id": 200, "title": "Medieval German Industry",
        "reward": {"gold": 100, "resources": {"3": 300}, "experience": 20},
        "tasks": [
            _t(1251, "Build an Iron Smelter", kind="count", type=IRON_SMELTER, need=1),
            _t(1252, "Build a Statue of Might", kind="count", type=STATUE_OF_MIGHT, need=1),
        ],
    },
    {
        "id": 350, "title": "Use Brute Force",
        "reward": {"gold": 80, "resources": {"3": 200}, "experience": 15},
        "tasks": [
            _t(402, "Hire 4 Bedouin Brutes", kind="units", unit=BEDOUIN_BRUTE, need=4),
        ],
    },
    {
        "id": 400, "title": "The Might Strategist",
        "reward": {"gold": 100, "resources": {"1": 500}, "experience": 20},
        "tasks": [
            _t(601, "Harvest 50 Lumber", kind="produced", resource=1, need=50),
            _t(1253, "Have 4 resource producers upgraded to Level 2",
               kind="kind_count", kind_name="resource_producer", min_level=2, need=4),
        ],
    },
    {
        "id": 500, "title": "Save your Resources",
        "reward": {"gold": 100, "resources": {"2": 500}, "experience": 20},
        "tasks": [
            _t(5001, "Build a Stock Pile", kind="count", type=STOCK_PILE, need=1),
        ],
    },
    {
        "id": 600, "title": "Access Higher Technology",
        "reward": {"gold": 150, "resources": {"1": 500, "2": 500}, "experience": 30},
        "tasks": [
            _t(6001, "Upgrade your City Center to level 2", kind="city_level", need=2),
            _t(15002, "Upgrade 1 resource producer to level 3",
               kind="kind_count", kind_name="resource_producer", min_level=3, need=1),
        ],
    },
    {
        "id": 800, "title": "Janissaries Have Arrived",
        "reward": {"gold": 150, "resources": {"3": 400}, "experience": 30},
        "tasks": [
            _t(8001, "Build a Recruitment Chamber", kind="count", type=RECRUITMENT_CHAMBER, need=1),
            _t(8002, "Recruit Janissary in the Recruitment Chamber",
               kind="units", unit=JANISSARY, need=1),
        ],
    },
    {
        "id": 850, "title": "Combined Arms",
        "reward": {"gold": 150, "resources": {"3": 500}, "experience": 30},
        "tasks": [
            _t(8501, "Hire 10 Bedouin Brutes", kind="units", unit=BEDOUIN_BRUTE, need=10),
            _t(8502, "Hire 3 Janissaries", kind="units", unit=JANISSARY, need=3),
        ],
    },
    {
        "id": 1700, "title": "Defense First & Always",
        "reward": {"gold": 200, "resources": {"2": 800}, "experience": 40},
        "tasks": [
            _t(4001, "Build a Bombard Tower", kind="count", type=BOMBARD_TOWER, need=1),
            _t(17002, "Have 2 Archers Towers", kind="towers", need=2),
            _t(17003, "Build 5 Walls", kind="walls", need=5),
        ],
    },
    {
        "id": 2600, "title": "Upgrade Security",
        "reward": {"gold": 200, "resources": {"2": 1000}, "experience": 40},
        "tasks": [
            _t(26002, "Build 5 Buried Spikes", kind="traps", need=5),
            _t(26003, "Upgrade 2 towers to level 2", kind="towers", need=2, min_level=2),
        ],
    },
    {
        "id": 2700, "title": "Higher Standards",
        "reward": {"gold": 250, "resources": {"1": 1000}, "experience": 50},
        "tasks": [
            _t(27001, "Upgrade your City Center to level 3", kind="city_level", need=3),
            _t(27003, "Harvest 10,000 resources", kind="produced_total", need=10000),
        ],
    },
    {
        "id": 1000, "title": "For more Productivity",
        "reward": {"gold": 300, "resources": {"1": 1500}, "experience": 60},
        "tasks": [
            _t(19001, "Upgrade all Lumber Blades to level 3",
               kind="all_level", type=LUMBER_BLADE, level=3),
            _t(19002, "Upgrade all Stone Grinders to level 3",
               kind="all_level", type=STONE_GRINDER, level=3),
            _t(19003, "Harvest 500 Lumber", kind="produced", resource=1, need=500),
        ],
    },
    {
        "id": 1100, "title": "For a better Army",
        "reward": {"gold": 300, "resources": {"4": 1500}, "experience": 60},
        "tasks": [
            _t(20001, "Upgrade all Statue of Mights to level 3",
               kind="all_level", type=STATUE_OF_MIGHT, level=3),
            _t(20002, "Upgrade all Iron Smelters to level 3",
               kind="all_level", type=IRON_SMELTER, level=3),
            _t(20003, "Harvest 500 Iron", kind="produced", resource=4, need=500),
        ],
    },
    {
        "id": 1500, "title": "Hoard more Resources",
        "reward": {"gold": 250, "resources": {"2": 2000}, "experience": 50},
        "tasks": [
            _t(15001, "Have 8 resource producers at level 2",
               kind="kind_count", kind_name="resource_producer", min_level=2, need=8),
            _t(15003, "Build a second Stock Pile", kind="count", type=STOCK_PILE, need=2),
        ],
    },
    {
        "id": 2900, "title": "Artillery Support",
        "reward": {"gold": 350, "resources": {"2": 2000}, "experience": 70},
        "tasks": [
            _t(29001, "Build a Catapult", kind="count", type=CATAPULT, need=1),
        ],
    },
    {
        "id": 5300, "title": "Men the Ranks!",
        "reward": {"gold": 350, "resources": {"3": 2000}, "experience": 70},
        "tasks": [
            _t(53001, "Build a Watch Post", kind="count", type=WATCH_POST, need=1),
            _t(53002, "Put 10 Mercs into the Watch Post", kind="watch_post", need=10),
        ],
    },
    {
        "id": 4000, "title": "Elite Standards",
        "reward": {"gold": 500, "resources": {"1": 3000, "2": 3000}, "experience": 100},
        "tasks": [
            _t(40001, "Upgrade your City Center to Level 5", kind="city_level", need=5),
            _t(40002, "Gain 3 victories against Clans", kind="stat", name="wins", need=3),
        ],
    },
]

_BY_ID = {int(q["id"]): q for q in QUESTS}


def all_quests():
    return list(QUESTS)


def quest(quest_id):
    return _BY_ID.get(int(quest_id))


def find_quest_of_task(task_id):
    for q in QUESTS:
        for task in q["tasks"]:
            if int(task["id"]) == int(task_id):
                return q
    return None


def resolve_quest_id(quest_id):
    """claimQuest may name a quest or one of its tasks."""
    q = quest(quest_id)
    if q is not None:
        return q
    return find_quest_of_task(quest_id)


# ------------------------------------------------------------------ evaluation
def _buildings(city):
    return [b for b in city.get("buildings", [])]


def _count_of(city, type_id):
    return sum(1 for b in _buildings(city) if int(b.get("y", 0)) == int(type_id))


def _levels_of(city, type_id):
    return [max(0, int(b.get("l", 0))) for b in _buildings(city)
            if int(b.get("y", 0)) == int(type_id)]


def _kind_types(kind_name):
    return domain.type_ids_of_kind(kind_name)


def progress(city, task):
    """How far the player is on one task, as a number to compare with `need`."""
    kind = task.get("kind")
    if kind == "count":
        return _count_of(city, task["type"])
    if kind == "level":
        return max(_levels_of(city, task["type"]) or [0])
    if kind == "count_level":
        return sum(1 for lvl in _levels_of(city, task["type"]) if lvl >= int(task["level"]))
    if kind == "all_level":
        levels = _levels_of(city, task["type"])
        if not levels:
            return 0
        return min(min(levels), int(task["level"]))
    if kind == "kind_count":
        types = _kind_types(task["kind_name"])
        min_level = int(task.get("min_level", 1))
        return sum(1 for b in _buildings(city)
                   if int(b.get("y", 0)) in types and int(b.get("l", 0)) >= min_level)
    if kind == "units":
        return int((city.get("units") or {}).get(str(int(task["unit"])), 0) or 0)
    if kind == "units_total":
        return sum(int(v) for v in (city.get("units") or {}).values())
    if kind == "produced":
        return int(((city.get("stats") or {}).get("produced") or {}).get(str(int(task["resource"])), 0) or 0)
    if kind == "produced_total":
        produced = ((city.get("stats") or {}).get("produced") or {})
        return sum(int(v) for v in produced.values())
    if kind == "stat":
        return int((city.get("stats") or {}).get(task["name"], 0) or 0)
    if kind == "city_level":
        return int(city.get("owner_level", 1) or 1)
    if kind == "workers":
        return int(city.get("number_of_workers", 1) or 1)
    if kind == "decorations":
        return len(city.get("decorations") or [])
    if kind == "walls":
        return sum(1 for b in _buildings(city) if domain.kind_of(int(b.get("y", 0))) == "wall")
    if kind == "towers":
        min_level = int(task.get("min_level", 1))
        return sum(1 for b in _buildings(city)
                   if domain.kind_of(int(b.get("y", 0))) == "defensive_building"
                   and int(b.get("l", 0)) >= min_level)
    if kind == "traps":
        return sum(1 for b in _buildings(city) if int(b.get("y", 0)) in (39, 40))
    if kind == "watch_post":
        posts = city.get("watch_post_units") or {}
        return sum(int(v) for units in posts.values() for v in (units or {}).values())
    return 0


def task_state(city, task):
    have = int(progress(city, task))
    need = int(task.get("need", 1) or 1)
    return {"have": have, "need": need, "done": have >= need,
            "progress": min(have, need), "target": need}


def quest_state(city, quest_def):
    tasks = [task_state(city, t) for t in quest_def["tasks"]]
    return {"done": all(t["done"] for t in tasks) if tasks else False,
            "progress": sum(1 for t in tasks if t["done"]), "target": len(tasks),
            "tasks": tasks}


def _closed(city):
    claimed = {int(x) for x in (city.get("claimed_quests") or [])}
    skipped = {int(x) for x in (city.get("skipped_quests") or [])}
    return claimed, skipped


def visible_quests(city, limit=VISIBLE_LIMIT):
    """The quests the player can see: the first unclosed ones in chain order."""
    claimed, skipped = _closed(city)
    out = []
    for quest_def in QUESTS:
        qid = int(quest_def["id"])
        if qid in claimed or qid in skipped:
            continue
        out.append(quest_def)
        if len(out) >= limit:
            break
    return out


def payload(city, limit=VISIBLE_LIMIT):
    """getVisibleQuestsResponse.quests, and the same list in userStatus."""
    rows = []
    for quest_def in visible_quests(city, limit):
        state = quest_state(city, quest_def)
        reward = quest_def.get("reward") or {}
        rows.append({
            "questId": int(quest_def["id"]),
            "title": quest_def["title"],
            "progress": state["progress"],
            "target": state["target"],
            "completed": state["done"],
            "rewardGold": int(reward.get("gold", 0)),
            "rewardResources": {str(k): int(v) for k, v in (reward.get("resources") or {}).items()},
            "rewardExperience": int(reward.get("experience", 0)),
            "tasks": [
                {"taskId": int(t["id"]), "title": t["title"], "progress": s["progress"],
                 "target": s["target"], "completed": s["done"]}
                for t, s in zip(quest_def["tasks"], state["tasks"])
            ],
        })
    return rows


def claim(city, quest_id):
    """Pay a finished quest once. Returns (ok, message, reward)."""
    quest_def = resolve_quest_id(quest_id)
    if quest_def is None:
        return False, "No such quest", {}
    qid = int(quest_def["id"])
    claimed, skipped = _closed(city)
    if qid in claimed:
        return False, "That quest is already claimed", {}
    if qid in skipped:
        return False, "That quest was skipped", {}
    if not quest_state(city, quest_def)["done"]:
        return False, "That quest is not finished yet", {}
    reward = quest_def.get("reward") or {}
    gold = int(reward.get("gold", 0) or 0)
    if gold:
        city["gold"] = int(city.get("gold", 0)) + gold
    resources = city.setdefault("resources", {})
    for rid, amount in (reward.get("resources") or {}).items():
        key = str(rid)
        resources[key] = int(resources.get(key, 0)) + int(amount)
    xp = int(reward.get("experience", 0) or 0)
    if xp:
        city["experience"] = int(city.get("experience", 0)) + xp
    city.setdefault("claimed_quests", []).append(qid)
    return True, "", {"gold": gold,
                      "resources": {str(k): int(v) for k, v in (reward.get("resources") or {}).items()},
                      "experience": xp}


def skip(city, quest_id):
    """Close a quest without paying it. Returns (ok, message)."""
    quest_def = resolve_quest_id(quest_id)
    if quest_def is None:
        return False, "No such quest"
    qid = int(quest_def["id"])
    claimed, skipped = _closed(city)
    if qid in claimed or qid in skipped:
        return True, ""
    city.setdefault("skipped_quests", []).append(qid)
    return True, ""


def skip_all(city):
    """Skip every quest that is still open."""
    count = 0
    for _ in range(len(QUESTS) + 1):
        rows = visible_quests(city, limit=len(QUESTS))
        if not rows:
            break
        ok, _ = skip(city, rows[0]["id"])
        if not ok:
            break
        count += 1
    return count
