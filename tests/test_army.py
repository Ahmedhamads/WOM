import unittest
from womserver.city import grant_starter_army

class StarterArmy(unittest.TestCase):
    def test_needs_finished_barracks(self):
        for buildings in ([], [{"y": 19, "l": 1, "c": False}]):
            self.assertEqual(grant_starter_army({"buildings": buildings}), 0)
    def test_granted_once(self):
        city = {"buildings": [{"y": 19, "l": 1, "c": True}]}
        self.assertEqual(grant_starter_army(city), 10)
        self.assertEqual(city["units"], {"10": 10})
        city["units"] = {}
        self.assertEqual(grant_starter_army(city), 0)
