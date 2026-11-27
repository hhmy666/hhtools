import unittest
from random import Random
from types import SimpleNamespace
from unittest.mock import patch

import sources  # Resolves the shared client template/geometry modules.
from scenario_inputs import Entry, Parameters
from sim_core.template_reader import LevelTemplate, Tile
from simulation import (
    FEATURE_COUNT, FEATURE_VERSION, Behavior, OldLuck, PlayerBoard, State, Trial,
    _finish_labels, _level_profile_weights, _play_index, _priority_tables, _rollout,
    _sample_policy_indexes, _visible_dead_ends, build_engine,
)
from fit_replay_behavior import collect_first_attempt_timing
from first_attempt_calibration import calibrate
from collections import Counter, defaultdict


class FixedDraw:
    def __init__(self, value):
        self.value = value

    def get_random(self, maximum):
        if maximum != 100:
            raise AssertionError(maximum)
        return self.value

    def random(self):
        return self.value

    def choices(self, options, *, weights):
        return (next(option for option, weight in zip(options, weights) if weight),)


def state_for(labels, blockers, dependents, towers=(), memberships=None):
    board = PlayerBoard(
        list(labels), blockers, dependents,
        tuple((cover,) * 4 for cover in blockers),
        tuple((i * 2, 0) for i in range(len(labels))),
    )
    return State(board, towers, memberships or (None,) * len(labels), 7)


