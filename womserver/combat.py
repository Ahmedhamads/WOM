"""Attacks and battle reports.

The client simulates the battle locally and then reports what happened
(endAttack with info.defenderInfo.healthPoints and lootedHarvestedResources).
The server is the authority: it fires the defender's traps at the incoming army,
clamps the reported damage to each building's real health, clamps loot to what
the defender actually holds, applies the damage to the defender's stored city,
transfers the loot, and writes an attack log for both sides in the shape the
client's defence log reads.

Shapes come from the client's offline layer (offAttackStart / offAttackEnd).
"""

from . import db, domain, eventitems, traps
from .world import bump, find_building, now_ms, record_max

STAR_3, STAR_2, STAR_1 = 100, 75, 50


def _city_status(city):
    from . import render
    return render.status({"id": 0, "name": "Defender"}, city)


def start_attack(attacker, attacker_city, defender_uid, defender_city, defender_name,
                 quick=False):
    """Payload for startAttackResponse: the defender's city plus a seed."""
    guid = now_ms()
    armed = traps.armed_traps(defender_city)
    return {
        "resultCode": 0,
        "resultMessage": "",
        "guid": guid,
        "lastCatapultFiredTimes": [],
        "quickAttack": bool(quick),
        "bpGainEnabled": True,
        "npcDefender": None,
        "defenderNpcClanId": None,
        # the client builds its defender profile from this triple; without it
        # StartAttackResponse.deserialize throws and the battle never starts
        "defender": [int(defender_uid), None, defender_name or ""],
        "defenderGameUid": int(defender_uid),
        "defenderName": defender_name,
        "defenderCity": _city_status(defender_city),
        "defenderTrapCount": len(armed),
        "beastHealth": -1,
        "seedNumber": int(guid % 1000000),
        "tournamentAttack": False,
    }


def _max_hp(building):
    return domain.health_for(int(building.get("y", 0)), max(1, int(building.get("l", 1))))


def resolve(attacker_city, defender_city, info, attacker_level, defender_level):
    """Apply a reported battle to both cities. Returns (battle report, star)."""
    info = info or {}
    dinfo = info.get("defenderInfo") or {}

    # -- the defender's traps hit the army before it reaches the walls ------
    trap_result = traps.resolve(
        defender_city,
        attacker_city.get("units") or {},
        attacker_city.get("unit_levels") or {},
        damage_multiplier=eventitems.trap_damage_multiplier(defender_city),
        beast_present=bool(attacker_city.get("beast")),
    )
    if trap_result["losses"]:
        traps.apply_losses(attacker_city.setdefault("units", {}), trap_result["losses"])
        bump(attacker_city, "units_lost", trap_result["kills"])

    # -- damage, clamped to each building's real health ---------------------
    reported = {}
    for row in dinfo.get("healthPoints") or []:
        try:
            reported[int(row["id"])] = float(row["healthPoints"])
        except (KeyError, TypeError, ValueError):
            continue

    brl = []
    seen = destroyed = towers_destroyed = city_center_down = 0
    ts = now_ms()
    for b in defender_city.get("buildings", []):
        inst = int(b["i"])
        maxhp = _max_hp(b)
        if inst in reported:
            left = max(0.0, min(float(reported[inst]), maxhp))
        else:
            continue
        seen += 1
        b["h"] = int(left)
        if maxhp > 0 and left < maxhp:
            pct = int(round(100 * (maxhp - left) / maxhp))
            if pct > 0:
                brl.append({"lt": 1, "ot": ts,
                            "bd": {"b": int(b.get("y", 0)), "d": pct, "l": int(b.get("l", 1))}})
        if left <= 0:
            destroyed += 1
            if domain.kind_of(int(b.get("y", 0))) == "defensive_building":
                towers_destroyed += 1
            if int(b.get("y", 0)) == 10:
                city_center_down = 1
    # stars follow buildings destroyed, not buildings scratched
    dp = int(round(100 * destroyed / seen)) if seen else -1
    star = 3 if dp >= STAR_3 else 2 if dp >= STAR_2 else 1 if dp >= STAR_1 else 0

    # -- loot, clamped to what the defender actually holds ------------------
    loot = {}
    for row in info.get("lootedHarvestedResources") or []:
        try:
            rid = int(row["id"])
            amt = int(row["amount"])
        except (KeyError, TypeError, ValueError):
            continue
        if 1 <= rid <= 4 and amt > 0:
            loot[str(rid)] = loot.get(str(rid), 0) + amt

    lr = []
    dres = defender_city.setdefault("resources", {})
    ares = attacker_city.setdefault("resources", {})
    cap = int(round(eventitems.total_capacity(attacker_city)
                    * eventitems.loot_multiplier(attacker_city)))
    for rid in ("1", "2", "3", "4"):
        want = int(loot.get(rid, 0))
        if want <= 0:
            continue
        have = int(dres.get(rid, 0))
        take = min(want, have)
        room = max(0, cap - int(ares.get(rid, 0)))
        take = min(take, room)
        if take <= 0:
            continue
        dres[rid] = have - take
        ares[rid] = int(ares.get(rid, 0)) + take
        lr.append({"id": int(rid), "amount": take})

    # -- counters the quests read ------------------------------------------
    looted = sum(int(row["amount"]) for row in lr)
    bump(attacker_city, "attacks", 1)
    if star >= 1:
        bump(attacker_city, "wins", 1)
        attacker_city["experience"] = int(attacker_city.get("experience", 0)) + 100
    if city_center_down:
        bump(attacker_city, "city_centers", 1)
    if destroyed:
        bump(attacker_city, "buildings_destroyed", destroyed)
    if towers_destroyed:
        bump(attacker_city, "towers_destroyed", towers_destroyed)
    if looted:
        bump(attacker_city, "loot_total", looted)
        record_max(attacker_city, "best_loot", looted)
    attacker_city["battle_points"] = int(attacker_city.get("battle_points", 0)) + star * 10
    if not traps.armed_traps(defender_city):
        bump(defender_city, "defenses", 1)

    report = {
        "lr": lr,
        "lp": [],
        "brl": brl,
        "dp": dp,
        "idp": 0,
        "qa": False,
        "al": int(attacker_level),
        "dl": int(defender_level),
        "ta": False,
        "aa": None,
        "da": None,
        "tra": False,
        "tp": 0,
    }
    report.update(traps.report_block(trap_result))
    return report, star


def log_entry(log_id, attacker_id, attacker_name, defender_id, defender_name,
              start_ms, duration_ms, star, report, attacker_level, defender_level):
    return {
        "id": log_id,
        "attacker": [int(attacker_id), None, "0:" + (attacker_name or "Player")],
        "defender": [int(defender_id), None, "0:" + (defender_name or "Player")],
        "attackStartInMillis": start_ms,
        "attackDurationInMillis": duration_ms,
        "isRead": False,
        "quickAttack": False,
        "battlePoints": {"star": star, "battlePointDifference": 0},
        "eventPoint": -1,
        "attackerLevel": int(attacker_level),
        "defenderLevel": int(defender_level),
        "tutorialAttack": False,
        "attackerAlliance": None,
        "defenderAlliance": None,
        "battleReport": report,
    }


def save_log(attacker_id, defender_id, entry):
    return db.append_attack_log(attacker_id, defender_id, entry)


def recent_logs(player_id, limit=20):
    return db.get_attack_logs(player_id, limit)
