"""The City Center must read as a finished building, not a construction site.

The client draws an unfinished building as a construction site, and the only
action on that window is "ask friends for help" - which is what the player saw
when tapping his own City Center.
"""

import support
from womserver import world


def _center(city):
    for b in city.get("buildings", []):
        if int(b.get("y", 0)) == 10:
            return b
    return None


def test_a_new_city_has_a_finished_city_center():
    assert _center(world.new_city())["c"] is True


def test_an_old_save_with_an_unfinished_city_center_is_repaired_on_load():
    city = world.new_city()
    _center(city)["c"] = False
    world.ensure(city)
    assert _center(city)["c"] is True


def test_a_city_center_being_upgraded_stays_unfinished():
    city = world.new_city()
    center = _center(city)
    center["c"] = False
    city["construction_jobs"] = [{"instanceId": int(center["i"]), "type": 1,
                                  "targetLevel": 2, "finish_at_ms": 9_999_999_999_999}]
    world.ensure(city)
    assert _center(city)["c"] is False, "a real job in progress must not be marked finished"
