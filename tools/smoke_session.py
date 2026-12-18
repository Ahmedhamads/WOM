#!/usr/bin/env python3
"""A scripted session against a running server: the four rules that used to be
missing, exercised over the real wire protocol.

    WOM_PUBLIC_HOST=127.0.0.1 WOM_TCP_PORT=21872 WOM_HTTP_PORT=55400 python3 run.py &
    python3 tools/smoke_session.py 127.0.0.1 21872

Prints one line per check and exits non-zero if any of them fails.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tools.fake_client import FakeClient  # noqa: E402

SPIKES = 39
BRUTE = 10

failures = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ((" - " + str(detail)) if detail else ""))
    if not ok:
        failures.append(name)


def call(client, msg_type, content=None, expect=None, msg_id=1):
    client.send(msg_type, content or {}, msg_id)
    wanted = expect or (msg_type + "Response")
    for _ in range(6):
        for raw in client.recv(1):
            msg = json.loads(raw)
            if msg.get("t") == wanted:
                return msg.get("c")
    return None


def main():
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 21872

    # --- the defender: a city with traps ---------------------------------
    defender = FakeClient(host, port)
    call(defender, "authenticate", {"gameid": 2}, expect="authResponse")
    call(defender, "status", {}, expect="statusNotification")
    built = 0
    for i in range(3):
        out = call(defender, "constructBuilding",
                   {"buildingTypeId": SPIKES, "position": {"x": 20 + i * 6, "y": 20}})
        if out and not out.get("_r"):
            built += 1
    call(defender, "status", {}, expect="statusNotification")
    # a new city can pay for one set of spikes; the rest are refused for resources
    check("defender built its traps", built >= 1, "%d accepted" % built)

    # --- the attacker -----------------------------------------------------
    attacker = FakeClient(host, port)
    call(attacker, "authenticate", {"gameid": 1}, expect="authResponse")
    city = call(attacker, "status", {}, expect="statusNotification")["cityStatus"]
    check("attacker starts with a city", bool(city["buildings"]))
    call(attacker, "buyUnits", {"unitTypeId": BRUTE, "amount": 6})

    start = call(attacker, "startAttack", {"defenderGameUid": 2})
    check("startAttack names the defender's traps", start and "defenderTrapCount" in start,
          start.get("defenderTrapCount") if start else None)

    report = call(attacker, "endAttack", {"info": {"defenderInfo": {"healthPoints": []},
                                                   "lootedHarvestedResources": []}})
    battle = (report or {}).get("battleReport") or {}
    check("battle report carries trap damage", "trapDamage" in battle, battle.get("trapDamage"))
    check("traps killed part of the army", bool(battle.get("trapLosses")), battle.get("trapLosses"))
    after = call(attacker, "status", {}, expect="statusNotification")["cityStatus"]
    check("the army is really smaller afterwards",
          sum(int(v) for v in after["unitAmounts"].values()) < 6,
          after["unitAmounts"])

    # --- quests -----------------------------------------------------------
    quests = call(attacker, "getVisibleQuests", {})["quests"]
    check("quests are listed", bool(quests), [q["title"] for q in quests][:3])
    first = quests[0]
    early = call(attacker, "claimQuest", {"questId": first["questId"]})
    check("an unfinished quest cannot be claimed", early.get("result") is False)

    # --- event items ------------------------------------------------------
    locked = call(attacker, "buildEventItem", {"eventItemTypeId": 1})
    check("event items need the Blacksmith", bool(locked.get("_r")), locked.get("resultMessage"))
    unlocked = call(attacker, "unlockEventItem", {"eventItemTypeId": 1})
    check("an event item can be unlocked", not unlocked.get("_r"))

    # --- captcha ----------------------------------------------------------
    notification = None
    for _ in range(140):
        attacker.send("userStatus", {}, 1)
        for raw in attacker.recv(1):
            msg = json.loads(raw)
            if msg.get("t") == "captchaRequiredEventNotification":
                notification = msg.get("c")
        if notification:
            break
    check("the server asks for a captcha on its own", bool(notification), notification)
    if notification:
        gated = call(attacker, "worldChat", {"message": "hello"})
        check("chat is held until it is answered", gated.get("captchaRequired") is True)
        wrong = call(attacker, "confirmCaptcha",
                     {"captchaId": notification["captchaId"], "answer": "999"})
        check("a wrong answer is rejected", wrong.get("correct") is False)
        fresh = call(attacker, "getNewCaptcha", {})
        check("a fresh challenge comes with a question", "+" in (fresh.get("question") or ""))

    defender.close()
    attacker.close()

    print("\n%d checks failed" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
