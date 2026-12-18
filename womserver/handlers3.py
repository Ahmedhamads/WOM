"""NPC attacks, watch posts, city visiting, unit execution, the tusk horn,
beasts and quests.

Everything here follows the client's own offline reference
(MobileConnectionService.as: offNpcPlan / offStartNpc / offEndNpc / offDeployWatchPost /
offVisitClan / offExecuteUnits / offBeast* / offTuskhornStart) except quests, where the
client ships only task titles and hints, so the objectives are evaluated against real
city state and the rewards are server-defined (noted in docs).
"""

import logging
import random

from . import city as cityrules
from . import db, domain, eventitems, quests, render, traps
from .beasts import beast_def as _beast_def, beast_state as _beast_state, beast_view as _beast_view
from .handlers import HANDLERS, _after_change, handler
from .world import now_ms

log = logging.getLogger("wom.handlers3")

NPC_CLANS = ["NPC_1", "NPC_2", "NPC_3", "NPC_4"]
NPC_CLAN_NAMES = ["Shrieking Dragon", "Raging Bull", "Demon King", "Iron Hand"]
NPC_ATTACK_INTERVAL_MS = 6 * 3600 * 1000
NPC_ATTACK_DELAY_MS = 30 * 60 * 1000
NPC_LAYOUTS = [
    [[10, 0, 0], [19, 14, 0], [19, 14, 14]],
    [[10, 0, 0], [19, 14, 0], [19, 14, 14], [19, 0, 14]],
    [[10, 0, 0], [19, 14, 0], [19, 14, 14], [19, 0, 14], [19, -14, 14]],
]


def _building_id_by_name(name):
    for b in domain.load().get("buildings", []):
        if str(b.get("name", "")).lower() == str(name).lower():
            return int(b["id"])
    return None


# ------------------------------------------------------------------ NPC city
def npc_city(city, clan_index=0):
    """An NPC city scaled to the player's level, same shape as offNpcCity()."""
    level = max(1, int(city.get("owner_level", 1)) + clan_index)
    layout = NPC_LAYOUTS[clan_index % len(NPC_LAYOUTS)]
    buildings = []
    for i, row in enumerate(layout, start=1):
        tid, x, y = int(row[0]), int(row[1]), int(row[2])
        lvl = min(level, domain.max_level(tid))
        buildings.append({"i": i, "y": tid, "l": max(1, lvl), "x": x, "py": y,
                          "h": domain.health_for(tid, max(1, lvl)), "f": 0, "c": True})
    units = {}
    for u in domain.load().get("units", [])[:3]:
        units[str(u["id"])] = max(1, level * 2)
    return {"owner_level": level, "buildings": buildings, "units": units,
            "resources": {"1": 200 * level, "2": 200 * level, "3": 100 * level, "4": 100 * level},
            "grid": {"rows": 200, "cols": 200}, "battle_points": level * 10}


def _npc_batches(npc):
    out = []
    for uid in sorted(npc["units"], key=lambda k: int(k))[:3]:
        amt = int(npc["units"][uid])
        if amt > 0:
            out.append({"direction": 0, "batch": {"id": int(uid), "amount": amt}})
    return out


def _npc_plan(city):
    idx = int(city.get("npc_attack_clan", 0)) % len(NPC_CLANS)
    npc = npc_city(city, idx)
    plan = {"npc": NPC_CLAN_NAMES[idx], "clanIndex": idx,
            "batches": _npc_batches(npc), "created_ms": now_ms()}
    city["npc_attack"] = plan
    city["npc_attack_clan"] = (idx + 1) % len(NPC_CLANS)
    return plan


@handler("prepareNPCAttack")
def prepare_npc_attack(sess, content):
    plan = sess.city.get("npc_attack") or _npc_plan(sess.city)
    return [("prepareNPCAttackResponse", {"npcName": plan["npc"], "batches": plan["batches"]})]


