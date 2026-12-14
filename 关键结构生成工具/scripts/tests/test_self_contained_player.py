"""Model and developer scripts must work when this directory is shared alone."""
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace as Record
import unittest
from unittest.mock import patch

import app

SCRIPTS = Path(__file__).resolve().parents[1]


class StandalonePlayerTests(unittest.TestCase):
    def test_candidate_uses_local_model_and_keeps_user_override(self):
        level = Record(tower_member_indices=(), tiles=())
        item = Record(source=Record(level=level), candidates=[
            Record(candidate=Record(candidate_id="a", replacements=[]))])
        with tempfile.TemporaryDirectory() as tmp:
            state = Record(
                lock=threading.Lock(), player_preview_lock=threading.Lock(), player_previews={},
                profile_service=Record(settings_path=Path(tmp) / "settings.json"),
                get_job=lambda _: Record(result=Record(items=[item])),
            )
            model = SCRIPTS / "player_engine" / "models" / "online-player-model.json"
            prediction = Record(win_rate=0.25, player_count=1200, scenario_count=10)
            with (patch.object(app, "load_player_model", wraps=app.load_player_model) as load,
                  patch.object(app, "rewrite_template"), patch.object(app, "parse_level_bytes"),
                  patch.object(app, "predict_player_candidate", return_value=prediction)):
                result = app.AppState.job_player_estimate(state, "job", "a")
                self.assertEqual(result["naked_pass_probability"], 0.25)
                load.assert_called_once_with(model)
                override = Path(tmp) / model.name
                override.write_bytes(model.read_bytes())
                app.AppState.job_player_estimate(state, "job", "a")
                load.assert_called_with(override)

    def test_offline_entrypoints_without_pythonpath_or_site_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("benchmark_player_consumption", "calibrate_online_player_replay",
                         "train_online_player_styles"):
                with self.subTest(script=name):
                    subprocess.run([sys.executable, "-ESB", str(SCRIPTS / "tools" / (name + ".py")),
                                    "--help"], cwd=tmp, stdout=subprocess.DEVNULL, check=True)

    def test_offline_reader_uses_own_template_parser(self):
        from tools.training_replay import ReplayRestorer, parse_replay
        from puzzle_core.template_reader import parse_level_file
        reader = ReplayRestorer(None, Path("."), 0)
        self.assertIs(reader.parse_level_file, parse_level_file)
        self.assertEqual(parse_replay("120#1:7|40#1:9")[1]["tile_nums"], [9])
