"""Tournaments, captcha, event items, traps, catapult recharges, alliance
invitations and the friend graph.

Replaces the acknowledgement stubs from handlers4 with rules and state.
"""

import logging

from . import anticheat, eventitems
from . import city as cityrules
from . import combat, db, domain, render, traps
from .handlers import HANDLERS, _after_change, _push_changes, handler
from .registry import ONLINE
from .world import now_ms

log = logging.getLogger("wom.handlers5")

CATAPULT_COOLDOWN_MS = 6 * 3600 * 1000
BEAST_CANNON_COOLDOWN_MS = 12 * 3600 * 1000
TRAP_REARM_COST = {"1": 200, "2": 100}


# ------------------------------------------------------------------ tournaments
def _tournament_rows():
    rows = db.alliance_page(200)
    out = []
    for i, a in enumerate(rows, start=1):
        out.append({
            "allianceId": a["id"], "name": a["name"], "rank": i,
            "memberCount": a.get("memberCount", 0), "membershipType": 0,
            "tournamentPoints": int(a.get("tournament_points", 0) or 0),
            "description": a.get("description", ""), "coa": None,
            "leader": {"gid": a["leader_id"], "pid": None, "a": "0:"},
        })
    return out


@handler("getTournamentsPage")
def get_tournaments_page(sess, content):
    rows = _tournament_rows()
    return [("getTournamentsPageResponse", {
        "resultCode": 0, "resultMessage": "",
        "alliancesPage": {"allianceInfos": rows, "pageOrder": 1,
                          "totalPageCount": 1, "lastPage": True},
    })]


@handler("tournamentAttack")
def tournament_attack(sess, content):
    """A tournament attack is a normal battle that also scores for the alliance."""
    content = content or {}
    target = int(content.get("defenderGameUid", 0) or content.get("gameUid", 0) or 0)
    if target <= 0 or target == int(sess.player_id):
        return [("tournamentAttackResponse", render.refuse("No eligible target"))]
    defender = db.get_or_create_player(target)
    dcity = db.load_city(target)
    info = content.get("info") or {}
    report, star = combat.resolve(
        sess.city, dcity, info, sess.city.get("owner_level", 1), dcity.get("owner_level", 1))
    db.save_city(target, dcity)
    _push_changes(db.refresh_online_city(target))
    alliance = db.alliance_of(sess.player_id)
    points = star * 20
    if alliance and points:
        db.add_tournament_points(alliance["id"], points)
    return [("tournamentAttackResponse", {"resultCode": 0, "resultMessage": "",
                                          "star": star, "tournamentPoints": points,
                                          "battleReport": report})] + _after_change(sess)


# ---------------------------------------------------------------------- captcha
# A real challenge/response, and now the server asks for one on its own: see
# womserver/anticheat.py for the score that decides when.
@handler("getNewCaptcha")
def get_new_captcha(sess, content):
    challenge = anticheat.issue(sess, "requested")
    return [("getNewCaptchaResponse", {"resultCode": 0, "captchaId": challenge["captchaId"],
                                       "image": "", "question": challenge["question"]})]


@handler("confirmCaptcha")
def confirm_captcha(sess, content):
    content = content or {}
    cap_id = int(content.get("captchaId", 0) or 0)
    answer = content.get("answer", content.get("captcha", content.get("phrase", "")))
    correct, message = anticheat.verify(sess, cap_id, answer)
    out = [("confirmCaptchaResponse", {"correct": correct, "resultCode": 0,
                                       "resultMessage": message})]
    if not correct and message:
        out[0][1]["_r"] = 1
    return out


@handler("chatAnomalyDetected")
def chat_anomaly_detected(sess, content):
    """The client tells us its chat filter tripped; ask for a challenge."""
    if anticheat.pending(sess) is None:
        challenge = anticheat.issue(sess, "client-anomaly")
        return [("chatAnomalyDetectedResponse", render.ok()),
                ("captchaRequiredEventNotification", challenge)]
    return [("chatAnomalyDetectedResponse", render.ok())]


# ------------------------------------------------------------------ event items
@handler("unlockEventItem")
def unlock_event_item(sess, content):
    content = content or {}
    tid = int(content.get("eventItemTypeId", content.get("itemId", 0)) or 0)
    code, msg = eventitems.unlock(sess.city, tid)
    if code:
        return [("unlockEventItemResponse", render.refuse(msg))]
    return [("unlockEventItemResponse", render.ok(eventItemTypeId=tid))] + _after_change(sess)


@handler("buildEventItem")
def build_event_item(sess, content):
    """Prepare an unlocked event reward in the Blacksmith."""
    content = content or {}
    tid = int(content.get("eventItemTypeId", content.get("buildingTypeId", 0)) or 0)
    if tid <= 0:
        return [("buildEventItemResponse", render.refuse("Unknown event item"))]
    code, msg = eventitems.start(sess.city, tid)
    if code:
        return [("buildEventItemResponse", render.refuse(msg))]
    entry = eventitems.item(tid) or {}
    job = eventitems.jobs(sess.city)[-1]
    return [("buildEventItemResponse", render.ok(eventItemTypeId=tid)),
            ("eventItemBuildStartedEventNotification", {
                "eventItemTypeId": tid,
                "name": entry.get("name", ""),
                "remainingDuration": max(0, int(job.get("finish_at_ms", 0)) - now_ms()),
            })] + _after_change(sess)


