import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
import first_play
from scenario_inputs import Entry, Parameters


class FirstPlayTest(unittest.TestCase):
    def test_routing(self):
        e = Entry('new', 1, Parameters(9, 0, 100, 4), level_index=200)
        self.assertTrue(first_play.eligible(e))
        self.assertTrue(first_play.eligible(replace(e, duplicate=10, level_index=16700)))
        for args in (dict(level_index=199), dict(level_index=None), dict(duplicate=11),
                     dict(strategy_id=5), dict(seed_group=1)):
            self.assertFalse(first_play.eligible(replace(e, **args)))

    def test_no_hidden_or_removed_candidate(self):
        state = SimpleNamespace(capacity=7, size=5, choices=lambda: {1:1, 2:2, 3:0},
                                displaced_click=2, last_click=2, defer_match=[1,1], slot_goal=9)
        from random import Random
        with patch.object(first_play.simulation, '_click_weights', return_value=[1]) as weights:
            self.assertEqual(first_play.play(state, {}, Random(1)), 3)
            self.assertEqual(weights.call_args.args[1], {3:0})
            self.assertIsNone(state.slot_goal)
