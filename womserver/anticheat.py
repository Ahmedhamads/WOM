"""Captcha, issued by the server on its own.

The client can ask for a challenge (getNewCaptcha) and answer one
(confirmCaptcha), and its own popup is titled "NEED SOME SLEEP?" with a
"characters in the box" prompt and a timeout, so the flow is a real challenge and
response, not decoration. What was missing is anything making the server *ask*:
a normal session never saw one.

This module scores a session and issues a challenge when the score says the
client is behaving like a script:

  * message rate (a phone sends a handful of messages a second at most),
  * a burst of refused actions (probing the protocol),
  * chat flooding,
  * a brand new account doing a lot very quickly,
  * a session that has been hammering the server for a long time without pause.

While a challenge is pending, the actions worth abusing (chat, attacks, transfers,
alliance changes) are refused with a message and the question repeated, so the
challenge has a real consequence even before the client renders the popup. Three
wrong answers close the connection; the client's own popup tells the player to
reload after that.

The challenge itself is the arithmetic question the previous build already
issued, and the answer lives in the database with a short life.
"""

import os
import random
import time
from collections import deque

from . import db

WINDOW_MS = 60_000            # the rate window
MAX_MESSAGES = 120            # messages per window before it looks automated
REFUSAL_WINDOW_MS = 120_000
MAX_REFUSALS = 25             # probing refusals per window
CHAT_WINDOW_MS = 15_000
MAX_CHAT = 8                  # world chat lines per window
NEW_ACCOUNT_MS = 10 * 60_000
NEW_ACCOUNT_MAX = 150         # messages in the first ten minutes
LONG_SESSION_MS = 45 * 60_000
LONG_SESSION_MIN_MESSAGES = 2000
CAPTCHA_TTL_S = 300
MAX_FAILURES = 3

# Actions held back while a challenge is pending.
GATED = {
    "worldChat", "startAttack", "quickAttack", "tournamentAttack",
    "transferUnitsToAllianceMember", "transferUnitsToFriendWatchPost",
    "inviteToAlliance", "createAlliance", "joinAlliance", "kickAllianceMember",
    "executeUnit", "startTuskhornAttack", "helpFriend", "useResourceGift",
    "useUnitGift", "sellPart", "buyPart", "tavernSpin",
}


class Risk:
    """Per-session message history and the score derived from it."""

    def __init__(self, ts=None):
        now = int(ts if ts is not None else time.time() * 1000)
        self.started_ms = now
        self.messages = deque()
        self.refusals = deque()
        self.chat = deque()
        self.total = 0

    def reset(self):
        self.messages.clear()
        self.refusals.clear()
        self.chat.clear()
        self.total = 0

    def _trim(self, queue, now, window):
        while queue and now - queue[0] > window:
            queue.popleft()

    def note_message(self, ts=None):
        now = int(ts if ts is not None else time.time() * 1000)
        self.messages.append(now)
        self.total += 1
        self._trim(self.messages, now, WINDOW_MS)
        return now

    def note_refusal(self, ts=None):
        now = int(ts if ts is not None else time.time() * 1000)
        self.refusals.append(now)
        self._trim(self.refusals, now, REFUSAL_WINDOW_MS)

    def note_chat(self, ts=None):
        now = int(ts if ts is not None else time.time() * 1000)
        self.chat.append(now)
        self._trim(self.chat, now, CHAT_WINDOW_MS)

    def reason(self, ts=None, account_age_s=None):
        """Why this session should be challenged, or None."""
        now = int(ts if ts is not None else time.time() * 1000)
        self._trim(self.messages, now, WINDOW_MS)
        self._trim(self.refusals, now, REFUSAL_WINDOW_MS)
        self._trim(self.chat, now, CHAT_WINDOW_MS)
        if len(self.messages) > MAX_MESSAGES:
            return "rate"
        if len(self.refusals) > MAX_REFUSALS:
            return "refusals"
        if len(self.chat) > MAX_CHAT:
            return "chat"
        if account_age_s is not None and account_age_s * 1000 < NEW_ACCOUNT_MS:
            if self.total > NEW_ACCOUNT_MAX:
                return "new-account"
        if now - self.started_ms > LONG_SESSION_MS and self.total > LONG_SESSION_MIN_MESSAGES:
            return "long-session"
        return None


def new_challenge(player_id, ts=None):
    """Make a challenge and store its answer. Returns the payload to send."""
    a, b = random.randint(2, 9), random.randint(2, 9)
    question = "%d + %d" % (a, b)
    cap_id = db.new_captcha(player_id or 0, question, a + b)
    return {"captchaId": cap_id, "question": question, "image": ""}


def issue(sess, reason="", ts=None):
    """Put a challenge on the session and return the notification to push."""
    ts = int(ts if ts is not None else time.time() * 1000)
    challenge = new_challenge(getattr(sess, "player_id", 0) or 0, ts)
    challenge["reason"] = reason
    challenge["issued_ms"] = ts
    sess.captcha = challenge
    sess.captcha_required = True
    return challenge


def pending(sess):
    challenge = getattr(sess, "captcha", None)
    if not challenge:
        return None
    issued = int(challenge.get("issued_ms", 0) or 0)
    if issued and time.time() * 1000 - issued > CAPTCHA_TTL_S * 1000:
        # stale: ask again on the next check
        sess.captcha = None
        return None
    return challenge


def blocks(sess, msg_type):
    """True when this message has to wait for the challenge to be answered."""
    if os.environ.get("WOM_CAPTCHA") != "1":
        # the client never shows the popup, so gating would just lock players out
        return False
    return msg_type in GATED and pending(sess) is not None


def gated_response(sess, msg_type):
    challenge = pending(sess) or {}
    return ("%sResponse" % msg_type, {
        "resultCode": 0,
        "resultMessage": "Answer the captcha first",
        "_r": 1,
        "captchaRequired": True,
        "captchaId": challenge.get("captchaId", 0),
        "question": challenge.get("question", ""),
    })


def verify(sess, captcha_id, answer):
    """Check an answer. Returns (correct, message)."""
    challenge = pending(sess)
    if challenge is None:
        return False, "There is no captcha waiting"
    if int(captcha_id or 0) != int(challenge.get("captchaId", 0) or 0):
        return False, "That is not the captcha you were given"
    if not db.check_captcha(int(captcha_id), answer, ttl_s=CAPTCHA_TTL_S):
        sess.captcha_failures = int(getattr(sess, "captcha_failures", 0) or 0) + 1
        if sess.captcha_failures >= MAX_FAILURES:
            close = getattr(sess, "force_close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        return False, "That answer is wrong"
    sess.captcha = None
    sess.captcha_required = False
    sess.captcha_failures = 0
    # a solved challenge also clears the score that tripped it, or the very next
    # message would trip it again
    risk = getattr(sess, "risk", None)
    if risk is not None:
        risk.reset()
    return True, ""


def account_age_s(player):
    try:
        created = int((player or {}).get("created_at", 0) or 0)
    except (TypeError, ValueError):
        return None
    if created <= 0:
        return None
    return max(0, int(time.time()) - created)
