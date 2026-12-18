"""Shared helpers for the tests: a throwaway database and a session stub.

The tests run on the standard library alone, like the server itself:
`python3 tests/run_all.py` (or pytest, which also picks them up).
"""

import os
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# A fresh database per test run, before anything imports womserver.db.
os.environ.setdefault("WOM_DB", os.path.join(tempfile.mkdtemp(prefix="wom-test-"), "test.sqlite3"))

from womserver import anticheat, db, handlers, world  # noqa: E402

db.init_db()

_next_id = [1000]


def fresh_city():
    city = world.new_city()
    city["resources"] = {"1": 2_000_000, "2": 2_000_000, "3": 2_000_000, "4": 2_000_000}
    city["gold"] = 100_000
    return city


def add_building(city, type_id, level=1, completed=True, x=20, y=20, health=None):
    """Place a finished building and return its instance id."""
    from womserver import domain
    inst = int(city["next_instance_id"])
    city["next_instance_id"] = inst + 1
    city["buildings"].append({
        "i": inst, "y": int(type_id), "l": int(level), "x": x, "py": y,
        "h": int(health if health is not None else domain.health_for(type_id, level)),
        "f": 0, "c": bool(completed),
    })
    return inst


class Session:
    """The bits of tcp.Session the handlers touch."""

    def __init__(self, player_id, city=None):
        self.player_id = int(player_id)
        self.player = db.get_or_create_player(self.player_id, "Tester")
        self.city = city if city is not None else fresh_city()
        self.pending_attack = None
        self.risk = anticheat.Risk()
        self.captcha = None
        self.captcha_required = False
        self.captcha_failures = 0
        self.sent = []
        self.closed = False

    def attach(self, player_id):
        self.player_id = int(player_id)
        self.player = db.get_or_create_player(self.player_id, "Tester")

    def save(self):
        db.save_city(self.player_id, self.city)

    def send(self, msg_type, msg_id, content):
        self.sent.append((msg_type, content))

    def force_close(self):
        self.closed = True


def session(city=None):
    _next_id[0] += 1
    return Session(_next_id[0], city)


def run(sess, msg_type, content=None):
    return handlers.dispatch(sess, msg_type, content if content is not None else {})


def find(out, msg_type):
    """The payload of one message type in a dispatch result."""
    for name, content in out:
        if name == msg_type:
            return content
    return None


def types(out):
    return [name for name, _ in out]


def finish_jobs(city):
    """Let every running construction/unit job finish right now."""
    from womserver import city as cityrules
    for job in city.get("construction_jobs", []):
        job["finish_at_ms"] = 0
    for job in city.get("train_jobs", []):
        job["finish_at_ms"] = 0
    cityrules.complete_jobs(city)
    cityrules.complete_unit_jobs(city)


def captcha_answer(sess):
    """Read the answer the server stored for the challenge on this session."""
    row = db._conn().execute("SELECT answer FROM captchas WHERE id=?",
                             (int(sess.captcha["captchaId"]),)).fetchone()
    return row["answer"] if row else None
