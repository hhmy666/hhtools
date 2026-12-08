import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from player_engine.scenario_inputs import Entry, Parameters
from services.consumption_calibration_service import _monotonic_ceiling_pairs, _select_monotonic_candidate_path, _prefilter_seed_candidates
from services.parameter_recommendation_service import DupParam
from services.player_consumption_estimate import PlayerConsumptionEstimator, load_player_consumption_estimator
from scripts.tests.test_difficulty import _level


class PlayerConsumptionEstimateTests(TestCase):
    def test_partial_dispatch_failure_releases_already_submitted_work(self):
        import threading
        from concurrent.futures import Future
        from unittest.mock import patch
        from services import player_rollout_workers as workers
        first, cancelled = Future(), threading.Event()
        pool = Mock()
        pool.submit.side_effect = [first, RuntimeError("pool stopped")]
        with patch.object(workers, "_POOL", pool):
            with self.assertRaisesRegex(RuntimeError, "pool stopped"):
                workers.candidate_rollouts(".", "model", (), None, None,
                                           [(1, ()), (2, ())], 300, 123, cancel_event=cancelled)
        self.assertTrue(cancelled.is_set())
        self.assertTrue(first.cancelled())

    def test_batch_keeps_source_board_and_candidate_order_when_completions_differ(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        from services import player_rollout_workers as workers
        def fake_run(directory, digest, signature, board, entry, params, trials, entropy, labels, event):
            return {"board": board, "parameter": params, "labels": labels}
        with ThreadPoolExecutor(max_workers=2) as pool, \
             patch.object(workers, "_POOL", pool), patch.object(workers, "_run_candidate", side_effect=fake_run):
            source, candidates = workers.candidate_rollouts(
                ".", "model", (), "new-board", None, [(1, (11,)), (2, (22,))], 300, 123,
                source_job=("original-board", 0, (33,)))
        self.assertEqual(source, {"board": "original-board", "parameter": 0, "labels": (33,)})
        self.assertEqual([row["parameter"] for row in candidates], [1, 2])
        self.assertTrue(all(row["board"] == "new-board" for row in candidates))

    def test_cancel_drains_running_dispatch_and_cancels_queued_dispatch_only_for_this_job(self):
        import threading
        from concurrent.futures import Future
        from services.calibration_control import CalibrationCancellation
        token, other = CalibrationCancellation(), CalibrationCancellation()
        running, queued, unrelated = Future(), Future(), Future()
        running.set_running_or_notify_cancel()
        token.track(running)
        token.track(queued)
        other.track(unrelated)
        token.cancel()
        drained = threading.Event()
        thread = threading.Thread(target=lambda: (token.drain(), drained.set()))
        thread.start()
        try:
            self.assertFalse(drained.wait(0.02))
            running.set_result(None)
            self.assertTrue(drained.wait(1))
            self.assertTrue(queued.cancelled())
            self.assertFalse(unrelated.cancelled())
        finally:
            thread.join(1)

    def test_source_and_candidates_share_the_parallel_batch(self):
        rollout = Mock(side_effect=AssertionError("Source must not run serially in the main process"))
        batch = Mock(return_value=({"player_styles": 300, "mean_cost": 1000},
                                  [{"player_styles": 300, "mean_cost": 800},
                                   {"player_styles": 300, "mean_cost": 900}]))
        estimator = PlayerConsumptionEstimator(rollout, lambda entry, config: (entry, None), Path("."), batch)
        source, candidate = SimpleNamespace(template_id="source"), SimpleNamespace(template_id="candidate")
        parameter = DupParam(12, "1", "100", 4)
        result = estimator.compare(source, candidate, ("T:1000",) * 3, parameter,
                                   [(parameter, ("S:C",) * 3)] * 2,
                                   level_index=579, level_id="level", duplicate=1,
                                   observed_cost=3000, trials=300)
        self.assertEqual([item["value"] for item in result], [2400, 2700])
        rollout.assert_not_called()
        source_board, source_params, source_labels = batch.call_args.kwargs["source_job"]
        self.assertIs(source_board, source)
        self.assertEqual(source_labels, (1000,) * 3)
        self.assertEqual(str(source_params), "12|1|100|4")
        self.assertIs(batch.call_args.args[0], candidate)

    def test_workers_use_all_cores_and_cancel_at_engine_checkpoints(self):
        import threading
        from unittest.mock import patch
        from services.calibration_control import CalibrationCancelled
        from services.player_rollout_workers import worker_count, _run_candidate
        event = threading.Event()
        with patch("services.player_rollout_workers.os.cpu_count", return_value=10):
            self.assertEqual(worker_count(), 10)
        def fake_engine(*args, **kwargs):
            kwargs['progress'](50, 1000)
            event.set()
            kwargs['progress'](100, 1000)
            self.fail("Engine continued after cancellation")
        with patch("services.player_rollout_workers.config_signature", return_value=()), \
             patch("services.player_rollout_workers._engine", return_value=fake_engine):
            with self.assertRaises(CalibrationCancelled):
                _run_candidate(".", "model", (), None, None, None, 1000, 1, (), event)

    def test_invalid_candidate_does_not_discard_other_parallel_candidates(self):
        rollout = Mock(return_value={"player_styles": 100, "mean_cost": 1000})
        batch = Mock(return_value=({"player_styles": 100, "mean_cost": 1000},
                                  [{"player_styles": 100, "mean_cost": 800},
                                   {"player_styles": 100, "mean_cost": 900}]))
        estimator = PlayerConsumptionEstimator(rollout, lambda entry, config: (entry, None), Path("."), batch)
        original = DupParam(12, "1", "100", 4)
        board = SimpleNamespace(template_id="source")
        result = estimator.compare(board, board, ("T:1000",) * 3, original,
            [(original, ("T:1000",) * 3), (original, ("A",) * 3), (original, ("S:C",) * 3)],
            level_index=579, level_id="level", duplicate=1, observed_cost=3000, trials=100)
        self.assertEqual([item["value"] if item else None for item in result], [2400, None, 2700])
        self.assertEqual(len(batch.call_args.args[2]), 2)

    def test_player_shortlist_runs_ten_distinct_seeds_and_retains_original(self):
        original = DupParam(12, "31", "100", 4)
        candidates = [
            {"parameter": DupParam(a, str(seed), "100", 4), "light_seed_distance": seed}
            for a in (10, 11) for seed in range(32)
        ]
        selected, evidence = _prefilter_seed_candidates(
            candidates, original=original, player_ab=(10, 4),
        )
        actual = [item["parameter"].seed for item in selected if item["parameter"].a == 10]
        self.assertEqual(set(actual), {str(seed) for seed in range(10)} | {"31"})
        self.assertEqual(len(actual), len(set(actual)))
        self.assertEqual(evidence["player_seed_shortlist_size"], 10)
        self.assertLessEqual(len(selected), evidence["full_simulation_upper_bound"])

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

    def test_parallel_seed_rollouts_are_identical_to_serial_engine(self):
        # Use the same frozen model, input labels, entropy and 100 players per Seed.
        import hashlib
        from player_engine.production_model import MODELS
        from services.player_rollout_workers import candidate_rollouts, config_signature
        board = _level()
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            tables = {
                "config_client_game": "Key,Value\ntower_help_game_progress_param,0|0|0\ntower_help_bag_tile_param,0|0|0|0|0|0|0\n",
                "config_client_level_fuuu_dup": "LevelFuuuDup\n",
                "config_client_tile": "TileId,IconType,Board,Icon\n1000,0,bg,a\n1001,0,bg,b\n1002,0,bg,c\n1003,0,bg,d\n",
                "config_client_level_tile": "Id,StartLevel,TileList1,TileList2\n1,0,,1000|1001|1002|1003\n",
                "config_level": "LevelId,TemplateId\n",
                "config_level_list": "LevelIndex,LevelId\n",
            }
            for name, data in tables.items():
                (config / f"{name}.csv").write_text(data)
            serial = load_player_consumption_estimator(config, parallel=False)
            entry = Entry(board.template_id, 1, None, level_index=579)
            labels = (1000, 1001, 1002, 1003) * 3
            jobs = [(Parameters(4, seed, 100, 3), labels) for seed in range(10)]
            expected = [serial.rollout(board, entry, params, 100, 164, materialized_labels=materialized)
                        for params, materialized in jobs]
            updates = []
            actual = candidate_rollouts(
                str(config), hashlib.sha256((MODELS / "online-player-model.json").read_bytes()).hexdigest(),
                config_signature(config), board, entry, jobs, 100, 164,
                progress=lambda index, done, total: updates.append((index, done, total)),
            )
            self.assertEqual(actual, expected)
            self.assertEqual({index for index, _, _ in updates}, set(range(10)))
            self.assertEqual([done for _, done, _ in updates], list(range(1, 11)))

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
