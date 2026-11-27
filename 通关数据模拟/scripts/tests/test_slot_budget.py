import unittest
from hashlib import sha256
from pathlib import Path
from random import Random

from simulation import Behavior, FEATURE_COUNT, _priority_tables, _rollout
from test_simulation import state_for
from trial_slot_budget import ConsecutiveToolBehavior, choose_slot_budget, plan_shortest_triples


class SlotBudgetTest(unittest.TestCase):
    priorities = _priority_tables((0,) * FEATURE_COUNT)

    def test_last_slot_only_chooses_a_triple_when_one_is_playable(self):
        state = state_for([1, 1, 1, 2, 3, 4, 5, 6, 6], (0,) * 9, ((),) * 9)
        for index in (0, 1, 3, 4, 5, 7):
            state.play(index, None)
        self.assertEqual({choose_slot_budget(state, self.priorities, Random(n)) for n in range(20)}, {2})

    def test_at_two_slots_the_known_third_card_beats_an_unrelated_pair(self):
        state = state_for([1, 1, 2, 3, 4, 5, 1, 2], (0, 0, 0, 0, 0, 0, 32, 0),
                          ((), (), (), (), (), (6,), (), ()))
        for index in range(5):
            state.play(index, None)
        state.exposed_cells[6] = 2
        self.assertEqual(plan_shortest_triples(state, state.choices()), (2, {1: {5}}))
        state.exposed_cells[6] = 0
        self.assertEqual(plan_shortest_triples(state, state.choices()), (None, {}))
        state.board.labels[6] = 2
        self.assertEqual(plan_shortest_triples(state, state.choices()), (None, {}))

    def test_counts_shared_cover_once_and_preserves_bag_capacity(self):
        state = state_for([1, 1, 1, 2, 3, 4, 5, 6], (0, 8, 8, 0, 0, 0, 0, 0),
                          ((), (), (), (1, 2), (), (), (), ()))
        for index in (0, 4, 5, 6):
            state.play(index, None)
        state.exposed_cells[1] = state.exposed_cells[2] = 2
        self.assertEqual(plan_shortest_triples(state, state.choices()), (3, {1: {3}}))
        state.capacity -= 1
        self.assertEqual(plan_shortest_triples(state, state.choices()), (None, {}))

    def test_last_slot_without_triple_explores_without_pair_preference(self):
        state = state_for(list(range(1, 7)) + [7, 6, 8, 9], (0,) * 8 + (64, 64),
                          ((),) * 6 + ((8, 9), (), (), ()))
        for index in range(6):
            state.play(index, None)
        self.assertEqual({choose_slot_budget(state, self.priorities, Random(n)) for n in range(20)}, {6})

    def test_follow_up_tools_can_rescue_before_next_click_and_both_are_counted(self):
        state = state_for(range(1, 10), (0,) * 9, ((),) * 9)
        for index in range(6):
            state.play(index, None)
        follow_ups = []

        class TwoTools(Behavior):
            def __init__(self):
                super().__init__({})
                self.props = {True: True}
                self.used = False

            def prop(self, *_args, **_kwargs):
                if not self.used:
                    self.used = True
                    return 502
                return None

            def follow_up_prop(self, current, previous, free_before, _rng, **_kwargs):
                follow_ups.append((current.last_click, free_before))
                return 508 if previous == 502 else None

        trial = _rollout(state, (self.priorities, self.priorities), Random(5), TwoTools(), None)
        self.assertEqual(follow_ups, [(5, 1), (5, 2)])
        self.assertEqual(trial.assets, (502, 508))
        self.assertEqual(trial.costs()[1], 1200)

    def test_post_aid_rescue_uses_repeat_data_without_overriding_first_aid(self):
        state = state_for(range(1, 9), (0,) * 8, ((),) * 8)
        for index in range(6):
            state.play(index, None)
        source = Path(__file__).parents[1] / "trial_slot_budget.py"
        behavior = ConsecutiveToolBehavior({"prop_trigger": [
            {"bag": 6, "surface": 0, "retry": 0, "opportunities": 100, "asset_502": 20},
        ]}, fitted={"aid": [], "revive": [], "consecutive_tool_fit": {
            "policy_sha256": sha256(source.read_bytes()).hexdigest(), "rows": [],
            "repeat_rescue": [{"tower": False, "free": 1, "counts": {"1": 60, "502": 40}}],
        }})
        first, _ = behavior.prop_options(state, 0, first_aid=True)
        repeated, _ = behavior.prop_options(state, 0, first_aid=False)
        self.assertAlmostEqual(sum(first), 244 / 447)
        self.assertAlmostEqual(sum(repeated), (40 + 24 * sum(first)) / 124)