@handler("cancelEventItemBuild")
def cancel_event_item_build(sess, content):
    content = content or {}
    tid = int(content.get("eventItemTypeId", content.get("buildingTypeId", 0)) or 0)
    index = content.get("index")
    code, msg = eventitems.cancel(sess.city, tid or None,
                                  int(index) if index is not None else None)
    if code:
        return [("cancelEventItemBuildResponse", render.refuse(msg))]
    return [("cancelEventItemBuildResponse", render.ok())] + _after_change(sess)


@handler("finishEventItemBuild")
def finish_event_item_build(sess, content):
    content = content or {}
    tid = int(content.get("eventItemTypeId", content.get("buildingTypeId", 0)) or 0)
    index = content.get("index")
    code, msg = eventitems.finish(sess.city, tid or None,
                                  int(index) if index is not None else None)
    if code:
        return [("finishEventItemBuildResponse", render.refuse(msg))]
    eventitems.complete_jobs(sess.city)
    return [("finishEventItemBuildResponse", render.ok())] + _after_change(sess)


@handler("useItem")
def use_item(sess, content):
    """Inventory items. 1002 is the stockpile boost the client ships."""
    content = content or {}
    item = int(content.get("itemId", 0) or 0)
    if item == 1002:
        sess.city["stockpile_boost_count"] = int(sess.city.get("stockpile_boost_count", 0)) + 1
        sess.city["total_resource_capacity"] = int(sess.city.get("total_resource_capacity", 10000)) + 5000
        return [("useItemResponse", render.ok())] + _after_change(sess)
    return [("useItemResponse", render.refuse("That item cannot be used here"))]


# ----------------------------------------------------------------------- traps
@handler("rearmTraps")
def rearm_traps(sess, content):
    """Re-arm every spent trap. Costs resources, as the client's own popup says."""
    spent = [row for row in traps.trap_rows(sess.city) if not row["armed"]]
    if not spent:
        return [("rearmTrapsResponse", render.refuse("No trap needs re-arming"))]
    res = sess.city.setdefault("resources", {})
    cost = {"1": TRAP_REARM_COST["1"] * len(spent), "2": TRAP_REARM_COST["2"] * len(spent)}
    if int(res.get("1", 0)) < cost["1"] or int(res.get("2", 0)) < cost["2"]:
        return [("rearmTrapsResponse", render.refuse("Not enough resources"))]
    res["1"] = int(res["1"]) - cost["1"]
    res["2"] = int(res["2"]) - cost["2"]
    count = traps.rearm(sess.city)
    sess.city["traps_rearmed_at"] = now_ms()
    return [("rearmTrapsResponse", render.ok(rearmed=count))] + _after_change(sess)


@handler("fortifyBuilding")
def fortify_building(sess, content):
    """Fortification repairs a building to full and records the fortification."""
    inst = int((content or {}).get("instanceId", 0) or 0)
    b = cityrules.find_building(sess.city, inst)
    if b is None:
        return [("fortifyBuildingResponse", render.refuse("Unknown building"))]
    b["h"] = domain.health_for(int(b.get("y", 0)), max(1, int(b.get("l", 1))))
    b["f"] = int(b.get("f", 0)) + 1
    return [("fortifyBuildingResponse", render.ok())] + _after_change(sess)


# --------------------------------------------------------- catapult / cannon
@handler("rechargeCatapults")
def recharge_catapults(sess, content):
    now = now_ms()
    ready = int(sess.city.get("catapult_ready_at", 0))
    if now < ready:
        return [("rechargeCatapultsResponse",
                 render.refuse("The catapults are still cooling down"))]
    sess.city["catapult_ready_at"] = now + CATAPULT_COOLDOWN_MS
    return [("rechargeCatapultsResponse", render.ok())] + _after_change(sess)


@handler("rechargeBeastCannon")
def recharge_beast_cannon(sess, content):
    now = now_ms()
    ready = int(sess.city.get("beast_cannon_ready_at", 0))
    if now < ready:
        return [("rechargeBeastCannonResponse",
                 render.refuse("The beast cannon is still cooling down"))]
    sess.city["beast_cannon_ready_at"] = now + BEAST_CANNON_COOLDOWN_MS
    return [("rechargeBeastCannonResponse", render.ok())] + _after_change(sess)


@handler("catapultUsed")
def catapult_used(sess, content):
    from .world import bump
    bump(sess.city, "catapult_uses", 1)
    return [("catapultUsedResponse", render.ok())]


