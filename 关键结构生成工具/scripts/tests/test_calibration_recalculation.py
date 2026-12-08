from __future__ import annotations

import unittest
import copy
import base64
import tempfile
from contextlib import ExitStack
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import patch

from puzzle_core.errors import InputValidationError
from services.calibration_recalculation import fresh_seed_values, manual_search_upper, used_seeds_by_duplicate
from services.parameter_recommendation_service import parse_dup_param
from services.profile_service import Profile
from services.profile_service import ProfileService
from app import AppState
from services import consumption_calibration_service as service
from scripts.tests.test_consumption_calibration_service import _history, HEADER
from scripts.tests.test_difficulty import _level


class RecalculationTests(unittest.TestCase):
    def test_explicit_cap_can_exceed_deducted_cap(self):
        upper = manual_search_upper(parse_dup_param("12|0|100|4"), parse_dup_param("4|0|100|4"), 11)
        self.assertEqual(upper.render(), "11|0|100|4")
        with self.assertRaises(InputValidationError):
            manual_search_upper(parse_dup_param("12|0|100|4"), parse_dup_param("4|0|100|4"), 13)

    def test_recalculation_preserves_b_floor_and_lucky(self):
        self.assertEqual(manual_search_upper(parse_dup_param("6|2|80|8"), parse_dup_param("4|2|80|3"), 7).render(), "6|2|80|7")
        with self.assertRaises(InputValidationError):
            manual_search_upper(parse_dup_param("6|2|80|8"), parse_dup_param("4|2|80|3"), 3)

    def test_raising_max_does_not_undo_the_other_components_deduction(self):
        self.assertEqual(manual_search_upper(
            parse_dup_param("12|0|100|6"), parse_dup_param("4|0|100|3"), 11,
            automatic_upper=parse_dup_param("10|0|100|4")).render(), "11|0|100|4")
        self.assertEqual(manual_search_upper(
            parse_dup_param("6|0|100|8"), parse_dup_param("4|0|100|3"), 7,
            automatic_upper=parse_dup_param("4|0|100|6")).render(), "4|0|100|7")

    def test_seed_history_is_cumulative_and_duplicate_specific(self):
        row = {"duplicates": [
            {"duplicate_index": 1, "search_evidence": {"player_seed_history": ["0", "1"], "player_simulated_seeds": ["2"], "player_attempted_seeds": ["3"]}},
            {"duplicate_index": 2, "search_evidence": {"player_simulated_seeds": ["9"]}},
        ]}
        used = used_seeds_by_duplicate(row, {"1": ["4"]})
        self.assertEqual(used["1"], ["0", "1", "2", "3", "4"])
        self.assertEqual(used["2"], ["9"])
        self.assertEqual(fresh_seed_values(used["1"], duplicate_index=1), list(map(str, range(5, 32))))

    def test_exhaustion_never_reuses_old_seeds(self):
        self.assertEqual(fresh_seed_values(list(map(str, range(31))), duplicate_index=4), ["31"])
        with self.assertRaisesRegex(InputValidationError, "已保留原结果"):
            fresh_seed_values(list(map(str, range(32))), duplicate_index=4)


