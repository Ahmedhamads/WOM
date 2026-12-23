import unittest
from tools.fake_client import FakeClient
from tools.smoke_session import call
from tests.test_server import Base

class Visit(Base):
    insecure = "1"
    def test_visit_names_the_owner_and_tournament_ends_loading(self):
        c = FakeClient("127.0.0.1", 21881)
        call(c, "authenticate", {"gameid": 1}, "authResponse")
        out = call(c, "startVisitingCity", {"gameUid": "2"}, "startVisitingCityResponse")
        self.assertEqual(out["plyr"][0], 2)
        self.assertIn("cityStatus", out["view"])
        self.assertFalse(any(b["c"] for b in out["view"]["cityStatus"]["buildings"]))
        out = call(c, "tournamentAttack", {}, "startAttackResponse")
        self.assertEqual(out["resultCode"], 0)
        self.assertTrue(out["tournamentAttack"])
