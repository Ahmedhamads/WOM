"""The rest of the message types: economy, quests, tavern, alliances, beasts,
watch posts and the NPC attack flow.

Imported for its side effect of registering handlers; behaviour follows the
client's offline reference (see docs/message-map.json) wherever that reference
has real logic, and answers cleanly where a feature is not built yet so the
client never hangs.
"""

import logging
import math
import random

from . import city as cityrules
from . import combat, db, domain, eventitems, render
from .handlers import HANDLERS, _after_change, handler
from .registry import ONLINE

log = logging.getLogger("wom.handlers2")


def _ok(name, extra=None, sess=None):
    out = [("%sResponse" % name, render.ok(**(extra or {})))]
    if sess is not None:
        out += _after_change(sess)
    return out


def _no(name, message, extra=None):
    return [("%sResponse" % name, render.refuse(message, **(extra or {})))]


# ---------------------------------------------------------------- repairs
@handler("startRepairs")
def start_repairs(sess, content):
    for b in sess.city.get("buildings", []):
        b["h"] = domain.health_for(int(b.get("y", 0)), max(1, int(b.get("l", 1))))
    return _ok("startRepairs", sess=sess)


# ---------------------------------------------------------------- banking
@handler("bankResources")
def bank_resources(sess, content):
    return _ok("bankResources", sess=sess)


@handler("bankAllResources")
def bank_all_resources(sess, content):
    return _ok("bankAllResources", sess=sess)


@handler("bankGold")
def bank_gold(sess, content):
    stock = float(sess.city.get("gold_stock", 0) or 0)
    banked = int(stock)
    if banked > 0:
        sess.city["gold"] = int(sess.city.get("gold", 0)) + banked
        sess.city["gold_stock"] = stock - banked
    # The client rebuilds its gold countdown from this number
    # (HandleGoldBankedEventNotificationCommand: new GoldCapacityInfo(remainingTime,
    # getTimer())). Sending 0 told it the stock was already full, which drew the
    # "!" permanently and made every later tap compute 4 unharvested gold, so the
    # tap sent bankGold again and returned before any window could open: a loop
    # that a fresh status alone could not break.
    remaining = render.gold_remaining_ms(sess.city)
    return [("bankGoldResponse", render.ok()),
            ("goldBankedEventNotification", {"remainingTime": remaining, "bankedGold": banked}),
            ("goldTimerUpdatedEventNotification", {"remainingTime": remaining})] + _after_change(sess)


# ---------------------------------------------------------------- items/workers
# The client builds the store list itself (GetStoreItemsCommand) and sends
# buyItem with one of these ids. The resource packs are three per resource:
# +10% of capacity, +50% of capacity, and fill to capacity.
STORE_RESOURCE_ITEMS = {
    3001: ("1", 0.10), 3002: ("1", 0.50), 3003: ("1", None),   # Lumber
    3004: ("2", 0.10), 3005: ("2", 0.50), 3006: ("2", None),   # Stone
    3007: ("3", 0.10), 3008: ("3", 0.50), 3009: ("3", None),   # Might
    3010: ("4", 0.10), 3011: ("4", 0.50), 3012: ("4", None),   # Iron
}
STORE_CAPACITY_ITEM = 3013
STORE_MAX_CAPACITY_BOOSTS = 10


def _resource_price(amount):
    """The client's own formula (StoreUtil.resourcePrice): int(sqrt(amount/2)^0.75)."""
    if amount <= 0:
        return 0
    return int(math.pow(math.sqrt(amount / 2.0), 0.75))


def _resource_amounts(city):
    res = city.get("resources") or {}
    return {str(k): int(res.get(str(k), 0) or 0) for k in (1, 2, 3, 4)}


@handler("buyItem")
def buy_item(sess, content):
    content = content or {}
    item = int(content.get("itemId", 0) or 0)
    if item == 1001:
        return _hire_worker(sess)
    if item in STORE_RESOURCE_ITEMS:
        return _buy_resource(sess, item)
    if item == STORE_CAPACITY_ITEM:
        return _buy_capacity(sess, item)
    return _no("buyItem", "That item is not for sale here", {"itemId": item})


