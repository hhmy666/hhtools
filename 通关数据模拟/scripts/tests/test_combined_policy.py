import unittest
from random import Random

from simulation import FEATURE_COUNT, _priority_tables
from test_simulation import state_for
from trial_combined_policy import action_weights, track_displaced_click
from backtest_combined_calibration import fit, normalized_family


class CombinedPolicyTests(unittest.TestCase):
    def setUp(self):
        self.priorities = _priority_tables((0,) * FEATURE_COUNT)

    def test_discourages_dead_pair_and_rewards_two_releases(self):
        state = state_for([1, 2, 3, 1, 4, 5, 6], (0, 0, 0, 0, 0, 16, 16),
                          ((), (), (), (), (5, 6), (), ()))
        for index in (0, 1, 2):
            state.play(index, None)
        weights = action_weights(state, self.priorities)
        self.assertGreater(weights[4], 5 * weights[3])
        state.board.labels[5], state.board.labels[6] = 1, 2
        self.assertEqual(weights, action_weights(state, self.priorities))

    def test_undo_excludes_the_displaced_tile_until_it_can_match(self):
        state = state_for([1, 2, 3, 4, 5, 6], (0,) * 6, ((),) * 6)
        for index in (0, 1, 2):
            state.play(index, None)
        with track_displaced_click():
            self.assertTrue(state.apply_prop(502, Random(0)))
        self.assertEqual(action_weights(state, self.priorities)[2], 0)
        state.bag[3] = 2
        self.assertGreater(action_weights(state, self.priorities)[2], 0)

    def test_three_move_route_keeps_room_for_its_recognizable_target(self):
        state = state_for([1, 1, 1, 2, 3, 4, 5, 6], (0, 0, 128, 0, 0, 0, 0, 0),
                          ((), (), (), (), (), (), (), (2,)))
        for index in (0, 3, 4, 5):
            state.play(index, None)
        state.exposed_cells[2] = 2
        known = action_weights(state, self.priorities)
        self.assertGreater(known[7], known[6])
        state.exposed_cells[2] = 0
        hidden = action_weights(state, self.priorities)
        self.assertGreater(known[7] / known[6], hidden[7] / hidden[6])

    def test_calibration_rejects_an_evaluation_family_under_another_export_name(self):
        exported = "newv2aipuzzlefixedntxkd031v2s6"
        self.assertEqual(normalized_family(exported), "xkd031")
        with self.assertRaisesRegex(ValueError, "share 1 template families"):
            fit([{"template_id": exported}], {"xkd031"})
