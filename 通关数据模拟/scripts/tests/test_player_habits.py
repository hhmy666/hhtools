import unittest

from fit_player_habits import Evidence, _individual_profile


class PlayerHabitsFitTest(unittest.TestCase):
    def test_absent_opportunities_keep_player_on_group_prior(self):
        result = _individual_profile(Evidence(), ((0,) * 13,) * 2)
        self.assertEqual(result["habits"], {"prop_odds": 1.0, "revive_odds": 1.0, "tempo": 1.0})

    def test_player_evidence_combines_click_props_revive_and_time(self):
        profile = Evidence()
        previous = Evidence()
        profile.clicks[0].add(0, 10, 4, 15)
        previous.clicks[0].add(0, 10, 4, 15)
        profile.prop.add(0, 4, 2, 10)
        previous.prop.add(0, 3, 1, 10)
        profile.revive.add(0, 1, 2, 3)
        previous.revive.add(0, 0, 1, 2)
        profile.timing.add(0, 6, 0, 3)
        profile.merge(previous)
        result = _individual_profile(profile, ((0,) * 13,) * 2)
        self.assertGreater(result["coefficients"][0], 0)
        self.assertGreater(result["habits"]["prop_odds"], 1)
        self.assertLess(result["habits"]["revive_odds"], 1)
        self.assertGreater(result["habits"]["tempo"], 1)
