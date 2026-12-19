#!/usr/bin/env python3
"""End-to-end check of the City Center / finish-construction fixes.

Starts its own server on a scratch database and walks the sequence the game
does: status -> the gold countdown -> tap (bankGold) -> upgrade -> FINISH.

    python3 tools/check_citycenter.py
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from tools.fake_client import FakeClient  # noqa: E402

HOST = "127.0.0.1"
TCP = 21973
HTTP = 55473

failures = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ((" - " + str(detail)) if detail else ""))
    if not ok:
        failures.append(name)


def call(client, msg_type, content=None, expect=None, msg_id=1, drain=8):
    client.send(msg_type, content or {}, msg_id)
    wanted = expect or (msg_type + "Response")
    for _ in range(drain):
        for raw in client.recv(1):
            msg = json.loads(raw)
            if msg.get("t") == wanted:
                return msg.get("c")
    return None


def gold_pushes(client, seconds=0.8):
    """Every gold number the server pushed in the next moment."""
    seen = []
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            for raw in client.recv(1, timeout=0.2):
                msg = json.loads(raw)
                c = msg.get("c") or {}
                if isinstance(c, dict):
                    if "numberOfGolds" in c:
                        seen.append(int(c["numberOfGolds"]))
                    elif msg.get("t") == "goldAmountChangedEventNotification":
                        seen.append(int(c.get("amount", c.get("gold", 0)) or 0))
        except (socket.timeout, TimeoutError):
            break
    return seen


def city_of(client):
    return call(client, "status", {}, expect="statusNotification")["cityStatus"]


def free_port(port):
    for _ in range(40):
        try:
            s = socket.socket()
            s.bind((HOST, port))
            s.close()
            return port
        except OSError:
            port += 1
    raise SystemExit("no free port")


def main():
    global TCP, HTTP
    TCP = free_port(TCP)
    HTTP = free_port(HTTP)
    db_path = tempfile.mktemp(suffix=".db")
    os.environ["WOM_DB"] = db_path
    from womserver import db
    db.init_db()

    env = dict(os.environ, WOM_DB=db_path, WOM_TCP_PORT=str(TCP),
               WOM_HTTP_PORT=str(HTTP), WOM_PUBLIC_HOST=HOST, WOM_BUILD="check",
               WOM_ADMIN_KEY="checkkey")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    server = subprocess.Popen([sys.executable, "run.py"], env=env, cwd=root,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(100):
            try:
                socket.create_connection((HOST, TCP), timeout=0.5).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise SystemExit("server did not come up")

        # ---- a fresh city -----------------------------------------------
        client = FakeClient(HOST, TCP)
        call(client, "authenticate", {"gameid": 1}, expect="authResponse")
        city = city_of(client)
        center = next(b for b in city["buildings"] if int(b["y"]) == 10)
        check("city has a City Center", bool(center), center)
        check("the City Center is sent as complete (c is the incomplete flag)",
              center["c"] is False, center)

        # ---- the "!" badge and the tap read this number ------------------
        remaining = city["goldCapacityRemainingTime"]
        check("gold countdown is not a hardcoded 0", remaining > 0, remaining)
        check("an empty City Center counts down its full cycle",
              remaining == 43200000, remaining)

        banked = call(client, "bankGold", {})
        check("tapping an empty City Center is answered",
              (banked or {}).get("_r") in (None, 0), banked)
        check("nothing appeared out of an empty stock", not gold_pushes(client, 0.5),
              gold_pushes(client, 0.2))

        # ---- give the City Center gold and resources, then log in fresh --
        stored = db.load_city(1)
        stored["gold_stock"] = 3.0
        stored["resources"] = {"1": 9000, "2": 9000, "3": 9000, "4": 9000}
        db.save_city(1, stored)
        client.close()

        client = FakeClient(HOST, TCP)
        call(client, "authenticate", {"gameid": 1}, expect="authResponse")
        city = city_of(client)
        check("3 stored gold shows a 9h countdown",
              city["goldCapacityRemainingTime"] == 10800000,
              city["goldCapacityRemainingTime"])

        client.send("bankGold", {}, 1)
        seen = {}
        deadline = time.time() + 1.0
        while time.time() < deadline:
            try:
                for raw in client.recv(1, timeout=0.2):
                    msg = json.loads(raw)
                    seen[msg.get("t")] = msg.get("c")
            except (socket.timeout, TimeoutError):
                break
        check("the tap is answered",
              (seen.get("bankGoldResponse") or {}).get("_r") in (None, 0),
              seen.get("bankGoldResponse"))
        banked = seen.get("goldBankedEventNotification") or {}
        check("the collect reports 3 gold", banked.get("bankedGold") == 3, banked)
        check("the collect hands back a full-cycle countdown",
              banked.get("remainingTime") == 43200000, banked)
        total = (seen.get("goldAmountChangedEventNotification") or {}).get("numberOfGolds")
        check("the client is told the new gold total", total == 2003, total)
        city = city_of(client)
        check("the stock is empty again", float(city.get("goldStock", 0) or 0) < 1.0,
              city.get("goldStock"))
        check("a drained City Center counts down from empty",
              city["goldCapacityRemainingTime"] == 43200000,
              city["goldCapacityRemainingTime"])

        # ---- upgrade the City Center to level 2 --------------------------
        center = next(b for b in city["buildings"] if int(b["y"]) == 10)
        up = call(client, "upgradeBuilding", {"instanceId": int(center["i"])})
        check("the upgrade is accepted", (up or {}).get("_r") in (None, 0), up)
        city = city_of(client)
        jobs = city.get("constructionJobs") or []
        job = jobs[0] if jobs else {}
        check("a job is running for the City Center",
              int(job.get("instanceId", -1)) == int(center["i"]), jobs)
        check("the job targets level 2", int(job.get("targetLevel", 0)) == 2, job)
        center = next(b for b in city["buildings"] if int(b["y"]) == 10)

        # ---- FINISH: what the construction window's button sends ---------
        out = call(client, "activateBuilding", {"instanceId": int(center["i"])})
        check("FINISH answers with a result", (out or {}).get("_r") in (None, 0), out)
        city = city_of(client)
        center = next(b for b in city["buildings"] if int(b["y"]) == 10)
        check("FINISH moved the building to level 2", int(center["l"]) == 2, center["l"])
        check("FINISH cleared the job", not (city.get("constructionJobs") or []),
              city.get("constructionJobs"))
        check("FINISH left the building complete", center["c"] is False, center["c"])

        # ---- a stale incomplete flag is repaired -------------------------
        stored = db.load_city(1)
        for b in stored["buildings"]:
            b["c"] = False
        db.save_city(1, stored)
        client.close()
        client = FakeClient(HOST, TCP)
        call(client, "authenticate", {"gameid": 1}, expect="authResponse")
        city = city_of(client)
        stale = [b for b in city["buildings"] if b["c"]]
        check("no building is sent incomplete without a job", not stale, stale)

        # ---- the attack gate: put the player at level 9 -------------------
        url = "http://%s:%s/admin/level?player=1&level=9&key=checkkey" % (HOST, HTTP)
        with urllib.request.urlopen(url, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        check("the admin level switch answers", body.get("ok") is True, body)
        check("level 9 is the client's own experience figure",
              body.get("experience") == 28811, body)
        check("the online client is told the new experience",
              body.get("pushed") is True, body)
        pushed = []
        deadline = time.time() + 1.0
        while time.time() < deadline:
            try:
                for raw in client.recv(1, timeout=0.2):
                    msg = json.loads(raw)
                    if msg.get("t") == "experiencePointsChangedEventNotification":
                        pushed.append(int(msg["c"]["experiencePoints"]))
            except (socket.timeout, TimeoutError):
                break
        check("the client sees 28811 experience", pushed and pushed[-1] == 28811, pushed)

        client.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
        if failures and server.stdout:
            print("---- server log tail ----")
            print("\n".join(server.stdout.read().splitlines()[-20:]))
        try:
            os.unlink(db_path)
        except OSError:
            pass

    print("\n%d checks failed" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