@handler("startNPCAttack")
def start_npc_attack(sess, content):
    plan = sess.city.get("npc_attack") or _npc_plan(sess.city)
    seed = now_ms() % 1000000
    sess.city["npc_attack_active"] = {"npc": plan["npc"], "start_ms": now_ms(), "seed": seed}
    return [("startNPCAttackResponse", {"resultCode": 0, "resultMessage": "",
                                        "npcName": plan["npc"], "batches": plan["batches"],
                                        "seedNumber": seed})]


@handler("endNPCAttack")
def end_npc_attack(sess, content):
    info = ((content or {}).get("info") or {})
    dinfo = info.get("defenderInfo") or {}
    active = sess.city.get("npc_attack_active") or {}
    plan = sess.city.get("npc_attack") or {}
    npc = active.get("npc") or plan.get("npc") or NPC_CLAN_NAMES[0]

    # the clan's raiders walk into the player's traps before they reach a wall
    raiders = {}
    for row in plan.get("batches") or []:
        batch = (row or {}).get("batch") or {}
        try:
            uid, amount = int(batch.get("id", 0) or 0), int(batch.get("amount", 0) or 0)
        except (TypeError, ValueError):
            continue
        if uid > 0 and amount > 0:
            raiders[str(uid)] = raiders.get(str(uid), 0) + amount
    trap_result = traps.resolve(sess.city, raiders, {},
                                damage_multiplier=eventitems.trap_damage_multiplier(sess.city))
    if trap_result["losses"]:
        traps.apply_losses(raiders, trap_result["losses"])
    from .world import bump
    bump(sess.city, "defenses", 1)

    damaged = []
    for row in dinfo.get("healthPoints") or []:
        try:
            inst, left = int(row["id"]), float(row["healthPoints"])
        except (KeyError, TypeError, ValueError):
            continue
        b = cityrules.find_building(sess.city, inst)
        if b is None:
            continue
        top = domain.health_for(int(b.get("y", 0)), max(1, int(b.get("l", 1))))
        left = max(0.0, min(left, top))
        b["h"] = int(left)
        if left <= 0:
            damaged.append({"id": inst, "type": int(b.get("y", 0))})
    sess.city["npc_attack"] = None
    sess.city["npc_attack_active"] = None
    sess.city["npc_attack_next_ms"] = now_ms() + NPC_ATTACK_INTERVAL_MS
    out = [("endNPCAttackResponse", {"resultCode": 0, "resultMessage": "", "npcName": npc,
                                     "defenderInfo": {"npcName": npc},
                                     "raidersLeft": [{"id": int(uid), "amount": int(amount)}
                                                     for uid, amount in sorted(raiders.items())],
                                     **traps.report_block(trap_result)})]
    if damaged:
        out.append(("buildingsDestroyedEventNotification", {"buildings": damaged}))
    out += _after_change(sess)
    return out


@handler("delayNPCAttack")
def delay_npc_attack(sess, content):
    sess.city["npc_attack_next_ms"] = now_ms() + NPC_ATTACK_DELAY_MS
    sess.city["npc_attack_delayed"] = True
    return [("delayNPCAttackResponse", render.ok()),
            ("npcAttackTimeUpdatedEventNotification",
             {"remainingTime": NPC_ATTACK_DELAY_MS, "delayed": True})]


@handler("skipNPCAttack")
def skip_npc_attack(sess, content):
    sess.city["npc_attack"] = None
    sess.city["npc_attack_active"] = None
    sess.city["npc_attack_delayed"] = False
    sess.city["npc_attack_next_ms"] = now_ms() + NPC_ATTACK_INTERVAL_MS
    sess.city["npc_attack_clan"] = (int(sess.city.get("npc_attack_clan", 0)) + 1) % len(NPC_CLANS)
    return [("skipNPCAttackResponse", render.ok()),
            ("npcAttackTimeUpdatedEventNotification",
             {"remainingTime": NPC_ATTACK_INTERVAL_MS, "delayed": False})]


