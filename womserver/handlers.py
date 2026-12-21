"""Message handlers: one function per client message type.

Client sends {"t": type, "m": id, "c": content}; the server answers
{"t": "<type>Response", "m": id, "c": {...}} and may push extra notifications
(statusNotification is how the city is delivered, exactly as the offline layer
inside the client does it).

Only the boot path is implemented so far; anything else is logged and refused so
it shows up loudly instead of corrupting client state.
"""

import json
import logging
import os

from . import anticheat, eventitems
from . import city as cityrules
from . import combat, db, render
from .registry import CHAT_ONLINE, ONLINE
from .world import tick

log = logging.getLogger("wom.handlers")

HANDLERS = {}


_DEFINED = {}


def handler(name):
    """Register a message handler, remembering every definition of the name.

    Several handler modules define the same message; the last import wins. The
    list here is what makes that visible at startup instead of a surprise.
    """
    def wrap(fn):
        _DEFINED.setdefault(name, []).append(fn.__module__)
        HANDLERS[name] = fn
        return fn
    return wrap


def _old_handler(name):
    def deco(fn):
        HANDLERS[name] = fn
        return fn
    return deco


def _close_other_session(sess, player_id):
    """Tell an older socket for the same player that it is being replaced."""
    other = ONLINE.get(int(player_id))
    if other is None or other is sess:
        return
    try:
        other.send("sessionClosedNotification", 1,
                   {"disconnecting": True, "reason": 0})
    except Exception:
        pass
    ONLINE.pop(int(player_id), None)


@handler("authenticate")
def authenticate(sess, content):
    # The socket is bound to whoever the HTTP authenticate reply was issued to:
    # that reply's `sig` comes back here. A named gameid alone is not trusted
    # when a valid secret is present.
    if isinstance(content, dict):
        claimed = None
        for key in ("gameUid", "gameid", "gid", "user", "plyr", "playerId", "id"):
            if content.get(key) is not None:
                try:
                    claimed = int(content[key])
                    break
                except (TypeError, ValueError):
                    continue
        try:
            bound = db.session_player(content.get("sig"))
        except Exception:
            # the database was unreachable even after a reconnect and retry:
            # answer a clean refusal so the client shows a message instead of a
            # broken login
            log.exception("authenticate could not read the session secret")
            payload = dict(render.auth({"id": 0, "name": ""}))
            payload.update({"resultCode": 1,
                            "resultMessage": "Server busy, please try again",
                            "success": False})
            return [("authResponse", payload)]
        if bound is not None:
            if claimed is not None and claimed != bound:
                # the client often names a stale id here; the session secret is
                # what decides, so this is information, not a problem
                log.info("socket auth: client named %s, session binds player %s",
                         claimed, bound)
            _close_other_session(sess, bound)
            sess.attach(bound)
            if cityrules.grant_starter_army(sess.city):
                sess.save()
            return [("authResponse", render.auth(sess.player))]
        if claimed is not None:
            log.warning("socket auth without a valid session secret (player %s)", claimed)
    if os.environ.get("WOM_INSECURE") != "1":
        payload = dict(render.auth({"id": 0, "name": ""}))
        payload.update({"resultCode": 1, "success": False,
                        "resultMessage": "Please sign in again"})
        return [("authResponse", payload)]
    # development only: trust the id the caller names
    gameid = None
    if isinstance(content, dict):
        for key in ("gameid", "gameUid", "gid", "user", "plyr", "playerId", "id"):
            if content.get(key) is not None:
                try:
                    gameid = int(content[key])
                    break
                except (TypeError, ValueError):
                    continue
    if gameid is None:
        gameid = 1
    sess.attach(gameid)
    return [("authResponse", render.auth(sess.player))]


@handler("chatAuthenticate")
def chat_authenticate(sess, content):
    """The chat socket's own login.

    The client opens a second connection for chat and identifies the player here
    with the game id in `guid`. Binding it is what lets the worldChat and
    allianceChat messages that follow on this socket be accepted at all.
    """
    content = content or {}
    try:
        pid = int(content.get("guid") or 0)
    except (TypeError, ValueError):
        pid = 0
    # chat carries no secret, so only a player with a signed-in game socket may bind
    if os.environ.get("WOM_INSECURE") != "1" and pid not in ONLINE:
        pid = 0
    if pid > 0:
        sess.chat_player_id = pid
        # the name the client sends here is the fallback when the account has
        # none of its own, so a line is never shown as "Player"
        sess.chat_auth_name = str(content.get("name") or "").strip()[:40]
        CHAT_ONLINE[pid] = sess
        log.info("chat socket bound to player %s (%s)", pid, sess.chat_auth_name)
    else:
        log.info("chat socket authenticated without a usable guid: %r", content.get("guid"))
    return [("chatAuthenticateResponse", {
        "resultCode": 0 if pid > 0 else 1,
        "success": pid > 0,
        "remainingDuration": -1,
        "filteredWords": {"lang": "en", "wholeWords": [], "insideWords": []},
    })]


