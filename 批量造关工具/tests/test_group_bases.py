import os
from itertools import product
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import engine
import normal_layout


class GroupBaseTests(unittest.TestCase):
    def setUp(self):
        self.options=dict(normalStyle='groups',groupLayout='row',groupCount=3,
                          groupTiles=[8,20,8],symmetry='x')

    def test_minimum_and_known_good_boards(self):
        with self.assertRaisesRegex(ValueError,'3 组至少需要 3 张底牌，即 12 格'):
            normal_layout.group_base_options(self.options,(8,),(6,),36)
        params=dict(self.options,a=36,b=0,towerCount=0,towerTiles=0,layers=6,baseArea=24)
        invalid=dict(params,baseArea=8)
        self.assertIn('3 组至少需要 3 张底牌，即 12 格',engine.preflight('C',None,invalid)[0])
        with self.assertRaisesRegex(ValueError,'3 组至少需要 3 张底牌，即 12 格'):
            engine.generate('C',None,invalid,0)
        self.assertEqual(engine.preflight('C',None,params),[])
        for seed in range(3):
            board=engine.generate('C',None,params,seed)
            self.assertEqual(engine.validate_candidate('C',board,params=params),[])
            self.assertEqual(engine.metrics(board)['layerAreas']['0'],24)

    def test_planner_filters_each_draw_and_preflight_checks_wide_domains(self):
        params=dict(self.options,a=36,b=0,towerCount=0,towerTiles=0,layers=6)
        params['rules']={'baseArea':{'mode':'range','min':4,'max':12}}
        for seed in range(10):
            self.assertEqual(engine._plan('C',None,params,random.Random(seed))[8],12)
        del params['a']
        params['rules']['a']={'mode':'range','min':0,'max':600}
        params['rules']['baseArea']['max']=8
        self.assertIn('3 组至少需要 3 张底牌，即 12 格',engine.preflight('C',None,params)[0])
        params['rules']['baseArea'].update(min=112,max=128)
        self.assertIn('底座最多 27 张牌，即 108 格',engine.preflight('C',None,params)[0])
        del params['layers']
        params['rules']['layers']={'mode':'range','min':2,'max':6}
        self.assertEqual(engine.preflight('C',None,params),[])

    def test_fixed_group_area_trend_filters_bases_and_layer_choices(self):
        params=dict(self.options,a=36,b=0,towerCount=0,layers=6,baseArea=64,layerTrend='increase')
        self.assertIn('96 张', ' '.join(engine.preflight('C',None,params)))
        with self.assertRaisesRegex(ValueError, '96 张'):
            engine._plan('C',None,params,random.Random(1))
        del params['baseArea']
        params['rules']={'baseArea':{'mode':'range','min':24,'max':64}}
        for seed in range(10):
            self.assertEqual(engine._plan('C',None,params,random.Random(seed))[8],24)
        params.update(layerTrend='decrease',baseArea=20)
        self.assertIn('趋势', ' '.join(engine.preflight('C',None,params)))
        del params['layers']
        params.update(baseArea=48,layerTrend='increase',rules={'layers':{'mode':'range','min':3,'max':6}})
        self.assertEqual(engine.preflight('C',None,params),[])
        for seed in range(10):
            self.assertEqual(engine._plan('C',None,params,random.Random(seed))[2],3)

    def test_automatic_groups_draw_only_trend_compatible_tower_budgets(self):
        params=dict(self.options,groupTiles=[],a=36,b=0,towerCount=1,layers=4,baseArea=24,
                    layerTrend='increase',towerRatioRange=[10,60])
        self.assertEqual(engine.preflight('C',None,params),[])
        for seed in range(20):
            plan=engine._plan('C',None,params,random.Random(seed))
            self.assertGreaterEqual(plan[5],24)

    def test_global_span_rejects_all_group_quantity_ranges(self):
        from board_codec import decode
        fixture=Path(os.environ.get('BATCH_TEST_FIXTURES') or Path(__file__).with_name('fixtures')) / 'hr0029_m.bytes'
        if not fixture.is_file():
            self.skipTest('real project fixture unavailable')
        source=decode(fixture.read_bytes())
        for upper in (36,450):
            params=dict(self.options,b=0,towerCount=0,towerTiles=0,layers=6,baseArea=24,widthDelta=4,
                        rules={'a':{'mode':'range','min':3,'max':upper}})
            self.assertIn('跨度', ' '.join(engine.preflight('B',source,params)),upper)
            self.assertEqual(engine.preflight('B',source,dict(params,widthDelta=0)),[])

    def test_default_base_filters_the_full_tower_budget_before_drawing(self):
        params=dict(a=18,b=0,towerCount=2,layers=3,baseArea=20,towerRatioRange=[15,85])
        self.assertEqual(engine.preflight('C',None,params),[])
        draws={engine._plan('C',None,params,random.Random(seed))[4] for seed in range(100)}
        self.assertEqual(draws,set(range(6,11)))
        for seed in range(24):
            board=engine.generate('C',None,params,seed)
            self.assertEqual(engine.validate_candidate('C',board,params=params),[])
        impossible=dict(params,towerRatioRange=[70,85])
        self.assertTrue(engine.preflight('C',None,impossible))
        impossible['rules']={'towerTiles':{'mode':'random','min':0,'max':128}}
        self.assertTrue(engine.preflight('C',None,impossible))

    def test_exposed_bottom_specials_do_not_consume_ab_coverage(self):
        params=dict(a=18,b=0,towerCount=2,layers=3,baseArea=20,towerRatioRange=[15,85])
        self.assertIn('覆盖底层 A/B',' '.join(engine.preflight('C',None,dict(params,towerTiles=11))))
        source=engine.generate('C',None,params,0)
        anchors={(t['x'],t['y']) for t in source['towers']}
        bottom=[t for t in source['tiles'] if not t['z'] and (t['x'],t['y']) not in anchors]
        for tile in bottom[:3]:
            tile['tile_id']=42
        valid=dict(params,a=15,towerTiles=11)
        self.assertEqual(engine.preflight('B',source,valid),[])
        board=engine.generate('B',source,valid,0)
        self.assertEqual(engine.validate_candidate('B',board,source=source,params=valid),[])

    def test_fixed_tower_footprint_leaves_room_for_the_entire_bottom(self):
        params=dict(a=90,b=0,towerCount=1,towerTiles=6,towerRegions=['center'],layers=2,baseArea=224)
        for direction in (None,0,1,2,3):
            cfg=dict(params,centerTowerDirection=direction)
            self.assertIn('单层可用位置',' '.join(engine.preflight('C',None,cfg)))
            with self.assertRaisesRegex(ValueError,'单层可用位置'):
                engine.generate('C',None,cfg,0)
        for direction in (0,2):
            edge=dict(params,baseArea=212,centerTowerDirection=direction)
            board=engine.generate('C',None,edge,9)
            self.assertEqual(engine.validate_candidate('C',board,params=edge),[])
        for direction in (1,3):
            self.assertIn('52 张',' '.join(engine.preflight('C',None,dict(params,baseArea=212,centerTowerDirection=direction))))
        from unittest.mock import patch
        auto=dict(params,baseArea=212)
        self.assertEqual(engine.preflight('C',None,auto),[])
        with patch.object(engine,'_regional_layout',wraps=engine._regional_layout) as placements:
            board=engine.generate('C',None,auto,27)
        self.assertTrue(placements.call_args_list)
        self.assertTrue(all(call.args[9] in (0,2) for call in placements.call_args_list))
        self.assertEqual(engine.validate_candidate('C',board,params=auto),[])
        variable=dict(params,baseArea=212,centerTowerDirection=0,towerTiles=None,
                      rules={'towerTiles':{'mode':'range','min':6,'max':24}})
        sampled={engine._plan('C',None,variable,random.Random(seed))[4] for seed in range(90)}
        self.assertEqual(sampled,set(range(6,14)))
        legacy={'tiles':[dict(x=0,y=y,z=0,tile_id=engine.A) for y in range(2,18,2)],'towers':[]}
        self.assertEqual(engine.preflight('B',legacy,params),[])
        valid=dict(params,baseArea=208)
        board=engine.generate('C',None,valid,0)
        self.assertEqual(engine.validate_candidate('C',board,params=valid),[])
        empty=dict(params,towerCount=0,towerTiles=0,towerRegions=[])
        self.assertEqual(engine.preflight('C',None,empty),[])
        mixed=dict(params,a=None,rules={'a':{'mode':'range','min':90,'max':600}})
        self.assertIn('单层可用位置',' '.join(engine.preflight('C',None,mixed)))

    def test_only_mandatory_source_towers_block_their_original_positions(self):
        params=dict(a=48,b=0,towerCount=1,towerTiles=6,towerRegions=['center'],layers=4,baseArea=48)
        source=engine.generate('C',None,params,0)
        for mode in ('ordinaryOnly','preserveTotal'):
            move=dict(params,quantityMode=mode,towerRegions=['topLeft'],layers=3,baseArea=64)
            board=engine.generate('B',source,move,0)
            self.assertNotEqual(engine._parts(source)[1],engine._parts(board)[1])
            self.assertEqual(engine.validate_candidate('B',board,source,params=move),[])
        blocked=dict(a=90,b=0,layers=2,baseArea=224,lockTowers=True)
        self.assertIn('单层可用位置',' '.join(engine.preflight('B',source,blocked)))
        del blocked['lockTowers']
        tower_xy={t[:2] for t in engine._parts(source)[1]}
        next(t for t in source['tiles'] if engine._xy(t) in tower_xy)['protected']=True
        self.assertIn('单层可用位置',' '.join(engine.preflight('B',source,blocked)))

    def test_small_base_must_reach_every_requested_upper_tile(self):
        params=dict(a=18,b=0,towerCount=0,layers=2,baseArea=4)
        self.assertIn('承接',' '.join(engine.preflight('C',None,params)))
        with self.assertRaisesRegex(ValueError,'承接'):
            engine.generate('C',None,params,0)
        ranged=dict(params,a=None,rules={'a':{'mode':'range','min':18,'max':450}})
        self.assertIn('承接',' '.join(engine.preflight('C',None,ranged)))
        ranged['rules']['a']['min']=3
        self.assertEqual(engine.preflight('C',None,ranged),[])
        valid=dict(params,baseArea=16)
        board=engine.generate('C',None,valid,0)
        self.assertEqual(engine.validate_candidate('C',board,params=valid),[])

    def test_locked_bottom_sets_a_minimum_for_random_base_areas(self):
        valid=dict(a=36,b=0,towerCount=0,layers=4,baseArea=24)
        source=engine.generate('C',None,valid,0)
        locks=[t.get('index',i) for i,t in enumerate(source['tiles']) if t['z']==0][:3]
        valid['lockedIndices']=locks
        for rules in ({},{'towerTiles':{'mode':'range','min':0,'max':128}}):
            params=dict(valid,baseArea=8,rules=rules)
            self.assertIn('锁定',' '.join(engine.preflight('B',source,params)))
            with self.assertRaisesRegex(ValueError,'锁定'):
                engine.generate('B',source,params,0)
        board=engine.generate('B',source,valid,0)
        self.assertEqual(engine.validate_candidate('B',board,source,params=valid),[])
        del valid['baseArea']
        valid['rules']={'baseArea':{'mode':'range','min':4,'max':12}}
        self.assertEqual(engine.preflight('B',source,valid),[])
        for seed in range(10):
            self.assertEqual(engine._plan('B',source,valid,random.Random(seed))[8],12)

    def test_safe_bottom_capacity_counts_only_retained_base_anchors(self):
        params=dict(a=90,b=0,towerCount=0,layers=3,baseArea=240)
        for upper in (None,127,128):
            plan=dict(params)
            if upper is not None:
                plan['rules']={'towerTiles':{'mode':'random','min':0,'max':upper}}
            self.assertIn('56 张',' '.join(engine.preflight('C',None,plan)))
            with self.assertRaisesRegex(ValueError,'56 张'):
                engine.generate('C',None,plan,0)
        self.assertEqual(engine.preflight('C',None,dict(params,baseArea=224)),[])
        valid=dict(params,baseArea=224)
        board=engine.generate('C',None,valid,8)
        self.assertEqual(engine.validate_candidate('C',board,params=valid),[])
        tiles=[dict(x=0,y=y,z=0,tile_id=engine.A) for y in (2,4,6,8)]
        source={'tiles':tiles,'towers':[]}
        self.assertEqual(engine.preflight('B',source,params),[])
        tiles[0]['z']=1
        self.assertTrue(engine.preflight('B',source,params))

    def test_default_layout_trend_uses_base_and_resolved_ordinary_count(self):
        params=dict(a=36,b=0,towerCount=0,layers=6,baseArea=64,layerTrend='increase')
        for upper in (None,127,128):
            plan=dict(params)
            if upper is not None:
                plan['rules']={'towerTiles':{'mode':'random','min':0,'max':upper}}
            self.assertIn('至少需要 96 张非塔牌', ' '.join(engine.preflight('C',None,plan)))
            with self.assertRaisesRegex(ValueError,'至少需要 96 张非塔牌'):
                engine.generate('C',None,plan,0)
        valid=dict(params,baseArea=24)
        self.assertEqual(engine.preflight('C',None,valid),[])
        for seed in range(3):
            board=engine.generate('C',None,valid,seed)
            self.assertEqual(engine.validate_candidate('C',board,params=valid),[])
            self.assertEqual(set(engine.metrics(board)['layerAreas'].values()),{24})
        falling=dict(valid,baseArea=20,layerTrend='decrease')
        self.assertIn('最多可放 30 张非塔牌',' '.join(engine.preflight('C',None,falling)))
        ranged=dict(params,a=None,rules={'a':{'mode':'range','min':36,'max':450}})
        self.assertEqual(engine.preflight('C',None,ranged),[])

    def test_locked_source_floor_rejects_all_group_quantity_ranges(self):
        from board_codec import decode
        fixture=Path(os.environ.get('BATCH_TEST_FIXTURES') or Path(__file__).with_name('fixtures')) / 'hr0029_m.bytes'
        if not fixture.is_file():
            self.skipTest('real project fixture unavailable')
        source=decode(fixture.read_bytes())
        self.assertEqual(source['tiles'][71]['z'],5)
        for upper in (36,450):
            params=dict(self.options,b=0,towerCount=0,layers=2,lockedIndices=[71],
                        rules={'a':{'mode':'range','min':3,'max':upper}})
            self.assertIn('锁定源牌', ' '.join(engine.preflight('B',source,params)))
            self.assertEqual(engine.preflight('B',source,dict(params,lockedIndices=[])),[])
            del params['layers']
            params['rules']['layers']={'mode':'range','min':2,'max':6}
            self.assertEqual(engine.preflight('B',source,params),[])
            for seed in range(8):
                self.assertEqual(engine._plan('B',source,params,random.Random(seed))[2],6)
            board=engine.generate('B',source,params,0)
            self.assertEqual(engine.validate_candidate('B',board,source=source,params=params),[])

    def test_wide_base_leaves_covering_tiles_in_the_mirrored_outer_piles(self):
        params=dict(self.options,a=36,b=0,towerCount=0,towerTiles=0,layers=6,baseArea=64)
        self.assertEqual(engine.preflight('C',None,params),[])
        for seed in range(50):
            board=engine.generate('C',None,params,seed)
            self.assertEqual(engine.validate_candidate('C',board,params=params),[],seed)
            self.assertEqual(engine.metrics(board)['layerAreas']['0'],64)

    def test_capacity_and_base_must_fit_the_same_layer_count(self):
        rules={'layers':{'mode':'range','min':2,'max':3}}
        fixed=dict(self.options,groupTiles=[3,36,3],a=42,b=0,towerCount=0,baseArea=156,rules=rules)
        wide=dict(fixed,rules=dict(rules,a={'mode':'range','min':0,'max':600}))
        del wide['a']
        for params in (fixed,wide):
            with self.subTest(wide=params is wide):
                self.assertTrue(engine.preflight('C',None,params))
                with self.assertRaisesRegex(ValueError,'均无法同时满足'):
                    engine.generate('C',None,params,0)
                self.assertTrue(engine.preflight('C',None,dict(params,baseArea=152)))
                valid=dict(params,baseArea=64)
                self.assertEqual(engine.preflight('C',None,valid),[])
                for seed in range(8):
                    board=engine.generate('C',None,valid,seed)
                    self.assertEqual(engine.validate_candidate('C',board,params=valid),[])
                    actual=engine.metrics(board)
                    self.assertEqual((actual['layers'],actual['layerAreas']['0']),(3,64))

    def test_fixed_domains_match_all_base_assignments(self):
        for quotas in ([2,2,2],[4,2,4],[4,3,4],[4,5,4],[3,4,5]):
            for symmetry in ('x','y','center','auto'):
                for heights in ((2,),(3,4),range(0,51)):
                    params=dict(self.options,groupTiles=quotas,symmetry=symmetry)
                    expected=set()
                    for h in heights:
                        if not 2<=h<=max(quotas):
                            continue
                        group_heights=normal_layout._group_heights(quotas,h)
                        for sym in (engine.SYMMETRIES if symmetry=='auto' else (symmetry,)):
                            pairs=normal_layout._partners('row',3,sym)
                            if any(quotas[i]!=quotas[j] for i,j in enumerate(pairs)):
                                continue
                            for bases in product(*(range(1,n-k+2) for n,k in zip(quotas,group_heights))):
                                if all(bases[i]==bases[j] for i,j in enumerate(pairs)):
                                    expected.add(4*sum(bases))
                    with self.subTest(quotas=quotas,symmetry=symmetry,heights=heights):
                        if expected:
                            actual=normal_layout.group_base_options(params,range(4,16001,4),heights)
                            self.assertIsInstance(actual,range)
                            self.assertEqual(set(actual),expected)
                        else:
                            with self.assertRaises(ValueError):
                                normal_layout.group_base_options(params,range(4,16001,4),heights)

    def test_automatic_upper_floor_reserve_and_parity(self):
        params=dict(self.options,groupCount=4,groupTiles=[])
        self.assertEqual(list(normal_layout.group_base_options(params,range(4,161,4),(5,),20)),
                         [16,24,32,40])
        with self.assertRaisesRegex(ValueError,'镜像组底牌须成对'):
            normal_layout.group_base_options(params,(20,),(5,),20)
        params['symmetry']='auto'
        self.assertEqual(list(normal_layout.group_base_options(params,range(4,161,4),range(5,51),20)),
                         list(range(16,53,4)))
        with self.assertRaisesRegex(ValueError,'最多 13 张牌，即 52 格'):
            normal_layout.group_base_options(params,(56,),(5,),20)

    def test_allocator_accepts_exactly_the_reachable_sums(self):
        for pairs,totals,heights in (([3,2,1,0],[6,4,4,6],[3,2,2,3]),
                                      ([2,1,0],[6,3,6],[3,3,3]),
                                      ([2,1,0],[5,6,5],[2,4,2])):
            reps=[i for i,j in enumerate(pairs) if i<=j]
            weights=[1+(pairs[i]!=i) for i in reps]
            possible={sum(n*w for n,w in zip(bases,weights))
                      for bases in product(*(range(1,totals[i]-heights[i]+2) for i in reps))}
            for target in range(sum(totals)+1):
                if target not in possible:
                    with self.assertRaises(ValueError):
                        normal_layout._bases(reps,pairs,totals,heights,target,random.Random(11))
                else:
                    assigned=normal_layout._bases(reps,pairs,totals,heights,target,random.Random(11))
                    self.assertEqual(sum(assigned[i]*w for i,w in zip(reps,weights)),target)
                    self.assertTrue(all(1<=n<=totals[i]-heights[i]+1 for i,n in assigned.items()))

    def test_large_target_preserves_balanced_budgets(self):
        pairs=list(range(7))
        bases=normal_layout._bases(pairs,pairs,[550]*7,[50]*7,1000,random.Random(1))
        self.assertEqual(sum(bases.values()),1000)
        self.assertLessEqual(max(bases.values())-min(bases.values()),1)


if __name__=='__main__':
    unittest.main()
