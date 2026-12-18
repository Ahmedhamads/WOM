"""Traps in battle resolution.

Rules under test come from the client's own data and tip text: Buried Spikes hit
ground units only, a Fire Trap needs one of the heavy units to go off, a trap is
spent once it fires, and rearming costs resources and arms everything again.
"""

import support
from womserver import combat, traps

SPIKES = traps.SPIKES
FIRE_TRAP = traps.FIRE_TRAP
BRUTE = 10          # Bedouin Brute, 200 hp, ground
JANISSARY = 11      # 1000 hp, ground
GARGANTUAN = 19     # 4000 hp, ground, and a fire-trap trigger
HEZARFEN = 23       # 1600 hp, flying


def _defender(with_spikes=0, with_fire=0):
    city = support.fresh_city()
    for i in range(with_spikes):
        support.add_building(city, SPIKES, x=10 + i * 6, y=10)
    for i in range(with_fire):
        support.add_building(city, FIRE_TRAP, x=10 + i * 6, y=-10)
    return city


def test_spikes_hit_ground_units():
    city = _defender(with_spikes=1)
    result = traps.resolve(city, {str(BRUTE): 5})
    assert result["kills"] == 5, result      # 1000 damage through five 200 hp brutes
    assert result["triggered"], "the trap should have fired"
    assert not traps.armed_traps(city), "a fired trap is spent"


def test_spikes_ignore_air_units():
    city = _defender(with_spikes=2)
    result = traps.resolve(city, {str(HEZARFEN): 3})
    assert result["kills"] == 0
    assert result["triggered"] == []
    assert len(traps.armed_traps(city)) == 2, "an untriggered trap stays armed"


def test_fire_trap_needs_a_heavy_unit():
    city = _defender(with_fire=1)
    result = traps.resolve(city, {str(BRUTE): 10})
    assert result["kills"] == 0, "brutes alone never set a fire trap off"
    assert traps.armed_traps(city), "it is still armed"

    city = _defender(with_fire=1)
    result = traps.resolve(city, {str(BRUTE): 10, str(GARGANTUAN): 1})
    assert result["kills"] >= 1
    assert result["triggered"], "the gargantuan wakes it up"


def test_fire_trap_damage_carries_and_splashes():
    city = _defender(with_fire=1)
    result = traps.resolve(city, {str(BRUTE): 20})
    # no heavy unit: nothing happens
    assert result["damage"] == 0

    city = _defender(with_fire=1)
    result = traps.resolve(city, {str(GARGANTUAN): 1, str(BRUTE): 20})
    assert result["damage"] == 10000
    # 4000 for the gargantuan, then 6000 through 30 brutes' worth of 200 hp
    assert result["kills"] >= 7, result


def test_a_trap_fires_once_until_rearmed():
    city = _defender(with_spikes=1)
    first = traps.resolve(city, {str(BRUTE): 5})
    assert first["kills"] == 5
    second = traps.resolve(city, {str(BRUTE): 5})
    assert second["kills"] == 0
    assert second["triggered"] == []

    rearmed = traps.rearm(city)
    assert rearmed == 1
    third = traps.resolve(city, {str(BRUTE): 5})
    assert third["kills"] == 5


def test_rearm_handler_costs_resources_and_arms_traps():
    sess = support.session(_defender(with_spikes=2))
    traps.resolve(sess.city, {str(BRUTE): 20})
    assert not traps.armed_traps(sess.city)

    before = int(sess.city["resources"]["1"])
    out = support.run(sess, "rearmTraps", {})
    payload = support.find(out, "rearmTrapsResponse")
    assert payload and not payload.get("_r"), payload
    assert int(sess.city["resources"]["1"]) < before, "rearming costs lumber"
    assert len(traps.armed_traps(sess.city)) == 2


def test_rearm_without_spent_traps_is_refused():
    sess = support.session(_defender(with_spikes=1))
    out = support.run(sess, "rearmTraps", {})
    assert support.find(out, "rearmTrapsResponse").get("_r") == 1


def test_battle_report_carries_trap_damage():
    sess = support.session()
    sess.city["units"] = {str(BRUTE): 10}
    defender = _defender(with_spikes=2)
    report, star = combat.resolve(sess.city, defender, {"defenderInfo": {"healthPoints": []}},
                                 1, 1)
    assert report["trapDamage"] == 2000, report
    assert report["trapsTriggered"], report
    assert report["trapLosses"] == [{"id": BRUTE, "amount": 10}], report
    # the army really lost them
    assert str(BRUTE) not in sess.city["units"]
    assert int(sess.city["stats"]["units_lost"]) == 10
    # the report keeps the shape the client already reads
    for key in ("lr", "lp", "brl", "dp", "idp", "qa", "al", "dl", "ta"):
        assert key in report, key
    assert star == 0


def test_traps_leave_the_attacker_alone_when_disarmed():
    sess = support.session()
    sess.city["units"] = {str(BRUTE): 4}
    defender = _defender(with_spikes=1)
    traps.resolve(defender, {str(BRUTE): 1})   # spend the trap on a scout first
    report, _ = combat.resolve(sess.city, defender, {"defenderInfo": {"healthPoints": []}}, 1, 1)
    assert report["trapLosses"] == []
    assert int(sess.city["units"][str(BRUTE)]) == 4


def test_attacker_city_keeps_at_least_zero_units():
    sess = support.session()
    sess.city["units"] = {str(JANISSARY): 1}
    defender = _defender(with_spikes=4)     # 4000 damage against one 1000 hp unit
    report, _ = combat.resolve(sess.city, defender, {"defenderInfo": {"healthPoints": []}}, 1, 1)
    assert report["trapLosses"] == [{"id": JANISSARY, "amount": 1}]
    assert sess.city["units"] == {}


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("trap tests OK")


def test_npc_raid_walks_into_the_traps():
    sess = support.session(_defender(with_spikes=1))
    support.run(sess, "prepareNPCAttack", {})
    support.run(sess, "startNPCAttack", {})
    out = support.run(sess, "endNPCAttack", {"info": {"defenderInfo": {"healthPoints": []}}})
    payload = support.find(out, "endNPCAttackResponse")
    assert payload is not None, support.types(out)
    assert payload["trapDamage"] == 1000, payload
    assert payload["trapsTriggered"], payload
    assert payload["trapLosses"], "the clan lost raiders to the spikes"
    assert int(sess.city["stats"]["defenses"]) >= 1