def chat_identity(sess):
    """(player id, display name) for a chat message, from either socket."""
    pid = getattr(sess, "chat_player_id", None) or sess.player_id
    if not pid:
        return None, ""
    name = getattr(sess, "chat_name", None)
    if not name:
        try:
            name = db.get_or_create_player(int(pid)).get("name") or ""
        except Exception:
            name = ""
        if name in ("", "Player"):
            name = getattr(sess, "chat_auth_name", "") or name
        sess.chat_name = name
    return int(pid), name


def chat_line(sess, message, is_admin=False):
    pid, name = chat_identity(sess)
    return {"senderPid": int(pid or 0), "message": message,
            "senderName": name, "isAdmin": bool(is_admin)}


def chat_deliver(players, msg_type, line):
    """Send one chat line to each of these players, once per player.

    A player may have both a game socket and a chat socket open; the chat one is
    used when it exists, so the same line never arrives twice.
    """
    for pid in players:
        target = CHAT_ONLINE.get(int(pid)) or ONLINE.get(int(pid))
        if target is None:
            continue
        try:
            target.send(msg_type, 1, line)
        except Exception:
            log.exception("chat push to player %s failed", pid)


@handler("userStatus")
def user_status(sess, content):
    gifts = db.unclaimed_gold_gifts(sess.player_id) if sess.player_id else []
    if gifts:
        db.mark_gold_gifts_notified([g["id"] for g in gifts])
        # gold credited while the player was away is in the database, not in the
        # copy this session loaded: reload it and let the counters below move
        # the number on screen
        sess.city = db.load_city(sess.player_id)
        sess.last_saved_gold = int(sess.city.get("gold", 0) or 0)
    return [("userStatusResponse", render.user_status(sess.player, sess.city, gifts))] \
        + _change_messages(sess)


@handler("status")
def status(sess, content):
    # A status request is always answered: the client asked, so it gets the city
    # back even when nothing changed. The counters are still deduped.
    try:
        status_payload = render.status(sess.player, sess.city)
    except Exception:
        # a payload we cannot build must not leave the client on "city is
        # loading" with no way in: log the whole traceback and send the city
        # without the optional parts
        log.exception("status payload failed for player %s; sending the minimal one",
                      sess.player_id)
        status_payload = render.minimal_status(sess.player, sess.city)
    sess.last_status_sig = _signature(status_payload)
    return [("statusNotification", status_payload)] + _change_messages(sess)


