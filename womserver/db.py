"""SQLite persistence: accounts, players and their cities.

The database is created by the server itself on first start; there is nothing to
create in a hosting panel. Where it lives is decided here, in this order:

  DATABASE_URL   a managed database: mysql://user:pass@host:port/db
                 or postgresql://user:pass@host:port/db  (Falix panel -> Databases)
  WOM_DB_PATH    the SQLite file (default: <server folder>/data/wom.sqlite3)
  WOM_DB         the old name for WOM_DB_PATH, still honoured

The default sits inside the server folder, which is the part of the host that
survives restarts and reinstalls on Falix; /tmp and the home folder do not.
`init_db()` creates the schema, then runs a write/read self-test and fails loudly
if the database cannot be used, so a broken path shows up at startup instead of
in the middle of a player's login.
"""

import hashlib
import json
import logging
import os
import re
import random
import secrets
import sqlite3
import threading
import urllib.parse
import time

from .world import ensure, new_city

log = logging.getLogger("wom.db")

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
DEFAULT_SQLITE = os.path.join(_ROOT, "data", "wom.sqlite3")

# filled in by _resolve()
BACKEND = "sqlite"
TARGET = DEFAULT_SQLITE
DISPLAY = DEFAULT_SQLITE
DSN = None
PARTS = None
IntegrityError = sqlite3.IntegrityError

STATUS = {"backend": None, "target": None, "selftest": None, "selftest_error": None,
          "tables": 0, "players": 0, "size_bytes": None, "server_version": None}

_local = threading.local()

# every spelling of every password we have seen, so it can be scrubbed from output
SECRETS = []


def _register_secret(value):
    if not value:
        return
    value = str(value)
    for form in (value, urllib.parse.quote(value, safe=""),
                 urllib.parse.quote_plus(value), value.replace(" ", "+")):
        if form and form not in SECRETS:
            SECRETS.append(form)
    SECRETS.sort(key=len, reverse=True)


def _mask(text):
    """Replace the real password (and its encoded forms) anywhere in a string.

    Masking the value beats masking the URL: a password may contain @, #, / or :,
    so a regex on the connection string either stops at the first @ or raises.
    """
    if text is None:
        return text
    out = str(text)
    for secret in SECRETS:
        if secret and secret in out:
            out = out.replace(secret, "***")
    # belt and braces for anything that still looks like user:password@host
    return re.sub(r"://([^:/@]*):[^@/]*@", r"://\1:***@", out)


MYSQL_ENV = ("MYSQL_HOST", "MYSQL_PORT", "MYSQL_DATABASE", "MYSQL_USER", "MYSQL_PASSWORD")


def _mysql_from_env():
    """The five MYSQL_* variables as plain values.

    No connection string is built and nothing is parsed here: the values go to the
    driver as they are, so a password containing @ # / : % works untouched.
    """
    host = (os.environ.get("MYSQL_HOST") or "").strip()
    name = (os.environ.get("MYSQL_DATABASE") or "").strip()
    user = (os.environ.get("MYSQL_USER") or "").strip()
    if not (host or name or user):
        return None
    raw_port = (os.environ.get("MYSQL_PORT") or "3306").strip()
    password = os.environ.get("MYSQL_PASSWORD") or ""
    _register_secret(password)
    missing = [k for k, v in (("MYSQL_HOST", host), ("MYSQL_DATABASE", name),
                              ("MYSQL_USER", user), ("MYSQL_PASSWORD", password)) if not v]
    if missing:
        raise RuntimeError(
            "MySQL is configured but %s is empty. Fill every value from the Falix "
            "database page (Databases -> your database -> Connection details), or "
            "unset MYSQL_HOST to fall back to the SQLite file." % ", ".join(missing))
    try:
        port = int(raw_port)
    except ValueError:
        raise RuntimeError("MYSQL_PORT=%r is not a number." % _mask(raw_port))
    return {"host": host, "port": port, "database": name, "user": user,
            "password": password}


