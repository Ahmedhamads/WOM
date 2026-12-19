"""The store's resource packs: the wood and stone he tried to buy.

The client builds the store list itself and sends buyItem with fixed ids
(3001-3012 for the four resources, 3013 for the stockpile boost), priced with
StoreUtil.resourcePrice. The server has to accept those ids, charge the same
price the client showed, credit the resource and tell the client both numbers.
"""

import support
from womserver.handlers2 import _resource_price


def _city(sess, lumber=0, stone=0, gold=100_000, capacity=10_000):
    sess.city["resources"] = {"1": lumber, "2": stone, "3": 0, "4": 0}
    sess.city["total_resource_capacity"] = capacity
    sess.city["stockpile_boost_count"] = 0
    sess.city["gold"] = gold
    return sess.city


def test_the_price_matches_the_clients_own_formula():
    # StoreUtil.resourcePrice: int(pow(sqrt(amount/2), 0.75))
    assert _resource_price(250) == 6
    assert _resource_price(1250) == 11
    assert _resource_price(2500) == 14


def test_buying_lumber_credits_it_and_charges_gold():
    sess = support.session()
    city = _city(sess, lumber=0, gold=10_000)
    out = support.run(sess, "buyItem", {"itemId": 3001})       # +10% of 2500
    assert int(city["resources"]["1"]) == 250
    assert int(city["gold"]) == 10_000 - 6
    assert support.find(out, "buyItemResponse")["resultCode"] == 0
    assert support.find(out, "resourcesChangedEventNotification")["resources"]["1"] == 250
    assert [c for t, c in out if t == "goldAmountChangedEventNotification"][-1]["numberOfGolds"] == 9_994


def test_buying_stone_uses_the_stone_ids():
    sess = support.session()
    city = _city(sess, stone=0, gold=10_000)
    support.run(sess, "buyItem", {"itemId": 3005})             # +50% of 2500
    assert int(city["resources"]["2"]) == 1_250
    assert int(city["resources"]["1"]) == 0


def test_the_fill_up_pack_tops_the_resource_to_capacity():
    sess = support.session()
    city = _city(sess, lumber=2_000, gold=10_000)
    support.run(sess, "buyItem", {"itemId": 3003})
    assert int(city["resources"]["1"]) == 2_500
    assert int(city["gold"]) == 10_000 - _resource_price(500)


def test_a_full_store_is_refused_with_a_reason():
    sess = support.session()
    city = _city(sess, lumber=2_500, gold=10_000)
    out = support.run(sess, "buyItem", {"itemId": 3001})
    payload = support.find(out, "buyItemResponse")
    assert payload.get("_r") == 1, payload
    assert "full" in payload["resultMessage"].lower()
    assert int(city["gold"]) == 10_000


def test_no_gold_means_no_resource():
    sess = support.session()
    city = _city(sess, lumber=0, gold=2)
    out = support.run(sess, "buyItem", {"itemId": 3002})
    payload = support.find(out, "buyItemResponse")
    assert payload.get("_r") == 1 and "gold" in payload["resultMessage"].lower(), payload
    assert int(city["resources"]["1"]) == 0
    assert int(city["gold"]) == 2


def test_the_stockpile_boost_grows_the_capacity():
    sess = support.session()
    city = _city(sess, gold=10_000, capacity=10_000)
    out = support.run(sess, "buyItem", {"itemId": 3013})
    assert support.find(out, "buyItemResponse")["resultCode"] == 0
    assert int(city["stockpile_boost_count"]) == 1
    assert int(city["total_resource_capacity"]) == 11_000
    assert int(city["gold"]) == 9_950


def test_an_unknown_item_is_still_refused():
    sess = support.session()
    _city(sess)
    out = support.run(sess, "buyItem", {"itemId": 4242})
    assert support.find(out, "buyItemResponse").get("_r") == 1
