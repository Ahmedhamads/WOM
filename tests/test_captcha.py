"""The captcha the server asks for on its own.

A quiet session is never challenged. A session that looks like a script gets a
challenge, the actions worth abusing are held until it is answered, three wrong
answers drop the connection, and a stale challenge is not a lock.
"""

import time

import support
from womserver import anticheat


def _spam(sess, count):
    """Send `count` cheap messages through the dispatcher, keeping every answer."""
    out = []
    for _ in range(count):
        out.extend(support.run(sess, "userStatus", {}))
    return out


def test_quiet_session_is_never_challenged():
    sess = support.session()
    for _ in range(20):
        out = support.run(sess, "userStatus", {})
        assert "captchaRequiredEventNotification" not in support.types(out)
    assert sess.captcha is None


def test_rate_trips_a_challenge():
    sess = support.session()
    out = _spam(sess, anticheat.MAX_MESSAGES + 5)
    assert sess.captcha is not None, "the server should have asked"
    assert "captchaRequiredEventNotification" in support.types(out)
    challenge = support.find(out, "captchaRequiredEventNotification")
    assert challenge["captchaId"] and "+" in challenge["question"]


def test_gated_action_is_refused_while_pending():
    sess = support.session()
    _spam(sess, anticheat.MAX_MESSAGES + 5)
    out = support.run(sess, "worldChat", {"message": "hello"})
    payload = support.find(out, "worldChatResponse")
    assert payload["_r"] == 1
    assert payload["captchaRequired"] is True
    assert payload["captchaId"] == sess.captcha["captchaId"]


def test_answering_clears_it_and_the_action_works():
    sess = support.session()
    _spam(sess, anticheat.MAX_MESSAGES + 5)
    answer = support.captcha_answer(sess)
    out = support.run(sess, "confirmCaptcha",
                      {"captchaId": sess.captcha["captchaId"], "answer": answer})
    payload = support.find(out, "confirmCaptchaResponse")
    assert payload["correct"] is True, payload
    assert sess.captcha is None

    out = support.run(sess, "worldChat", {"message": "hello"})
    assert not support.find(out, "worldChatResponse").get("_r")


def test_wrong_answer_keeps_the_gate_closed():
    sess = support.session()
    _spam(sess, anticheat.MAX_MESSAGES + 5)
    out = support.run(sess, "confirmCaptcha",
                      {"captchaId": sess.captcha["captchaId"], "answer": "999"})
    payload = support.find(out, "confirmCaptchaResponse")
    assert payload["correct"] is False
    assert sess.captcha is not None
    assert support.find(support.run(sess, "worldChat", {"message": "hi"}),
                        "worldChatResponse")["_r"] == 1


def test_three_wrong_answers_close_the_connection():
    sess = support.session()
    _spam(sess, anticheat.MAX_MESSAGES + 5)
    for _ in range(anticheat.MAX_FAILURES):
        support.run(sess, "confirmCaptcha",
                    {"captchaId": sess.captcha["captchaId"], "answer": "999"})
    assert sess.closed is True


def test_a_stale_challenge_does_not_lock_the_session():
    sess = support.session()
    _spam(sess, anticheat.MAX_MESSAGES + 5)
    assert anticheat.blocks(sess, "worldChat")
    sess.captcha["issued_ms"] = int(time.time() * 1000) - (anticheat.CAPTCHA_TTL_S + 10) * 1000
    assert anticheat.pending(sess) is None, "an expired challenge is not a lock"
    assert not anticheat.blocks(sess, "worldChat")
    # and a quiet session is then let through
    sess.risk.reset()
    out = support.run(sess, "worldChat", {"message": "hello"})
    assert not support.find(out, "worldChatResponse").get("_r")


def test_expired_answer_is_rejected():
    sess = support.session()
    challenge = anticheat.issue(sess, "test")
    answer = support.captcha_answer(sess)
    # age the stored challenge past its life
    support.db._conn().execute("UPDATE captchas SET created_at=created_at-? WHERE id=?",
                               (anticheat.CAPTCHA_TTL_S + 10, challenge["captchaId"]))
    support.db._conn().commit()
    correct, message = anticheat.verify(sess, challenge["captchaId"], answer)
    assert correct is False
    assert "wrong" in message.lower()


def test_chat_flood_trips_it_too():
    sess = support.session()
    out = []
    for i in range(anticheat.MAX_CHAT + 2):
        out = support.run(sess, "worldChat", {"message": "spam %d" % i})
    assert sess.captcha is not None


def test_the_client_reporting_an_anomaly_asks_for_one():
    sess = support.session()
    out = support.run(sess, "chatAnomalyDetected", {})
    assert sess.captcha is not None
    assert "captchaRequiredEventNotification" in support.types(out)


def test_get_new_captcha_returns_a_real_question():
    sess = support.session()
    out = support.run(sess, "getNewCaptcha", {})
    payload = support.find(out, "getNewCaptchaResponse")
    assert payload["captchaId"] > 0
    assert "+" in payload["question"]
    answer = support.captcha_answer(sess)
    left, right = [int(part) for part in payload["question"].split("+")]
    assert int(answer) == left + right


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("captcha tests OK")


def test_a_busy_but_human_session_is_left_alone():
    """A player who plays for a long time is not a script."""
    sess = support.session()
    sess.risk.started_ms = int(time.time() * 1000) - 46 * 60 * 1000
    sess.risk.total = anticheat.LONG_SESSION_MIN_MESSAGES - 1
    assert sess.risk.reason(account_age_s=86400) is None
    sess.risk.total = anticheat.LONG_SESSION_MIN_MESSAGES + 1
    assert sess.risk.reason(account_age_s=86400) == "long-session"


def test_a_new_account_gets_some_room():
    sess = support.session()
    for _ in range(50):
        sess.risk.note_message()
    assert sess.risk.reason(account_age_s=60) is None