def _parse_dsn(dsn):
    """Split scheme://user:pass@host:port/db without urllib.parse.

    A password containing @ or # makes urlparse raise "Invalid IPv6 URL" (or
    silently drop the tail of the password), so the credentials are cut off at the
    LAST @, the host ends at the first / after that, and the credentials are
    percent-decoded. Special characters should be percent-encoded in DATABASE_URL,
    which is what a provider's ready-made connection string already does.
    """
    if "://" not in dsn:
        raise RuntimeError("DATABASE_URL must look like mysql://user:pass@host:port/db")
    scheme, rest = dsn.split("://", 1)
    if "@" in rest:
        creds, hostpart = rest.rsplit("@", 1)
    else:
        creds, hostpart = "", rest
    user = password = ""
    if creds:
        if ":" in creds:
            user, password = creds.split(":", 1)
        else:
            user = creds
    user = urllib.parse.unquote(user)
    password = urllib.parse.unquote(password)
    _register_secret(password)
    if "/" in hostpart:
        hostport, database = hostpart.split("/", 1)
    else:
        hostport, database = hostpart, ""
    database = urllib.parse.unquote(database)
    port = None
    if hostport.startswith("["):                      # [::1]:3306
        host, _, tail = hostport.partition("]")
        host = host.lstrip("[")
        port = tail.lstrip(":") or None
    elif ":" in hostport:
        host, _, port = hostport.rpartition(":")
    else:
        host = hostport
    try:
        port = int(port) if port else None
    except ValueError:
        raise RuntimeError("DATABASE_URL has a non-numeric port: %r" % _mask(port))
    return {"scheme": scheme.lower(), "host": host, "port": port,
            "database": database, "user": user, "password": password}


def _resolve():
    """Work out which database to use, once, from the environment.

    Order: the five MYSQL_* variables, then DATABASE_URL, then the SQLite file.
    MySQL is what a Falix server uses (Panel -> Databases); SQLite is the fallback
    that needs nothing set at all.
    """
    global BACKEND, TARGET, DISPLAY, DSN, PARTS, IntegrityError

    parts = _mysql_from_env()
    if parts is not None:
        BACKEND = "mysql"
        PARTS = parts
        DSN = None
        TARGET = "mysql"
        DISPLAY = _mask("mysql://%s:%s@%s:%s/%s" % (parts["user"], parts["password"],
                                                   parts["host"], parts["port"],
                                                   parts["database"]))
        _require_driver("mysql")
        log.info("database: mysql %s:%s/%s as %s (from MYSQL_* variables)",
                 parts["host"], parts["port"], parts["database"], parts["user"])
        return

    dsn = (os.environ.get("DATABASE_URL") or "").strip()
    if dsn:
        parts = _parse_dsn(dsn)
        scheme = parts["scheme"]
        if scheme in ("mysql", "mysql2", "mariadb"):
            BACKEND = "mysql"
        elif scheme in ("postgres", "postgresql"):
            BACKEND = "postgres"
        else:
            raise RuntimeError(
                "DATABASE_URL is not a supported database (found %r). Use mysql:// or "
                "postgresql://, or remove it to use the built-in SQLite file." % scheme)
        PARTS = parts
        DSN = dsn
        TARGET = "managed"
        DISPLAY = _mask(dsn)
        _require_driver(BACKEND)
        log.info("database: managed %s at %s (from DATABASE_URL)", BACKEND, DISPLAY)
        return

    path = (os.environ.get("WOM_DB_PATH") or os.environ.get("WOM_DB")
            or DEFAULT_SQLITE).strip()
    path = os.path.abspath(os.path.expanduser(path))
    BACKEND = "sqlite"
    TARGET = path
    DISPLAY = path
    DSN = None
    PARTS = None
    IntegrityError = sqlite3.IntegrityError
    log.info("database: sqlite file %s", path)


def _require_driver(backend):
    global IntegrityError
    if backend == "mysql":
        try:
            import pymysql  # noqa: F401
        except ImportError:
            raise RuntimeError(
                "MySQL is configured but the driver is missing. Uncomment "
                "'PyMySQL' in requirements.txt (Falix installs it on start) or remove "
                "the MYSQL_* variables to use the SQLite file.")
        IntegrityError = _mysql_integrity()
    else:
        try:
            import pg8000.dbapi  # noqa: F401
        except ImportError:
            raise RuntimeError(
                "PostgreSQL is configured but the driver is missing. Uncomment "
                "'pg8000' in requirements.txt or remove DATABASE_URL.")
        IntegrityError = _pg_integrity()


def _mysql_integrity():
    import pymysql
    return pymysql.err.IntegrityError


