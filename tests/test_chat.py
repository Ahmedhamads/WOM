"""In-game chat, over the socket the client actually uses.

The client opens a second connection for chat and identifies the player there
with chatAuthenticate (guid), not with the game's authenticate. Before this the
server dropped every chat line from that socket as unauthenticated, and it never
echoed a line to its own sender, so nothing ever appeared on screen.
"""

import support
from womserver.registry import CHAT_ONLINE, ONLINE


def _bind(pid, name):
    sess = support.session()
    sess.player_id = int(pid)
    sess.player = support.db.get_or_create_player(int(pid), name)
    support.run(sess, "chatAuthenticate", {"guid": str(pid), "name": name})
    return sess


def _cleanup(*sessions):
    for s in sessions:
        CHAT_ONLINE.pop(getattr(s, "player_id", None), None)
        ONLINE.pop(getattr(s, "player_id", None), None)


def test_chat_authenticate_binds_the_chat_socket():
    sess = support.session()
    out = support.run(sess, "chatAuthenticate", {"guid": str(sess.player_id), "name": "Ahmed"})
    try:
        payload = support.find(out, "chatAuthenticateResponse")
        assert payload["success"] is True and payload["resultCode"] == 0
        assert sess.chat_player_id == sess.player_id
        assert CHAT_ONLINE[sess.player_id] is sess
    finally:
        _cleanup(sess)


def test_world_chat_reaches_the_sender_and_everyone_else():
    a = _bind(9101, "Ahmed")
    b = _bind(9102, "Sara")
    try:
        out = support.run(a, "worldChat", {"message": "hello world"})
        mine = [c for t, c in a.sent if t == "wChatNotification"]
        theirs = [c for t, c in b.sent if t == "wChatNotification"]
        assert mine and mine[-1]["message"] == "hello world", "the sender must get his own line back"
        assert theirs and theirs[-1]["senderPid"] == 9101
        assert theirs[-1]["senderName"] == "Ahmed"
        assert theirs[-1]["isAdmin"] is False
        assert support.find(out, "worldChatResponse")["resultCode"] == 0
    finally:
        _cleanup(a, b)


def test_an_empty_chat_line_is_not_broadcast():
    a = _bind(9103, "Ahmed")
    try:
        support.run(a, "worldChat", {"message": "   "})
        assert not [t for t, _ in a.sent if t == "wChatNotification"]
    finally:
        _cleanup(a)


def test_alliance_chat_needs_an_alliance_then_reaches_the_members():
    a = _bind(9104, "Ahmed")
    b = _bind(9105, "Sara")
    try:
        refused = support.run(a, "allianceChat", {"message": "anyone?"})
        assert support.find(refused, "allianceChatResponse").get("_r") == 1

        created = support.run(a, "createAlliance", {"name": "ChatTest"})
        assert support.find(created, "createAllianceResponse")["resultCode"] == 0

        support.run(a, "allianceChat", {"message": "for the alliance"})
        mine = [c for t, c in a.sent if t == "aChatNotification"]
        assert mine and mine[-1]["message"] == "for the alliance"
        assert not [t for t, _ in b.sent if t == "aChatNotification"], "a non-member must not see it"
    finally:
        _cleanup(a, b)
