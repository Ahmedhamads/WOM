"""The remaining client message types: chat, friends, alliance extras, event
items, captcha, tusk horn end, traps and the small notifications the client
sends during a battle.
"""

import logging

from . import city as cityrules
from . import db, domain, quests, render, world
from .handlers import HANDLERS, _after_change, chat_deliver, chat_identity, chat_line, handler
from .registry import CHAT_ONLINE, ONLINE

log = logging.getLogger("wom.handlers4")


# ------------------------------------------------------------------- chat
@handler("worldChat")
def world_chat(sess, content):
    message = str((content or {}).get("message") or (content or {}).get("text") or "").strip()[:200]
    pid, name = chat_identity(sess)
    if not message or pid is None:
        return [("worldChatResponse", render.ok())]
    # the client's WorldChatMessageReceivedEventNotification reads a flat line:
    # senderPid / message / senderName / isAdmin, and it marks a line as the
    # player's own by comparing senderPid with his game id, so the sender has to
    # receive his own line back or it never appears on his screen
    line = chat_line(sess, message)
    log.info("chat world: %s (%s): %s", name, pid, message)
    chat_deliver(set(CHAT_ONLINE) | set(ONLINE), "wChatNotification", line)
    return [("worldChatResponse", render.ok())]


# ---------------------------------------------------------------- friends
@handler("getUserIdsOfFriends")
def get_friend_ids(sess, content):
    return [("getUserIdsOfFriendsResponse", {"resultCode": 0, "userIds": []})]


@handler("helpFriend")
def help_friend(sess, content):
    return [("helpFriendResponse", render.ok())]


@handler("getWatchPostUnitsOfFriend")
def watch_post_of_friend(sess, content):
    return [("getWatchPostUnitsOfFriendResponse", {"resultCode": 0, "unitAmounts": {}})]


# ------------------------------------------------------------ alliance extras
@handler("cancelAllianceInvitation")
def cancel_alliance_invitation(sess, content):
    return [("cancelAllianceInvitationResponse", render.ok())]


@handler("removeRejectedAllianceInvitation")
def remove_rejected_invitation(sess, content):
    return [("removeRejectedAllianceInvitationResponse", render.ok())]


@handler("replyToAllianceInvitation")
def reply_to_invitation(sess, content):
    content = content or {}
    aid = int(content.get("allianceId", 0) or 0)
    if content.get("accept") and aid:
        db.join_alliance(aid, sess.player_id)
    return [("replyToAllianceInvitationResponse", render.ok())]


@handler("editAlliance")
def edit_alliance(sess, content):
    a = db.alliance_of(sess.player_id)
    if not a or int(a["leader_id"]) != int(sess.player_id):
        return [("editAllianceResponse", render.refuse("Only the leader can edit the alliance"))]
    content = content or {}
    c = db._conn()
    c.execute("UPDATE alliances SET description=?, min_level=?, min_score=? WHERE id=?",
              (str(content.get("description") or a.get("description") or ""),
               int(content.get("minLevel", a.get("min_level", 1)) or 1),
               int(content.get("minScore", a.get("min_score", 0)) or 0), int(a["id"])))
    c.commit()
    return [("editAllianceResponse", render.ok())]


@handler("getAllianceMemberContributions")
def alliance_contributions(sess, content):
    a = db.alliance_of(sess.player_id)
    if not a:
        return [("getAllianceMemberContributionsResponse",
                 {"resultCode": 0, "contributions": []})]
    rows = [{"playerId": int(m["player_id"]), "amount": 0} for m in db.alliance_members(a["id"])]
    return [("getAllianceMemberContributionsResponse",
             {"resultCode": 0, "contributions": rows})]


@handler("getUnitsOfAllianceMember")
def units_of_member(sess, content):
    pid = int((content or {}).get("playerId", 0) or 0)
    if not pid:
        return [("getUnitsOfAllianceMemberResponse", {"resultCode": 0, "unitAmounts": {}})]
    city = db.load_city(pid)
    return [("getUnitsOfAllianceMemberResponse",
             {"resultCode": 0, "unitAmounts": dict(city.get("units") or {})})]