class RecalculationFlowTests(unittest.TestCase):
    def setUp(self):
        self.level = _level()
        self.manifest = {"source_template_id": "source", "output_template_id": "output",
                         "source_sha256": self.level.sha256, "replacements": []}
        self.rollouts = []
        self.history = _history([["source", "12|0|100|4", index, "1003", "", 100, 500, 365, "level365"]
                                 for index in range(1, 11)], header=[*HEADER, "level_index", "level_id"])

    def run_calibration(self, **kwargs):
        def compare(_estimator, _source, _new, _labels, _original, candidates, **options):
            self.rollouts.append((options["duplicate"], [parameter for parameter, _ in candidates]))
            future = Future()
            future.set_result([{"value": 500 + int(parameter.seed), "method": "player_rollout"} for parameter, _ in candidates])
            return future
        baseline = {"rows": [{"status": "ready", "source_template_id": "source", "output_template_id": "output",
                              "level_ids": ["level365"], "online_positions": [365], "before_dup": ["12|0|100|4"] * 10,
                              "recommended_dup": ["8|0|100|4"] * 10}]}
        patches = {
            "build_parameter_recommendations": {"return_value": baseline},
            "load_template_id": {"return_value": SimpleNamespace(level=self.level)},
            "manifest_replacement_type_counts": {"return_value": (2, 0)},
            "_legacy_seed_config_context": {"return_value": ({"config_directory": "/tmp/config", "source_paths": []}, None)},
            "_strategy_group_config": {"return_value": {"status": "available", "rules": ["0|0|0"] * 10, "warnings": [], "source_paths": []}},
            "_whole_board_labels": {"return_value": (tuple("A" for _ in self.level.tiles), {"mode": "legacy"})},
            "_load_structure_correction_model": {"return_value": None},
            "compare_duplicate_difficulty_pair": {"return_value": {"source": {}, "difficulty_distance": {"primary_distance": 0}, "legacy_score_difference": 0, "evidence": {}}},
            "load_player_consumption_estimator": {"return_value": object()},
            "submit_comparison": {"side_effect": compare},
        }
        with ExitStack() as stack:
            for name, options in patches.items():
                stack.enter_context(patch.object(service, name, **options))
            return service.calibrate_consumption_parameters(
                Profile("p", "test", None, None, "/tmp/out", "/tmp/config"), [self.manifest],
                config_set_id="csv", history_data=self.history, history_filename="history.csv",
                first_duplicate_structure_deduction_count=2, optimize_all_duplicate_seeds=True, **kwargs,
            )["rows"][0]

    def rerun(self, previous, **kwargs):
        return self.run_calibration(focus_output_template_id="output", focus_history_level_id="level365",
                                    previous_calibration_row=previous, **kwargs)

    def test_whole_level_can_raise_cap_and_uses_fresh_seeds_in_every_duplicate(self):
        original = self.run_calibration()
        initial = copy.deepcopy(original)
        self.rollouts.clear()
        updated = self.rerun(original, first_duplicate_max=11)
        self.assertEqual(len(self.rollouts), 10)
        self.assertTrue(all(parameter.a == 11 for parameter in self.rollouts[0][1]))
        for before, after in zip(original["duplicates"], updated["duplicates"], strict=True):
            old = set(before["search_evidence"]["player_simulated_seeds"])
            new = set(after["search_evidence"]["player_simulated_seeds"])
            self.assertGreaterEqual(len(new), 10)
            self.assertFalse(old & new)
            self.assertIn(after["recommended_dup"].split("|")[1], new)
            self.assertTrue(old | new <= set(after["search_evidence"]["player_seed_history"]))
        self.assertEqual(original, initial)
        self.assertEqual(updated["first_duplicate_adjustment"]["upper_bound"], 12)

    def test_single_duplicate_leaves_other_nine_exactly_unchanged(self):
        previous = self.run_calibration()
        self.rollouts.clear()
        updated = self.rerun(previous, focus_duplicate_index=4, duplicate_max=11)
        self.assertEqual([index for index, _ in self.rollouts], [4])
        self.assertEqual(updated["duplicates"][3]["recalculation_bounds"]["requested_max"], 11)
        for index in range(10):
            if index != 3:
                self.assertEqual(updated["duplicates"][index], previous["duplicates"][index])

    def test_multiple_reruns_consume_the_remaining_seeds_then_preserve_result(self):
        row = self.run_calibration()
        for _ in range(3):
            row = self.rerun(row, focus_duplicate_index=1, duplicate_max=11)
        self.assertEqual(len(row["duplicates"][0]["search_evidence"]["player_seed_history"]), 32)
        self.assertLess(len(row["duplicates"][0]["search_evidence"]["player_simulated_seeds"]), 10)
        self.rollouts.clear()
        with self.assertRaisesRegex(InputValidationError, "Seed 0–31 已全部"):
            self.rerun(row, focus_duplicate_index=1, duplicate_max=11)
        self.assertFalse(self.rollouts)


class RecalculationApiTests(unittest.TestCase):
    def test_rerun_uses_bound_row_and_remembers_cancelled_dispatches(self):
        with tempfile.TemporaryDirectory() as temporary:
            from pathlib import Path
            profiles = ProfileService(Path(temporary) / "settings.json")
            profile = profiles.initialize(Path(temporary) / "tool")
            state = AppState(profiles)
            state.parameter_selections["selection"] = {"manifests": [{"output_template_id": "output"}]}
            original = {"output_template_id": "output", "history_level_id": "level365", "duplicates": [
                {"duplicate_index": index, "search_evidence": {"player_simulated_seeds": ["0"]}}
                for index in range(1, 11)]}
            bound = state._bind_calibration_context(profile, {
                "config_set_id": "csv", "selection_id": "selection", "rows": [original]})
            # A cancelled attempt may never produce a complete result row.
            state._calibration_seed_recorder("selection")("output", "level365", 3, ["1", "2"])
            payload = {"selection_id": "selection", "config_set_id": "csv", "history_file": {
                "name": "history.csv", "data_base64": base64.b64encode(b"history").decode()},
                "focus_output_template_id": "output", "focus_history_level_id": "level365",
                "recalculation_context_id": bound["rows"][0]["calibration_context_id"],
                "focus_duplicate_index": 3, "duplicate_max": 11}
            _, _, kwargs, _ = state._prepare_consumption_calibration(payload)
            self.assertEqual(kwargs["previous_calibration_row"], original)
            self.assertEqual(kwargs["focus_duplicate_index"], 3)
            self.assertEqual(kwargs["duplicate_max"], 11)
            self.assertEqual(kwargs["used_seed_history"]["3"], ["1", "2"])
            self.assertFalse(kwargs["used_seed_history"]["2"])
            self.assertNotIn("rows", bound["calibration_context"])
            with self.assertRaisesRegex(InputValidationError, "另一项重算"):
                state._calibration_seed_recorder("selection", exclude_used=True)("output", "level365", 3, ["2", "3"])
            self.assertNotIn("3", state.calibration_seed_usage[("selection", "output", "level365", 3)])
            with self.assertRaisesRegex(InputValidationError, "没有这个关卡"):
                state._prepare_consumption_calibration({**payload, "focus_history_level_id": "other365"})
            with self.assertRaisesRegex(InputValidationError, "来源或配置环境"):
                state._prepare_consumption_calibration({**payload, "recalculation_context_id": "missing"})
