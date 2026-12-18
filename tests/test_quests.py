"""Quest objectives and rewards.

The objectives are evaluated from real city state (buildings, levels, units,
production counters), the chain opens one quest at a time, and a claim pays once.
"""

import support
from womserver import quests

STONE_GRINDER = 12
LUMBER_BLADE = 11


def _build(sess, type_id, x=20, y=20):
    out = support.run(sess, "constructBuilding",
                      {"buildingTypeId": type_id, "position": {"x": x, "y": y}})
    payload = support.find(out, "constructBuildingResponse")
    assert payload is not None and not payload.get("_r"), payload
    support.finish_jobs(sess.city)


def _upgrade(sess, instance_id):
    out = support.run(sess, "upgradeBuilding", {"instanceId": instance_id})
    payload = support.find(out, "upgradeBuildingResponse")
    assert payload is not None and not payload.get("_r"), payload
    support.finish_jobs(sess.city)


def _instance(sess, type_id):
    for b in sess.city["buildings"]:
        if int(b["y"]) == int(type_id):
            return int(b["i"])
    return None


def test_first_quest_is_visible_and_unfinished():
    sess = support.session()
    out = support.run(sess, "getVisibleQuests", {})
    rows = support.find(out, "getVisibleQuestsResponse")["quests"]
    assert rows, "a new player must see a quest"
    assert rows[0]["questId"] == 10
    assert rows[0]["title"] == "First things first"
    assert rows[0]["completed"] is False
    assert rows[0]["progress"] == 0 and rows[0]["target"] == 2
    assert len(rows[0]["tasks"]) == 2


def test_building_and_upgrading_finishes_the_quest():
    sess = support.session()
    _build(sess, STONE_GRINDER)
    rows = support.find(support.run(sess, "getVisibleQuests", {}), "getVisibleQuestsResponse")["quests"]
    assert rows[0]["progress"] == 1
    assert rows[0]["completed"] is False, "level 2 is still missing"

    _upgrade(sess, _instance(sess, STONE_GRINDER))
    rows = support.find(support.run(sess, "getVisibleQuests", {}), "getVisibleQuestsResponse")["quests"]
    assert rows[0]["completed"] is True
    assert all(task["completed"] for task in rows[0]["tasks"])


def test_claim_pays_once():
    sess = support.session()
    _build(sess, STONE_GRINDER)
    _upgrade(sess, _instance(sess, STONE_GRINDER))

    gold_before = int(sess.city["gold"])
    lumber_before = int(sess.city["resources"]["1"])
    out = support.run(sess, "claimQuest", {"questId": 10})
    payload = support.find(out, "claimQuestResponse")
    assert payload["result"] is True, payload
    assert int(sess.city["gold"]) == gold_before + 50
    assert int(sess.city["resources"]["1"]) == lumber_before + 200
    assert 10 in sess.city["claimed_quests"]

    again = support.find(support.run(sess, "claimQuest", {"questId": 10}), "claimQuestResponse")
    assert again["result"] is False
    assert int(sess.city["gold"]) == gold_before + 50, "no double payment"


def test_unfinished_quest_cannot_be_claimed():
    sess = support.session()
    payload = support.find(support.run(sess, "claimQuest", {"questId": 10}), "claimQuestResponse")
    assert payload["result"] is False
    assert 10 not in sess.city["claimed_quests"]


def test_claim_accepts_a_task_id():
    sess = support.session()
    _build(sess, STONE_GRINDER)
    _upgrade(sess, _instance(sess, STONE_GRINDER))
    payload = support.find(support.run(sess, "claimQuest", {"questId": 1002}), "claimQuestResponse")
    assert payload["result"] is True, payload
    assert 10 in sess.city["claimed_quests"]


def test_chain_runs_in_order_and_closes_behind_you():
    sess = support.session()
    rows = support.find(support.run(sess, "getVisibleQuests", {}), "getVisibleQuestsResponse")["quests"]
    ids = [row["questId"] for row in rows]
    assert ids[0] == 10
    assert ids == sorted(ids, key=lambda qid: [q["id"] for q in quests.all_quests()].index(qid)), \
        "the list follows the chain order"
    assert len(rows) == quests.VISIBLE_LIMIT, "the log shows the next few quests, not all of them"

    _build(sess, STONE_GRINDER)
    _upgrade(sess, _instance(sess, STONE_GRINDER))
    support.run(sess, "claimQuest", {"questId": 10})
    rows = support.find(support.run(sess, "getVisibleQuests", {}), "getVisibleQuestsResponse")["quests"]
    assert 10 not in [row["questId"] for row in rows]
    assert rows[0]["questId"] == 100


def test_skip_closes_without_paying():
    sess = support.session()
    gold_before = int(sess.city["gold"])
    payload = support.find(support.run(sess, "skipQuestTask", {"questId": 10}), "skipQuestTaskResponse")
    assert not payload.get("_r"), payload
    assert 10 in sess.city["skipped_quests"]
    assert 10 not in sess.city["claimed_quests"]
    assert int(sess.city["gold"]) == gold_before
    rows = support.find(support.run(sess, "getVisibleQuests", {}), "getVisibleQuestsResponse")["quests"]
    assert rows[0]["questId"] == 100


def test_skip_all_quest_tasks_closes_the_visible_chain():
    sess = support.session()
    support.run(sess, "skipAllQuestTasks", {})
    rows = support.find(support.run(sess, "getVisibleQuests", {}), "getVisibleQuestsResponse")["quests"]
    assert rows == []


def test_production_counters_feed_harvest_tasks():
    sess = support.session()
    sess.city["resources"] = {"1": 100, "2": 100, "3": 100, "4": 100}
    support.add_building(sess.city, LUMBER_BLADE, x=40, y=40)
    sess.city["prod_ms"] = sess.city["prod_ms"] - 3 * 3600 * 1000   # three hours pass
    from womserver import city as cityrules
    cityrules.produce(sess.city)
    produced = int(sess.city["stats"]["produced"]["1"])
    assert produced > 0, sess.city["stats"]

    task = next(t for q in quests.all_quests() for t in q["tasks"] if t["id"] == 601)
    state = quests.task_state(sess.city, task)
    assert state["have"] == produced
    assert state["done"] is (produced >= 50)


def test_units_feed_hire_tasks():
    sess = support.session()
    sess.city["units"] = {"10": 4}
    task = next(t for q in quests.all_quests() for t in q["tasks"] if t["id"] == 402)
    assert quests.task_state(sess.city, task)["done"] is True


def test_quest_payload_is_json_and_matches_the_client_keys():
    import json
    sess = support.session()
    rows = support.find(support.run(sess, "getVisibleQuests", {}), "getVisibleQuestsResponse")["quests"]
    json.dumps(rows)
    for key in ("questId", "title", "progress", "target", "completed", "rewardGold"):
        assert key in rows[0], key


def test_user_status_shows_the_same_quests():
    sess = support.session()
    status = support.find(support.run(sess, "userStatus", {}), "userStatusResponse")["status"]
    assert status["visibleQuests"], "the quest screen reads this list"
    assert status["visibleQuests"][0]["questId"] == 10


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("quest tests OK")
