"""Event item bonuses.

The catalogue is the server's (data/event_items.json), and each effect has to be
visible in the state it claims to change: production, capacity, build time,
training time, trap damage, loot and gold.
"""

import support
from womserver import city as cityrules
from womserver import eventitems, render, traps

BLACKSMITH = 44
LUMBER_BLADE = 11
BRUTE = 10

GOLDEN_ANVIL = 1     # +15% production
IRON_CONVOY = 2      # +5000 capacity
MASTER_BLUEPRINTS = 3  # -20% build time
DRILL_SERGEANT = 4   # -25% training time
SPIKE_OIL = 5        # +25% trap damage
LOOT_CART = 6        # +30% loot
GOLD_CHARTER = 7     # +50 gold/hour


def _city_with_blacksmith(level=1):
    city = support.fresh_city()
    support.add_building(city, BLACKSMITH, level=level, x=0, y=40)
    return city


def _prepare(city, item_id):
    code, message = eventitems.unlock(city, item_id)
    assert code == 0, message
    code, message = eventitems.start(city, item_id)
    assert code == 0, message
    code, message = eventitems.finish(city, item_id)
    assert code == 0, message
    eventitems.complete_jobs(city)


def test_unknown_item_is_refused():
    sess = support.session(_city_with_blacksmith())
    payload = support.find(support.run(sess, "unlockEventItem", {"eventItemTypeId": 9999}),
                           "unlockEventItemResponse")
    assert payload.get("_r") == 1


def test_item_must_be_unlocked_before_preparing():
    sess = support.session(_city_with_blacksmith())
    payload = support.find(support.run(sess, "buildEventItem", {"eventItemTypeId": GOLDEN_ANVIL}),
                           "buildEventItemResponse")
    assert payload.get("_r") == 1
    assert not eventitems.jobs(sess.city)


def test_blacksmith_is_required():
    city = support.fresh_city()
    eventitems.unlock(city, GOLDEN_ANVIL)
    code, message = eventitems.start(city, GOLDEN_ANVIL)
    assert code == 1 and "Blacksmith" in message, message


def test_slots_are_capped_by_the_blacksmith_level():
    city = _city_with_blacksmith(level=1)
    assert eventitems.slots(city) == 1
    _prepare(city, GOLDEN_ANVIL)
    eventitems.unlock(city, IRON_CONVOY)
    code, message = eventitems.start(city, IRON_CONVOY)
    assert code == 1 and "slot" in message, message

    city = _city_with_blacksmith(level=3)
    assert eventitems.slots(city) == 3


def test_build_handler_prepares_and_reports():
    sess = support.session(_city_with_blacksmith())
    support.run(sess, "unlockEventItem", {"eventItemTypeId": GOLDEN_ANVIL})
    out = support.run(sess, "buildEventItem", {"eventItemTypeId": GOLDEN_ANVIL})
    payload = support.find(out, "buildEventItemResponse")
    assert payload and not payload.get("_r"), payload
    assert len(eventitems.jobs(sess.city)) == 1
    started = support.find(out, "eventItemBuildStartedEventNotification")
    assert started and started["eventItemTypeId"] == GOLDEN_ANVIL

    support.run(sess, "finishEventItemBuild", {"eventItemTypeId": GOLDEN_ANVIL})
    assert [item["id"] for item in eventitems.active(sess.city)] == [GOLDEN_ANVIL]


def test_cancel_refunds_half_and_frees_the_slot():
    sess = support.session(_city_with_blacksmith())
    support.run(sess, "unlockEventItem", {"eventItemTypeId": GOLDEN_ANVIL})
    gold_before = int(sess.city["gold"])
    support.run(sess, "buildEventItem", {"eventItemTypeId": GOLDEN_ANVIL})
    assert int(sess.city["gold"]) == gold_before - 400
    payload = support.find(support.run(sess, "cancelEventItemBuild", {"eventItemTypeId": GOLDEN_ANVIL}),
                           "cancelEventItemBuildResponse")
    assert payload and not payload.get("_r"), payload
    assert int(sess.city["gold"]) == gold_before - 200
    assert eventitems.free_slots(sess.city) == 1


def test_production_bonus_reaches_the_city():
    plain = support.fresh_city()
    plain["resources"] = {"1": 100, "2": 100, "3": 100, "4": 100}
    support.add_building(plain, LUMBER_BLADE, x=40, y=40)
    boosted = _city_with_blacksmith()
    boosted["resources"] = {"1": 100, "2": 100, "3": 100, "4": 100}
    support.add_building(boosted, LUMBER_BLADE, x=40, y=40)
    _prepare(boosted, GOLDEN_ANVIL)

    for city in (plain, boosted):
        city["prod_ms"] = city["prod_ms"] - 3600 * 1000
        cityrules.produce(city)
    plain_made = int(plain["stats"]["produced"]["1"])
    boosted_made = int(boosted["stats"]["produced"]["1"])
    assert boosted_made > plain_made, (plain_made, boosted_made)


def test_capacity_bonus_shows_in_the_city_payload():
    sess = support.session(_city_with_blacksmith())
    _prepare(sess.city, IRON_CONVOY)
    assert eventitems.capacity_bonus(sess.city) == 5000
    city_status = support.find(support.run(sess, "status", {}), "statusNotification")["cityStatus"]
    assert city_status["totalResourceCapacity"] == 15000


def test_build_and_train_speed_bonuses():
    city = _city_with_blacksmith()
    base_build = cityrules._duration_ms(1000, city)
    base_train = eventitems.train_speed(city)
    _prepare(city, MASTER_BLUEPRINTS)
    assert cityrules._duration_ms(1000, city) == int(base_build * 0.8)
    assert eventitems.train_speed(city) == base_train

    city = _city_with_blacksmith()
    _prepare(city, DRILL_SERGEANT)
    assert abs(eventitems.train_speed(city) - 0.75) < 1e-9


def test_trap_damage_bonus_reaches_the_traps():
    attacker = {str(BRUTE): 5}
    plain = support.fresh_city()
    support.add_building(plain, traps.SPIKES, x=10, y=10)
    assert traps.resolve(plain, attacker)["damage"] == 1000

    boosted = _city_with_blacksmith()
    support.add_building(boosted, traps.SPIKES, x=10, y=10)
    _prepare(boosted, SPIKE_OIL)
    assert traps.resolve(boosted, attacker,
                         damage_multiplier=eventitems.trap_damage_multiplier(boosted))["damage"] == 1250


def test_loot_bonus_raises_the_haul():
    assert eventitems.loot_multiplier(_city_with_blacksmith()) == 1.0
    city = _city_with_blacksmith()
    _prepare(city, LOOT_CART)
    assert abs(eventitems.loot_multiplier(city) - 1.3) < 1e-9


def test_gold_charter_pays_per_hour():
    city = _city_with_blacksmith()
    _prepare(city, GOLD_CHARTER)
    gold_before = int(city["gold"])
    city["prod_ms"] = city["prod_ms"] - 3600 * 1000
    cityrules.produce(city)
    assert int(city["gold"]) >= gold_before + 50


def test_payload_lists_what_is_prepared():
    city = _city_with_blacksmith()
    _prepare(city, GOLDEN_ANVIL)
    rows = eventitems.payload(city)
    assert rows and rows[0]["typeId"] == GOLDEN_ANVIL and rows[0]["active"] is True


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("event item tests OK")