class SimulationTest(unittest.TestCase):
    def test_followup_avoids_immediately_reclicking_a_tile_only_after_undo(self):
        from trial_undo_followup import avoid_undo_reclick, track_last_undo

        class RecordWeights:
            def choices(self, positions, *, weights):
                self.weights = dict(zip(positions, weights, strict=True))
                return [positions[0]]

        state = state_for(range(1000, 1008), (0,) * 8, ((),) * 8)
        for pos in range(5):
            state.play(pos, None)
        with track_last_undo():
            self.assertTrue(state.apply_prop(502, Random(0)))
        self.assertEqual(state.undone_click, 4)
        self.assertIn(4, state.stage_tops())
        priorities = _priority_tables((0,) * FEATURE_COUNT)
        normal = state.fork()
        normal.undone_click = None
        draw = RecordWeights()
        avoid_undo_reclick(normal, priorities, draw)
        normal_weights = draw.weights
        avoid_undo_reclick(state, priorities, draw)
        self.assertAlmostEqual(draw.weights[4], normal_weights[4] * .15)
        self.assertEqual(draw.weights[5], normal_weights[5])
        state.play(5, None)
        avoid_undo_reclick(state, priorities, draw)
        normal.play(5, None)
        avoid_undo_reclick(normal, priorities, expected := RecordWeights())
        self.assertEqual(draw.weights, expected.weights)

    def test_preserving_last_visible_triple_does_not_depend_on_hidden_labels(self):
        from trial_tray_recovery import reserve_visible_triple

        class RecordWeights:
            def choices(self, positions, *, weights):
                self.weights = dict(zip(positions, weights, strict=True))
                return [positions[0]]

        blockers = (0,) * 8 + (1 << 7,)
        state = state_for([1000] * 3 + [1001, 1002, 1003, 1004, 1005, 1005], blockers,
                          ((),) * 7 + ((8,), ()))
        for pos in (3, 4, 5, 6):
            state.play(pos, None)
        priorities = _priority_tables((0,) * FEATURE_COUNT)
        draw = RecordWeights()
        reserve_visible_triple(state, priorities, draw)
        weights = draw.weights
        self.assertGreater(weights[0], weights[7])
        state.board.labels[8] = 1001
        reserve_visible_triple(state, priorities, draw)
        self.assertEqual(draw.weights, weights)

    def test_recovery_aid_only_changes_first_tool_odds_at_no_triple_board(self):
        from trial_tray_recovery import RecoveryBehavior

        state = state_for(range(1000, 1007), (0,) * 7, ((),) * 7)
        for pos in range(5):
            state.play(pos, None)
        behavior = RecoveryBehavior({"prop_trigger": [
            {"bag": 5, "surface": 0, "retry": 0, "opportunities": 100, "asset_502": 8, "asset_506": 2},
        ]}, rates={2: .25})
        weights, opportunities = behavior.prop_options(state, 0, first_aid=True)
        self.assertEqual(opportunities, 1)
        self.assertAlmostEqual(weights[0], .20)
        self.assertAlmostEqual(weights[2], .05)
        self.assertEqual(behavior.prop_options(state, 0)[1], 100)
        state.bag[state.board.labels[5]] = 2
        self.assertEqual(behavior.prop_options(state, 0, first_aid=True)[1], 100)

    def test_sequence_can_start_new_triple_with_three_free_slots(self):
        from trial_triple_sequences import visible_triples

        state = state_for([1000, 1000, 1000, 1001, 1002, 1003, 1004], (0,) * 7, ((),) * 7)
        for pos in (3, 4, 5, 6):
            state.play(pos, None)
        self.assertEqual(visible_triples(state, state.choices()), {1000: (3, {0, 1, 2})})
        state.capacity = 6
        self.assertEqual(visible_triples(state, state.choices()), {})

    def test_sequence_never_uses_fully_hidden_target(self):
        from trial_triple_sequences import visible_triples

        state = state_for([1000, 1000, 1000, 1001], (0, 0, 1 << 3, 0), ((), (), (), (2,)))
        state.play(0, None)
        state.capacity = 4
        self.assertEqual(visible_triples(state, state.choices()), {})
        state.exposed_cells[2] = 2
        self.assertEqual(visible_triples(state, state.choices()), {1000: (3, {1, 3})})

    def test_sequence_reserves_room_for_a_blockers_own_blocker(self):
        from trial_triple_sequences import visible_triples

        state = state_for([1000, 1000, 1000, 1001, 1002, 1003], (0, 0, 1 << 3, 1 << 4, 0, 0),
                          ((), (), (), (2,), (3,), ()))
        state.play(0, None)
        state.exposed_cells[2] = state.exposed_cells[3] = 2
        state.capacity = 4
        self.assertEqual(visible_triples(state, state.choices()), {})
        state.capacity = 5
        self.assertEqual(visible_triples(state, state.choices()), {1000: (4, {1, 4})})

    def test_click_observer_sees_settled_bag_without_changing_trial(self):
        state = state_for([1000] * 3, (0,) * 3, ((),) * 3)
        priorities = (_priority_tables((0,) * FEATURE_COUNT),) * 2
        behavior = Behavior({})
        expected = _rollout(state.fork(), priorities, Random(7), behavior, None)
        history = []
        actual = _rollout(state, priorities, Random(7), behavior, None,
                          on_click=lambda current, clicks: history.append((clicks, current.size)))
        self.assertEqual(actual, expected)
        self.assertEqual(history, [(1, 1), (2, 2), (3, 0)])

    def test_full_bag_observer_reports_first_and_repeat_without_affecting_rollout(self):
        state = state_for(range(1000, 1013), (0,) * 13, ((),) * 13)
        choices = (_priority_tables((0,) * FEATURE_COUNT),) * 2

        class OneRevival(Behavior):
            def revival_tiles(self, state, revives, rng, *, odds_multiplier):
                return 3 if revives == 0 else 0

        behavior = OneRevival({})
        expected = _rollout(state.fork(), choices, Random(7), behavior, None)
        events = []
        actual = _rollout(state, choices, Random(7), behavior, None,
                          on_full_bag=lambda state, revives, moved: events.append((state.size, revives, moved)))
        self.assertEqual(actual, expected)
        self.assertEqual(events, [(7, 0, 3), (7, 1, 0)])

    def test_multi_step_target_uses_only_recognizable_tiles_and_available_capacity(self):
        from visible_targets import route_moves

        labels = [1000, 1000, 1001, 1001, 1000, 1002]
        covers = (1 << 2) | (1 << 3)
        board = PlayerBoard(labels, (0, 0, 0, 0, covers, 0),
                            ((), (), (4,), (4,), (), ()),
                            ((0,) * 4,) * 4 + ((1 << 2, 1 << 3, 0, 0), (0,) * 4),
                            tuple((i, 0) for i in range(6)))
        state = State(board, (), (None,) * 6, 7)
        for pos in (0, 1, 5):
            state.play(pos, None)
        self.assertEqual(route_moves(state), {2, 3})

        state.exposed_cells[4] = 0
        self.assertEqual(route_moves(state), set())
        state.exposed_cells[4] = 2
        state.capacity = 5
        self.assertEqual(route_moves(state), set())

    def test_continuation_compares_legal_routes_to_the_last_unfinished_pattern(self):
        from visible_targets import continuation_moves

        state = state_for((1000, 1001, 1002, 1000, 1001, 1000, 1001, 1003),
                          (0,) * 8, ((),) * 8)
        for tile in (1, 2, 0):
            state.play(tile, None)
        self.assertEqual(continuation_moves(state), {3, 5})
        state.play(7, None)
        self.assertEqual(continuation_moves(state), set())

    def test_player_sampling_uses_ten_thousand_distinct_profiles_when_available(self):
        weights = [1.0] * 11058
        self.assertEqual(len(set(_sample_policy_indexes(weights, 10000, Random(23)))), 10000)
        self.assertEqual(len(set(_sample_policy_indexes(weights[:1000], 2000, Random(23)))), 1000)

    def test_segment_weights_use_player_history_without_excluding_other_profiles(self):
        profiles = [{"level_bands": {"1": 4}}, {"level_bands": {"7": 2}}, {}]
        weights = [1.0] * len(profiles)
        self.assertEqual(_level_profile_weights(profiles, weights, None), weights)
        early = _level_profile_weights(profiles, weights, 200)
        late = _level_profile_weights(profiles, weights, 2250)
        self.assertGreater(early[0], early[2])
        self.assertGreater(early[2], early[1])
        self.assertGreater(late[1], late[0])
        self.assertTrue(all(weight > 0 for weight in (*early, *late)))

    def test_individual_intervention_weights_keep_same_game_context(self):
        behavior = Behavior({
            "prop_trigger": [{"bag": 1, "surface": -1, "retry": 0, "opportunities": 10, "asset_502": 4}],
            "revive_accept": [{"retry": 0, "opportunities": 10, "uses": 4}],
        })
        state = state_for((1000, 1001, 1002), (0, 0, 0), ((), (), ()))
        state.play(0, None)
        draw = FixedDraw(.5)
        self.assertEqual(behavior.prop(state, 0, draw, odds_multiplier=2), 502)
        self.assertIsNone(behavior.prop(state, 0, draw, odds_multiplier=.5))
        self.assertTrue(behavior.revive(0, draw, odds_multiplier=2))
        self.assertFalse(behavior.revive(0, draw, odds_multiplier=.5))

    def test_post_aid_preference_changes_type_without_changing_usage_threshold(self):
        behavior = Behavior({"prop_trigger": [
            {"bag": 0, "surface": -1, "retry": 0, "opportunities": 10, "asset_502": 3, "asset_503": 2},
        ]})
        state = state_for((1000,) * 3, (0,) * 3, ((), (), ()))
        self.assertIsNone(behavior.prop(state, 0, FixedDraw(.6), asset_biases={"503": 3}))

        class LargestWeight(FixedDraw):
            def choices(self, options, *, weights):
                return (max(zip(weights, options))[1],)

        self.assertEqual(behavior.prop(state, 0, LargestWeight(.4)), 502)
        self.assertEqual(behavior.prop(state, 0, LargestWeight(.4), asset_biases={"503": 3}), 503)

    def test_revival_uses_observed_room_and_repeated_rescue_context(self):
        behavior = Behavior({"revive_accept": [{"retry": 0, "opportunities": 10, "uses": 8}],
                             "revive_context": [
                                 {"late": False, "repeated": False, "capacity": 7,
                                  "opportunities": 10, "uses": 5, "moves": {"2": 5}},
                             ]})
        state = state_for(range(1000, 1009), (0,) * 9, ((),) * 9)
        self.assertEqual(behavior.revival_tiles(state, 0, FixedDraw(.6)), 0)
        self.assertEqual(behavior.revival_tiles(state, 0, FixedDraw(.3)), 2)
        self.assertEqual(behavior.revival_tiles(state, 1, FixedDraw(.6)), 3)

    def test_contextual_first_aid_uses_matching_decision_cells_only(self):
        state = state_for((1000, 1001, 1002), (0, 0, 0), ((), (), ()))
        context = {"free": 7, "progress_band": 0, "match_possible": False,
                   "opportunities": 2000, "asset_502": 40}
        behavior = Behavior({"prop_trigger": [
            {"bag": 0, "surface": -1, "retry": 0, "opportunities": 100, "asset_502": 20},
        ]}, first_aid_trace=(context,))
        self.assertEqual(behavior.prop(state, 0, FixedDraw(.1)), 502)
        self.assertIsNone(behavior.prop(state, 0, FixedDraw(.1), first_aid=True))
        self.assertEqual(behavior.prop(state, 0, FixedDraw(.01), first_aid=True), 502)

    def test_individual_tempo_applies_to_a_complete_trial(self):
        state = state_for((1000,) * 3, (0,) * 3, ((),) * 3)
        behavior = Behavior({
            "click_intervals_ms": [
                {"bag": bag, "surface": -1, "quantiles": (1000,) * 7} for bag in range(3)
            ],
        })
        choices = (_priority_tables([0] * FEATURE_COUNT),) * 2
        result = _rollout(state, choices, Random(22), behavior, None, habits={"tempo": 2})
        self.assertTrue(result.won)
        self.assertEqual(result.seconds, 6)

    def test_expansion_adds_one_slot_once_for_both_asset_types(self):
        for asset, remaining_asset in ((708, 508), (508, 708)):
            with self.subTest(asset=asset):
                state = state_for((1000,) * 3, (0,) * 3, ((),) * 3)
                self.assertTrue(state.apply_prop(asset, Random(0)))
                self.assertEqual(state.capacity, 8)
                self.assertFalse(state.apply_prop(remaining_asset, Random(0)))
                self.assertEqual(state.capacity, 8)
        state.can_expand = False
        state.capacity = 7
        self.assertFalse(state.apply_prop(708, Random(0)))

    def test_late_expansion_preserves_the_seven_slot_opening(self):
        state = state_for((1000,) * 3, (0,) * 3, ((),) * 3)
        priorities = (_priority_tables([0] * FEATURE_COUNT),) * 2
        original_play = state.play
        capacity_at_click = []

        def click(tile, luck):
            capacity_at_click.append(state.capacity)
            original_play(tile, luck)

        with patch.object(state, "play", side_effect=click):
            trial = _rollout(state, priorities, Random(0), Behavior({}), None, expansion_at=1)
        self.assertEqual(capacity_at_click, [7, 8, 8])
        self.assertEqual(trial.costs(), (0, 1200, 0))

    def test_unlimited_expansion_counts_once_but_excludes_the_naked_rate_denominator(self):
        tiles = tuple(Tile(i, i, i * 2, 0, 0, 1000, None, (), b"") for i in range(3))
        template = LevelTemplate(b"", (), "test", 0, tiles, ())
        params = Parameters(1, 0, 100, 0)
        model = {
            "feature_version": FEATURE_VERSION,
            "player_policies": [{"coefficients": [0] * FEATURE_COUNT}],
            "unlimited_space": {"probability": 1.0, "activation_counts": [1, 1]},
        }
        config = (((100,), (100,) * 7), {}, (), None, False, 1, 7, True)
        with patch("simulation._local_config", return_value=config):
            simulate = build_engine(model)
        result = simulate(template, Entry("test", 3, params), params, 10, 7)
        self.assertEqual(result["mean_cost"], 1200)
        self.assertEqual(result["mean_unlimited_space_cost"], 1200)
        self.assertEqual(result["assisted_win_rate"], 1)
        self.assertIsNone(result["naked_win_rate"])

    def test_every_duplicate_uses_first_attempt_prop_policy(self):
        tiles = tuple(Tile(i, i, i * 2, 0, 0, 1000, None, (), b"") for i in range(3))
        template = LevelTemplate(b"", (), "test", 0, tiles, ())
        params = Parameters(1, 0, 100, 0)
        model = {
            "feature_version": FEATURE_VERSION,
            "player_policies": [{"coefficients": [0] * FEATURE_COUNT}],
            "behavior": {"prop_trigger": [
                {"bag": 0, "surface": -1, "retry": 0, "opportunities": 1, "asset_508": 1},
            ]},
        }
        config = (((100,), (100,) * 7), {}, (), None, False, 1, 7, True)
        with patch("simulation._local_config", return_value=config):
            simulate = build_engine(model)
        for duplicate in (1, 3, 10):
            with self.subTest(duplicate=duplicate):
                result = simulate(template, Entry("test", duplicate, params), params, 1, 7)
                self.assertEqual(result["mean_tool_cost"], 600)

    def test_high_pressure_plan_counts_recognizable_reveals_only(self):
        state = state_for((1000, 1000, 1003, 1001), (0, 0, 0, 4), ((), (), (3,), ()))
        state.bag.update({1000: 1, 1001: 2, 1002: 2})
        state.size = 5
        self.assertEqual(_visible_dead_ends(state, state.choices()), {2})
        state.exposed_cells[3] = 2
        self.assertEqual(_visible_dead_ends(state, state.choices()), set())

    def test_high_pressure_plan_keeps_all_options_when_none_is_recognizably_safe(self):
        state = state_for((1000, 1001), (0, 0), ((), ()))
        state.bag.update({1000: 1, 1001: 1, 1002: 2, 1003: 2})
        state.size = 6
        self.assertEqual(_visible_dead_ends(state, state.choices()), set())

    def test_click_weights_only_count_reveals_the_player_can_recognize(self):
        state = state_for((23, 24, 25), (0, 0, 1), ((2,), (), ()))
        state.bag.update({25: 2, 26: 1})
        state.size = 3
        policy = _priority_tables([0] * FEATURE_COUNT)
        route_weights = {(1, False): (1.0, 2.0, 3.0)}
        rng = Random(3)
        with patch.object(rng, "choices", return_value=[0]) as choose:
            _play_index(state, policy, rng, visible_routes=route_weights)
            self.assertEqual(choose.call_args.kwargs["weights"], [1.0, 1.0])
            state.exposed_cells[2] = 2
            _play_index(state, policy, rng, visible_routes=route_weights)
            self.assertEqual(choose.call_args.kwargs["weights"], [2.0, 1.0])

    def test_visible_route_cost_adjustment_preserves_expansion_charge(self):
        tiles = tuple(Tile(i, i, i * 2, 0, 0, 1000, None, (), b"") for i in range(3))
        template = LevelTemplate(b"", (), "test", 0, tiles, ())
        params = Parameters(1, 0, 100, 0)
        model = {
            "feature_version": FEATURE_VERSION,
            "player_policies": [{"coefficients": [0] * FEATURE_COUNT}],
            "unlimited_space": {"probability": 1.0, "activation_counts": [1, 1]},
            "visible_routes": {
                "version": 1,
                "click_weights": [{"bag_bucket": 1, "late": False, "weights": [1, 2, 3]}],
                "cost_residual": {"intercept": -500, "coefficients": {}},
            },
        }
        config = (((100,), (100,) * 7), {}, (), None, False, 1, 7, True)
        with patch("simulation._local_config", return_value=config):
            simulate = build_engine(model)
        result = simulate(template, Entry("test", 3, params), params, 10, 7)
        self.assertEqual(result["mean_cost"], 1200)
        self.assertEqual(result["mean_unlimited_space_cost"], 1200)
        model["visible_routes"]["cost_residual"]["intercept"] = 100
        with patch("simulation._local_config", return_value=config):
            simulate = build_engine(model)
        self.assertEqual(simulate(template, Entry("test", 3, params), params, 10, 7)["mean_cost"], 1300)

    def test_first_aid_depends_on_a_visible_match_and_reuses_legacy_rate_afterwards(self):
        behavior = Behavior({
            "prop_trigger": [{"bag": 6, "surface": -1, "retry": 0, "opportunities": 100, "asset_502": 10}],
        }, first_aid_context=[
            {"bag": 6, "match_possible": False, "opportunities": 250, "502": 50},
            {"bag": 6, "match_possible": True, "opportunities": 250, "502": 0},
        ])
        state = state_for((1000, 1001), (0, 0), ((), ()))
        state.size = 6
        state.bag.update({1002: 2, 1003: 2, 1004: 2})
        self.assertEqual(behavior.prop(state, 0, FixedDraw(.2), first_aid=True), 502)
        self.assertIsNone(behavior.prop(state, 0, FixedDraw(.2)))
        state.bag[1000], state.bag[1002] = 2, 0
        self.assertIsNone(behavior.prop(state, 0, FixedDraw(.05), first_aid=True))
        self.assertEqual(behavior.prop(state, 0, FixedDraw(.05)), 502)

    def test_calibration_keeps_simulated_components_and_does_not_fill_missing_time(self):
        metrics = {
            "mean_cost": 200, "mean_tool_cost": 60, "mean_revive_cost": 90,
            "mean_duration_seconds": None, "naked_win_rate": .1, "assisted_win_rate": .75,
            "high_pressure_count": 3, "failure_dead_end_progress": .5,
        }
        model = {"version": 1, "models": {
            "mean_cost": {"features": ["loss_rate"], "bounds": [[0, .2]], "coefficients": [0, 1]},
            "mean_duration_seconds": {"features": ["loss_rate"], "bounds": [[0, 1]], "coefficients": [0, 1]},
        }}
        calibrate(metrics, model, pattern_count=10, tile_count=120, tower_fraction=.2)
        self.assertAlmostEqual(metrics["mean_cost"], 266.42082745)
        self.assertEqual(metrics["simulated_mean_cost"], 200)
        self.assertEqual(metrics["mean_tool_cost"], 60)
        self.assertIsNone(metrics["mean_duration_seconds"])
        self.assertNotIn("simulated_mean_duration_seconds", metrics)
        self.assertEqual(metrics["naked_win_rate"], .1)

    def test_cost_calibration_does_not_scale_the_unlimited_expansion_fee(self):
        original = {
            "mean_cost": 200, "mean_tool_cost": 60, "mean_revive_cost": 90,
            "mean_duration_seconds": None, "naked_win_rate": .1, "assisted_win_rate": .75,
            "high_pressure_count": 3, "failure_dead_end_progress": .5,
        }
        model = {"version": 1, "models": {
            "mean_cost": {"features": ["tool_cost"], "bounds": [[0, 3]], "coefficients": [.1, .2]},
        }}
        expanded = {**original, "mean_cost": 500, "mean_tool_cost": 360, "mean_unlimited_space_cost": 300}
        for metrics in (original, expanded):
            calibrate(metrics, model, pattern_count=10, tile_count=120, tower_fraction=.2)
        self.assertAlmostEqual(expanded["mean_cost"] - original["mean_cost"], 300)

    def test_first_attempt_separates_match_time_and_excludes_clicks_after_boosters(self):
        timing = defaultdict(Counter)
        actions = [(3500, 1), (1400, 1), (400, 1), (800, 1), (750, 1),
                   (1100, 502), (4000, 507), (300, 1), (6000, 507), (400, 1)]
        collect_first_attempt_timing(timing, actions, "1201267", (10,) * 7)
        self.assertEqual(timing[(2, 1, True)], {400: 1})
        self.assertEqual(timing[(1, 1, False)], {1400: 1, 750: 1})
        self.assertNotIn((6, 1, False), timing)

    def test_first_attempt_uses_completion_timing(self):
        behavior = Behavior({
            "first_attempt_timing_ms": [
                {"bag": 5, "surface": 1, "finishes": True, "quantiles": [500] * 7},
                {"bag": 5, "surface": 1, "finishes": False, "quantiles": [2500] * 7},
            ],
        })
        self.assertEqual(behavior.seconds(5, 12, .5, finishes=True), .5)
        self.assertEqual(behavior.seconds(5, 12, .5, finishes=False), 2.5)

    def test_consumption_counts_failed_life_and_only_dashboard_resources(self):
        # A shuffle and the separate coin purchase for reviving have no
        # independent weight in the dashboard's per-resource calculation.
        failed = Trial(False, 0, None, 10, 4, 1,
                       assets=(502, 506, 508, 515), failed=True)
        self.assertEqual(failed.costs(), (200, 2100, 900))
        self.assertEqual(failed.costs(unlimited_life=True), (100, 2100, 900))
        won = Trial(True, 0, None, 10, 0, 0)
        self.assertEqual(won.costs(), (0, 0, 0))

    def test_foreground_components_replace_legacy_multiplier(self):
        behavior = Behavior({
            'foreground_time_ratio': 2,
            'foreground_overhead_ms': [
                {'phase': 'first_click', 'quantiles': [4000] * 7},
                {'phase': 'end_fail', 'quantiles': [7500] * 7},
            ],
        })
        self.assertEqual(behavior.elapsed_seconds(20, False, FixedDraw(.5)), 31)
        self.assertEqual(Behavior({'foreground_time_ratio': 2}).elapsed_seconds(20, False, FixedDraw(.5)), 40)

    def test_structure_groups_share_a_pattern_and_avoid_dealt_patterns(self):
        slots = (1000, -12, -13, 1000, -12, -13, 1000, -12, -13)
        board = SimpleNamespace(template_id="pattern_test", tiles=slots)
        catalog = SimpleNamespace(normal_tile_ids=(1000, 1001, 1002))
        self.assertEqual(_finish_labels(board, slots, catalog), [1000, 1001, 1002] * 3)
        self.assertEqual(
            _finish_labels(board, slots, SimpleNamespace(normal_tile_ids=(1000,))),
            [1000] * 9,
        )

    def test_tower_help_uses_pre_click_bag_and_swaps_hidden_identities(self):
        state = state_for(
            (1000, 1001, 1002, 1003, 1003, 1003, 1002), (0, 1, 0, 4, 0, 0, 0),
            ((1,), (), (3,), (), (), (), ()), ((0, 1), (2, 3)),
            (0, 0, 1, 1, None, None, None),
        )
        luck = OldLuck(FixedDraw(29), (200, 100, 80, 50), (10,) * 7, 100, 10, True, 1)
        self.assertTrue(luck.helps(0, 0))
        self.assertFalse(luck.helps(50, 0))
        state.play(0, luck)
        self.assertEqual(state.board.labels[:4], [1000, 1003, 1002, 1001])
        self.assertEqual(state.slot_for_identity[:4], [0, 3, 2, 1])
        self.assertEqual(state.bag_order, [0])
        self.assertIn(1, state.available)

    def test_forced_removal_cannot_reintroduce_hidden_tile(self):
        state = state_for((1000, 1001, 1000), (0, 1, 0), ((1,), (), ()))
        state._remove_from_board(1)
        self.assertEqual(state.available, {0, 2})
        state.play(0, None)
        self.assertEqual(state.available, {2})
        self.assertEqual(state.exposed_cells, [0, 0, 4])

    def test_undo_prefers_last_click_still_in_bag(self):
        state = state_for((1000, 1001, 1000), (0, 0, 0), ((), (), ()))
        for position in range(3):
            state.play(position, None)
        self.assertEqual(state.bag_order, [0, 2, 1])
        self.assertTrue(state.apply_prop(502, Random(0)))
        self.assertEqual(state.bag_order, [0, 1])
        self.assertEqual(state.stage_tops(), [2])
        self.assertEqual(state.bag[1000], 1)

    def test_unmodeled_prop_activity_does_not_increase_supported_prop_rate(self):
        behavior = Behavior({"prop_trigger": [
            {"bag": 6, "surface": 0, "retry": 0, "uses": 80, "opportunities": 100,
             "asset_503": 20, "asset_504": 60},
        ]})
        state = SimpleNamespace(size=6, available={0}, stage_tops=lambda: ())
        self.assertIsNone(behavior.prop(state, 0, FixedDraw(.55)))
        self.assertEqual(behavior.prop(state, 0, FixedDraw(.1)), 503)


if __name__ == "__main__":
    unittest.main()
