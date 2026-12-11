from collections import Counter
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import engine
import normal_layout


def ring_params(area, symmetry='center', total=24, layers=4):
    return dict(a=total, b=0, layers=layers, towerCount=0, towerTiles=0,
                normalStyle='ring', symmetry=symmetry, baseArea=area)


class RingBaseTests(unittest.TestCase):
    def test_ratio_range_filters_tower_budgets_before_drawing_a_center_ring(self):
        params=dict(a=48,b=0,layers=4,towerCount=2,towerRatioRange=[10,40],
                    towerRegions=['left','right'],normalStyle='ring',symmetry='center',baseArea=24)
        self.assertEqual(engine.preflight('C',None,params),[])
        drawn={engine._plan('C',None,params,random.Random(seed))[4] for seed in range(120)}
        self.assertEqual(drawn,set(range(6,19,2)))
        for seed in range(5):
            board=engine.generate('C',None,params,seed)
            self.assertEqual(engine.validate_candidate('C',board,params=params),[])
        self.assertIn('偶数张非塔牌',engine.preflight('C',None,dict(params,towerRatioRange=[14,15]))[0])

    def test_increasing_ring_budget_on_both_sides_of_preflight_cutoff(self):
        for upper in (127,128,4000):
            params=dict(a=30,b=0,layers=4,towerCount=1,normalStyle='ring',baseArea=40,
                        layerTrend='increase',rules={'towerTiles':{'mode':'range','min':0,'max':upper}})
            self.assertIn('至少需要 40 张非塔牌，当前最多 26 张', ' '.join(engine.preflight('C',None,params)),upper)
            valid=dict(params,baseArea=24)
            self.assertEqual(engine.preflight('C',None,valid),[])
            board=engine.generate('C',None,valid,0)
            self.assertEqual(engine.validate_candidate('C',board,params=valid),[])
        del params['layers']
        params['rules']['layers']={'mode':'range','min':2,'max':6}
        self.assertEqual(engine.preflight('C',None,params),[])
        params.update(layers=4,baseArea=16,layerTrend='decrease')
        # A large draw can exceed this base's capacity while a smaller draw fits.
        del params['a']
        params['rules']['a']={'mode':'range','min':18,'max':99}
        self.assertEqual(engine.preflight('C',None,params),[])

    def test_percentage_caps_ordinary_budget_across_wide_tower_tile_ranges(self):
        for upper in (127,128,4000):
            params=dict(a=60,b=0,towerRatio=60,layers=4,baseArea=40,normalStyle='ring',
                        layerTrend='increase',rules={'towerTiles':{'mode':'random','min':0,'max':upper}})
            self.assertIn('当前最多 24 张',' '.join(engine.preflight('C',None,params)))
            with self.assertRaisesRegex(ValueError,'当前最多 24 张'):
                engine.generate('C',None,params,0)
            valid=dict(params,baseArea=24)
            self.assertEqual(engine.preflight('C',None,valid),[])
            board=engine.generate('C',None,valid,0)
            self.assertEqual(engine.validate_candidate('C',board,params=valid),[])
            self.assertEqual(engine.metrics(board)['towerTiles'],36)
        del params['towerRatio']
        params['rules']['towerRatio']={'mode':'random','min':30,'max':60}
        self.assertEqual(engine.preflight('C',None,params),[])

    def test_automatic_center_ring_base_rejects_only_all_odd_budgets(self):
        for upper in (127,128,4000):
            params=dict(a=27,b=0,towerCount=0,layers=4,normalStyle='ring',symmetry='center',
                        rules={'towerTiles':{'mode':'random','min':0,'max':upper}})
            self.assertIn('偶数张非塔牌', ' '.join(engine.preflight('C',None,params)))
            with self.assertRaisesRegex(ValueError,'偶数张非塔牌'):
                engine.generate('C',None,params,0)
            valid=dict(params,a=30)
            self.assertEqual(engine.preflight('C',None,valid),[])
            board=engine.generate('C',None,valid,0)
            self.assertEqual(engine.validate_candidate('C',board,params=valid),[])
        self.assertIn('偶数张非塔牌',' '.join(engine.preflight('C',None,dict(params,towerCount=2))))
        independent=dict(params,towerCount=1,towerRegions=['center'])
        self.assertEqual(engine.preflight('C',None,independent),[])
        del params['a']
        params['rules']['a']={'mode':'random','min':27,'max':30}
        self.assertEqual(engine.preflight('C',None,params),[])

    def test_center_rejects_five_bottom_tiles_before_generation(self):
        params = ring_params(20)
        error, = engine.preflight('C', None, params)
        for expected in ('中心对称环形', '至少需要 16 格底座', '8 的倍数'):
            self.assertIn(expected, error)
        with self.assertRaisesRegex(ValueError, '8 的倍数'):
            engine.generate('C', None, params, 0)

    def test_six_bottom_tiles_leave_symmetric_upper_floors(self):
        params = ring_params(24)
        self.assertEqual(engine.preflight('C', None, params), [])
        for seed in range(3):
            board = engine.generate('C', None, params, seed)
            self.assertEqual(engine.validate_candidate('C', board, params=params), [])
            normal, towers = engine._parts(board)
            axes = engine._axes(normal, towers)
            self.assertEqual(normal, {(axes[0]-x, axes[1]-y, z) for x,y,z in normal})
            counts = Counter(z for x,y,z in normal)
            self.assertEqual(counts[0], 6)
            self.assertTrue(all(count >= 2 and count % 2 == 0 for count in counts.values()))

    def test_fixed_axes_and_auto_can_use_five_bottom_tiles(self):
        for symmetry in ('x', 'y', 'auto'):
            with self.subTest(symmetry=symmetry):
                params = ring_params(20, symmetry)
                self.assertEqual(engine.preflight('C', None, params), [])
                board = engine.generate('C', None, params, 0)
                self.assertEqual(engine.metrics(board)['layerAreas']['0'], 20)
                self.assertEqual(engine.validate_candidate('C', board, params=params), [])

    def test_default_ring_yields_a_batch_of_distinct_valid_geometries(self):
        params = ring_params(None, symmetry='x', total=36)
        shapes = set()
        for seed in range(20):
            board = engine.generate('C', None, params, seed)
            self.assertEqual(engine.validate_candidate('C', board, params=params), [])
            shapes.add(engine.fingerprint(board))
        self.assertGreaterEqual(len(shapes), 12)

    def test_center_range_keeps_the_even_tile_count_between_odd_endpoints(self):
        params = ring_params(None)
        params['rules'] = {'baseArea': {'mode':'range', 'min':20, 'max':28}}
        self.assertEqual(engine.preflight('C', None, params), [])
        for seed in range(3):
            board = engine.generate('C', None, params, seed)
            self.assertEqual(engine.metrics(board)['layerAreas']['0'], 24)
            self.assertEqual(engine.validate_candidate('C', board, params=params), [])

    def test_filter_keeps_every_feasible_area_and_reserves_upper_pairs(self):
        self.assertEqual(normal_layout.ring_base_options(range(20, 33, 4), 'center', 4, 12), [24])
        self.assertEqual(normal_layout.ring_base_options([20, 24, 28], 'auto', 4, 12), [20, 24, 28])
        for area in (32, None):
            layers = 4 if area else 6
            with self.assertRaisesRegex(ValueError, '每层至少需要 2 张'):
                normal_layout.check_ring_base(area, 'center', 12, layers)
        with self.assertRaisesRegex(ValueError, '偶数张非塔牌'):
            normal_layout.check_ring_base(16, 'center', 15, 3)

    def test_even_budgets_sum_to_the_target_and_follow_the_selected_trend(self):
        for total in range(8, 54, 2):
            for layers in range(2, 8):
                for base in (None, 16, 24, 32):
                    for trend in ('increase', 'decrease', 'auto'):
                        try:
                            normal_layout.check_ring_base(base, 'center', total, layers, trend)
                        except ValueError:
                            continue
                        counts = normal_layout._paired_ring_counts(total, layers, base, trend)
                        self.assertEqual(len(counts), layers)
                        self.assertEqual(sum(counts), total)
                        self.assertTrue(all(count >= 2 and count % 2 == 0 for count in counts))
                        self.assertGreaterEqual(counts[0], 4)
                        if base is not None:
                            self.assertEqual(counts[0] * 4, base)
                        if trend != 'auto':
                            self.assertEqual(counts, sorted(counts, reverse=trend=='decrease'))


if __name__ == '__main__':
    unittest.main()
