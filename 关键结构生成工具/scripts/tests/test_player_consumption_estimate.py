import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from player_engine.scenario_inputs import Entry, Parameters
from services.consumption_calibration_service import _monotonic_ceiling_pairs, _select_monotonic_candidate_path
from services.parameter_recommendation_service import DupParam
from services.player_consumption_estimate import PlayerConsumptionEstimator, load_player_consumption_estimator
from scripts.tests.test_difficulty import _level


class PlayerConsumptionEstimateTests(TestCase):
    def test_pairs_seeds_with_same_players_and_reuses_source_rollout(self):
        rollout = Mock(side_effect=[
            {"player_styles": 100, "mean_cost": 1000},
            {"player_styles": 100, "mean_cost": 800},
            {"player_styles": 100, "mean_cost": 900},
        ])
        estimator = PlayerConsumptionEstimator(
            rollout, lambda entry, config: (entry, None), Path("."),
        )
        original = DupParam(12, "1", "100", 4)
        board = SimpleNamespace(template_id="nthr0062")
        estimates = estimator.compare(
            board, board, ("T:1000",) * 3, original,
            [(DupParam(8, seed, "100", 4), ("S:C",) * 3) for seed in ("5", "6")],
            level_index=579, level_id="list579r1v3nthr0062", duplicate=1,
            observed_cost=3000, trials=100,
        )
        self.assertEqual([result["value"] for result in estimates], [2400, 2700])
        self.assertEqual(estimates[0]["player_rollout"]["player_styles"], 100)
        source, first, second = rollout.call_args_list
        self.assertEqual(source.args[3:5], first.args[3:5])
        self.assertEqual(source.args[3:5], second.args[3:5])
        self.assertEqual(source.kwargs["materialized_labels"], (1000,) * 3)
        self.assertEqual(first.kwargs["materialized_labels"], (-12,) * 3)
        self.assertEqual(str(first.args[2]), "8|5|100|4")

    def test_large_runs_report_actual_distinct_styles(self):
        rollout = Mock(return_value={"player_styles": 3584, "mean_cost": 1000})
        estimator = PlayerConsumptionEstimator(
            rollout, lambda entry, config: (entry, None), Path("."),
        )
        parameter = DupParam(12, "1", "100", 4)
        board = SimpleNamespace(template_id="nthr0062")
        estimate, = estimator.compare(
            board, board, ("T:1000",) * 3, parameter, [(parameter, ("T:1000",) * 3)],
            level_index=579, level_id=None, duplicate=1, observed_cost=3000, trials=10_000,
        )
        self.assertEqual(estimate["player_rollout"]["player_styles"], 3584)
        self.assertEqual(estimate["player_rollout"]["trials_per_board"], 10_000)

    def test_bundled_engine_runs_the_frozen_calibration(self):
        board = _level()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            for name, data in {
                "config_client_game": (
                    "Key,Value\ntower_help_game_progress_param,0|0|0\n"
                    "tower_help_bag_tile_param,0|0|0|0|0|0|0\n"
                ),
                "config_client_level_fuuu_dup": "LevelFuuuDup\n",
                "config_client_tile": (
                    "TileId,IconType,Board,Icon\n1000,0,bg,a\n1001,0,bg,b\n"
                    "1002,0,bg,c\n1003,0,bg,d\n"
                ),
                "config_client_level_tile": "Id,StartLevel,TileList1,TileList2\n1,0,,1000|1001|1002|1003\n",
                "config_level": "LevelId,TemplateId\n",
                "config_level_list": "LevelIndex,LevelId\n",
            }.items():
                (config / f"{name}.csv").write_text(data, encoding="utf-8")
            estimator = load_player_consumption_estimator(config)
            result = estimator.rollout(
                board, Entry(board.template_id, 1, None, level_index=579),
                Parameters(4, 1, 100, 3), 100, 164,
                materialized_labels=(1000, 1001, 1002, 1003) * 3,
            )
        self.assertEqual(result["player_styles"], 100)
        self.assertIsNotNone(result["production_model"])
        self.assertGreaterEqual(result["mean_cost"], 0)

    def test_sampled_cost_ranks_seeds_before_the_joint_choice(self):
        original = DupParam(12, "1", "100", 4)
        candidates = []
        for seed, value, evidence in (
            ("1", 3000, {"structure_correction": {"applied": True}}),
            ("5", 3700, {"estimate_mode": "player_rollout"}),
            ("6", 3200, {"estimate_mode": "player_rollout"}),
        ):
            candidates.append({
                "parameter": DupParam(10, seed, "100", 4),
                "original": original,
                "simulation_score": 0.0,
                "consumption_prediction": {"value": value, "target": 3000, **evidence},
                "player_rollout_available": True,
            })
        self.assertEqual(_select_monotonic_candidate_path([candidates]), [2])
        self.assertEqual(
            _monotonic_ceiling_pairs([original, DupParam(11, "1", "100", 3)], first_cap=10),
            [(10, 4), (10, 3)],
        )
