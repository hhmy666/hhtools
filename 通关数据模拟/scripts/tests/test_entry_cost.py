import unittest
from dataclasses import replace
from entry_cost import apply
from scenario_inputs import Entry


class EntryCostTest(unittest.TestCase):
    def test_unknown_position_template_only_and_unverified_modes(self):
        entry = Entry('abc', 1, None, level_id='x', level_index=200)
        for args in [dict(level_index=199), dict(level_index=None), dict(level_id=None),
                     dict(duplicate=11), dict(duplicate=0), dict(strategy_id=1), dict(seed_group=1)]:
            m = {'mean_cost': 100}
            apply({}, replace(entry, **args), m, {}, 'abc', None)
            self.assertEqual(m, {'mean_cost': 100})
