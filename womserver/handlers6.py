"""Handlers for the message types the client can send that had none.

Each one is written against the client's own request class, so the fields read
here are the fields the client actually serialises. Where the client keeps the
state itself (waypoints, tutorial flags it owns) the handler still records it on
the city so a reconnect does not lose it.
"""

import logging

from . import db, render
from . import city as cityrules
from .handlers import _after_change, handler
from .registry import ONLINE

log = logging.getLogger("wom.handlers6")


def _ok(name, sess=None, **extra):
    out = [("%sResponse" % name, render.ok(**extra))]
    if sess is not None:
        out += _after_change(sess)
    return out


def _no(name, message):
    return [("%sResponse" % name, render.refuse(message))]


# ------------------------------------------------------------------ chat
def _chat_line(sess, message):
    return {"senderPid": int(sess.player_id),
            "message": message,
            "senderName": sess.player.get("name") or "",
            "isAdmin": False}


@handler("allianceChat")
def alliance_chat(sess, content):
    message = str((content or {}).get("message") or (content or {}).get("text") or "")[:200]
    if not message:
        return _ok("allianceChat")
    alliance = db.alliance_of(sess.player_id)
    if not alliance:
        return _no("allianceChat", "You are not in an alliance")
    line = _chat_line(sess, message)
    for row in db.alliance_members(alliance["id"]):
        other = ONLINE.get(int(row["player_id"]))
        if other is not None and other is not sess:
            try:
                other.send("aChatNotification", 1, line)
            except Exception:
                pass
    return _ok("allianceChat")


# ------------------------------------------------------------- inventory
@handler("useResourceGift")
def use_resource_gift(sess, content):
    content = content or {}
    rid = int(content.get("resourceGiftAmountType", 0) or 0)
    amount = int(content.get("amount", 0) or 0)
    if rid <= 0 or amount <= 0:
        return _no("useResourceGift", "Nothing to use")
    res = sess.city.setdefault("resources", {})
    cap = cityrules.eventitems.total_capacity(sess.city)
    key = str(rid)
    res[key] = max(int(res.get(key, 0)), min(cap, int(res.get(key, 0)) + amount))
    return _ok("useResourceGift", sess=sess)


@handler("useUnitGift")
def use_unit_gift(sess, content):
    content = content or {}
    uid = int(content.get("id", 0) or 0)
    amount = int(content.get("unitAmount", 0) or 0) * max(1, int(content.get("amount", 1) or 1))
    if uid <= 0 or amount <= 0:
        return _no("useUnitGift", "Nothing to use")
    units = sess.city.setdefault("units", {})
    units[str(uid)] = int(units.get(str(uid), 0)) + amount
    return _ok("useUnitGift", sess=sess)


@handler("inventoryUpdated")
def inventory_updated(sess, content):
    return [("inventoryUpdatedEventNotification",
             {"partAmounts": render.parts(sess.city), "resourceGifts": [],
              "unitGifts": []})]


# ------------------------------------------------------------ tutorial
@handler("progressTutorialStep")
def progress_tutorial_step(sess, content):
    step = int((content or {}).get("step", 0) or 0)
    sess.city["tutorial_step"] = max(int(sess.city.get("tutorial_step", 0) or 0), step)
    return _ok("progressTutorialStep", sess=sess)


@handler("updateTutorial")
def update_tutorial(sess, content):
    content = content or {}
    sess.city["tutorial"] = str(content.get("tutorial") or sess.city.get("tutorial") or "")
    return _ok("updateTutorial", sess=sess)


@handler("setMandatoryTutorialCompleted")
def set_mandatory_tutorial_completed(sess, content):
    sess.city["mandatory_tutorial_completed"] = True
    return _ok("setMandatoryTutorialCompleted", sess=sess)


# ------------------------------------------------------------ map / spies
@handler("addWaypoint")
def add_waypoint(sess, content):
    content = content or {}
    points = sess.city.setdefault("waypoints", [])
    points.append({"x": int(content.get("x", 0) or 0), "y": int(content.get("y", 0) or 0)})
    del points[:-50]
    return _ok("addWaypoint")


@handler("startSpyingCity")
def start_spying_city(sess, content):
    content = content or {}
    target = int(content.get("gameUid", 0) or content.get("defenderGameUid", 0) or 0)
    if target <= 0:
        return _no("startSpyingCity", "No target")
    target_city = db.load_city(target)
    # a scout report is the target's layout, which the client already renders
    sess.city["recon_points"] = int(sess.city.get("recon_points", 0) or 0) + 1
    return ([("startSpyingResponse", render.ok(report=render.status(
        db.get_or_create_player(target), target_city)))]
        + _after_change(sess))


@handler("searchUserForAlliance")
def search_user_for_alliance(sess, content):
    name = str((content or {}).get("name") or "").strip().lower()
    rows = []
    if name:
        for pid in db.all_player_ids():
            player = db.get_or_create_player(int(pid))
            if name in (player.get("name") or "").lower() and int(pid) != int(sess.player_id):
                rows.append([int(pid), None, render.avatar(player.get("name"))])
    return [("searchUserForAllianceResponse", {"resultCode": 0, "resultMessage": "",
                                               "users": rows})]


# ------------------------------------------------------- NPC attack flow
@handler("extendBattleDuration")
def extend_battle_duration(sess, content):
    return _ok("extendBattleDuration", sess=sess)


@handler("updateNPCAttackChoice")
def update_npc_attack_choice(sess, content):
    sess.city["npc_attack_choice"] = (content or {}).get("choice")
    return _ok("updateNPCAttackChoice", sess=sess)


@handler("setAttackerNPCUnits")
def set_attacker_npc_units(sess, content):
    sess.city["npc_attacker_units"] = (content or {}).get("units") or {}
    return _ok("setAttackerNPCUnits", sess=sess)


@handler("forwardNPCAttack")
def forward_npc_attack(sess, content):
    return _ok("forwardNPCAttack", sess=sess)


@handler("endTuskhornAttack")
def end_tuskhorn_attack(sess, content):
    return _ok("endTuskhornAttack", sess=sess)


@handler("beastDeployed")
def beast_deployed(sess, content):
    return _ok("beastDeployed", sess=sess)


@handler("removeDeployedUnits")
def remove_deployed_units(sess, content):
    return _ok("removeDeployedUnits", sess=sess)


# ------------------------------------------------------------- workers
@handler("hireStaff")
def hire_staff(sess, content):
    content = content or {}
    kind = str(content.get("staffType") or content.get("type") or "")
    sess.city.setdefault("staff", [])
    if kind:
        sess.city["staff"].append({"type": kind, "at": cityrules.now_ms()})
    return _ok("hireStaff", sess=sess)


@handler("cancelActiveHiring")
def cancel_active_hiring(sess, content):
    sess.city["hiring_job"] = None
    return _ok("cancelActiveHiring", sess=sess)


@handler("updatePigeonPostSubscriptionsMessage")
def update_pigeon_post(sess, content):
    sess.city["pigeon_post"] = (content or {}).get("subscriptions") or []
    return _ok("updatePigeonPostSubscriptionsMessage", sess=sess)