def _signature(obj):
    import hashlib
    import json as _json
    return hashlib.sha1(_json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def _change_messages(sess):
    """The status payload plus the two counters the client listens to.

    goldAmountChangedEventNotification and battlePointsChangedEventNotification
    are what move the numbers on screen; without them gold and points only
    refresh on a full login.
    """
    counters = {
        "goldAmountChangedEventNotification":
            {"numberOfGolds": int(sess.city.get("gold", 0) or 0)},
        "battlePointsChangedEventNotification":
            {"battlePoints": int(sess.city.get("battle_points", 0) or 0)},
        "experiencePointsChangedEventNotification":
            {"experiencePoints": int(sess.city.get("experience", 0) or 0)},
        "reconPointsChangedEventNotification":
            {"reconPoints": int(sess.city.get("recon_points", 0) or 0)},
        "resourceCapacityUpdatedEventNotification":
            {"newCapacity": int(sess.city.get("total_resource_capacity", 10000) or 10000)},
        "eventPointsChangedEventNotification":
            {"eventPoints": int(sess.city.get("event_points", 0) or 0),
             "maxEventPointsReached": False},
    }
    # A push the client has already seen is noise, and noise is what makes the
    # phone stutter: send a counter only when its number actually moved.
    last = getattr(sess, "last_counters", None) or {}
    out = []
    for msg_type, payload in counters.items():
        sig = _signature(payload)
        if last.get(msg_type) != sig:
            last[msg_type] = sig
            if msg_type == "goldAmountChangedEventNotification":
                value = int(payload["numberOfGolds"])
                previous = getattr(sess, "last_gold_value", None)
                if previous is not None and abs(value - previous) >= 10000:
                    # a jump this size is either an admin action or a bug: name it
                    log.warning("gold jump: player=%s %s -> %s (%+d)",
                                getattr(sess, "player_id", None), previous, value,
                                value - previous)
                sess.last_gold_value = value
                log.info("gold push: player=%s value=%s",
                         getattr(sess, "player_id", None), value)
            out.append((msg_type, payload))
    sess.last_counters = last
    return out


def _push_changes(sess):
    """Send another player's live session the numbers that just changed.

    Used when a request changed someone else's city (a battle, a tournament
    hit): their client only redraws a counter when it is told the new value.
    """
    if sess is None:
        return
    try:
        for msg_type, payload in _after_change(sess):
            sess.send(msg_type, 1, payload)
    except Exception:
        log.exception("push to player %s failed", getattr(sess, "player_id", "?"))


def _after_change(sess):
    """A fresh status plus the counters, but only what really changed.

    The client asks for a lot right after it logs in, and answering every one of
    those with a full city payload is how a phone ends up not responding. A
    status that renders the same as the last one pushed is dropped.
    """
    status = render.status(sess.player, sess.city)
    sig = _signature(status)
    out = []
    if getattr(sess, "last_status_sig", None) != sig:
        sess.last_status_sig = sig
        out.append(("statusNotification", status))
    return out + _change_messages(sess)


@handler("constructBuilding")
def construct_building(sess, content):
    content = content or {}
    pos = content.get("position") or {}
    code, msg = cityrules.construct(sess.city, int(content.get("buildingTypeId", 0)),
                                    int(pos.get("x", 0)), int(pos.get("y", 0)))
    if code:
        return [("constructBuildingResponse", render.refuse(msg, **{
            "buildingTypeId": int(content.get("buildingTypeId", 0)),
            "position": {"x": int(pos.get("x", 0)), "y": int(pos.get("y", 0))}}))]
    return [("constructBuildingResponse", render.ok())] + _after_change(sess)


@handler("upgradeBuilding")
def upgrade_building(sess, content):
    content = content or {}
    inst = int(content.get("instanceId", 0))
    code, msg = cityrules.upgrade(sess.city, inst)
    if code:
        return [("upgradeBuildingResponse", render.refuse(msg))]
    b = cityrules.find_building(sess.city, inst) or {}
    job = next((j for j in sess.city["construction_jobs"] if int(j["instanceId"]) == inst), None)
    out = [("upgradeBuildingResponse", render.ok())]
    if job:
        out.append(("buildingLevelUpgradeJobScheduledEventNotification", {
            "instanceId": inst,
            "targetLevel": int(job["targetLevel"]),
            "durationRemaining": max(0, int(job["finish_at_ms"]) - __import__("womserver.world", fromlist=["now_ms"]).now_ms()),
            "type": 1,
        }))
    return out + _after_change(sess)


@handler("moveBuilding")
def move_building(sess, content):
    content = content or {}
    inst = int(content.get("instanceId", 0))
    pos = content.get("targetPosition") or {}
    code, msg = cityrules.move(sess.city, inst, int(pos.get("x", 0)), int(pos.get("y", 0)))
    if code:
        return [("moveBuildingResponse", render.refuse(msg))]
    return [("moveBuildingResponse", render.ok())] + _after_change(sess)


@handler("cancelConstruction")
def cancel_construction(sess, content):
    content = content or {}
    code, msg = cityrules.cancel(sess.city, int(content.get("instanceId", 0)))
    if code:
        return [("cancelConstructionResponse", render.refuse(msg))]
    return [("cancelConstructionResponse", render.ok())] + _after_change(sess)


@handler("recycleBuilding")
def recycle_building(sess, content):
    content = content or {}
    code, msg = cityrules.recycle(sess.city, int(content.get("instanceId", 0)))
    if code:
        return [("recycleBuildingResponse", render.refuse(msg))]
    return [("recycleBuildingResponse", render.ok())] + _after_change(sess)


def _unit_job(sess, kind, content):
    content = content or {}
    inst = int(content.get("instanceId", 0))
    first = int(content.get("unitTypeId", 0) or 0)
    pairs = []
    if first > 0:
        pairs.append((first, 1))
    else:
        for one in content.get("unitAmounts") or []:
            if not one:
                continue
            uid = int(one.get("id", 0) or 0)
            amt = max(1, int(one.get("amount", 1) or 1))
            if uid > 0:
                pairs.append((uid, amt))
    if not pairs:
        return [("%sResponse" % kind, render.refuse("Unknown unit"))]

    resp = "%sResponse" % kind
    out = []
    for uid, amt in pairs:
        code, msg, queued = cityrules.start_unit_job(sess.city, kind, inst, uid, amt)
        if code and queued == 0:
            out.append((resp, render.refuse(msg)))
            return out
        level = int((sess.city.get("unit_levels") or {}).get(str(uid), 1))
        remaining = cityrules.domain.unit_duration(uid, level, training=(kind == "trainUnit")) * 1000
        if kind == "trainUnit":
            out.append(("trainUnitJobScheduledEventNotification", {"activeJob": {
                "unitTypeId": uid, "remainingDuration": remaining,
                "trainingBuildingInstanceId": inst}}))
        elif kind == "recruitUnit":
            out.append(("recruitUnitJobScheduledEventNotification", {"activeJob": {
                "unitTypeId": uid, "remainingDuration": remaining}}))
    return [(resp, render.ok())] + out


@handler("trainUnit")
def train_unit(sess, content):
    return _unit_job(sess, "trainUnit", content) + _after_change(sess)


@handler("recruitUnit")
def recruit_unit(sess, content):
    return _unit_job(sess, "recruitUnit", content) + _after_change(sess)


@handler("hireUnit")
def hire_unit(sess, content):
    return _unit_job(sess, "hireUnit", content) + _after_change(sess)


@handler("hireWorker")
def hire_worker(sess, content):
    city = sess.city
    from . import domain as _dom
    w = _dom.load().get("worker") or {}
    costs = w.get("base_cost_per_instance") or []
    n = int(city.get("number_of_workers", 1))
    mx = int(w.get("max_instance", 5))
    if n >= mx:
        return [("hireWorkerResponse", render.refuse("No more workers can be hired"))]
    cost = int(costs[n]) if len(costs) > n else 0
    if cost > 0 and int(city.get("gold", 0)) < cost:
        return [("hireWorkerResponse", render.refuse("Not enough gold"))]
    city["gold"] = int(city.get("gold", 0)) - cost
    city["number_of_workers"] = n + 1
    return [("hireWorkerResponse", render.ok()),
            ("numberOfWorkersChangedEventNotification", {"numberOfWorkers": n + 1})] + _after_change(sess)


@handler("finishAllHires")
def finish_all_hires(sess, content):
    # every queued unit is paid for already; finish them now
    for j in sess.city.get("train_jobs", []):
        j["finish_at_ms"] = 0
    cityrules.complete_unit_jobs(sess.city)
    return [("finishAllHiresResponse", render.ok())] + _after_change(sess)


@handler("cancelUnitTraining")
def cancel_unit_training(sess, content):
    content = content or {}
    code, msg = cityrules.cancel_unit_job(sess.city, instance_id=int(content.get("instanceId", 0) or 0))
    if code:
        return [("cancelUnitTrainingResponse", render.refuse(msg))]
    return [("cancelUnitTrainingResponse", render.ok())] + _after_change(sess)


@handler("cancelRecruitment")
def cancel_recruitment(sess, content):
    content = content or {}
    code, msg = cityrules.cancel_unit_job(sess.city, unit_id=int(content.get("unitTypeId", 0) or 0) or None)
    if code:
        return [("cancelRecruitmentResponse", render.refuse(msg))]
    return [("cancelRecruitmentResponse", render.ok())] + _after_change(sess)


@handler("getHiringStatus")
def get_hiring_status(sess, content):
    jobs = []
    for j in sess.city.get("train_jobs", []):
        left = max(0, int(j.get("finish_at_ms", 0)) - cityrules.now_ms())
        jobs.append({"unitTypeId": int(j["unitTypeId"]), "remainingDuration": left,
                     "trainingBuildingInstanceId": int(j.get("instanceId", 0))})
    return [("getHiringStatusResponse", render.ok(jobs=jobs))]


@handler("startAttack")
def start_attack(sess, content):
    content = content or {}
    try:
        defender_uid = int(content.get("defenderGameUid", 0) or 0)
    except (TypeError, ValueError):
        defender_uid = 0
    if defender_uid <= 0 or defender_uid == sess.player_id:
        return [("startAttackResponse", {"resultCode": 30, "resultMessage": "No eligible target"})]
    defender = db.get_or_create_player(defender_uid)
    defender_city = db.load_city(defender_uid)
    payload = combat.start_attack(sess.player, sess.city, defender_uid, defender_city,
                                  defender.get("name"), quick=False)
    log.info("attack started: player %s -> %s (guid %s)", sess.player_id,
             defender_uid, payload.get("guid"))
    sess.pending_attack = {
        "defender_uid": defender_uid,
        "guid": payload["guid"],
        "start_ms": payload["guid"],
        "defender_level": int(defender_city.get("owner_level", 1)),
    }
    return [("startAttackResponse", payload)]


@handler("quickAttack")
def quick_attack(sess, content):
    # find anyone else to hit
    others = [int(p) for p in db.all_player_ids() if int(p) != int(sess.player_id)]
    if not others:
        return [("startAttackResponse", {"resultCode": 30, "resultMessage": "No eligible target"})]
    import random
    return start_attack(sess, {"defenderGameUid": random.choice(others)})


@handler("endAttack")
def end_attack(sess, content):
    pend = sess.pending_attack
    if not pend:
        return ([("endAttackResponse", render.refuse("No attack in progress")),
                 ("statusNotification", render.status(sess.player, sess.city))]
                + _change_messages(sess))
    defender_id = int(pend["defender_uid"])
    defender = db.get_or_create_player(defender_id)
    defender_city = db.load_city(defender_id)
    info = (content or {}).get("info") or {}
    report, star = combat.resolve(sess.city, defender_city, info,
                                  sess.city.get("owner_level", 1),
                                  defender_city.get("owner_level", 1))
    db.save_city(defender_id, defender_city)
    _push_changes(db.refresh_online_city(defender_id))
    sess.save()

    entry = combat.log_entry(0, sess.player_id, sess.player.get("name"), defender_id,
                             defender.get("name"), int(pend["start_ms"]),
                             cityrules.now_ms() - int(pend["start_ms"]), star, report,
                             sess.city.get("owner_level", 1),
                             defender_city.get("owner_level", 1))
    log_id = combat.save_log(sess.player_id, defender_id, entry)
    if star:
        alliance = db.alliance_of(sess.player_id)
        if alliance:
            db.add_tournament_points(alliance["id"], star * 20)

    log.info("attack ended: player %s -> %s, star %s, report %d bytes",
             sess.player_id, defender_id, star,
             len(json.dumps(report, default=str)))
    response = {
        "resultCode": 0,
        "resultMessage": "",
        "defender": [defender_id, None, render.avatar(defender.get("name"))],
        "attackerAttackLogId": log_id,
        "attackStartTimeInMillis": int(pend["start_ms"]),
        "attackDurationInMillis": cityrules.now_ms() - int(pend["start_ms"]),
        "battlePoints": {"star": star, "battlePointDifference": 0},
        "eventPoint": -1,
        "lastCatapultFiredTimes": [],
        "guid": int(pend["guid"]),
        "battleReport": report,
        "defenderAlliance": None,
    }
    sess.pending_attack = None

    # tell the defender, if they happen to be online
    other = ONLINE.get(defender_id)
    if other is not None and other is not sess:
        try:
            other.send("statusNotification", 1, render.status(other.player, other.city))
            for out_type, out_content in _change_messages(other):
                other.send(out_type, 1, out_content)
            other.send("getAttackLogsResponse", 1,
                       {"resultCode": 0, "logs": db.get_attack_logs(defender_id, 20)})
        except Exception:
            pass

    return ([("endAttackResponse", response),
             ("statusNotification", render.status(sess.player, sess.city))]
            + _change_messages(sess))


@handler("getAttackLogs")
def get_attack_logs(sess, content):
    return [("getAttackLogsResponse", {"resultCode": 0,
                                       "logs": db.get_attack_logs(sess.player_id, 20)})]


@handler("getBattleReport")
def get_battle_report(sess, content):
    content = content or {}
    log_id = int(content.get("logId", content.get("attackLogId", -1)) or -1)
    entry = db.find_log(sess.player_id, log_id)
    if not entry:
        return [("getBattleReportResponse", render.refuse("Report not found"))]
    return [("getBattleReportResponse", {"resultCode": 0,
                                         "battleReport": entry.get("battleReport")})]


@handler("readAttackLog")
def read_attack_log(sess, content):
    content = content or {}
    log_id = int(content.get("logId", content.get("attackLogId", -1)) or -1)
    entry = db.find_log(sess.player_id, log_id)
    if entry:
        entry["isRead"] = True
    return [("readAttackLogResponse", render.ok())]


def _map_position(player_id):
    """Deterministic spot on the world map, so a player always sits in the same place."""
    n = int(player_id)
    ring = 1 + (n % 6)
    angle = (n * 137) % 360
    import math
    r = 24 * ring
    return {"x": int(round(r * math.cos(math.radians(angle)))),
            "y": int(round(r * math.sin(math.radians(angle))))}


@handler("getRankingPage")
def get_ranking_page(sess, content):
    rows = []
    for pid in db.all_player_ids():
        player = db.get_or_create_player(int(pid))
        city = db.load_city(int(pid))
        rows.append({
            "id": int(pid),
            "platformId": None,
            "avatar": render.avatar(player.get("name")),
            "level": int(city.get("owner_level", 1)),
            "xp": int(city.get("experience", 0)),
            "bp": int(city.get("battle_points", 0)),
            "alliance": None,
        })
    rows.sort(key=lambda r: (-r["bp"], -r["xp"]))
    ranking_infos = [{k: v for k, v in r.items() if k != "bp"} for r in rows]
    return [("getRankingPageResponse", {
        "resultCode": 0,
        "resultMessage": "",
        "sortCriterion": 0,
        "rankingPage": {
            "firstRankInPage": 1,
            "pageOrder": 1,
            "totalPageCount": 1,
            "rank": int(next((i + 1 for i, r in enumerate(rows) if r["id"] == int(sess.player_id)), len(rows))),
            "isLastPage": True,
            "rankedEntityType": 0,
            "rankedEntityName": "",
            "rankingInfos": ranking_infos,
        },
    })]


@handler("getMapInfo")
def get_map_info(sess, content):
    members = []
    non_friends = []
    for pid in db.all_player_ids():
        if int(pid) == int(sess.player_id):
            continue
        other = db.get_or_create_player(int(pid))
        city = db.load_city(int(pid))
        pos = _map_position(int(pid))
        non_friends.append(int(pid))
        members.append({
            "mmi": [int(pid), None, render.avatar(other.get("name"))],
            "position": pos,
            "level": int(city.get("owner_level", 1)),
            "bp": int(city.get("battle_points", 0)),
            "online": 1 if ONLINE.get(int(pid)) else 0,
            "numberOfWins": 0,
            "numberOfBattles": 0,
            "playerRelation": 0,
            "underProtection": False,
            "mandatoryTutorialCompleted": True,
            "completelyDestroyed": False,
            "alliance": None,
            "canRetaliate": False,
        })
    return [("getMapInfoResponse", {
        "resultCode": 0,
        "resultMessage": "",
        "mapInfo": {
            "friendsOnMap": [],
            "nonFriendsOnMap": non_friends,
            "allianceEnemies": [],
            "revanchists": [],
            "mapMemberInfos": members,
            "raceMembers": [],
        },
    })]


# Message types whose reference implementation in the client is just an
# acknowledgement (offReply / offLog / offSimpleOk / offDead). They must still
# answer, or the client waits forever on that request.
ACK_ONLY = [
    "fortifyBuilding", "hireStaff", "progressTutorialStep", "startSpyingCity",
    "unlockEventItem", "updatePigeonPostSubscriptionsMessage", "updateTutorial",
    "useUnitGift", "cancelActiveHiring", "catapultUsed", "chatAnomalyDetected",
    "setMandatoryTutorialCompleted", "searchUserForAlliance", "allianceChat",
    "clientRequest", "size", "basesize", "buildingspace", "addFpsDeltaTime",
    "addWaypoint", "mobileApplicationStatusChanged", "updateNPCAttackChoice",
]


def _make_ack(name):
    def ack(sess, content):
        return [("%sResponse" % name, render.ok())]
    return ack


for _name in ACK_ONLY:
    HANDLERS.setdefault(_name, _make_ack(_name))


@handler("setAvatar")
def set_avatar(sess, content):
    content = content or {}
    avatar_id = content.get("avatarId", content.get("id"))
    if avatar_id is not None:
        sess.city["avatar_id"] = int(avatar_id)
    # The client builds its avatar string from these two fields and then, in the
    # same command, opens the chat socket. Sending them keeps the name right and
    # lets the chat connection start when the naming flow runs.
    return [("setAvatarResponse", render.ok(
        avatarId=int(sess.city.get("avatar_id", 0) or 0),
        name=sess.player.get("name") or "Player"))]


@handler("buyUnits")
def buy_units(sess, content):
    # gold-for-units shortcut; costs come from the unit's barracks gold cost
    content = content or {}
    unit_id = int(content.get("unitTypeId", 0) or 0)
    amount = max(1, int(content.get("amount", 1) or 1))
    u = cityrules.domain.unit(unit_id)
    if u is None:
        return [("buyUnitsResponse", render.refuse("Unknown unit"))]
    gold_cost = int(u.get("barracks_gold_costs_per_level", [1])[0]) * amount
    if int(sess.city.get("gold", 0)) < gold_cost:
        return [("buyUnitsResponse", render.refuse("Not enough gold"))]
    sess.city["gold"] = int(sess.city["gold"]) - gold_cost
    units = sess.city.setdefault("units", {})
    units[str(unit_id)] = int(units.get(str(unit_id), 0)) + amount
    return [("buyUnitsResponse", render.ok())] + _after_change(sess)


@handler("buyDecoration")
def buy_decoration(sess, content):
    content = content or {}
    did = int(content.get("decorationTypeId", 0) or 0)
    pos = content.get("position") or {}
    defs = {int(d["id"]): d for d in cityrules.domain.load().get("decorations", [])}
    d = defs.get(did)
    if d is None:
        return [("buyDecorationResponse", render.refuse("That decoration is not for sale"))]
    price = int(d.get("buying_gold_price", 0) or 0)
    if price and int(sess.city.get("gold", 0)) < price:
        return [("buyDecorationResponse", render.refuse("Not enough gold"))]
    sess.city["gold"] = int(sess.city.get("gold", 0)) - price
    inst = int(sess.city["next_instance_id"])
    sess.city["next_instance_id"] = inst + 1
    sess.city.setdefault("decorations", []).append({
        "i": inst, "y": did, "st": content.get("subType"),
        "x": int(pos.get("x", 0)), "py": int(pos.get("y", 0)),
    })
    return [("buyDecorationResponse", render.ok())] + _after_change(sess)


@handler("buyPart")
def buy_part(sess, content):
    content = content or {}
    pid = int(content.get("partId", 0) or 0)
    amt = int(content.get("amount", 0) or 0)
    by_rp = content.get("byRP") is True
    defs = {int(p["id"]): p for p in cityrules.domain.load().get("parts", [])}
    d = defs.get(pid)
    if d is None:
        return [("buyPartResponse", render.refuse("Unknown part"))]
    if amt <= 0:
        return [("buyPartResponse", render.refuse("Nothing to buy"))]
    unit = int(d.get("buying_rp_price" if by_rp else "buying_gold_price", 0) or 0)
    if unit <= 0:
        return [("buyPartResponse", render.refuse("That part cannot be bought that way"))]
    price = unit * amt
    field = "recon_points" if by_rp else "gold"
    if int(sess.city.get(field, 0)) < price:
        return [("buyPartResponse", render.refuse("Not enough %s" % ("recon points" if by_rp else "gold")))]
    sess.city[field] = int(sess.city.get(field, 0)) - price
    parts = sess.city.setdefault("parts", {})
    parts[str(pid)] = int(parts.get(str(pid), 0)) + amt
    return [("buyPartResponse", render.ok())] + _after_change(sess)


@handler("sellPart")
def sell_part(sess, content):
    content = content or {}
    pid = int(content.get("partId", 0) or 0)
    amt = int(content.get("amount", 0) or 0)
    parts = sess.city.setdefault("parts", {})
    have = int(parts.get(str(pid), 0))
    if amt <= 0 or have < amt:
        return [("sellPartResponse", render.refuse("You do not have that many"))]
    defs = {int(p["id"]): p for p in cityrules.domain.load().get("parts", [])}
    d = defs.get(pid) or {}
    rid = cityrules.domain.resource_id(d.get("selling_resource_type")) or 1
    parts[str(pid)] = have - amt
    res = sess.city.setdefault("resources", {})
    res[str(rid)] = int(res.get(str(rid), 0)) + 10 * amt
    return [("sellPartResponse", render.ok())] + _after_change(sess)


@handler("getCityPlans")
def get_city_plans(sess, content):
    plans = sess.city.setdefault("city_plans", {})
    return [("getCityPlansResponse", {
        "resultCode": 0, "resultMessage": "",
        "maxSlots": int(sess.city.get("max_city_plan_slots", 3)),
        "plans": [plans[k] for k in sorted(plans)],
    })]


@handler("saveCityPlan")
def save_city_plan(sess, content):
    content = content or {}
    slot = int(content.get("slot", 0) or 0)
    name = str(content.get("name") or "")
    plan = content.get("plan") or []
    sess.city.setdefault("city_plans", {})[str(slot)] = {"slot": slot, "name": name, "plan": plan}
    return [("saveCityPlanResponse", {"resultCode": 0, "resultMessage": "",
                                      "slot": slot, "name": name,
                                      "plan": {"slot": slot, "name": name, "plan": plan}})]


@handler("loadCityPlan")
def load_city_plan(sess, content):
    slot = int((content or {}).get("slot", 0) or 0)
    plan = sess.city.setdefault("city_plans", {}).get(str(slot)) or {"slot": slot, "name": "", "plan": []}
    return [("loadCityPlanResponse", {"resultCode": 0, "resultMessage": "", "plan": plan})]


@handler("setCityPlanSlots")
def set_city_plan_slots(sess, content):
    slots = int((content or {}).get("slots", 1) or 1)
    if slots < 1:
        return [("setCityPlanSlotsResponse", render.refuse("Invalid slot count"))]
    sess.city["max_city_plan_slots"] = slots
    return [("setCityPlanSlotsResponse", render.ok())] + _after_change(sess)


def _is_refusal(content):
    if not isinstance(content, dict):
        return False
    if content.get("_r"):
        return True
    if content.get("result") is False:
        return True
    code = content.get("resultCode")
    return code not in (0, None)


def _captcha_prefix(sess, msg_type):
    """Score the message, issue a challenge when the session looks automated,
    and hold back the actions that are worth abusing."""
    risk = getattr(sess, "risk", None)
    if risk is None:
        risk = anticheat.Risk()
        sess.risk = risk
    risk.note_message()
    if msg_type == "worldChat":
        risk.note_chat()
    out = []
    if anticheat.pending(sess) is None and msg_type not in ("confirmCaptcha", "getNewCaptcha"):
        reason = risk.reason(account_age_s=anticheat.account_age_s(sess.player))
        if reason:
            challenge = anticheat.issue(sess, reason)
            log.info("captcha issued to player %s (%s)", sess.player_id, reason)
            # The client's captcha popup renders a base64 image
            # (ShowCaptchaEventNotification: captcha/width/height), and the
            # anticheat here produces a text question, so pushing it would show
            # the player a broken image. The challenge is kept on the session
            # for the log instead, and the client's own getNewCaptcha path still
            # answers normally.
            log.info("captcha held for player %s (%s): %s", sess.player_id,
                     challenge.get("reason", ""), challenge.get("question", ""))
    return out


def _job_finished_messages(sess, finished):
    """Tell the client its construction or upgrade job is over.

    Without this the client keeps its own BuildingUpgrade component alive, so the
    building stays drawn as a construction site and tapping it only offers "ask
    friends", even though the server already finished it and the status payload
    says c:true. buildingView carries the finished building so the client updates
    level, health and the flag in one step.
    """
    out = []
    for job in finished:
        inst = int(job.get("instanceId", -1))
        building = cityrules.find_building(sess.city, inst)
        view = None
        if building is not None:
            view = {
                "l": int(building.get("l", 1)),
                "i": int(building.get("i", inst)),
                "y": int(building.get("y", 0)),
                "h": int(round(float(building.get("h", 0) or 0))),
                "p": {"x": int(building.get("x", 0)), "y": int(building.get("py", 0))},
                "f": int(building.get("f", 0)),
                # the client's incomplete flag, inverted from our save
                "c": not bool(building.get("c", True)),
            }
        payload = {
            "instanceId": inst,
            "targetLevel": int(job.get("targetLevel", 1)),
            "durationRemaining": 0,
            "type": int(job.get("type", 0)),
            "buildingIncomplete": False,
        }
        if view is not None:
            payload["buildingView"] = view
        out.append(("buildingLevelUpgradeJobFinishedEventNotification", payload))
        log.info("job finished: player=%s instance=%s level=%s",
                 getattr(sess, "player_id", None), inst, payload["targetLevel"])
    return out


def dispatch(sess, msg_type, content):
    finished = []
    if sess.city is not None:
        sess.city = tick(sess.city, completed=finished)
        cityrules.produce(sess.city)
        finished.extend(cityrules.complete_jobs(sess.city))
        cityrules.complete_unit_jobs(sess.city)
        eventitems.complete_jobs(sess.city)

    prefix = _captcha_prefix(sess, msg_type)
    if finished:
        prefix = prefix + _job_finished_messages(sess, finished)
    if anticheat.blocks(sess, msg_type):
        return prefix + [anticheat.gated_response(sess, msg_type)]

    fn = HANDLERS.get(msg_type)
    if fn is None:
        log.warning("no handler for %r (player %s)", msg_type, sess.player_id)
        return prefix + [("%sResponse" % msg_type, render.refuse("not implemented yet"))]
    try:
        outputs = fn(sess, content) or []
    except Exception:
        # A handler must never take the connection down with it.
        log.exception("handler %r failed for player %s", msg_type, sess.player_id)
        return prefix + [("%sResponse" % msg_type,
                          render.refuse("Something went wrong on the server"))]
    risk = getattr(sess, "risk", None)
    if risk is not None and outputs and _is_refusal(outputs[0][1]):
        risk.note_refusal()
    return prefix + outputs


# register the remaining message types
from . import handlers2  # noqa: E402,F401
from . import handlers3  # noqa: E402,F401
from . import handlers4  # noqa: E402,F401
from . import handlers5  # noqa: E402,F401

from . import handlers6  # noqa: E402,F401
