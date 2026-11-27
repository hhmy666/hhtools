import ast
import hashlib
import json
from pathlib import Path
import unittest

from mature_cost_fit import fit_joint, residual_prediction
from robust_calibration import predict_cost, wrap_joint
import test_slot_calibration as test_samples


class RobustCalibrationTest(unittest.TestCase):
    def sample(self, template, level=400):
        row = test_samples.SlotCalibrationTest.sample(template, costs=400, target=600, level=level)
        row['models']['baseline'] = {'mean_cost': 500, 'naked_win_rate': .2}
        return row

    def test_uncovered_band_uses_fixed_prior_even_with_an_extreme_fitted_intercept(self):
        rows = [self.sample(str(i), level=1200) for i in range(80)]
        joint = fit_joint(rows, .05, 0)
        joint[2][3][0] = 1e9
        model = wrap_joint(joint, rows)
        self.assertEqual(predict_cost(self.sample('held'), model), 450)
        # Held-out target is neither read nor able to affect the prediction.
        held = self.sample('held')
        held['target_cost'] = -1e9
        self.assertEqual(predict_cost(held, model), 450)

    def test_supported_band_still_bounds_an_extreme_residual(self):
        rows = [self.sample(str(i)) for i in range(80)]
        joint = fit_joint(rows, .05, 0)
        joint[2][3][0] = 1e9
        model = wrap_joint(joint, rows)
        self.assertEqual(predict_cost(rows[0], model), 675)
        joint[2][3][0] = -1e9
        self.assertEqual(predict_cost(rows[0], model), 225)

    def test_prior_cannot_discount_already_incurred_expansion_cost(self):
        row = self.sample('held')
        row['models']['slot_budget']['mean_unlimited_space_cost'] = 380
        row['models']['baseline']['mean_cost'] = 0
        self.assertEqual(predict_cost(row, wrap_joint(None, [])), 380)

    def test_high_tower_blend_applies_only_above_3000_with_towers(self):
        for level, tower, expected in ((3000, True, 450), (3001, False, 450),
                                        (5000, False, 450), (3001, True, 475)):
            with self.subTest(level=level, tower=tower):
                row = self.sample('held', level=level)
                row['tower'] = tower
                self.assertEqual(predict_cost(row, wrap_joint(None, [])), expected)

    def test_older_weights_keep_original_high_tower_prediction(self):
        row = self.sample('held', level=4000)
        row['tower'] = True
        model = wrap_joint(None, [])
        model.pop('high_tower_baseline_blend')
        self.assertEqual(predict_cost(row, model), 450)

    def test_supported_high_tower_blends_the_bounded_calibration_output(self):
        rows = [self.sample(str(i), level=4000) for i in range(80)]
        for row in rows:
            row['tower'] = True
        joint = fit_joint(rows, .05, 0)
        model = wrap_joint(joint, rows)
        joint[2][3][0] = 1e9
        self.assertEqual(predict_cost(rows[0], model), 587.5)
        joint[2][3][0] = -1e9
        self.assertEqual(predict_cost(rows[0], model), 362.5)

    def test_high_tower_blend_preserves_the_expansion_cost_floor(self):
        row = self.sample('held', level=4000)
        row['tower'] = True
        row['models']['slot_budget']['mean_unlimited_space_cost'] = 480
        row['models']['baseline']['mean_cost'] = 0
        self.assertEqual(predict_cost(row, wrap_joint(None, [])), 480)

    def test_json_roundtrip_preserves_production_prediction(self):
        path = Path(__file__).parents[2] / 'resources/models/production-calibration.json'
        artifact = json.loads(path.read_text())
        row = self.sample('held')
        model = artifact['full']['cost']
        self.assertEqual(predict_cost(row, model), predict_cost(row, json.loads(json.dumps(model))))
        self.assertTrue(all(artifact['acceptance']['gates'].values()))
        for name, fold in artifact['family_fold'].items():
            self.assertNotIn(name, artifact['folds'][fold]['training_families'])

    def test_normal_model_entry_selects_the_production_engine(self):
        from app import player_model
        import simulation
        from unittest.mock import patch
        payload = player_model()
        self.assertEqual(payload['production_model'], 'mature-robust-20261127')
        with patch('production_model.build_production_engine', return_value='production') as factory:
            self.assertEqual(simulation.build_engine(payload), 'production')
            self.assertIs(factory.call_args.args[0], payload)

    def test_accelerated_training_matches_existing_ridge(self):
        try:
            import numpy
        except ImportError:
            self.skipTest('Optional offline NumPy training accelerator is not installed')
        from mature_cost_fit import fit_residual
        from train_production_calibration import fast_residual
        vectors = [(i, i % 3, i / 7) for i in range(80)]
        target = [20 + i * .8 for i in range(80)]
        ordinary = fit_residual(vectors, target, .08, pairs=[(0, 1)], pair_weight=.3)
        accelerated = fast_residual(vectors, target, .08, pairs=[(0, 1)], pair_weight=.3)
        for features in ((0, 0, 0), (20, 1, 20 / 7), (200, -10, 300)):
            self.assertAlmostEqual(residual_prediction(features, ordinary),
                                   residual_prediction(features, accelerated), places=8)

    def test_original_action_engine_is_identical_except_for_entry_routing(self):
        root = Path(__file__).parents[2]
        artifact = json.loads((root / 'resources/models/production-calibration.json').read_text())
        for filename, expected in artifact['frozen_engine'].items():
            path = root / 'scripts' / filename
            raw = path.read_bytes()
            if filename == 'simulation.py':
                source = raw.decode()
                tree = ast.parse(source)
                factory = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'build_engine')
                route = factory.body[0]
                self.assertIsInstance(route, ast.If)
                self.assertIn('production_model', ast.unparse(route.test))
                lines = source.splitlines(keepends=True)
                raw = ''.join(lines[:route.lineno - 1] + lines[route.end_lineno:]).encode()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), expected, filename)


if __name__ == '__main__':
    unittest.main()
