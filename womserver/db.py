"""SQLite persistence: accounts, players and their cities."""

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time

from .world import ensure, new_city

DB_PATH = os.environ.get("WOM_DB", os.path.join(os.path.dirname(__file__), "..", "data", "wom.sqlite3"))

_local = threading.local()


def _conn():
    path = os.path.abspath(DB_PATH)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(path, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        _local.conn = c
    return c


def init_db():
    c = _conn()
    c.executescript("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE,
            pass_hash TEXT,
            pass_salt TEXT,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS players (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER REFERENCES accounts(id),
            name TEXT NOT NULL,
            level INTEGER NOT NULL DEFAULT 1,
            gold INTEGER NOT NULL DEFAULT 2000,
            last_seen INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS friends (
            player_id INTEGER NOT NULL,
            friend_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            PRIMARY KEY (player_id, friend_id)
        );
        CREATE TABLE IF NOT EXISTS alliance_invitations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alliance_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS captchas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_id INTEGER,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            used INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS friend_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_id INTEGER NOT NULL,
            to_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS player_settings (
            player_id INTEGER PRIMARY KEY,
            data TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS logins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_id INTEGER NOT NULL,
            ts INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS announcement_seen (
            player_id INTEGER NOT NULL,
            announcement_id INTEGER NOT NULL,
            PRIMARY KEY (player_id, announcement_id)
        );
        CREATE TABLE IF NOT EXISTS device_tokens (
            player_id INTEGER PRIMARY KEY,
            token TEXT,
            updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS alliances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            description TEXT DEFAULT '',
            leader_id INTEGER NOT NULL,
            min_level INTEGER DEFAULT 1,
            min_score INTEGER DEFAULT 0,
            tournament_points INTEGER DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS alliance_members (
            alliance_id INTEGER NOT NULL REFERENCES alliances(id),
            player_id INTEGER NOT NULL,
            role INTEGER DEFAULT 0,
            joined_at INTEGER NOT NULL,
            PRIMARY KEY (alliance_id, player_id)
        );
        CREATE TABLE IF NOT EXISTS alliance_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alliance_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tokens (
            token TEXT PRIMARY KEY,
            device TEXT,
            player_id INTEGER,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS attack_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attacker_id INTEGER NOT NULL,
            defender_id INTEGER NOT NULL,
            payload TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_attack_attacker ON attack_logs(attacker_id);
        CREATE INDEX IF NOT EXISTS idx_attack_defender ON attack_logs(defender_id);
        CREATE TABLE IF NOT EXISTS cities (
            player_id INTEGER PRIMARY KEY REFERENCES players(id),
            data TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        );
    """)
    c.commit()
    _migrate()
    seed_announcement()


def _migrate():
    """Add columns that newer builds need, without losing an existing database."""
    c = _conn()
    cols = [r[1] for r in c.execute("PRAGMA table_info(alliances)")]
    if "tournament_points" not in cols:
        c.execute("ALTER TABLE alliances ADD COLUMN tournament_points INTEGER DEFAULT 0")
        c.commit()


def seed_announcement():
    c = _conn()
    if not c.execute("SELECT 1 FROM announcements").fetchone():
        c.execute("INSERT INTO announcements (title, body, created_at) VALUES (?,?,?)",
                  ("Welcome", "The server is up. Build your city, train an army and take the map.",
                   int(time.time())))
        c.commit()


def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()


def register(email, password, name=None):
    email = (email or "").strip().lower()
    if "@" not in email or len(email) < 5:
        return {"ok": False, "error": "Enter a valid email"}
    if len(password or "") < 6:
        return {"ok": False, "error": "Password must be at least 6 characters"}
    c = _conn()
    if c.execute("SELECT 1 FROM accounts WHERE email=?", (email,)).fetchone():
        return {"ok": False, "error": "That email is already registered"}
    salt = secrets.token_hex(16)
    ts = int(time.time())
    try:
        cur = c.execute(
            "INSERT INTO accounts (email, pass_hash, pass_salt, created_at) VALUES (?,?,?,?)",
            (email, _hash(password, salt), salt, ts))
        account_id = cur.lastrowid
        pcur = c.execute("INSERT INTO players (account_id, name, created_at) VALUES (?,?,?)",
                         (account_id, name or email.split("@")[0][:20], ts))
        gameid = pcur.lastrowid
        c.execute("INSERT INTO cities (player_id, data, updated_at) VALUES (?,?,?)",
                  (gameid, json.dumps(new_city()), ts))
        c.commit()
    except sqlite3.IntegrityError as e:
        c.rollback()
        return {"ok": False, "error": "Could not create the account: %s" % e}
    return {"ok": True, "gameid": gameid}


def check_password(email, password):
    c = _conn()
    row = c.execute("SELECT * FROM accounts WHERE email=?", ((email or "").strip().lower(),)).fetchone()
    if not row or not row["pass_hash"]:
        return None
    if _hash(password or "", row["pass_salt"]) != row["pass_hash"]:
        return None
    p = c.execute("SELECT id FROM players WHERE account_id=?", (row["id"],)).fetchone()
    return p["id"] if p else None


def get_or_create_player(gameid, name="Player"):
    c = _conn()
    row = c.execute("SELECT * FROM players WHERE id=?", (gameid,)).fetchone()
    if not row:
        ts = int(time.time())
        c.execute("INSERT INTO players (id, name, created_at) VALUES (?,?,?)", (gameid, name, ts))
        c.execute("INSERT INTO cities (player_id, data, updated_at) VALUES (?,?,?)",
                  (gameid, json.dumps(new_city()), ts))
        c.commit()
        row = c.execute("SELECT * FROM players WHERE id=?", (gameid,)).fetchone()
    return dict(row)


def load_city(player_id):
    c = _conn()
    row = c.execute("SELECT data FROM cities WHERE player_id=?", (player_id,)).fetchone()
    if not row:
        city = new_city()
        save_city(player_id, city)
        return city
    return ensure(json.loads(row["data"]))


def save_city(player_id, city):
    c = _conn()
    c.execute("INSERT INTO cities (player_id, data, updated_at) VALUES (?,?,?) "
              "ON CONFLICT(player_id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
              (player_id, json.dumps(city), int(time.time())))
    c.commit()


def touch(player_id):
    c = _conn()
    c.execute("UPDATE players SET last_seen=? WHERE id=?", (int(time.time()), player_id))
    c.commit()


def append_attack_log(attacker_id, defender_id, entry):
    """Store one attack log; the row id becomes the log id both sides see."""
    c = _conn()
    cur = c.execute(
        "INSERT INTO attack_logs (attacker_id, defender_id, payload, created_at) VALUES (?,?,?,?)",
        (int(attacker_id), int(defender_id), "{}", int(time.time())))
    row_id = cur.lastrowid
    entry["id"] = row_id
    c.execute("UPDATE attack_logs SET payload=? WHERE id=?", (json.dumps(entry), row_id))
    c.commit()
    return row_id


def get_attack_logs(player_id, limit=20):
    c = _conn()
    rows = c.execute(
        "SELECT payload FROM attack_logs WHERE attacker_id=? OR defender_id=? "
        "ORDER BY id DESC LIMIT ?", (int(player_id), int(player_id), int(limit))).fetchall()
    return [json.loads(r["payload"]) for r in rows]


def find_log(player_id, log_id):
    for e in get_attack_logs(player_id, 100):
        if int(e.get("id", -1)) == int(log_id):
            return e
    return None


def create_token(device):
    c = _conn()
    token = secrets.token_hex(16)
    c.execute("INSERT INTO tokens (token, device, created_at) VALUES (?,?,?)",
              (token, device or "", int(time.time())))
    c.commit()
    return token


def token_player(token):
    """Player bound to a token, creating a guest player the first time."""
    c = _conn()
    row = c.execute("SELECT * FROM tokens WHERE token=?", (token,)).fetchone()
    if not row:
        return None
    if row["player_id"]:
        return get_or_create_player(int(row["player_id"]))
    player = get_or_create_player(int(time.time()) % 1000000 + 1, "Guest")
    c.execute("UPDATE tokens SET player_id=? WHERE token=?", (player["id"], token))
    c.commit()
    return player


def _row_dicts(rows):
    return [dict(r) for r in rows]


def create_alliance(name, description, leader_id, min_level=1, min_score=0):
    c = _conn()
    if c.execute("SELECT 1 FROM alliances WHERE name=?", (name,)).fetchone():
        return None
    ts = int(time.time())
    cur = c.execute(
        "INSERT INTO alliances (name, description, leader_id, min_level, min_score, created_at) "
        "VALUES (?,?,?,?,?,?)", (name, description, leader_id, min_level, min_score, ts))
    aid = cur.lastrowid
    c.execute("INSERT INTO alliance_members (alliance_id, player_id, role, joined_at) VALUES (?,?,?,?)",
              (aid, leader_id, 1, ts))
    c.commit()
    return aid


def alliance_of(player_id):
    c = _conn()
    row = c.execute(
        "SELECT a.* FROM alliances a JOIN alliance_members m ON m.alliance_id=a.id WHERE m.player_id=?",
        (int(player_id),)).fetchone()
    return dict(row) if row else None


def alliance_members(alliance_id):
    c = _conn()
    rows = c.execute("SELECT player_id, role FROM alliance_members WHERE alliance_id=? ORDER BY role DESC, joined_at",
                     (int(alliance_id),)).fetchall()
    return _row_dicts(rows)


def join_alliance(alliance_id, player_id):
    c = _conn()
    if not c.execute("SELECT 1 FROM alliances WHERE id=?", (int(alliance_id),)).fetchone():
        return False
    if alliance_of(player_id):
        return False
    c.execute("INSERT OR REPLACE INTO alliance_members (alliance_id, player_id, role, joined_at) VALUES (?,?,0,?)",
              (int(alliance_id), int(player_id), int(time.time())))
    c.commit()
    return True


def leave_alliance(player_id):
    c = _conn()
    c.execute("DELETE FROM alliance_members WHERE player_id=?", (int(player_id),))
    c.commit()


def kick_member(alliance_id, player_id):
    c = _conn()
    c.execute("DELETE FROM alliance_members WHERE alliance_id=? AND player_id=?",
              (int(alliance_id), int(player_id)))
    c.commit()


def alliance_page(limit=50):
    c = _conn()
    rows = c.execute("SELECT * FROM alliances ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["memberCount"] = len(alliance_members(d["id"]))
        out.append(d)
    return out


def add_friend_request(from_id, to_id):
    c = _conn()
    c.execute("INSERT INTO friend_requests (from_id, to_id, status, created_at) VALUES (?,?, 'pending', ?)",
              (int(from_id), int(to_id), int(time.time())))
    c.commit()


def friend_requests_for(player_id):
    c = _conn()
    rows = c.execute(
        "SELECT * FROM friend_requests WHERE to_id=? AND status='pending' ORDER BY id DESC",
        (int(player_id),)).fetchall()
    return _row_dicts(rows)


def resolve_friend_request(req_id, player_id, status):
    c = _conn()
    c.execute("UPDATE friend_requests SET status=? WHERE id=? AND to_id=?",
              (status, int(req_id), int(player_id)))
    c.commit()


def save_settings(player_id, data):
    c = _conn()
    c.execute("INSERT INTO player_settings (player_id, data, updated_at) VALUES (?,?,?) "
              "ON CONFLICT(player_id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
              (int(player_id), json.dumps(data), int(time.time())))
    c.commit()


def load_settings(player_id):
    c = _conn()
    row = c.execute("SELECT data FROM player_settings WHERE player_id=?", (int(player_id),)).fetchone()
    return json.loads(row["data"]) if row else {}


def record_login(player_id):
    c = _conn()
    c.execute("INSERT INTO logins (player_id, ts) VALUES (?,?)", (int(player_id), int(time.time())))
    c.commit()


def announcements_for(player_id):
    c = _conn()
    rows = c.execute(
        "SELECT a.* FROM announcements a WHERE a.id NOT IN "
        "(SELECT announcement_id FROM announcement_seen WHERE player_id=?) ORDER BY a.id DESC",
        (int(player_id),)).fetchall()
    return _row_dicts(rows)


def mark_announcement_seen(player_id, ann_id):
    c = _conn()
    c.execute("INSERT OR IGNORE INTO announcement_seen (player_id, announcement_id) VALUES (?,?)",
              (int(player_id), int(ann_id)))
    c.commit()


def set_device_token(player_id, token):
    c = _conn()
    c.execute("INSERT INTO device_tokens (player_id, token, updated_at) VALUES (?,?,?) "
              "ON CONFLICT(player_id) DO UPDATE SET token=excluded.token, updated_at=excluded.updated_at",
              (int(player_id), token, int(time.time())))
    c.commit()


# ---- friends ---------------------------------------------------------------
def add_friend(a, b):
    c = _conn()
    ts = int(time.time())
    for x, y in ((a, b), (b, a)):
        c.execute("INSERT OR IGNORE INTO friends (player_id, friend_id, created_at) VALUES (?,?,?)",
                  (int(x), int(y), ts))
    c.commit()


def friends_of(player_id):
    c = _conn()
    rows = c.execute("SELECT friend_id FROM friends WHERE player_id=?", (int(player_id),)).fetchall()
    return [int(r["friend_id"]) for r in rows]


def are_friends(a, b):
    c = _conn()
    return bool(c.execute("SELECT 1 FROM friends WHERE player_id=? AND friend_id=?",
                          (int(a), int(b))).fetchone())


# ---- alliance invitations --------------------------------------------------
def invite_to_alliance(alliance_id, player_id):
    c = _conn()
    if c.execute("SELECT 1 FROM alliance_members WHERE alliance_id=? AND player_id=?",
                 (int(alliance_id), int(player_id))).fetchone():
        return False
    if c.execute("SELECT 1 FROM alliance_invitations WHERE alliance_id=? AND player_id=? AND status='pending'",
                 (int(alliance_id), int(player_id))).fetchone():
        return True
    c.execute("INSERT INTO alliance_invitations (alliance_id, player_id, status, created_at) VALUES (?,?,'pending',?)",
              (int(alliance_id), int(player_id), int(time.time())))
    c.commit()
    return True


def invitations_for(player_id):
    c = _conn()
    rows = c.execute(
        "SELECT i.*, a.name, a.description FROM alliance_invitations i "
        "JOIN alliances a ON a.id=i.alliance_id WHERE i.player_id=? AND i.status='pending'",
        (int(player_id),)).fetchall()
    return _row_dicts(rows)


def resolve_invitation(inv_id, player_id, status):
    c = _conn()
    row = c.execute("SELECT * FROM alliance_invitations WHERE id=? AND player_id=?",
                    (int(inv_id), int(player_id))).fetchone()
    if not row:
        return None
    c.execute("UPDATE alliance_invitations SET status=? WHERE id=?", (status, int(inv_id)))
    c.commit()
    return dict(row)


def cancel_invitation(alliance_id, player_id):
    c = _conn()
    c.execute("DELETE FROM alliance_invitations WHERE alliance_id=? AND player_id=? AND status='pending'",
              (int(alliance_id), int(player_id)))
    c.commit()


def add_tournament_points(alliance_id, points):
    c = _conn()
    c.execute("UPDATE alliances SET tournament_points=COALESCE(tournament_points,0)+? WHERE id=?",
              (int(points), int(alliance_id)))
    c.commit()


# ---- captcha ---------------------------------------------------------------
def new_captcha(player_id, question, answer):
    c = _conn()
    cur = c.execute("INSERT INTO captchas (player_id, question, answer, created_at) VALUES (?,?,?,?)",
                    (int(player_id), question, str(answer), int(time.time())))
    c.commit()
    return cur.lastrowid


def check_captcha(cap_id, answer, ttl_s=None):
    """Check one answer. A challenge is single use, and with ttl_s it also expires."""
    c = _conn()
    row = c.execute("SELECT * FROM captchas WHERE id=?", (int(cap_id),)).fetchone()
    if not row or row["used"]:
        return False
    if ttl_s is not None and int(time.time()) - int(row["created_at"]) > int(ttl_s):
        c.execute("UPDATE captchas SET used=1 WHERE id=?", (int(cap_id),))
        c.commit()
        return False
    ok = str(row["answer"]).strip() == str(answer).strip()
    c.execute("UPDATE captchas SET used=1 WHERE id=?", (int(cap_id),))
    c.commit()
    return ok


def all_player_ids():
    c = _conn()
    return [str(r["id"]) for r in c.execute("SELECT id FROM players ORDER BY id").fetchall()]
