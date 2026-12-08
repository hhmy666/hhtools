from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services.consumption_calibration_service import preview_consumption_levels
from services.profile_service import Profile
from tests.test_parameter_recommendation_service import _write_table
from tests.test_consumption_calibration_service import HEADER, _history


class CalibrationLevelPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.csv = self.root / "csv"
        self.csv.mkdir()
        self.profile = Profile("p", "test", None, None, str(self.root / "out"), str(self.root))
        self.manifest = {"source_template_id": "noTzm0069v2plus1", "output_template_id": "aipuzzlenoTzm0069v2plus1s5", "signature": "s5", "source_tile_counts": {"A": 90, "B": 30}, "replacements": []}
        self.header = ["LevelId", "TemplateId", *[f"DupPara{i}" for i in range(1, 11)], "randomSeed_groupID"]
        self.configs = [
            ["level454", "zm0069v2plus1", *["12|1|100|6"] * 10, ""],
            ["level545", "zm0069v2plus1", *["10|2|100|5"] * 10, "0"],
            ["outside", "zm0069v2plus1", *["15|1|100|6"] * 10, ""],
            ["rs", "zm0069v2plus1", *["15|1|100|6"] * 10, "136"],
            ["processed1", "noTzm0069v2plus1", *["5|1|100|3"] * 10, ""],
            ["processed2", "noTzm0069v2plus1", *["6|2|100|3"] * 10, ""],
        ]
        _write_table(self.csv / "config_level.csv", self.header, self.configs)
        _write_table(self.csv / "config_level_list.csv", ["LevelIndex", "LevelId"], [["454", "level454"], ["545", "level545"], ["900", "outside"], ["500", "rs"], ["410", "processed1"], ["420", "processed2"]])

    def history(self, *, conflict=False, no_id=False):
        data = [["zm0069v2plus1", "all_para" if name != "level545" else "9|3|100|4", index, "", "", 100, consumption, position, "" if no_id else name]
                for name, position, consumption in [("level454", 454, 600), ("level545", 545, 900), ("outside", 900, 2000), ("rs", 500, 3000)] for index in range(1, 11)]
        if conflict:
            data += [["zm0069v2plus1", parameter, 1, "", "", 50, target, 454, "level454"] for parameter, target in [("11|1|100|4", 500), ("13|1|100|4", 800)]]
        return _history(data, header=[*HEADER, "level_index", "level_id"])

    def preview(self, **kwargs):
        return preview_consumption_levels(self.profile, [self.manifest], config_set_id="csv", level_start=400, level_end=600, history_data=self.history(), **kwargs)

    def test_exact_level_range_isolates_targets_and_ignores_processed_configs(self):
        result = self.preview()
        self.assertEqual([row["level_id"] for row in result["items"]], ["level454", "level545"])
        first, second = result["items"]
        self.assertEqual(first["online_template_id"], "zm0069v2plus1")
        self.assertEqual(first["positions"], [454])
        self.assertEqual(second["positions"], [545])
        self.assertEqual(first["duplicates"][0], {"duplicate_index": 1, "parameter": "12|1|100|6", "parameter_source": "config_level", "target": 600})
        self.assertEqual(second["duplicates"][0]["parameter"], "9|3|100|4")
        self.assertEqual(second["duplicates"][0]["parameter_source"], "CSV")
        self.assertEqual(second["duplicates"][0]["target"], 900)
        self.assertEqual(result["skipped_items"][0]["history_level_id"], "rs")

    def test_identical_parameters_at_two_levels_still_keep_distinct_positions(self):
        self.configs[1][2:12] = self.configs[0][2:12]
        _write_table(self.csv / "config_level.csv", self.header, self.configs)
        result = self.preview()
        self.assertEqual([(row["level_id"], row["positions"]) for row in result["items"]], [("level454", [454]), ("level545", [545])])

    def test_conflict_requires_selection_and_uses_only_selected_parameter_target(self):
        kwargs = dict(config_set_id="csv", level_start=400, level_end=600, history_data=self.history(conflict=True))
        result = preview_consumption_levels(self.profile, [self.manifest], **kwargs)
        conflict, = result["conflicts"]
        selected = preview_consumption_levels(self.profile, [self.manifest], **kwargs, history_parameter_choices={conflict["key"]: "13|1|100|4"})
        first = selected["items"][0]["duplicates"][0]
        self.assertFalse(selected["conflicts"])
        self.assertEqual(first["parameter"], "13|1|100|4")
        self.assertEqual(first["target"], 800)
        self.assertEqual(first["parameter_source"], "CSV")

    def test_random_choice_is_recorded_and_reusable(self):
        kwargs = dict(config_set_id="csv", level_start=400, level_end=600, history_data=self.history(conflict=True))
        key = json.dumps(["level454", 1], separators=(",", ":"))
        with patch("services.consumption_calibration_service.secrets.choice", return_value="11|1|100|4") as choice:
            selected = preview_consumption_levels(self.profile, [self.manifest], **kwargs, history_parameter_choices={key: "random"})
            again = preview_consumption_levels(self.profile, [self.manifest], **kwargs, history_parameter_choices=selected["parameter_choices"])
        self.assertEqual(choice.call_count, 1)
        self.assertEqual(selected["items"], again["items"])
        self.assertEqual(selected["items"][0]["duplicates"][0]["target"], 500)

    def test_csv_without_level_ids_cannot_merge_multiple_online_levels(self):
        result = preview_consumption_levels(self.profile, [self.manifest], config_set_id="csv", level_start=400, level_end=600, history_data=self.history(no_id=True))
        self.assertFalse(result["items"])
        self.assertTrue(result["skipped_items"])

    def test_exact_level_id_is_primary_even_if_csv_uses_an_old_template_name(self):
        history = self.history().replace(b"zm0069v2plus1", b"old_template_name")
        result = preview_consumption_levels(
            self.profile, [self.manifest], config_set_id="csv", level_start=400,
            level_end=600, history_data=history,
        )
        self.assertEqual([row["level_id"] for row in result["items"]], ["level454", "level545"])
        self.assertEqual(result["items"][1]["duplicates"][0]["parameter"], "9|3|100|4")
