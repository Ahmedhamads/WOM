"""Payload builders.

Every shape here is copied from the client's own offline simulation
(offAuth / offUserStatus / offStatus in MobileConnectionService.as) so that what
the real server sends is exactly what the client already knows how to read.
"""

from . import domain, eventitems, quests
from .beasts import beast_view
from .world import now_ms


def avatar(name: str) -> str:
    # offAvatar() returns "0:" + name
    return "0:" + (name or "Player")


def auth(player: dict, server_time_ms: int | None = None) -> dict:
    return {
        "success": True,
        "resultCode": 0,
        "serverSpeed": 1,
        "serverTime": server_time_ms if server_time_ms is not None else now_ms(),
        "plyr": [int(player["id"]), None, avatar(player.get("name"))],
        "friendInfos": [],
        "abTestPairs": [],
        "maintenanceTime": 0,
        "maintenanceType": None,
        "aname": None,
        "asig": None,
    }


def user_status(player: dict, city: dict, gold_gifts=None) -> dict:
    status = {
        "tutorial": '{"enabled":false}',
        "serverSpeed": 1,
        "numberOfGolds": int(city.get("gold", 0)),
        "reconPoints": int(city.get("recon_points", 0)),
        "experiencePoints": int(city.get("experience", 0)),
        "eventPoints": 0,
        "battlePoints": int(city.get("battle_points", 0)),
        "remainingDurationToNextNPCAttack": 0,
        "npcattackDelayed": False,
        "mandatoryTutorialCompleted": True,
        "receivedAttackOffline": False,
        "friendWatchPosts": [],
        "helpCounts": [],
        "helpedBuildings": [],
        "partAmounts": _parts_payload(city),
        "unlockedRaceItems": [],
        "tillNextSpin": 0,
        "unlockedTavernCards": _tavern_cards(city),
        "unlockedExtraBeastIds": [],
        "offlineReceivedGoldGifts": [_gold_gift(g) for g in (gold_gifts or [])],
        "resourceGifts": [],
        "visibleQuests": quests.payload(city),
        "claimedQuests": list(city.get("claimed_quests") or []),
        "itemInventory": {
            "stockPileBoostCount": int(city.get("stockpile_boost_count", 0)),
            "effects": [],
            "cooldownDurations": [],
        },
        "subscribedActions": [],
        "viralActions": [],
        "lastLogoutTime": now_ms(),
        "lastCatapultFiredTimes": [],
        "alliance": None,
        "unitGifts": [],
        "decorationGifts": [],
        "paidSpinCount": 0,
        "freeSpinCount": 0,
    }
    return {"status": status, "raceStatus": None}


def status(player: dict, city: dict) -> dict:
    """The city payload pushed as statusNotification (offStatus)."""
    payload = _status_full(player, city)
    return _apply_variant(player, payload)


def _status_full(player: dict, city: dict) -> dict:
    # A building without a running job is never "incomplete": the client's
    # incomplete path (finish marker, tap routing) assumes the type has part
    # requirements and throws when it does not, which kills the tap silently.
    jobbed = set()
    for j in city.get("construction_jobs") or []:
        try:
            jobbed.add(int(j.get("instanceId", -1)))
        except (TypeError, ValueError):
            pass
    buildings = []
    for b in city.get("buildings", []):
        buildings.append({
            "l": int(b.get("l", 1)),
            "i": int(b["i"]),
            "y": int(b.get("y", 0)),
            "h": int(round(float(b.get("h", 0)))),
            "p": {"x": int(b.get("x", 0)), "y": int(b.get("py", 0))},
            "f": int(b.get("f", 0)),
            # "c" is the client's INCOMPLETE flag: true means still under
            # construction (its own offline layer writes c:true when it places a
            # site and c:false when the job finishes). Our save stores the
            # opposite, complete, so it is inverted here. Sending it straight
            # through marked every finished building as a construction site.
            # ...and only ever true when a job is actually running, so the
            # client always has a component to skip the building with
            "c": (not bool(b.get("c", False))) and int(b["i"]) in jobbed,
        })
    for d in city.get("decorations", []) or []:
        buildings.append({
            "t": "de",
            "i": int(d["i"]),
            "y": int(d.get("y", 0)),
            "st": d.get("st"),
            "p": {"x": int(d.get("x", 0)), "y": int(d.get("py", 0))},
        })

    res = city.get("resources", {})
    city_status = {
        "ownerLevel": int(city.get("owner_level", 1)),
        "ownerBattlePoints": int(city.get("battle_points", 0)),
        "alliance": None,
        "numberOfWorkers": int(city.get("number_of_workers", 1)),
        "dimensions": {
            "numberOfRows": int(city.get("grid", {}).get("rows", 200)),
            "numberOfColumns": int(city.get("grid", {}).get("cols", 200)),
        },
        "constructionJobs": _job_list(city),
        "interruptedConstructionJobs": [],
        "repairBuildingJobs": [],
        "totalResourceCapacity": eventitems.total_capacity(city),
        "buildings": buildings,
        "stocksByInstanceId": _stocks_by_instance(city),
        "unitAmounts": _unit_amounts(city),
        "allianceUnitAmounts": {},
        "deployedUnits": {},
        "friendWatchPostDeployedUnits": [],
        "resourceAmounts": [0, int(res.get("1", 0)), int(res.get("2", 0)),
                            int(res.get("3", 0)), int(res.get("4", 0))],
        "unitLevels": dict(city.get("unit_levels") or {}),
        "recruitedUnits": list(city.get("recruited_units") or []),
        "activeRecruitmentJob": city.get("recruitment_job"),
        "activeTrainJobs": _train_jobs(city),
        "hiringInfo": _hiring_info(city),
        "beastView": beast_view(city),
        "beastLevelBonusTuples": [],
        "maxCityPlanSlots": int(city.get("max_city_plan_slots", 3)),
        "cityPlans": _plan_list(city),
        "workerStaff": [],
        "goldCapacityRemainingTime": gold_remaining_ms(city),
        "viralActions": [],
    }
    return {"cityStatus": city_status, "combatItems": []}


