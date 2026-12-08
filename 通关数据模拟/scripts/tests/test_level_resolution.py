import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import patch
from scenario_inputs import Entry, Parameters, parse_entries, resolve_level_ids
from sim_core.online_player_simulation import FEATURE_VERSION

CONFIG = ('LevelId,TemplateId,DupPara1,DupPara3,StrategyGroupId\n'
          'stage439,ntxkd042,12|1|100|4,10|3|100|3,1003\n'
          'stage545,ntxkd042,15|2|100|4,,1004\n')


class LevelResolutionTests(unittest.TestCase):
    def test_exact_level_ids_expand_own_duplicates_and_keep_level_identity(self):
        result = resolve_level_ids(parse_entries('stage439\nstage545'), CONFIG)
        self.assertEqual([(e.level_id, e.template_id, e.duplicate, str(e.parameters)) for e in result], [
            ('stage439', 'ntxkd042', 1, '12|1|100|4'),
            ('stage439', 'ntxkd042', 3, '10|3|100|3'),
            ('stage545', 'ntxkd042', 1, '15|2|100|4')])
        self.assertEqual([e.strategy_id for e in result], [1003,1003,1004])

    def test_explicit_parameters_override_local_and_unknown_template_remains_recommendation(self):
        result = resolve_level_ids(parse_entries('stage439 8|9|100|4\nnew-template'), CONFIG)
        self.assertEqual(result[0], Entry('ntxkd042', 1, Parameters(8,9,100,4), 'stage439', strategy_id=1003))
        self.assertEqual(result[1], Entry('new-template', 1, None))

    def test_uploaded_config_is_authoritative(self):
        row = Entry('uploaded',1,Parameters(4,0,100,3),'stage439')
        self.assertEqual(resolve_level_ids([row], CONFIG), [row])

    def test_matching_level_without_parameters_has_clear_error(self):
        with self.assertRaisesRegex(ValueError, 'stageX.*副本参数'):
            resolve_level_ids(parse_entries('stageX'), 'LevelId,TemplateId,DupPara1\nstageX,abc,\n')


class SettingsTests(unittest.TestCase):
    def test_incompatible_model_is_unavailable_before_simulation(self):
        import app
        model = {'feature_version': 'older-model', 'player_policies': [{}] * 1000}
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp)
            (config / 'config_level.csv').write_text(CONFIG)
            with patch('app.player_model', return_value=model), patch('app.require_config', return_value=config):
                self.assertFalse(app.player_settings()['model_available'])
                with self.assertRaisesRegex(ValueError, '特征版本不一致'):
                    app.prepare({'paste': 'stage439'})

    def test_prepare_keeps_level_ids_and_uses_list_range_without_filtering_inputs(self):
        import app
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp)
            (config / 'config_level.csv').write_text(CONFIG)
            (config / 'config_level_list.csv').write_text(
                'LevelIndex,LevelId,LevelFuuuDup\n439,stage439,2\n545,stage545,2\n')
            (config / 'config_client_level_fuuu_dup.csv').write_text(
                'LevelFuuuDup,TowerHelpGameProgressParam,TowerHelpBagTileParam\n1,100,100\n2,80,60\n')
            with patch('app.require_config', return_value=config), \
                 patch('app.player_model', return_value={'feature_version': FEATURE_VERSION, 'player_policies': [{}] * 1000}), \
                 patch('app.default_repository', return_value=''), \
                 patch('app.read_template', return_value=SimpleNamespace(template_id='ntxkd042')):
                prepared = app.prepare({'paste': 'stage439\nstage545', 'level_range': {'start': 500, 'end': 600},
                                        'trials': 10000})
            self.assertTrue(any('10,000 局使用 1,000 个独立玩家画像' in note for note in prepared[-1]))
            entries = prepared[0]
            self.assertEqual([e.level_id for e in entries], ['stage439', 'stage439', 'stage545'])
            self.assertEqual([e.fuuu for e in entries], [1, 1, 2])
            self.assertEqual([e.level_index for e in entries], [None, None, 545])
            self.assertEqual([str(e.parameters) for e in entries], ['12|1|100|4', '10|3|100|3', '15|2|100|4'])

    def test_preview_edits_and_range_match_running_parameters(self):
        import app
        from types import SimpleNamespace

        def board_for(template, _):
            if template == "typo":
                raise ValueError("找不到模板")
            return SimpleNamespace(template_id=template)

        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp)
            (config / "config_level.csv").write_text(CONFIG)
            (config / "config_level_list.csv").write_text(
                "LevelIndex,LevelId,LevelFuuuDup\n439,stage439,2\n545,stage545,3\n")
            (config / "config_client_level_fuuu_dup.csv").write_text(
                "LevelFuuuDup,TowerHelpGameProgressParam,TowerHelpBagTileParam\n1,100,100\n2,80,60\n3,60,40\n")
            with patch("app.require_config", return_value=config), \
                 patch("app.default_repository", return_value=""), \
                 patch("app.player_model", return_value={"feature_version": FEATURE_VERSION, "player_policies": [{}] * 1000}), \
                 patch("app.read_template", side_effect=board_for):
                payload = {"paste": "stage439\ntypo", "level_range": {"start": 500}}
                initial = app.preview(payload)
                self.assertEqual([row["duplicate"] for row in initial["rows"]], [1, 3, 1])
                self.assertEqual(initial["rows"][0]["status"], "已从 config_level 读到 2 个副本")
                self.assertIn(str(config / "config_level.csv"), initial["rows"][2]["error"])
                payload["row_edits"] = {"2": {"id": "stage545", "parameters": "9|1|100|3"}}
                corrected = app.preview(payload)
                self.assertEqual([row["template_id"] for row in corrected["rows"]], ["ntxkd042"] * 3)
                self.assertEqual([(row["id"], row["profile"], row["status"]) for row in corrected["fuuu"]],
                                 [("stage439", 1, "default"), ("stage545", 3, "matched")])
                entries = app.prepare(payload)[0]
                self.assertEqual([(e.level_id, str(e.parameters)) for e in entries],
                                 [(row["level_id"], row["parameters"]) for row in corrected["rows"]])

    def test_optional_level_range_validates_before_loading_templates(self):
        from app import parse_level_range
        self.assertIsNone(parse_level_range(None))
        self.assertIsNone(parse_level_range({'start': '', 'end': None}))
        self.assertEqual(parse_level_range({'start': 300, 'end': '600'}), (300, 600))
        self.assertEqual(parse_level_range({'start': '', 'end': 600}), (1, 600))
        self.assertEqual(parse_level_range({'start': 300}), (300, 1000000))
        for invalid in ([300, 600], {'start': 600, 'end': 300}, {'start': True}, {'end': 1.5}):
            with self.assertRaises(ValueError):
                parse_level_range(invalid)

    def test_saved_paths_merge_and_survive_repository_updates(self):
        import sources
        from config_paths import discover_config
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            with patch('sources.DATA', data), patch('config_paths.SETTINGS', data / 'settings.json'):
                sources.remember_settings({'repository':'/templates', 'config_directory':str(data / 'config')})
                sources.remember_repository(Path('/other-templates'))
                saved=json.loads((data/'settings.json').read_text())
                self.assertEqual(saved['repository'], '/other-templates')
                self.assertEqual(saved['config_directory'], str(data/'config'))
                with patch.dict('os.environ', {}, clear=True):
                    self.assertEqual(discover_config(), (data/'config').resolve())