def _pg_integrity():
    import pg8000.dbapi
    return pg8000.dbapi.IntegrityError


# --------------------------------------------------------------------- adapters

class _Cursor:
    """Cursor wrapper that hands back rows addressable by column name."""

    def __init__(self, cur, backend, conn):
        self._cur = cur
        self._backend = backend
        self._conn = conn
        self._rows = None

    # sqlite cursors expose lastrowid directly; the others need a hand
    @property
    def lastrowid(self):
        if self._backend == "sqlite" or self._backend == "mysql":
            return self._cur.lastrowid
        return self._conn.lastval()

    @property
    def rowcount(self):
        return getattr(self._cur, "rowcount", -1)

    def _wrap(self, rows):
        cols = [d[0] for d in (self._cur.description or [])]
        return [dict(zip(cols, r)) for r in rows]

    def fetchone(self):
        if self._rows is not None:
            return self._rows.pop(0) if self._rows else None
        row = self._cur.fetchone()
        if row is None:
            return None
        cols = [d[0] for d in (self._cur.description or [])]
        return dict(zip(cols, row))

    def fetchall(self):
        if self._rows is not None:
            rows, self._rows = self._rows, []
            return rows
        return self._wrap(self._cur.fetchall())

    def __iter__(self):
        if self._rows is None:
            self._rows = self._wrap(self._cur.fetchall())
        return iter(self._rows)