# ------------------------------------------------------- alliance invitations
@handler("inviteToAlliance")
def invite_to_alliance(sess, content):
    a = db.alliance_of(sess.player_id)
    if not a:
        return [("inviteToAllianceResponse", render.refuse("You are not in an alliance"))]
    # the client's InviteToAllianceRequest serialises {"userId": ...}
    target = int((content or {}).get("userId", 0) or (content or {}).get("playerId", 0) or 0)
    if not target:
        return [("inviteToAllianceResponse", render.refuse("No such player"))]
    if not db.invite_to_alliance(a["id"], target):
        return [("inviteToAllianceResponse", render.refuse("That player is already a member"))]
    other = ONLINE.get(target)
    if other is not None:
        try:
            # the client's UserIsInvitedToAllianceNotification reads allianceId,
            # allianceName and coa
            other.send("userIsInvitedToAllianceNotification", 1, {
                "allianceId": a["id"], "allianceName": a["name"],
                "coa": a.get("coa")})
        except Exception:
            pass
    return [("inviteToAllianceResponse", render.ok())]


@handler("getRequestedAlliances")
def get_requested_alliances(sess, content):
    rows = db.invitations_for(sess.player_id)
    return [("getRequestedAlliancesResponse", {
        "resultCode": 0, "resultMessage": "",
        "requestedAlliances": [
            {"invitationId": r["id"], "allianceId": r["alliance_id"], "name": r["name"],
             "description": r.get("description", "")} for r in rows],
    })]


@handler("replyToAllianceInvitation")
def reply_to_invitation(sess, content):
    content = content or {}
    inv_id = int(content.get("invitationId", 0) or 0)
    accept = bool(content.get("accept", content.get("accepted", False)))
    inv = db.resolve_invitation(inv_id, sess.player_id, "accepted" if accept else "declined")
    if inv is None:
        return [("replyToAllianceInvitationResponse", render.refuse("No such invitation"))]
    if accept:
        db.join_alliance(inv["alliance_id"], sess.player_id)
    return [("replyToAllianceInvitationResponse", render.ok())] + _after_change(sess)


@handler("cancelAllianceInvitation")
def cancel_alliance_invitation(sess, content):
    a = db.alliance_of(sess.player_id)
    if not a:
        return [("cancelAllianceInvitationResponse", render.refuse("You are not in an alliance"))]
    db.cancel_invitation(a["id"], int((content or {}).get("playerId", 0) or 0))
    return [("cancelAllianceInvitationResponse", render.ok())]


@handler("removeRejectedAllianceInvitation")
def remove_rejected_invitation(sess, content):
    return [("removeRejectedAllianceInvitationResponse", render.ok())]


@handler("getAllianceCandidates")
def get_alliance_candidates(sess, content):
    a = db.alliance_of(sess.player_id)
    if not a:
        return [("getAllianceCandidatesResponse", {"resultCode": 0, "candidates": []})]
    members = {int(m["player_id"]) for m in db.alliance_members(a["id"])}
    candidates = []
    for pid in db.all_player_ids():
        if int(pid) in members:
            continue
        p = db.get_or_create_player(int(pid))
        city = db.load_city(int(pid))
        candidates.append({"player": [int(pid), None, render.avatar(p.get("name"))],
                           "level": int(city.get("owner_level", 1)),
                           "battlePoints": int(city.get("battle_points", 0))})
    return [("getAllianceCandidatesResponse", {"resultCode": 0, "candidates": candidates})]


# --------------------------------------------------------------- friend graph
@handler("getUserIdsOfFriends")
def get_friend_ids(sess, content):
    return [("getUserIdsOfFriendsResponse", {
        "resultCode": 0,
        "facebookFriendInfos": [],
        "userIds": db.friends_of(sess.player_id),
    })]


@handler("helpFriend")
def help_friend(sess, content):
    target = int((content or {}).get("playerId", 0) or 0)
    if not target or not db.are_friends(sess.player_id, target):
        return [("helpFriendResponse", render.refuse("That player is not your friend"))]
    helped = sess.city.setdefault("helped_today", {})
    key = str(target)
    if int(helped.get(key, 0)) >= 4:
        return [("helpFriendResponse", render.refuse("You already helped them today"))]
    helped[key] = int(helped.get(key, 0)) + 1
    other = ONLINE.get(target)
    if other is not None:
        try:
            other.send("buildingHelpedNotification", 1,
                       {"from": [int(sess.player_id), None, render.avatar(sess.player.get("name"))]})
        except Exception:
            pass
    return [("helpFriendResponse", render.ok())]


@handler("getWatchPostUnitsOfFriend")
def watch_post_of_friend(sess, content):
    target = int((content or {}).get("playerId", 0) or 0)
    if not target or not db.are_friends(sess.player_id, target):
        return [("getWatchPostUnitsOfFriendResponse", {"resultCode": 0, "unitAmounts": {}})]
    city = db.load_city(target)
    posts = city.get("watch_post_units") or {}
    merged = {}
    for units in posts.values():
        for uid, amt in units.items():
            merged[uid] = merged.get(uid, 0) + int(amt)
    return [("getWatchPostUnitsOfFriendResponse", {"resultCode": 0, "unitAmounts": merged})]