# -------------------------------------------------------------- league list
@handler("getLeagueMembers")
def get_league_members(sess, content):
    members = []
    for pid in db.all_player_ids():
        p = db.get_or_create_player(int(pid))
        city = db.load_city(int(pid))
        members.append({"player": [int(pid), None, render.avatar(p.get("name"))],
                        "level": int(city.get("owner_level", 1)),
                        "battlePoints": int(city.get("battle_points", 0)),
                        "rank": 0, "alliance": None})
    members.sort(key=lambda m: -m["battlePoints"])
    for i, m in enumerate(members, start=1):
        m["rank"] = i
    return [("getLeagueMembersResponse", {"resultCode": 0, "resultMessage": "",
                                          "members": members})]


@handler("getTournamentsPage")
def get_tournaments_page(sess, content):
    return [("getTournamentsPageResponse", {"resultCode": 0, "resultMessage": "",
                                            "tournaments": [], "pageOrder": 1,
                                            "totalPageCount": 1, "isLastPage": True})]


# ------------------------------------------------------------- visiting a player
@handler("startVisitingCity")
def start_visiting_city(sess, content):
    pid = int((content or {}).get("gameUid", 0) or (content or {}).get("playerId", 0) or 0)
    if pid <= 0 or pid == int(sess.player_id):
        return [("startVisitingCityResponse", render.refuse("No such city"))]
    other = db.get_or_create_player(pid)
    city = world.ensure(db.load_city(pid))
    return [("startVisitingCityResponse", {"resultCode": 0, "resultMessage": "",
                                           "guid": cityrules.now_ms(),
                                           # without the owner triple the client
                                           # never finishes loading the city
                                           "plyr": [pid, None, render.avatar(other.get("name"))],
                                           "interactable": False,
                                           "view": render.status(other, city)})]


# ------------------------------------------------------------ transfers
@handler("transferUnitsToAllianceMember")
def transfer_to_member(sess, content):
    content = content or {}
    target = int(content.get("playerId", 0) or 0)
    if not target:
        return [("transferUnitsToAllianceMemberResponse", render.refuse("No such member"))]
    moved = _move_units(sess.city, db.load_city(target), content.get("unitAmounts"))
    if target in ONLINE:
        ONLINE[target].save()
    return [("transferUnitsToAllianceMemberResponse", render.ok(unitAmounts=moved))] + _after_change(sess)


@handler("transferUnitsToFriendWatchPost")
def transfer_to_friend_post(sess, content):
    content = content or {}
    target = int(content.get("playerId", 0) or 0)
    if not target:
        return [("transferUnitsToFriendWatchPostResponse", render.refuse("No such friend"))]
    moved = _move_units(sess.city, db.load_city(target), content.get("unitAmounts"))
    if target in ONLINE:
        ONLINE[target].save()
    return [("transferUnitsToFriendWatchPostResponse", render.ok(unitAmounts=moved))] + _after_change(sess)


def _move_units(src, dst, rows):
    moved = []
    su = src.setdefault("units", {})
    du = dst.setdefault("units", {})
    for row in rows or []:
        uid = str(int((row or {}).get("id", 0) or 0))
        amt = int((row or {}).get("amount", 0) or 0)
        have = int(su.get(uid, 0))
        amt = min(amt, have)
        if amt > 0:
            su[uid] = have - amt
            if su[uid] <= 0:
                del su[uid]
            du[uid] = int(du.get(uid, 0)) + amt
            moved.append({"id": int(uid), "amount": amt})
    return moved


# ------------------------------------------------------------------ quests
# Skipping closes a quest without paying it; it does not look like a claim.
@handler("skipQuestTask")
def skip_quest_task(sess, content):
    qid = int((content or {}).get("questId", 0) or 0)
    ok, message = quests.skip(sess.city, qid) if qid else (False, "No such quest")
    if not ok:
        return [("skipQuestTaskResponse", render.refuse(message))]
    return [("skipQuestTaskResponse", render.ok())] + _after_change(sess)


@handler("skipAllQuestTasks")
def skip_all_quest_tasks(sess, content):
    quests.skip_all(sess.city)
    return [("skipAllQuestTasksResponse", render.ok())] + _after_change(sess)


# ------------------------------------- small battle/notification messages
# Notifications the client sends during a battle, plus the ones handlers5 now
# answers with real rules (captcha, event items, traps) - those are registered
# there, so setdefault here never shadows them.
_ACKS = [
    "beastDeployed", "endTuskhornAttack", "extendBattleDuration", "forwardNPCAttack",
    "setAttackerNPCUnits", "removeDeployedUnits", "useResourceGift",
]


def _make_ack(name):
    def fn(sess, content):
        return [("%sResponse" % name, render.ok())]
    return fn


for _n in _ACKS:
    HANDLERS.setdefault(_n, _make_ack(_n))