class _Conn:
    """Small DB-API shim: same calls on SQLite, MySQL and PostgreSQL."""

    def __init__(self, raw, backend, dsn=None):
        self.raw = raw
        self.backend = backend
        self.dsn = dsn

    # -- SQL rewriting ---------------------------------------------------
    def _sql(self, sql):
        if self.backend == "sqlite":
            return sql
        out = sql.replace("?", "%s")
        if self.backend == "mysql":
            out = out.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "INT AUTO_INCREMENT PRIMARY KEY")
        else:
            out = out.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
        return out

    # -- surviving a dropped connection -----------------------------------
    @staticmethod
    def _retry_safe(sql):
        """Statements that can run twice without changing the result.

        A SELECT never writes. An UPDATE or DELETE with the same parameters
        lands on the same row state, so running it again is harmless. An INSERT
        is not: if the server ran it before dropping the connection, a retry
        would create a second row.
        """
        head = (sql or "").strip().split(None, 1)
        return bool(head) and head[0].upper() in ("SELECT", "WITH", "UPDATE", "DELETE")

    @staticmethod
    def _is_lost(exc):
        """Did this exception mean the connection itself is gone?"""
        if type(exc).__name__ == "InterfaceError":
            # pymysql raises this before sending, when the connection is already
            # closed: the statement never reached the server
            return True
        args = getattr(exc, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        if code in (2006, 2013, 2055):
            return True
        text = str(exc).lower()
        return "gone away" in text or "lost connection" in text or "server closed" in text

    def _reconnect(self):
        log.warning("database connection was lost; reconnecting")
        try:
            self.raw.close()
        except Exception:
            pass
        fresh = _connect()
        self.raw = fresh.raw
        self.backend = fresh.backend
        self.dsn = fresh.dsn
        _local.conn = self

    def _keepalive(self):
        """Do not let a long idle period hand the next request a dead socket."""
        if self.backend == "sqlite":
            return
        if time.time() - getattr(self, "last_used", 0) < 30:
            return
        ping = getattr(self.raw, "ping", None)
        if ping is None:
            return
        try:
            ping(reconnect=True)
        except Exception as exc:
            log.warning("database ping failed (%s); reconnecting", type(exc).__name__)
            self._reconnect()

    def _execute_once(self, sql, params):
        cur = self.raw.cursor()
        cur.execute(self._sql(sql), tuple(params))
        return _Cursor(cur, self.backend, self)

    def execute(self, sql, params=()):
        self._keepalive()
        try:
            out = self._execute_once(sql, params)
        except Exception as exc:
            if self.backend == "sqlite" or not self._is_lost(exc):
                raise
            log.warning("database connection lost (%s: %s)", type(exc).__name__, str(exc)[:120])
            self._reconnect()
            if not (self._retry_safe(sql) or type(exc).__name__ == "InterfaceError"):
                log.error("not retrying %r: the server may already have run it",
                          (sql or "").strip().split(None, 1)[:1])
                raise
            log.info("retrying the statement once on the new connection")
            out = self._execute_once(sql, params)
        self.last_used = time.time()
        return out

    def executescript(self, script):
        if self.backend == "sqlite":
            self.raw.executescript(script)
            return
        for stmt in [s.strip() for s in script.split(";")]:
            if not stmt:
                continue
            # MySQL and PostgreSQL have no "IF NOT EXISTS" on CREATE INDEX in
            # every version; a duplicate index is not worth failing over.
            try:
                self.raw.cursor().execute(self._sql(stmt))
            except Exception as exc:
                if "exist" not in str(exc).lower():
                    raise

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()

    # -- helpers ---------------------------------------------------------
    def columns(self, table):
        if self.backend == "sqlite":
            return [r[1] for r in self.raw.execute("PRAGMA table_info(%s)" % table)]
        if self.backend == "mysql":
            cur = self.raw.cursor()
            cur.execute("SHOW COLUMNS FROM %s" % table)
            return [r[0] for r in cur.fetchall()]
        cur = self.raw.cursor()
        cur.execute("SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = %s", (table,))
        return [r[0] for r in cur.fetchall()]

    def lastval(self):
        cur = self.raw.cursor()
        cur.execute("SELECT lastval()")
        row = cur.fetchone()
        return row[0] if row else None


def _connect():
    if BACKEND == "sqlite":
        path = TARGET
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        c = sqlite3.connect(path, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        return _Conn(c, "sqlite")
    p = PARTS or {}
    if BACKEND == "mysql":
        import pymysql
        raw = pymysql.connect(host=p.get("host"), port=p.get("port") or 3306,
                              user=p.get("user"), password=p.get("password") or "",
                              database=p.get("database") or None,
                              autocommit=False, charset="utf8mb4",
                              # UPDATE ... rowcount must count matched rows, or the
                              # "update, insert if nothing matched" upserts below
                              # would insert a duplicate row
                              client_flag=pymysql.constants.CLIENT.FOUND_ROWS)
        return _Conn(raw, "mysql", DISPLAY)
    import pg8000.dbapi
    raw = pg8000.dbapi.connect(user=p.get("user"), password=p.get("password") or "",
                               host=p.get("host"), port=p.get("port") or 5432,
                               database=p.get("database") or None)
    raw.autocommit = False
    return _Conn(raw, "postgres", DISPLAY)


def _conn():
    c = getattr(_local, "conn", None)
    if c is None:
        try:
            c = _connect()
        except Exception as exc:
            log.error("=" * 70)
            log.error("DATABASE CONNECTION FAILED: %s", _mask(DISPLAY))
            log.error("  %s: %s", type(exc).__name__, _mask(exc))
            log.error("  Fix the database settings and start the server again:")
            log.error("    MySQL: MYSQL_HOST, MYSQL_PORT, MYSQL_DATABASE, MYSQL_USER, MYSQL_PASSWORD")
            log.error("           (or one DATABASE_URL=mysql://user:pass@host:port/db)")
            log.error("    SQLite fallback: WOM_DB_PATH to a writable file inside the server folder")
            log.error("=" * 70)
            raise
        _local.conn = c
    return c


# kept for callers that only want to display where the data lives
DB_PATH = TARGET


def init_db():
    _resolve()
    STATUS["backend"] = BACKEND
    STATUS["target"] = DISPLAY
    c = _conn()
    c.executescript("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email VARCHAR(190) UNIQUE,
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
            status VARCHAR(32) NOT NULL DEFAULT 'pending',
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
            status VARCHAR(32) NOT NULL DEFAULT 'pending',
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
            token VARCHAR(128),
            updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS alliances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(64) UNIQUE NOT NULL,
            description VARCHAR(255) DEFAULT '',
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
        CREATE TABLE IF NOT EXISTS device_logins (
            device VARCHAR(128) PRIMARY KEY,
            player_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            secret VARCHAR(64) PRIMARY KEY,
            player_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS gold_gifts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_player INTEGER,
            to_player INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            notified INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fb_accounts (
            fbid VARCHAR(64) PRIMARY KEY,
            player_id INTEGER,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tokens (
            token VARCHAR(64) PRIMARY KEY,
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
    self_test()


def _migrate():
    """Add columns that newer builds need, without losing an existing database."""
    c = _conn()
    cols = c.columns("alliances")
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


def self_test():
    """Write, read back and delete a row. Loud failure beats a silent half-database."""
    c = _conn()
    stamp = secrets.token_hex(8)
    try:
        c.executescript("""
            CREATE TABLE IF NOT EXISTS wom_selftest (
                k VARCHAR(64) PRIMARY KEY,
                v VARCHAR(64) NOT NULL,
                ts INTEGER NOT NULL
            );
        """)
        c.execute("DELETE FROM wom_selftest WHERE k=?", ("probe",))
        c.execute("INSERT INTO wom_selftest (k, v, ts) VALUES (?,?,?)", ("probe", stamp, int(time.time())))
        c.commit()
        row = c.execute("SELECT v FROM wom_selftest WHERE k=?", ("probe",)).fetchone()
        got = row["v"] if row else None
        c.execute("DELETE FROM wom_selftest WHERE k=?", ("probe",))
        c.commit()
        if got != stamp:
            raise RuntimeError("wrote %r but read back %r" % (stamp, got))
    except Exception as exc:
        STATUS["selftest"] = "FAILED"
        STATUS["selftest_error"] = "%s: %s" % (type(exc).__name__, exc)
        log.error("=" * 70)
        log.error("DATABASE SELF-TEST FAILED for %s", _mask(DISPLAY))
        log.error("  %s", _mask(exc))
        log.error("  The server cannot store players like this.")
        log.error("  Fix the path/permissions (WOM_DB_PATH) or DATABASE_URL, then start again.")
        log.error("=" * 70)
        raise
    STATUS["selftest"] = "ok"
    STATUS["selftest_error"] = None
    STATUS["selftest_at"] = int(time.time())
    log.info("database self-test: write + read + delete ok")
    return True


def status():
    """Everything /diag shows about the database."""
    out = dict(STATUS)
    out["backend"] = BACKEND
    out["target"] = _mask(DISPLAY)
    out["dsn"] = _mask(DSN) if DSN else None
    out["config_source"] = ("MYSQL_* variables" if PARTS and not DSN else
                            "DATABASE_URL" if DSN else "WOM_DB_PATH")
    try:
        c = _conn()
        if BACKEND == "sqlite":
            out["size_bytes"] = os.path.getsize(TARGET) if os.path.exists(TARGET) else 0
            out["server_version"] = "sqlite %s" % sqlite3.sqlite_version
            out["wal"] = True
            out["tables"] = len([r for r in c.raw.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")])
        else:
            cur = c.raw.cursor()
            cur.execute("SELECT version()" if BACKEND == "postgres" else "SELECT VERSION()")
            row = cur.fetchone()
            out["server_version"] = (row[0] if row else "")[:80]
            cur.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = "
                        + ("current_schema()" if BACKEND == "postgres" else "DATABASE()"))
            row = cur.fetchone()
            out["tables"] = row[0] if row else None
        out["players"] = len(all_player_ids())
    except Exception as exc:
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
    return out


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
    except IntegrityError as e:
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


SESSION_TTL = 12 * 3600
DEVICE_LOGIN_TTL = 1800


def bind_device_login(device, player_id):
    """Remember that this handset just signed into an account.

    When two different accounts sign in from the same address inside the window,
    the address cannot identify either of them, so it is marked ambiguous (0) and
    the next handshake from it is treated as a plain guest instead of guessing.
    """
    """Remember that this handset just signed into an account.

    The client's own login screen only knows how to start the guest handshake
    after a successful sign in, so the server carries the account across: the
    next handshake from this device lands in that account instead of a new guest.
    """
    device = (device or "").strip()
    if not device:
        return False
    c = _conn()
    now = int(time.time())
    row = c.execute("SELECT player_id, created_at FROM device_logins WHERE device=?",
                    (device,)).fetchone()
    player = int(player_id)
    if (row and int(row["player_id"]) not in (0, player)
            and now - int(row["created_at"]) <= DEVICE_LOGIN_TTL):
        log.warning("two accounts signed in from %s inside the window: not resuming either",
                    device)
        player = 0
    c.execute("REPLACE INTO device_logins (device, player_id, created_at) VALUES (?,?,?)",
              (device, player, now))
    c.commit()
    return True


def take_device_login(device):
    """The account this device signed into recently, consumed once."""
    device = (device or "").strip()
    if not device:
        return None
    c = _conn()
    row = c.execute("SELECT player_id, created_at FROM device_logins WHERE device=?",
                    (device,)).fetchone()
    if not row:
        return None
    c.execute("DELETE FROM device_logins WHERE device=?", (device,))
    c.commit()
    if int(time.time()) - int(row["created_at"]) > DEVICE_LOGIN_TTL:
        return None
    player = int(row["player_id"])
    return player if player > 0 else None


def new_session(player_id):
    """The secret the client echoes back on the game socket.

    The HTTP authenticate reply carries it in `sig`; the client sends that value
    in its TCP authenticate, which binds the socket to the player the token
    belonged to instead of trusting whatever id the client names.
    """
    c = _conn()
    secret = secrets.token_hex(16)
    c.execute("INSERT INTO sessions (secret, player_id, created_at) VALUES (?,?,?)",
              (secret, int(player_id), int(time.time())))
    c.commit()
    return secret


def session_player(secret):
    secret = (secret or "").strip()
    if not secret:
        return None
    c = _conn()
    row = c.execute("SELECT player_id, created_at FROM sessions WHERE secret=?",
                    (secret,)).fetchone()
    if not row:
        return None
    if int(time.time()) - int(row["created_at"]) > SESSION_TTL:
        return None
    return int(row["player_id"])


def add_gold_gift(from_player, to_player, amount):
    """Credit gold to a player and remember the gift so the client can thank the sender.

    The client has no send-gift request: gifts are a server-side event. The gold
    is credited at once and the gift row is what the status push reports, so the
    recipient sees the thanks popup and the new total together.
    """
    amount = int(amount)
    if amount <= 0:
        raise ValueError("gift amount must be positive")
    c = _conn()
    if not c.execute("SELECT 1 FROM players WHERE id=?", (int(to_player),)).fetchone():
        raise ValueError("no such player: %s" % to_player)
    cur = c.execute("INSERT INTO gold_gifts (from_player, to_player, amount, notified, created_at) "
                    "VALUES (?,?,?,0,?)",
                    (int(from_player) if from_player else None, int(to_player), amount,
                     int(time.time())))
    c.commit()
    # gold lives in the city document (render reads city["gold"]), not on the player
    city = load_city(int(to_player))
    city["gold"] = int(city.get("gold", 0) or 0) + amount
    save_city(int(to_player), city)
    return cur.lastrowid


def unclaimed_gold_gifts(player_id):
    """Gifts this player has not been shown yet, newest last."""
    c = _conn()
    return [dict(r) for r in c.execute(
        "SELECT * FROM gold_gifts WHERE to_player=? AND notified=0 ORDER BY id",
        (int(player_id),)).fetchall()]


def mark_gold_gifts_notified(ids):
    if not ids:
        return
    c = _conn()
    c.execute("UPDATE gold_gifts SET notified=1 WHERE id IN (%s)" % ",".join("?" * len(ids)),
              tuple(int(i) for i in ids))
    c.commit()


def new_player_id():
    """A free player id.

    Time-based ids collided: two guests arriving in the same second got the
    same player. Pick at random and confirm it is unused.
    """
    c = _conn()
    for _ in range(50):
        candidate = random.randint(100000, 999999999)
        if not c.execute("SELECT 1 FROM players WHERE id=?", (candidate,)).fetchone():
            return candidate
    raise RuntimeError("no free player id")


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
    """Write the city document, which is the only place gold really lives.

    players.gold is a mirror kept in step here so a manual SELECT shows the same
    number. Nothing in the game reads it: editing that column by hand changes
    nothing, which is why /admin/gold exists.
    """
    c = _conn()
    data = json.dumps(city)
    ts = int(time.time())
    cur = c.execute("UPDATE cities SET data=?, updated_at=? WHERE player_id=?", (data, ts, player_id))
    if not cur.rowcount:
        c.execute("INSERT INTO cities (player_id, data, updated_at) VALUES (?,?,?)",
                  (player_id, data, ts))
    try:
        c.execute("UPDATE players SET gold=? WHERE id=?", (int(city.get("gold", 0) or 0), int(player_id)))
    except Exception:
        pass
    c.commit()


def mirror_gold(player_id):
    """The players.gold mirror, for /diag/gold. Not the real value."""
    c = _conn()
    row = c.execute("SELECT gold FROM players WHERE id=?", (int(player_id),)).fetchone()
    return None if not row else int(row["gold"])


def set_gold(player_id, value=None, delta=None):
    """Change a player's gold in the authoritative place and return the new total."""
    city = load_city(int(player_id))
    current = int(city.get("gold", 0) or 0)
    if delta is not None:
        new = max(0, current + int(delta))
    else:
        new = max(0, int(value or 0))
    city["gold"] = new
    save_city(int(player_id), city)
    return new


def refresh_online_city(player_id):
    """Reload a connected player's copy of their city after another writer saved it.

    Gifts, attacks and payouts write the target's city straight to the database.
    If that player is connected, their session holds the older copy and would
    write it back on the next request, so the change has to reach the live copy.
    Returns the session, or None when the player is not connected.
    """
    from .registry import ONLINE
    sess = ONLINE.get(int(player_id))
    if sess is None:
        return None
    try:
        sess.city = load_city(int(player_id))
        if hasattr(sess, "last_saved_gold"):
            sess.last_saved_gold = int(sess.city.get("gold", 0) or 0)
    except Exception:
        return None
    return sess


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


def player_for_facebook(fbid):
    """The player bound to a Facebook id, created on first sight.

    The client hands us its Facebook access token at handshake time; the id is
    what stays stable, so it is the account key here.
    """
    fbid = str(fbid or "").strip()
    if not fbid:
        return None
    c = _conn()
    row = c.execute("SELECT player_id FROM fb_accounts WHERE fbid=?", (fbid,)).fetchone()
    if row and row["player_id"]:
        return get_or_create_player(int(row["player_id"]))
    player = get_or_create_player(new_player_id(), "FB Player")
    c.execute("INSERT INTO fb_accounts (fbid, player_id, created_at) VALUES (?,?,?)",
              (fbid, player["id"], int(time.time())))
    c.commit()
    return player


def player_for_token_or_fb(token, fbid):
    """Prefer the Facebook identity, fall back to the token's own guest player."""
    player = player_for_facebook(fbid) if fbid else None
    if player is not None:
        return player
    return token_player(token)


def create_token(device, player_id=None):
    c = _conn()
    token = secrets.token_hex(16)
    c.execute("INSERT INTO tokens (token, device, player_id, created_at) VALUES (?,?,?,?)",
              (token, device or "", player_id, int(time.time())))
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
    player = get_or_create_player(new_player_id(), "Guest")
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
    c.execute("DELETE FROM alliance_members WHERE alliance_id=? AND player_id=?",
              (int(alliance_id), int(player_id)))
    c.execute("INSERT INTO alliance_members (alliance_id, player_id, role, joined_at) VALUES (?,?,0,?)",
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
    payload = json.dumps(data)
    ts = int(time.time())
    cur = c.execute("UPDATE player_settings SET data=?, updated_at=? WHERE player_id=?",
                    (payload, ts, int(player_id)))
    if not cur.rowcount:
        c.execute("INSERT INTO player_settings (player_id, data, updated_at) VALUES (?,?,?)",
                  (int(player_id), payload, ts))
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
    try:
        c.execute("INSERT INTO announcement_seen (player_id, announcement_id) VALUES (?,?)",
                  (int(player_id), int(ann_id)))
        c.commit()
    except IntegrityError:
        c.rollback()


def set_device_token(player_id, token):
    c = _conn()
    ts = int(time.time())
    cur = c.execute("UPDATE device_tokens SET token=?, updated_at=? WHERE player_id=?",
                    (token, ts, int(player_id)))
    if not cur.rowcount:
        c.execute("INSERT INTO device_tokens (player_id, token, updated_at) VALUES (?,?,?)",
                  (int(player_id), token, ts))
    c.commit()


# ---- friends ---------------------------------------------------------------
def add_friend(a, b):
    c = _conn()
    ts = int(time.time())
    for x, y in ((a, b), (b, a)):
        if c.execute("SELECT 1 FROM friends WHERE player_id=? AND friend_id=?",
                     (int(x), int(y))).fetchone():
            continue
        c.execute("INSERT INTO friends (player_id, friend_id, created_at) VALUES (?,?,?)",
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