def _buy_resource(sess, item):
    """A resource pack bought with gold: the wood and stone he tried to buy."""
    key, share = STORE_RESOURCE_ITEMS[item]
    per_resource = int(eventitems.total_capacity(sess.city)) >> 2
    res = sess.city.setdefault("resources", {})
    current = int(res.get(key, 0) or 0)
    if per_resource <= 0:
        return _no("buyItem", "Storage is not ready yet", {"itemId": item})
    if current >= per_resource:
        return _no("buyItem", "Your storage is full", {"itemId": item})
    if share is None:
        amount = per_resource - current
    else:
        amount = int(per_resource * share)
    amount = min(amount, per_resource - current)
    if amount <= 0:
        return _no("buyItem", "Your storage is full", {"itemId": item})
    price = _resource_price(amount)
    gold = int(sess.city.get("gold", 0) or 0)
    if price > gold:
        return _no("buyItem", "Not enough gold", {"itemId": item})
    sess.city["gold"] = gold - price
    res[key] = current + amount
    log.info("store: player %s bought resource %s +%s for %s gold (gold %s -> %s)",
             sess.player_id, key, amount, price, gold, sess.city["gold"])
    return [("buyItemResponse", render.ok(itemId=item)),
            ("resourcesChangedEventNotification", {"resources": _resource_amounts(sess.city)})] \
        + _after_change(sess)


def _buy_capacity(sess, item):
    """The stockpile boost: more room for every resource, the last item in the tab."""
    count = int(sess.city.get("stockpile_boost_count", 0) or 0)
    if count >= STORE_MAX_CAPACITY_BOOSTS:
        return _no("buyItem", "No more storage upgrades", {"itemId": item})
    price = count * 50 + 50
    gold = int(sess.city.get("gold", 0) or 0)
    if price > gold:
        return _no("buyItem", "Not enough gold", {"itemId": item})
    base = int(sess.city.get("total_resource_capacity", 10000) or 10000)
    sess.city["stockpile_boost_count"] = count + 1
    # the bare capacity comes from the buildings, so recompute rather than
    # scaling whatever number happened to be stored
    eventitems.apply_capacity(sess.city)
    sess.city["gold"] = gold - price
    log.info("store: player %s bought a stockpile boost for %s gold (capacity %s -> %s)",
             sess.player_id, price, base, sess.city["total_resource_capacity"])
    return [("buyItemResponse", render.ok(itemId=item))] + _after_change(sess)


def _hire_worker(sess):
    w = domain.load().get("worker") or {}
    costs = w.get("base_cost_per_instance") or []
    n = int(sess.city.get("number_of_workers", 1))
    mx = int(w.get("max_instance", 5))
    if n >= mx:
        return _no("buyItem", "No more workers can be hired", {"itemId": 1001})
    cost = int(costs[n]) if len(costs) > n else 0
    if cost > int(sess.city.get("gold", 0)):
        return _no("buyItem", "Not enough gold", {"itemId": 1001})
    sess.city["gold"] = int(sess.city.get("gold", 0)) - cost
    sess.city["number_of_workers"] = n + 1
    return [("buyItemResponse", render.ok(itemId=1001)),
            ("numberOfWorkersChangedEventNotification", {"numberOfWorkers": n + 1})] + _after_change(sess)


@handler("removeQueuedHires")
def remove_queued_hires(sess, content):
    content = content or {}
    uid = int(content.get("unitTypeId", 0) or 0)
    inst = int(content.get("instanceId", 0) or 0)
    for j in list(sess.city.get("train_jobs", [])):
        if (not uid or int(j.get("unitTypeId", 0)) == uid) and (not inst or int(j.get("instanceId", 0)) == inst):
            sess.city["train_jobs"].remove(j)
    return _ok("removeQueuedHires", sess=sess)