# Bisecting a client that stops after statusNotification.
# /admin/status?variant=NAME&player=ID sets one of these for that player; the
# next statusNotification is built with it. "full" clears it again.
VARIANTS = ("full", "minimal", "nodecor", "nojobs", "nohiring", "nocenter",
            "flat", "onebuilding")
_VARIANT = {}


def set_variant(player_id, name):
    name = (name or "full").strip().lower()
    if name not in VARIANTS:
        raise ValueError("unknown variant %r" % (name,))
    if name == "full":
        _VARIANT.pop(int(player_id), None)
    else:
        _VARIANT[int(player_id)] = name
    return name


def variant_of(player_id):
    return _VARIANT.get(int(player_id), "full")


def minimal_status(player, city):
    """A city payload with only what the client cannot load without.

    Used when building the full one raises: the client gets its buildings and
    its dimensions and can draw the city, instead of sitting on "city is
    loading" while the traceback goes to the log.
    """
    buildings = []
    for b in city.get("buildings", []) or []:
        try:
            buildings.append({"l": int(b.get("l", 1)), "i": int(b["i"]),
                              "y": int(b.get("y", 0)),
                              "h": int(round(float(b.get("h", 0) or 0))),
                              "p": {"x": int(b.get("x", 0)), "y": int(b.get("py", 0))},
                              "f": int(b.get("f", 0)), "c": False})
        except Exception:
            continue
    res = city.get("resources", {}) or {}
    return {"cityStatus": {
        "ownerLevel": int(city.get("owner_level", 1)),
        "ownerBattlePoints": int(city.get("battle_points", 0)),
        "alliance": None,
        "numberOfWorkers": int(city.get("number_of_workers", 1)),
        "dimensions": {"numberOfRows": int(city.get("grid", {}).get("rows", 200)),
                       "numberOfColumns": int(city.get("grid", {}).get("cols", 200))},
        "constructionJobs": [],
        "interruptedConstructionJobs": [],
        "repairBuildingJobs": [],
        "totalResourceCapacity": eventitems.total_capacity(city),
        "buildings": buildings,
        "stocksByInstanceId": {},
        "unitAmounts": {},
        "allianceUnitAmounts": {},
        "deployedUnits": {},
        "friendWatchPostDeployedUnits": [],
        "resourceAmounts": [0, int(res.get("1", 0)), int(res.get("2", 0)),
                            int(res.get("3", 0)), int(res.get("4", 0))],
        "unitLevels": dict(city.get("unit_levels") or {}),
        "recruitedUnits": list(city.get("recruited_units") or []),
        "activeRecruitmentJob": None,
        "activeTrainJobs": [],
        "hiringInfo": [],
        "beastView": None,
        "beastLevelBonusTuples": [],
        "maxCityPlanSlots": int(city.get("max_city_plan_slots", 3)),
        "cityPlans": [],
        "workerStaff": [],
        "goldCapacityRemainingTime": gold_remaining_ms(city),
        "viralActions": [],
    }, "combatItems": []}


