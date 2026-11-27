import unittest
from collections import Counter
from hashlib import sha256
from pathlib import Path
from random import Random
from unittest.mock import patch

from fit_mature_play import perception
from mature_play import MatureToolBehavior, conditional_tool_rates
from simulation import FEATURE_COUNT, _priority_tables
from test_simulation import state_for
from trial_slot_budget import choose_slot_budget, slot_weights


class MaturePlayTests(unittest.TestCase):
    def test_open_tray_aid_only_applies_to_first_use_without_a_visible_route(self):
        source = Path(__file__).parents[1] / "trial_slot_budget.py"
        fitted = {"aid": [], "revive": [], "consecutive_tool_fit": {"rows": [],
                  "policy_sha256": sha256(source.read_bytes()).hexdigest()},
                  "mature_play": {"use_counts": {"0": {"1": 200}}, "open_tray_first_aid_rate": .24}}
        behavior = MatureToolBehavior({}, fitted=fitted)
        state = state_for(range(1, 11), (0,) * 10, ((),) * 10)
        with patch("trial_slot_budget.SlotBudgetBehavior.prop_options", return_value=([2, 1, 0, 0, 0], 100)):
            for pos in range(4):
                state.play(pos, None)
            weights, opportunities = behavior.prop_options(state, 0, first_aid=True)
            self.assertEqual(opportunities, 1)
            self.assertAlmostEqual(sum(weights), .24)
            self.assertEqual(behavior.prop_options(state, 0), ([2, 1, 0, 0, 0], 100))
            state.board.labels[5:8] = [5, 5, 5]
            self.assertEqual(behavior.prop_options(state, 0, first_aid=True), ([2, 1, 0, 0, 0], 100))

    def test_first_danger_window_keeps_aid_when_the_budget_is_spent(self):
        source = Path(__file__).parents[1] / "trial_slot_budget.py"
        fitted = {"aid": [], "revive": [], "consecutive_tool_fit": {"rows": [],
                  "policy_sha256": sha256(source.read_bytes()).hexdigest()},
                  "mature_play": {"use_counts": {"0": {"1": 200}}, "protect_first_rescue": True}}
        state = state_for(range(1, 10), (0,) * 9, ((),) * 9)
        state.level_index = 400
        behavior = MatureToolBehavior({}, fitted=fitted)
        behavior.prepare_attempt(state, Random(1))
        state.items_used_so_far = 1
        for pos in range(5):
            state.play(pos, None)
        self.assertTrue(behavior.aid_budget_available(state))
        state.play(5, None)
        self.assertTrue(behavior.aid_budget_available(state))
        state.revive(3)
        self.assertTrue(behavior.aid_budget_available(state))
        self.assertEqual(state.completed_rescue_episodes, 1)
        state.play(6, None)
        state.play(7, None)
        self.assertFalse(behavior.aid_budget_available(state))

    def test_midgame_blend_keeps_profile_choices_and_weakens_as_a_increases(self):
        state = state_for([1, 1, 1, 2, 3, 4, 5, 6, 7], (0,) * 9, ((),) * 9)
        state.play(0, None)
        priorities = _priority_tables((0,) * FEATURE_COUNT)
        state.a_kinds = 6
        config = {"plan_weight": .7, "a_base": 6, "a_slope": .08}
        small, _ = slot_weights(state, priorities, profile_blend=config)
        state.a_kinds = 10
        large, _ = slot_weights(state, priorities, profile_blend=config)
        self.assertGreater(small[3], 0)
        self.assertGreater(large[3], small[3])
        self.assertGreater(small[1], large[1])

    def test_low_a_trial_changes_only_the_matching_parameter_range(self):
        state = state_for([1, 1, 1, 2, 3, 4, 5, 6, 7], (0,) * 9, ((),) * 9)
        state.play(0, None)
        priorities = _priority_tables((0,) * FEATURE_COUNT)
        base = {"plan_weight": .7, "a_base": 8, "a_slope": .045}
        trial = {**base, "low_a": {"max_a": 10, "plan_weight": .30, "pressure_weight": .80}}
        state.a_kinds = 10
        self.assertGreater(slot_weights(state, priorities, profile_blend=trial)[0][3],
                           slot_weights(state, priorities, profile_blend=base)[0][3])
        state.a_kinds = 11
        self.assertEqual(slot_weights(state, priorities, profile_blend=trial),
                         slot_weights(state, priorities, profile_blend=base))

    def test_whole_attempt_preference_applies_consistently_to_open_tray(self):
        state = state_for([1, 1, 1, 2, 3, 4, 5, 6, 7], (0,) * 9, ((),) * 9)
        state.play(0, None)
        priorities = _priority_tables((0,) * FEATURE_COUNT)
        state.a_kinds = 8
        config = {"plan_weight": .65, "a_base": 6, "a_slope": .08, "whole_attempt": True}
        state.planning_preference = .2
        planned, _ = slot_weights(state, priorities, profile_blend=config)
        state.planning_preference = .8
        profile, _ = slot_weights(state, priorities, profile_blend=config)
        self.assertEqual(planned[3], 0)
        self.assertGreater(profile[3], 0)
        self.assertAlmostEqual(sum(planned.values()), 1)
        self.assertAlmostEqual(sum(profile.values()), 1)

    def test_transition_denominators_include_only_players_reaching_previous_use(self):
        self.assertEqual(conditional_tool_rates({0: 6, 1: 2, 2: 1, 4: 1}), [.4, .5, .5, 1])

    def test_spending_budget_stops_both_regular_and_consecutive_tools(self):
        source = Path(__file__).parents[1] / "trial_slot_budget.py"
        fitted = {"aid": [], "revive": [], "consecutive_tool_fit": {"rows": [],
                  "policy_sha256": sha256(source.read_bytes()).hexdigest()},
                  "mature_play": {"use_counts": {"0": {"1": 200}}}}
        state = state_for(range(1, 8), (0,) * 7, ((),) * 7)
        state.level_index = 400
        behavior = MatureToolBehavior({}, fitted=fitted)
        behavior.prepare_attempt(state, Random(1))
        self.assertEqual(state.tool_budget, 1)
        state.items_used_so_far = 1
        self.assertIsNone(behavior.prop(state, 0, Random(1)))
        self.assertIsNone(behavior.follow_up_prop(state, 502, 1, Random(1)))

    def test_followup_probability_uses_pressure_after_the_tool_when_requested(self):
        source = Path(__file__).parents[1] / "trial_slot_budget.py"
        fitted = {"aid": [], "revive": [], "consecutive_tool_fit": {
            "policy_sha256": sha256(source.read_bytes()).hexdigest(),
            "rows": [{"tower": False, "asset": 502, "route": False, "free": free, "counts": counts}
                     for free, counts in [(1, {"1": 4, "503": 36}), (3, {"1": 36, "503": 4})]]},
            "mature_play": {"use_counts": {"0": {"1": 200}}, "condition_chain_on_free_slots": True}}
        behavior = MatureToolBehavior({}, fitted=fitted)
        context = (False, 502, False)
        self.assertGreater(sum(behavior.follow_up_rates(context, 1)), sum(behavior.follow_up_rates(context, 3)))
        self.assertEqual(behavior.follow_up_rates(context, 4), behavior.transitions[context])

    def test_perception_changes_multistep_search_and_preserves_last_slot_triple(self):
        data = {(0, False): Counter(other=20, routed=180), (2, False): Counter(other=70, routed=130)}
        fitted = perception(data)
        self.assertEqual(fitted["0:0"], 0)
        self.assertGreater(fitted["2:0"], fitted["0:0"])
        state = state_for([1, 1, 1, 2, 3, 4, 5, 6], (0,) * 8, ((),) * 8)
        for index in (0, 1, 3, 4, 5, 6):
            state.play(index, None)
        priorities = _priority_tables((0,) * FEATURE_COUNT)
        all_missed = {f"{band}:{sparse}": 1 for band in range(3) for sparse in range(2)}
        self.assertEqual(choose_slot_budget(state, priorities, Random(1), perception=all_missed), 2)