# ------------------------------------------------------------- watch posts
@handler("deployUnitsToWatchPost")
def deploy_units(sess, content):
    content = content or {}
    inst = int(content.get("instanceId", 0) or 0)
    b = cityrules.find_building(sess.city, inst)
    if b is None:
        return [("deployUnitsToWatchPostResponse", render.refuse("Unknown building"))]
    moved = []
    units = sess.city.setdefault("units", {})
    posts = sess.city.setdefault("watch_post_units", {})
    key = str(inst)
    for row in content.get("unitAmounts") or []:
        uid = str(int((row or {}).get("id", 0) or 0))
        amt = int((row or {}).get("amount", 0) or 0)
        have = int(units.get(uid, 0))
        amt = min(amt, have)
        if amt > 0:
            units[uid] = have - amt
            if units[uid] <= 0:
                del units[uid]
            posts.setdefault(key, {})
            posts[key][uid] = int(posts[key].get(uid, 0)) + amt
            moved.append({"id": int(uid), "amount": amt})
    out = [("deployUnitsToWatchPostResponse", render.ok())]
    if moved:
        out.append(("unitsDeployedToWatchPostEventNotification",
                    {"instanceId": inst, "unitAmounts": moved}))
    return out + _after_change(sess)


@handler("killUnitsInWatchPost")
def kill_units_in_watch_post(sess, content):
    content = content or {}
    inst = str(int(content.get("instanceId", 0) or 0))
    posts = sess.city.setdefault("watch_post_units", {})
    removed = []
    for row in content.get("unitAmounts") or []:
        uid = str(int((row or {}).get("id", 0) or 0))
        amt = int((row or {}).get("amount", 0) or 0)
        have = int(posts.get(inst, {}).get(uid, 0))
        amt = min(amt, have)
        if amt > 0:
            posts[inst][uid] = have - amt
            if posts[inst][uid] <= 0:
                del posts[inst][uid]
            removed.append({"id": int(uid), "amount": amt})
    out = [("killUnitsInWatchPostResponse", render.ok())]
    if removed:
        out.append(("unitsKilledInWatchPostEventNotification",
                    {"instanceId": int(inst), "unitAmounts": removed}))
    return out + _after_change(sess)


# ----------------------------------------------------------- visiting a city
@handler("startVisitingNPCCity")
def start_visiting_npc_city(sess, content):
    content = content or {}
    name = content.get("npcName")
    idx = NPC_CLAN_NAMES.index(name) if name in NPC_CLAN_NAMES else 0
    gid = int(content.get("gameUid", -1) or -1)
    if 900001 <= gid < 900001 + len(NPC_CLANS):
        idx = gid - 900001
    npc = npc_city(sess.city, idx)
    view = render.status({"id": 0, "name": NPC_CLAN_NAMES[idx]}, npc)
    return [("startVisitingCityResponse", {"resultCode": 0, "resultMessage": "",
                                           "guid": now_ms(),
                                           "npcName": NPC_CLAN_NAMES[idx],
                                           "npcClanId": NPC_CLAN_NAMES[idx],
                                           "view": view})]


@handler("endVisitingCity")
def end_visiting_city(sess, content):
    return [("endVisitingCityResponse", render.ok())] + _after_change(sess)


# ------------------------------------------------------------- execute units
@handler("executeUnit")
def execute_unit(sess, content):
    content = content or {}
    units = sess.city.setdefault("units", {})
    killed = []
    for row in content.get("unitAmounts") or []:
        uid = str(int((row or {}).get("id", 0) or 0))
        amt = int((row or {}).get("amount", 0) or 0)
        have = int(units.get(uid, 0))
        amt = min(amt, have)
        if amt > 0:
            units[uid] = have - amt
            if units[uid] <= 0:
                del units[uid]
            killed.append({"id": int(uid), "amount": amt})
    out = [("executeUnitResponse", render.ok())]
    if killed:
        out.append(("unitsExecutedEventNotification", {"unitAmounts": killed}))
    return out + _after_change(sess)


# --------------------------------------------------------------- tusk horn
@handler("startTuskhornAttack")
def start_tuskhorn_attack(sess, content):
    """The tusk horn is a boss fight: the army is spent, the loot is real."""
    army = sess.city.get("units") or {}
    if not any(int(v) > 0 for v in army.values()):
        return [("startTuskhornAttackResponse", render.refuse("You have no units to send"))]
    power = sum(int(v) for v in army.values())
    sess.city["units"] = {}
    reward = min(power * 5, 5000)
    res = sess.city.setdefault("resources", {})
    res["3"] = int(res.get("3", 0)) + reward
    return [("startTuskhornAttackResponse", render.ok(reward=reward, unitAmounts=[]))] + _after_change(sess)


