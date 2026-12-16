"""Contract of the independent first-entry estimator and its search baseline."""
import json
from pathlib import Path
import unittest
from dataclasses import replace
from types import SimpleNamespace
import deal_forecast as model
from scenario_inputs import Parameters, Entry


class ForecastTests(unittest.TestCase):
    def setUp(self):
        self.b = SimpleNamespace(tiles=[])
        self.p = Parameters(12, 0, 100, 4)
        self.e = Entry("fresh", 1, self.p, level_index=200, fuuu=1)

    def test_only_confirmed_rules_enter_the_estimator(self):
        for x in (200, 10000):
            self.assertTrue(model.eligible(self.b, replace(self.e, level_index=x), self.p, None, None))
        for kw in [dict(level_index=None), dict(level_index=199), dict(level_index=10001),
                   dict(strategy_id=1), dict(seed_group=2), dict(duplicate=11), dict(fuuu=None)]:
            self.assertFalse(model.eligible(self.b, replace(self.e, **kw), self.p, None, None))
        self.assertFalse(model.eligible(self.b, self.e, self.p, 1, None))
        self.assertFalse(model.eligible(self.b, self.e, self.p, None, (1, 2, 3)))

    def test_tree_threshold_and_unseen_averaging(self):
        tree = [[0, 2, 1, 2], [4], [-1]]
        models = {'families': [], 'models': [[[1, [tree]], [2, [tree]]]]}
        self.assertEqual(model.static_estimate([2], 'new', models), [5.5])
        self.assertEqual(model.static_estimate([3], 'new', models), [.5])

    def test_production_heads_and_search_separate(self):
        path = Path(__file__).parents[2] / 'resources/models/first-play-six.json'
        a = json.loads(path.read_bytes())
        self.assertEqual(a['model_id'], model.MODEL_ID)
        self.assertFalse(a['use_search'])
        for j, name in enumerate(a['modes']):
            self.assertEqual(len(a['models'][j]), 4)
            self.assertEqual(len(a['fits'][name][j][0]), 85)
            self.assertGreater(a['weights'][j], 0)