def _apply_variant(player, payload):
    pid = int((player or {}).get("id", 0) or 0)
    name = _VARIANT.get(pid)
    if not name:
        return payload
    cs = payload.get("cityStatus") or {}
    if name in ("minimal", "onebuilding", "nocenter"):
        center = [b for b in (cs.get("buildings") or []) if b.get("y") == 10][:1]
        cs["buildings"] = center if name != "nocenter" else []
        cs["stocksByInstanceId"] = {}
        cs["constructionJobs"] = []
        cs["interruptedConstructionJobs"] = []
        cs["repairBuildingJobs"] = []
        cs["activeTrainJobs"] = []
        cs["activeRecruitmentJob"] = None
        cs["hiringInfo"] = []
        cs["beastView"] = None
        cs["beastLevelBonusTuples"] = []
        cs["cityPlans"] = []
        cs["workerStaff"] = []
        cs["recruitedUnits"] = []
        cs["unitAmounts"] = {}
        cs["deployedUnits"] = {}
        cs["viralActions"] = []
        payload["combatItems"] = []
    elif name == "flat":
        cs["beastView"] = None
        cs["hiringInfo"] = []
        cs["cityPlans"] = []
        cs["workerStaff"] = []
        cs["stocksByInstanceId"] = {}
    if name == "nodecor":
        cs["buildings"] = [b for b in (cs.get("buildings") or []) if b.get("t") != "de"]
    if name == "nojobs":
        cs["constructionJobs"] = []
        cs["interruptedConstructionJobs"] = []
        cs["repairBuildingJobs"] = []
        cs["activeTrainJobs"] = []
        cs["activeRecruitmentJob"] = None
    if name == "nohiring":
        cs["hiringInfo"] = []
    return payload


def gold_remaining_ms(city):
    """Milliseconds until the City Center's gold stock is full.

    The client draws the green "!" on the City Center when
    now - updatedTimer >= goldCapacityRemainingTime, and it uses the same number
    to decide how much gold a tap is worth. A constant 0 made the badge permanent
    and told the client the stock was always full.
    """
    stock = float(city.get("gold_stock", 0) or 0)
    level = 1
    for b in city.get("buildings", []):
        if int(b.get("y", 0)) == 10:
            level = int(b.get("l", 1))
            break
    try:
        from . import domain
        amount, period_hours, capacity = domain.gold_center(level)
    except Exception:
        return 0
    if capacity <= 0 or amount <= 0:
        return 0
    if stock >= capacity:
        return 0
    missing = capacity - stock
    return int(missing * (period_hours / amount) * 3_600_000)


# the older private name, kept so nothing that imports it breaks
_gold_remaining_ms = gold_remaining_ms


def _gold_gift(row):
    """One received gold gift, in the shape GoldGift.createGoldGift reads."""
    sender = int(row.get("from_player") or 0)
    return {"sender": {"gid": sender, "pid": sender, "a": 0},
            "amount": int(row.get("amount", 0))}


# -- helpers mirroring the offline layer's small renderers -------------------

def _unit_amounts(city):
    out = {}
    for k, v in (city.get("units") or {}).items():
        n = int(v)
        if n > 0:
            out[k] = n
    return out


def _stocks_by_instance(city):
    out = {}
    for k, v in (city.get("stocks") or {}).items():
        a = int(float((v or {}).get("a", 0)))
        if a > 0:
            out[k] = v
    return out


def _job_list(city):
    out = []
    ts = now_ms()
    for j in city.get("construction_jobs") or []:
        out.append({
            "instanceId": int(j["instanceId"]),
            "targetLevel": int(j.get("targetLevel", 1)),
            "durationRemaining": max(0, int(j.get("finish_at_ms", ts) - ts)),
            "type": int(j.get("type", 0)),
        })
    return out


def _train_jobs(city):
    return list(city.get("train_jobs") or [])


def _hiring_info(city):
    return []


def _plan_list(city):
    return []


def _parts_payload(city):
    return {str(k): int(v) for k, v in (city.get("parts") or {}).items() if int(v) > 0}


def _tavern_cards(city):
    cards = city.get("tavern_cards") or []
    return [i for i, on in enumerate(cards) if on]


def ok(**extra):
    out = {"resultCode": 0, "resultMessage": ""}
    out.update(extra)
    return out


def refuse(message="", **extra):
    out = {"resultCode": 0, "resultMessage": message, "_r": 1}
    out.update(extra)
    return out


def parts(city):
    """Part amounts in the shape the inventory notification expects."""
    out = {}
    for k, v in (city.get("parts") or {}).items():
        n = int(v)
        if n > 0:
            out[str(k)] = n
    return out
