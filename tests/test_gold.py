"""Gold credited from outside a live session has to reach the number on screen.

The client draws gold from one place: the goldAmountChangedEventNotification it
gets from the server. So the value has to survive the trip through the database
and back, even while the player is connected and their session holds its own
copy of the city.
"""

import support
from womserver import db, tcp
from womserver.registry import ONLINE


def test_merged_gold_keeps_an_outside_credit():
    # database was credited 500 behind this session's back, session spent 100
    assert tcp.merged_gold(local_gold=900, last_saved_gold=1000, db_gold=1500) == 1400
    # nothing changed outside: the session's own value stands
    assert tcp.merged_gold(local_gold=900, last_saved_gold=1000, db_gold=1000) == 900
    # another session spent it: the lower database value wins
    assert tcp.merged_gold(local_gold=1000, last_saved_gold=1000, db_gold=600) == 600
    # never below zero
    assert tcp.merged_gold(local_gold=0, last_saved_gold=5000, db_gold=0) == 0


def test_a_session_save_does_not_wipe_gold_credited_while_it_was_open():
    sess = support.session()
    sess.save()
    live = tcp.Session(None)
    live.player_id = sess.player_id
    live.city = db.load_city(sess.player_id)
    live.last_saved_gold = int(live.city["gold"])

    db.add_gold_gift(0, sess.player_id, 700)          # credit from outside

    live.save()                                        # next request writes its copy
    assert int(db.load_city(sess.player_id)["gold"]) == int(live.last_saved_gold)
    assert int(live.city["gold"]) == 100_000 + 700


def test_refresh_online_city_hands_the_credit_to_the_live_copy():
    sess = support.session()
    sess.save()

    class Live:
        def __init__(self, city):
            self.city = city
            self.last_saved_gold = int(city["gold"])

    live = Live(db.load_city(sess.player_id))
    ONLINE[sess.player_id] = live
    try:
        db.add_gold_gift(0, sess.player_id, 250)
        got = db.refresh_online_city(sess.player_id)
        assert got is live
        assert int(live.city["gold"]) == 100_250
        assert live.last_saved_gold == 100_250
    finally:
        ONLINE.pop(sess.player_id, None)


def test_user_status_pushes_the_new_gold_after_a_gift():
    sess = support.session()
    sess.save()                                        # the city the database holds
    support.run(sess, "status", {})                    # prime the counters
    db.add_gold_gift(0, sess.player_id, 400)           # credited while away

    out = support.run(sess, "userStatus", {})
    pushes = [c for t, c in out if t == "goldAmountChangedEventNotification"]
    assert pushes, [t for t, _ in out]
    assert pushes[-1]["numberOfGolds"] == int(sess.city["gold"]) == 100_400
    assert support.find(out, "userStatusResponse")["status"]["numberOfGolds"] == 100_400


def test_a_second_status_does_not_repeat_an_unchanged_gold_push():
    sess = support.session()
    support.run(sess, "status", {})
    again = support.run(sess, "status", {})
    assert [t for t, _ in again] == ["statusNotification"]
