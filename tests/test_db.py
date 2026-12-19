"""A dropped database connection must not take a handler down.

On a free host MySQL drops idle connections. The driver then raises
InterfaceError or OperationalError 2006/2013 on the next statement, which used
to escape dispatch and fail the login. The shim now pings when a connection has
been idle, reconnects once, and retries the statement when retrying is safe.
"""

import support
from womserver import db


class InterfaceError(Exception):
    pass


class OperationalError(Exception):
    pass


class FakeCursor:
    description = [("n",)]

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params):
        self.raw.calls += 1
        if self.raw.errors:
            raise self.raw.errors.pop(0)

    def fetchall(self):
        return [(7,)]

    def fetchone(self):
        return (7,)


class FakeRaw:
    def __init__(self, errors=()):
        self.errors = list(errors)
        self.calls = 0
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def close(self):
        self.closed = True


import contextlib


@contextlib.contextmanager
def _patched_connect(errors, fresh=None):
    """A mysql-backed shim whose reconnect lands on a fake connection."""
    conn = db._Conn(FakeRaw(errors), "mysql", "fake")
    conn._keepalive = lambda: None          # no ping in a unit test
    fresh = fresh or FakeRaw()
    real = db._connect
    real_cached = getattr(db._local, "conn", None)
    db._connect = lambda: db._Conn(fresh, "mysql", "fake")
    try:
        yield conn, fresh
    finally:
        db._connect = real
        # a reconnect caches the fake as this thread's connection; put the real
        # one back so later tests use the database
        db._local.conn = real_cached


def test_a_select_is_retried_on_a_new_connection():
    with _patched_connect([InterfaceError(0, "")]) as (conn, fresh):
        rows = conn.execute("SELECT n FROM t").fetchall()
        assert rows == [{"n": 7}]
        assert fresh.calls == 1, "the retry ran on the fresh connection"


def test_a_lost_insert_is_not_run_twice():
    with _patched_connect([OperationalError(2013, "Lost connection during query")]) as (conn, fresh):
        try:
            conn.execute("INSERT INTO t (a) VALUES (?)", (1,))
        except OperationalError:
            pass
        else:
            raise AssertionError("a write that may have run must not be retried silently")
        assert fresh.calls == 0, "nothing ran on the new connection"


def test_an_insert_that_never_left_is_retried():
    with _patched_connect([InterfaceError(0, "")]) as (conn, fresh):
        conn.execute("INSERT INTO t (a) VALUES (?)", (1,))
        assert fresh.calls == 1, "InterfaceError means the statement was never sent"


def test_an_update_is_safe_to_retry():
    with _patched_connect([OperationalError(2006, "MySQL server has gone away")]) as (conn, fresh):
        conn.execute("UPDATE t SET a=? WHERE b=?", (1, 2))
        assert fresh.calls == 1


def test_a_sqlite_error_is_not_treated_as_a_lost_connection():
    conn = db._Conn(FakeRaw(), "sqlite", ":memory:")
    conn._keepalive = lambda: None
    assert conn.execute("SELECT 1").fetchall() == [{"n": 7}]


def test_authenticate_answers_a_refusal_when_the_database_fails():
    sess = support.session()
    real = db.session_player

    def boom(secret):
        raise InterfaceError(0, "")

    db.session_player = boom
    try:
        out = support.run(sess, "authenticate", {"sig": "whatever"})
    finally:
        db.session_player = real
    payload = support.find(out, "authResponse")
    assert payload["resultCode"] != 0
    assert payload["success"] is False
    assert payload["resultMessage"], "the client needs something to show"


class PingRaw(FakeRaw):
    """A connection whose ping fails: the server dropped it while idle."""

    def __init__(self):
        FakeRaw.__init__(self)
        self.pinged = 0

    def ping(self, reconnect=True):
        self.pinged += 1
        raise InterfaceError(0, "")


def test_an_idle_connection_is_pinged_and_replaced():
    conn = db._Conn(PingRaw(), "mysql", "fake")
    fresh = FakeRaw()
    real = db._connect
    real_cached = getattr(db._local, "conn", None)
    db._connect = lambda: db._Conn(fresh, "mysql", "fake")
    try:
        conn.last_used = 0            # idle for ever: the ping runs
        assert conn.execute("SELECT n FROM t").fetchall() == [{"n": 7}]
        assert fresh.calls == 1, "the statement ran on the replacement connection"
    finally:
        db._connect = real
        db._local.conn = real_cached