# -------------------------------------------------------------------- beasts
@handler("captureBeast")
def capture_beast(sess, content):
    if sess.city.get("beast"):
        return [("captureBeastResponse", render.refuse("You already have a beast"))]
    if _beast_state(sess.city, create=True) is None:
        return [("captureBeastResponse", render.refuse("No beast is available"))]
    return [("captureBeastResponse", render.ok())] + _after_change(sess)


@handler("trainBeast")
def train_beast(sess, content):
    b = _beast_state(sess.city)
    if b is None:
        return [("trainBeastResponse", render.refuse("You have no beast"))]
    d = _beast_def(b["id"])
    lvl = max(1, int(b.get("level", 1)))
    need = int((d.get("number_of_trainings_to_level_up_per_level") or [1])[min(lvl, len(d.get("number_of_trainings_to_level_up_per_level") or [1])) - 1])
    b["trainings"] = int(b.get("trainings", 0)) + 1
    if b["trainings"] >= need and lvl < int(d.get("max_levels", 1)):
        b["level"] = lvl + 1
        b["trainings"] = 0
        b["health"] = int(d["health_points_per_level"][b["level"] - 1])
    return [("trainBeastResponse", render.ok())] + _after_change(sess)


@handler("healBeast")
def heal_beast(sess, content):
    b = _beast_state(sess.city)
    if b is None:
        return [("healBeastResponse", render.refuse("You have no beast"))]
    d = _beast_def(b["id"])
    lvl = max(1, int(b.get("level", 1)))
    b["health"] = int(d["health_points_per_level"][lvl - 1])
    return [("healBeastResponse", render.ok())] + _after_change(sess)


@handler("freezeBeast")
def freeze_beast(sess, content):
    b = _beast_state(sess.city)
    if b is None:
        return [("freezeBeastResponse", render.refuse("You have no beast"))]
    b["frozen_until_ms"] = now_ms() + 24 * 3600 * 1000
    return [("freezeBeastResponse", render.ok())] + _after_change(sess)


@handler("thawBeast")
def thaw_beast(sess, content):
    b = _beast_state(sess.city)
    if b is None:
        return [("thawBeastResponse", render.refuse("You have no beast"))]
    b["frozen_until_ms"] = 0
    return [("thawBeastResponse", render.ok())] + _after_change(sess)


@handler("evolveBeast")
def evolve_beast(sess, content):
    b = _beast_state(sess.city)
    if b is None:
        return [("evolveBeastResponse", render.refuse("You have no beast"))]
    d = _beast_def(b["id"])
    stage = int(b.get("bonusStage", 0))
    if stage >= int(d.get("max_bonus_stages", 0)):
        return [("evolveBeastResponse", render.refuse("Your beast cannot evolve further"))]
    b["bonusStage"] = stage + 1
    return [("evolveBeastResponse", render.ok())] + _after_change(sess)


# -------------------------------------------------------------------- quests
# Objectives are evaluated from real city state and rewards are server-defined;
# the table, the rules and the evaluation all live in womserver/quests.py, and
# docs/coverage.md says which parts are the client's and which are ours.
@handler("getVisibleQuests")
def get_visible_quests(sess, content):
    return [("getVisibleQuestsResponse", {"resultCode": 0, "resultMessage": "",
                                          "quests": quests.payload(sess.city)})]


@handler("claimQuest")
def claim_quest(sess, content):
    qid = int((content or {}).get("questId", 0) or 0)
    ok, message, reward = quests.claim(sess.city, qid)
    if not ok:
        return [("claimQuestResponse", {"result": False, "questId": qid,
                                        "resultCode": 0, "resultMessage": message})]
    return [("claimQuestResponse", {"result": True, "questId": qid, "resultCode": 0,
                                    "resultMessage": "", "reward": reward})] + _after_change(sess)
