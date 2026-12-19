"""Every message type the client can send still answers.

The list comes from docs/protocol.md (the client's own request classes), and the
handlers table must cover it exactly. Each type is dispatched against a session
holding a real city, and must come back with its `<type>Response` - the two
documented exceptions are the city push (`status` answers with
`statusNotification`) and visiting an NPC clan (the client's offline layer answers
that one with `startVisitingCityResponse`).
"""

import json
import os

import support

PROTOCOL = os.path.join(support.ROOT, "docs", "protocol.md")

EXCEPTIONS = {
    "authenticate": "authResponse",
    "status": "statusNotification",
    "startVisitingNPCCity": "startVisitingCityResponse",
}


def protocol_types():
    """The 130 request types, read out of the protocol document."""
    text = open(PROTOCOL, "r", encoding="utf-8").read()
    marker = "## 5. Message types the client sends"
    body = text.split(marker, 1)[1]
    block = []
    collecting = False
    for line in body.splitlines():
        stripped = line.strip()
        if not collecting:
            if stripped.startswith("activateBuilding"):
                collecting = True
                block.append(stripped)
            continue
        if not stripped:
            break
        block.append(stripped)
    joined = " ".join(block)
    return [name.strip() for name in joined.split(",") if name.strip()]


def test_protocol_lists_130_types():
    names = protocol_types()
    assert len(names) == 130, "protocol.md lists %d types" % len(names)
    assert len(set(names)) == 130


def test_every_protocol_type_has_a_handler():
    handlers = support.handlers.HANDLERS
    missing = [name for name in protocol_types() if name not in handlers]
    assert not missing, "no handler for %s" % missing
    assert len(handlers) >= 130, "handlers table has %d entries" % len(handlers)


def test_every_type_answers():
    sess = support.session()
    failures = []
    for name in protocol_types():
        out = support.run(sess, name, {})
        expected = EXCEPTIONS.get(name, name + "Response")
        if not out:
            failures.append((name, "no answer"))
            continue
        if expected not in support.types(out):
            failures.append((name, support.types(out)))
            continue
        payload = support.find(out, expected)
        try:
            json.dumps(payload)
        except (TypeError, ValueError):
            failures.append((name, "payload is not JSON"))
    assert not failures, failures


def test_every_type_answers_twice():
    """A second pass must not blow up on state the first one wrote."""
    sess = support.session()
    for name in protocol_types():
        out = support.run(sess, name, {})
        assert out, name
        expected = EXCEPTIONS.get(name, name + "Response")
        assert expected in support.types(out), (name, support.types(out))


def test_unknown_type_is_refused_not_dropped():
    sess = support.session()
    out = support.run(sess, "somethingTheClientNeverSends", {})
    payload = support.find(out, "somethingTheClientNeverSendsResponse")
    assert payload and payload.get("_r") == 1


if __name__ == "__main__":
    test_protocol_lists_130_types()
    test_every_protocol_type_has_a_handler()
    test_every_type_answers()
    test_every_type_answers_twice()
    test_unknown_type_is_refused_not_dropped()
    print("all 130 message types answer: OK")


def test_old_saves_are_migrated_on_load():
    """A city stored by the previous build has no stats, traps or event items."""
    from womserver import world
    old = {"buildings": [], "resources": {"1": 10}, "units": {"10": 2},
           "owner_level": 1, "total_resource_capacity": 5000}
    city = world.ensure(dict(old))
    assert city["units"] == {"10": 2}, "units must stay a mapping"
    assert city["resources"] == {"1": 10}
    assert city["stats"]["attacks"] == 0
    assert city["trap_state"] == {}
    assert city["event_item_jobs"] == []
    assert world.ensure({})["units"] == {}