# ---------------------------------------------------------------- city
def _finish_now_gold_cost(job):
    """Gold for finishing a job right away: one per remaining minute, at least one."""
    left_ms = max(0, int(job.get("finish_at_ms", 0)) - cityrules.now_ms())
    return max(1, int((left_ms + 59999) // 60000))


@handler("activateBuilding")
def activate_building(sess, content):
    """FINISH in the "finish your building" window.

    The client sends this with just an instanceId, or with byGold when the
    player pays. Either way the construction job behind the building has to be
    finished here: leaving it in construction_jobs keeps the building drawn as a
    construction site with a timer that never ends, and leaves the level at 0.
    """
    content = content or {}
    inst = int(content.get("instanceId", 0) or 0)
    b = cityrules.find_building(sess.city, inst)
    if b is None:
        return _no("activateBuilding", "Unknown building")
    job = None
    for j in sess.city.get("construction_jobs") or []:
        if int(j.get("instanceId", 0)) == inst:
            job = j
            break
    finished = []
    if job is not None:
        if content.get("byGold"):
            price = _finish_now_gold_cost(job)
            if int(sess.city.get("gold", 0) or 0) < price:
                return _no("activateBuilding", "Not enough gold")
            sess.city["gold"] = int(sess.city.get("gold", 0) or 0) - price
        job["finish_at_ms"] = 0
        finished = cityrules.complete_jobs(sess.city)
        log.info("finish now: player %s instance %s (byGold=%s)",
                 sess.player_id, inst, bool(content.get("byGold")))
    if not b.get("c"):
        # nothing was being built: the building simply stands from here
        if int(b.get("l", 0) or 0) < 1:
            b["l"] = 1
            b["h"] = cityrules.domain.health_for(int(b.get("y", 0)), 1)
        b["c"] = True
    out = [("activateBuildingResponse", render.ok())]
    if finished:
        from . import handlers as _handlers
        out = _handlers._job_finished_messages(sess, finished) + out
    return out + _after_change(sess)


@handler("applyCityPlan")
def apply_city_plan(sess, content):
    content = content or {}
    slot = int(content.get("slot", 0) or 0)
    plan = sess.city.setdefault("city_plans", {}).get(str(slot))
    if not plan:
        return _no("applyCityPlan", "That plan slot is empty")
    for row in plan.get("plan") or []:
        try:
            inst, x, y = int(row[0]), int(row[1]), int(row[2])
        except (TypeError, ValueError, IndexError):
            continue
        b = cityrules.find_building(sess.city, inst)
        if b is not None:
            b["x"], b["py"] = x, y
    return _ok("applyCityPlan", sess=sess)


# ---------------------------------------------------------------- quests/tavern
@handler("claimQuest")
def claim_quest(sess, content):
    qid = int((content or {}).get("questId", 0) or 0)
    # No quest definitions are wired up yet, so nothing can be claimed.
    return [("claimQuestResponse", {"result": False, "questId": qid, "resultCode": 0, "resultMessage": ""})]


@handler("tavernSpin")
def tavern_spin(sess, content):
    rid = random.randint(1, 4)
    amount = random.choice([50, 100, 150, 200])
    res = sess.city.setdefault("resources", {})
    res[str(rid)] = int(res.get(str(rid), 0)) + amount
    return [("tavernSpinResponse", render.ok(resourceId=rid, amount=amount))] + _after_change(sess)


# ---------------------------------------------------------------- alliances
def _alliance_row(a):
    return {
        "allianceId": a["id"], "name": a["name"], "description": a.get("description", ""),
        "leader": [a["leader_id"], None, "0:" + str(a.get("leader_name", ""))],
        "memberCount": a.get("memberCount", 1), "minLevel": a.get("min_level", 1),
        "minScore": a.get("min_score", 0), "allianceBP": 0, "dailyBP": 0,
        "coa": None, "membershipType": 0,
    }


@handler("getAlliancesPage")
def get_alliances_page(sess, content):
    rows = [_alliance_row(a) for a in db.alliance_page(50)]
    return [("getAlliancesPageResponse", {
        "resultCode": 0, "resultMessage": "", "sortType": 0, "sortDirection": 0,
        "alliancesPage": {"alliances": rows, "pageOrder": 1, "totalPageCount": 1,
                          "isLastPage": True},
    })]


@handler("createAlliance")
def create_alliance(sess, content):
    content = content or {}
    name = str(content.get("name") or "").strip()
    if not name:
        return _no("createAlliance", "Enter an alliance name")
    if db.alliance_of(sess.player_id):
        return _no("createAlliance", "You are already in an alliance")
    aid = db.create_alliance(name, str(content.get("description") or ""), sess.player_id,
                             int(content.get("minLevel", 1) or 1), int(content.get("minScore", 0) or 0))
    if aid is None:
        return _no("createAlliance", "That name is taken")
    return [("createAllianceResponse", render.ok(allianceId=aid, name=name))] + _after_change(sess)


@handler("joinAlliance")
def join_alliance(sess, content):
    aid = int((content or {}).get("allianceId", 0) or 0)
    if db.alliance_of(sess.player_id):
        return _no("joinAlliance", "You are already in an alliance")
    if not db.join_alliance(aid, sess.player_id):
        return _no("joinAlliance", "That alliance does not exist")
    return [("joinAllianceResponse", render.ok(allianceId=aid))] + _after_change(sess)


@handler("leaveAlliance")
def leave_alliance(sess, content):
    if not db.alliance_of(sess.player_id):
        return _no("leaveAlliance", "You are not in an alliance")
    db.leave_alliance(sess.player_id)
    return _ok("leaveAlliance", sess=sess)


@handler("getAllianceInfo")
def get_alliance_info(sess, content):
    a = db.alliance_of(sess.player_id)
    if not a:
        return _no("getAllianceInfo", "You are not in an alliance")
    a["memberCount"] = len(db.alliance_members(a["id"]))
    return [("getAllianceInfoResponse", {"resultCode": 0, "resultMessage": "",
                                         "alliance": _alliance_row(a)})]


@handler("getAllianceMembers")
def get_alliance_members(sess, content):
    a = db.alliance_of(sess.player_id)
    if not a:
        return _no("getAllianceMembers", "You are not in an alliance")
    members = []
    for m in db.alliance_members(a["id"]):
        p = db.get_or_create_player(int(m["player_id"]))
        city = db.load_city(int(m["player_id"]))
        members.append({"player": [int(m["player_id"]), None, render.avatar(p.get("name"))],
                        "level": int(city.get("owner_level", 1)),
                        "battlePoints": int(city.get("battle_points", 0)),
                        "role": int(m.get("role", 0)), "online": bool(ONLINE.get(int(m["player_id"])))})
    return [("getAllianceMembersResponse", {"resultCode": 0, "resultMessage": "", "members": members})]


@handler("kickAllianceMember")
def kick_alliance_member(sess, content):
    a = db.alliance_of(sess.player_id)
    if not a or int(a["leader_id"]) != int(sess.player_id):
        return _no("kickAllianceMember", "Only the leader can remove members")
    db.kick_member(a["id"], int((content or {}).get("playerId", 0) or 0))
    return _ok("kickAllianceMember", sess=sess)


@handler("inviteToAlliance")
def invite_to_alliance(sess, content):
    a = db.alliance_of(sess.player_id)
    if not a:
        return _no("inviteToAlliance", "You are not in an alliance")
    return _ok("inviteToAlliance")


@handler("replyToAllianceJoinRequest")
def reply_join_request(sess, content):
    return _ok("replyToAllianceJoinRequest")


@handler("getAllianceCandidates")
def get_alliance_candidates(sess, content):
    return [("getAllianceCandidatesResponse", {"resultCode": 0, "resultMessage": "", "candidates": []})]


@handler("getRequestedAlliances")
def get_requested_alliances(sess, content):
    return [("getRequestedAlliancesResponse", {"resultCode": 0, "resultMessage": "", "alliances": []})]


@handler("searchAlliance")
def search_alliance(sess, content):
    rows = [_alliance_row(a) for a in db.alliance_page(50)]
    return [("searchAllianceResponse", {
        "resultCode": 0, "resultMessage": "",
        "alliancesPage": {"alliances": rows, "pageOrder": 1, "totalPageCount": 1,
                          "isLastPage": True},
    })]


# ---------------------------------------------------------------- not built yet
# These features exist in the client but have no server-side state yet. They
# answer with the right response type and a clear refusal instead of hanging.
_NOT_YET = {
    "captureBeast": "Beasts are not available yet",
    "healBeast": "Beasts are not available yet",
    "freezeBeast": "Beasts are not available yet",
    "thawBeast": "Beasts are not available yet",
    "trainBeast": "Beasts are not available yet",
    "evolveBeast": "Beasts are not available yet",
    "deployUnitsToWatchPost": "Watch posts are not available yet",
    "killUnitsInWatchPost": "Watch posts are not available yet",
    "startVisitingNPCCity": "Visiting other cities is not available yet",
    "endVisitingCity": "Visiting other cities is not available yet",
    "prepareNPCAttack": "NPC attacks are not available yet",
    "startNPCAttack": "NPC attacks are not available yet",
    "endNPCAttack": "NPC attacks are not available yet",
    "skipNPCAttack": "NPC attacks are not available yet",
    "delayNPCAttack": "NPC attacks are not available yet",
    "startTuskhornAttack": "Tusk horn is not available yet",
    "executeUnit": "Execution is not available yet",
}


def _make_not_yet(name, message):
    def fn(sess, content):
        return [("%sResponse" % name, render.refuse(message))]
    return fn


for _n, _m in _NOT_YET.items():
    HANDLERS.setdefault(_n, _make_not_yet(_n, _m))
