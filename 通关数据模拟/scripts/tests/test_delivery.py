"""Contract tests for the published estimator, search and replay boundary."""
import json
import tempfile
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from unittest.mock import patch

import app
import forecast_run as forecast
from fuuu import enrich
from parameters import int_field
from replay_check import replay_board
from scenario_inputs import Entry, parse_entries
from test_simulation import state_for


class SpecialTileTest(unittest.TestCase):
    def setUp(self):
        self.board = state_for([1001]*6 + [1009]*3, [0]*9, [()]*9)
        self.board.level_index = 661
        self.board.deal_seed = 1
        self.board.coin_rule = (30, (10,), 10, (1001, 1009, 1302))
        self.observed = "2#1:1_9000|3#1:2_9000|1#1:3_9000|1#1:4_1001"

    def test_exact_coin_prefix(self):
        state, error = replay_board(self.board, self.observed)
        self.assertIsNone(error)
        self.assertEqual(state.board.labels, [9000]*3+[1001]*3+[1009]*3)
        self.assertEqual(self.board.board.labels[0], 1001)

    def test_missing_coin_or_wrong_identity_stays_conflict(self):
        for replay in (self.observed.replace("3#1:2_9000|",""),
                       self.observed.replace("3_9000","5_9000"),
                       self.observed + "|1#1:5_1200"):
            self.assertEqual(replay_board(self.board, replay)[1], "partial_deal_conflict")

    def test_no_coin_policy_cannot_repair(self):
        self.board.coin_rule = None
        self.assertEqual(replay_board(self.board, self.observed)[1], "partial_deal_conflict")

    def test_other_coin_quota_rejected(self):
        self.board.coin_rule = (30, (20,), 10, (1001,))
        self.assertEqual(replay_board(self.board, self.observed)[1], "partial_deal_conflict")


class DeliveryTest(unittest.TestCase):
    def test_reference_counts_and_mae(self):
        root = Path(__file__).parents[2]
        groups = json.loads((root/'resources/models/forecast-reference.json').read_bytes())['groups']
        self.assertEqual(sum(n for n, _ in groups.values()), 191)
        for key, (count, mae) in groups.items():
            duplicate, tower, band = map(int, key.split('/'))
            ref = forecast.reference(duplicate, bool(tower), [300,661,4000][band])
            self.assertEqual(ref['count'], count)
            self.assertEqual(ref['mae'], mae if count >= 10 else None)
        self.assertIsNone(forecast.reference(1,True,10000))

    def test_search_rank_is_not_presented_as_prediction(self):
        rows = [(501,dict(mean_cost=690,parameters='10|1|100|4')),
                (551,dict(mean_cost=490,parameters='11|1|100|4'))]
        r = forecast.select(rows, 'mean_cost', 500)
        self.assertEqual(r['mean_cost'],690)
        self.assertEqual(r['target_delta'],190)
        self.assertEqual(r['alternatives'][0]['target_delta'],-10)
        self.assertEqual(r['nearest_parameters'],rows[1][1]['parameters'])
        self.assertFalse(r['outside_reviewed_range'])
        self.assertTrue(forecast.select(rows,'mean_cost',100)['outside_reviewed_range'])

    def test_no_estimate_not_zero(self):
        with self.assertRaises(ValueError):
            forecast.select([(2,{'naked_win_rate':None})],'naked_win_rate',0)

    def test_explicit_sampling_is_batch_index_independent(self):
        for seed in [0,2**63-1]:
            self.assertEqual(forecast.sample_seed(seed,177,True,True),forecast.sample_seed(seed,0,False,True))
            self.assertNotEqual(forecast.sample_seed(seed,0,True,False),forecast.sample_seed(seed,0,False,False))
            self.assertEqual(int_field(str(seed),'seed',0,2**63-1),seed)

    def test_pause_cancel_wakes_worker(self):
        signal = forecast.Control()
        signal.ready.clear()
        signal.cancel()
        self.assertTrue(signal.ready.is_set())
        with self.assertRaises(CancelledError):
            signal.check()

    def test_csv_invalid_strategy_cannot_turn_into_normal_seed(self):
        with self.assertRaises(ValueError):
            parse_entries("TemplateId,DupPara1,randomSeed_groupID\nfoo,1|2|3|4,bad")

    def test_explicit_unreleased_position_and_version_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = Path(tmp)
            (c/'config_level.csv').write_text('LevelId,TemplateId\nknown,board\n')
            (c/'config_level_list.csv').write_text('LevelIndex,LevelId,LevelFuuuDup\n382,known,2\n')
            (c/'config_client_level_fuuu_dup.csv').write_text('LevelFuuuDup,TowerHelpGameProgressParam,TowerHelpBagTileParam\n1,100,100\n2,90,90\n')
            with patch('app.require_config',return_value=c):
                request = dict(scenarios=[dict(template_id='new',level_index=382,duplicate=3)])
                records,_,_,_,snapshot = app._load_import(request)
                entry = records[0][0]
                self.assertEqual(enrich(entry,c)[0].fuuu,2)
                self.assertEqual(entry.duplicate,3)
                with self.assertRaises(ValueError):
                    app._load_import(dict(request,paste='known'))
                (c/'config_level.csv').write_text('LevelId,TemplateId\nknown,board2\n')
                with self.assertRaisesRegex(ValueError,'变化'):
                    app._load_import(dict(request,expected_snapshot=snapshot))

    def test_structured_invalid_inputs(self):
        with patch('app.require_config',return_value=Path('.')):
            for item in [dict(duplicate=0),dict(level_index=-5),dict(fuuu_profile=5),
                         dict(parameters="1|2|3"),dict(seed_group=False),dict(level_id=12)]:
                with self.assertRaises(ValueError):
                    app._load_import(dict(scenarios=[dict(template_id="test",**item)]))

    def test_cancel_behind_paused_job_releases_queue(self):
        ctrl = forecast.Control()
        with patch.dict(app.CONTROLS, {"waiting": ctrl}), patch.dict(app.WAITING, {"waiting": object()}), \
                patch.dict(app.JOBS, {"waiting": {"status": "paused"}}), patch("app._serve_job") as serve:
            with app.LOCK:
                app._cancel_locked("waiting")
            self.assertNotIn("waiting", app.WAITING)
            self.assertNotIn("waiting", app.CONTROLS)
            self.assertEqual(app.JOBS["waiting"]["status"], "cancelled")
            app._dequeue("waiting")
            serve.assert_not_called()

    def test_new_release_requires_restart(self):
        with patch("app.LOADED_RELEASE", b"earlier"):
            with self.assertRaisesRegex(ValueError, "重启"):
                app.player_model()
