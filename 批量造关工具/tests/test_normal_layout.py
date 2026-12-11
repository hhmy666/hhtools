from collections import Counter
from pathlib import Path
import random
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import engine
import normal_layout


def settings(total, layers=4, **options):
    return dict(a=total, b=0, layers=layers, towerCount=0, towerTiles=0, **options)


class NonTowerLayoutTests(unittest.TestCase):
    def test_horizontal_piles_have_exact_budgets_and_taller_center(self):
        for total, middle in ((36,20),(39,23)):
            with self.subTest(middle=middle):
                options=settings(total,normalStyle='groups',groupLayout='row',groupCount=3,
                                 groupTiles=[8,middle,8],symmetry='x')
                result=engine.generate('C',None,options,11)
                self.assertEqual(engine.validate_candidate('C',result,params=options),[])
                normal=engine._parts(result)[0]
                piles=[{p for p in normal if min_x<=p[0]<=max_x}
                       for min_x,max_x in ((0,5),(6,10),(11,16))]
                self.assertEqual([len(pile) for pile in piles],[8,middle,8])
                self.assertEqual([max(p[2] for p in pile)+1 for pile in piles],[2,4,2])
                spans=[max(p[1] for p in pile)-min(p[1] for p in pile) for pile in piles]
                self.assertGreater(spans[1],max(spans[0],spans[2]))
                self.assertEqual({(16-x,y,z) for x,y,z in piles[0]},piles[2])

    def test_orientation_and_order_are_revalidated_from_actual_records(self):
        for layout,quotas,symmetry in (('column',[8,20,8],'y'),('corners',[10,10,8,8],'x'),
                                       ('sides',[6,10,10,10],'x')):
            with self.subTest(layout=layout):
                options=settings(36,3,normalStyle='groups',groupLayout=layout,
                                 groupCount=len(quotas),groupTiles=quotas,symmetry=symmetry)
                board=engine.generate('C',None,options,15)
                self.assertEqual(engine.validate_candidate('C',board,params=options),[])
                wrong={**options,'groupLayout':{'column':'row','corners':'sides','sides':'corners'}[layout]}
                self.assertTrue(engine.validate_candidate('C',board,params=wrong))
                wrong={**options,'groupTiles':[quotas[0]+1,quotas[1]-1,*quotas[2:]]}
                self.assertIn('实际张数',' '.join(engine.validate_candidate('C',board,params=wrong)))

    def test_center_symmetry_supports_odd_or_even_middle_piles(self):
        for total in (36,39):
            options=settings(total,normalStyle='groups',groupCount=3,groupTiles=[8,total-16,8],symmetry='center')
            board=engine.generate('C',None,options,6)
            normal=engine._parts(board)[0]
            self.assertEqual(normal,{(16-x,18-y,z) for x,y,z in normal})
            self.assertEqual(engine.validate_candidate('C',board,params=options),[])

    def test_ring_closes_around_tile_sized_hole_on_multiple_layers(self):
        options=settings(36,3,normalStyle='ring',symmetry='x')
        board=engine.generate('C',None,options,7)
        normal,towers=engine._parts(board)
        self.assertEqual(engine.validate_candidate('C',board,params=options),[])
        cx,cy=(v//2 for v in engine._axes(normal,towers))
        self.assertTrue(engine._cells({(cx,cy)}).isdisjoint(engine._cells({p[:2] for p in normal})))
        self.assertEqual(len(normal),36)
        self.assertTrue(normal_layout.shape_errors(options,normal|{(cx,cy,0)}))
        # Cutting a complete radial slit keeps the center empty, but unseals it.
        open_ring={p for p in normal if not (p[0]<=cx<=p[0]+1 and p[1]<=cy)}
        self.assertTrue(normal_layout.shape_errors(options,open_ring))

    def test_compact_ring_can_close_across_layers(self):
        for total,layers in ((15,3),(21,4)):
            options=settings(total,layers,normalStyle='ring')
            board=engine.generate('C',None,options,42)
            self.assertEqual(engine.validate_candidate('C',board,params=options),[])
            self.assertEqual(len(board['tiles']),total)

    def test_ring_base_capacity_is_checked_for_fixed_and_ranged_budgets(self):
        params=settings(24,4,normalStyle='ring',symmetry='x')
        for area in (4,8,12):
            options={**params,'baseArea':area}
            self.assertIn('至少需要 16 格底座',engine.preflight('C',None,options)[0])
            with self.assertRaisesRegex(ValueError,'至少需要 16 格底座'):
                engine.generate('C',None,options,0)
        wide={**params,'rules':{'a':{'mode':'range','min':0,'max':600},
                                'baseArea':{'mode':'range','min':4,'max':12}}}
        del wide['a']
        self.assertIn('至少需要 16 格底座',engine.preflight('C',None,wide)[0])
        wide['rules']['baseArea']['max']=16
        self.assertEqual(engine.preflight('C',None,wide),[])
        self.assertEqual(engine.preflight('C',None,{**params,'baseArea':16}),[])
        boundary={**params,'a':21,'baseArea':16}
        board=engine.generate('C',None,boundary,0)
        self.assertEqual(engine.metrics(board)['layerAreas']['0'],16)
        self.assertEqual(engine.validate_candidate('C',board,params=boundary),[])

    def test_fixed_group_budgets_must_fit_one_partition_together(self):
        options=settings(78,2,normalStyle='groups',groupLayout='sides',groupCount=4,
                         groupTiles=[20,19,19,20],symmetry='x')
        error,=engine.preflight('C',None,options)
        for text in ('没有同一种摆法','左组目标 19 张、最多 18 张','右组目标 19 张、最多 18 张'):
            self.assertIn(text,error)
        with self.assertRaisesRegex(ValueError,'没有同一种摆法'):
            engine.generate('C',None,options,0)
        options.update(a=60,groupTiles=[16,14,14,16])
        self.assertEqual(engine.preflight('C',None,options),[])
        board=engine.generate('C',None,options,0)
        self.assertEqual(engine.validate_candidate('C',board,params=options),[])

    def test_review_rejects_joined_piles_and_flat_group(self):
        options=settings(36,normalStyle='groups',groupCount=3,groupTiles=[8,20,8],symmetry='x')
        board=engine.generate('C',None,options,11)
        normal,_=engine._parts(board)
        joined=normal | {(x,9,0) for x in range(2,15)}
        self.assertTrue(normal_layout.shape_errors(options,joined))
        flat={p for p in normal if p[0]>5 or p[2]==0}
        self.assertIn('堆叠',' '.join(normal_layout.shape_errors(options,flat)))

    def test_tower_footprints_automatic_counts_and_base_area(self):
        for layout,count in [('row',3),('column',2),('corners',4),('sides',4)]:
            options=dict(normalStyle='groups',groupLayout=layout,groupCount=count,groupTiles=[])
            board=engine.generate('C',None,options,7)
            normal,towers=engine._parts(board)
            self.assertEqual(len(towers),2)
            self.assertEqual(len(normal),72)
            self.assertTrue(all(engine._clear_normal(x,y,engine._tower_rects(towers)) for x,y,z in normal))
            self.assertEqual(engine.validate_candidate('C',board,params=options),[])
        options=settings(36,normalStyle='groups',groupTiles=[8,20,8],baseArea=48,layerTrend='decrease')
        board=engine.generate('C',None,options,21)
        floors=Counter(z for x,y,z in engine._parts(board)[0])
        self.assertEqual(floors[0],12)
        self.assertEqual([floors[z] for z in range(4)],sorted(floors.values(),reverse=True))

    def test_mode_b_with_source_index_lock(self):
        options=settings(36,symmetry='x')
        original=engine.generate('C',None,options,42)
        for i,tile in enumerate(original['tiles']):
            tile['index']=i
        options.update(normalStyle='groups',groupCount=3,groupTiles=[8,20,8],lockedIndices=[10])
        variant=engine.generate('B',original,options,42)
        locked=next(tile for tile in variant['tiles'] if tile.get('index')==10)
        self.assertEqual(locked,original['tiles'][10])
        self.assertEqual(engine.validate_candidate('B',variant,original,params=options),[])

    def test_preflight_rejects_only_contradictory_group_budgets(self):
        options=settings(36,normalStyle='groups',groupCount=3,groupTiles=[8,20,8])
        self.assertEqual(engine.preflight('C',None,options),[])
        for change in (dict(groupTiles=[8,20,7]),dict(groupTiles=[8,19,9],symmetry='x'),
                       dict(groupCount=4,groupLayout='sides'),dict(groupTiles=[True,27,8]),
                       dict(groupCount=6,groupTiles=[]),dict(groupCount=3,groupTiles=[1,34,1])):
            self.assertTrue(engine.preflight('C',None,{**options,**change}),change)
        self.assertEqual(engine.preflight('C',None,{**options,'groupTiles':[8,19,9],'symmetry':'y'}),[])

    def test_group_capacity_diagnostic_precedes_geometry_search(self):
        source=engine.generate('C',None,settings(48,3),7)
        for layout,quotas,group,limit in [('row',[3,3,36,3,3],3,16),
                                           ('column',[3,36,3,3,3],2,14),
                                           ('corners',[21,21,3,3],1,18),
                                           ('sides',[6,6,6,30],4,20)]:
            options=settings(48,2,normalStyle='groups',groupLayout=layout,
                             groupCount=len(quotas),groupTiles=quotas)
            expected=f'第 {group} 组目标 {quotas[group-1]} 张，当前布局最多 {limit} 张'
            for mode in ('A','B','C'):
                with self.subTest(layout=layout,mode=mode):
                    src=source if mode!='C' else None
                    errors=engine.preflight(mode,src,options)
                    self.assertEqual(len(errors),1)
                    self.assertIn(expected,errors[0])
                    self.assertIn('增加非塔层数',errors[0])
                    with self.assertRaisesRegex(ValueError,expected):
                        engine.generate(mode,src,options,19)

    def test_random_rules_use_largest_possible_layer_count_for_rejection(self):
        options=settings(48,2,normalStyle='groups',groupLayout='row',groupCount=5,
                         groupTiles=[3,3,36,3,3])
        options.pop('a')
        # Too many quantity combinations for exhaustive preflight.
        options['rules']={'a':{'mode':'range','min':0,'max':600}}
        self.assertIn('当前布局最多 16 张',engine.preflight('C',None,options)[0])
        options.pop('layers')
        options['rules']['layers']={'mode':'range','min':2,'max':5}
        self.assertEqual(engine.preflight('C',None,options),[])

    def test_near_capacity_layout_and_historical_edge_slots(self):
        options=settings(27,2,normalStyle='groups',groupLayout='row',groupCount=5,
                         groupTiles=[3,3,15,3,3])
        self.assertEqual(engine.preflight('C',None,options),[])
        board=engine.generate('C',None,options,0)
        self.assertEqual(engine.validate_candidate('C',board,params=options),[])
        # Both historical edge anchors add room to the center strip on floor 0.
        for y,z in [(0,0),(18,0),(1,1)]:
            board['tiles'].append(dict(board['tiles'][0],x=8,y=y,z=z))
        options.update(a=30,groupTiles=[3,3,18,3,3])
        self.assertIn('当前布局最多 16 张',engine.preflight('C',None,options)[0])
        for mode in ('A','B'):
            self.assertEqual(engine.preflight(mode,board,options),[])

    def test_automatic_group_total_is_checked_before_search(self):
        source=engine.generate('C',None,settings(90,4),7)
        options=settings(90,2,normalStyle='groups',groupLayout='row',groupCount=5,
                         groupTiles=[],symmetry='x')
        for mode in ('A','B','C'):
            src=None if mode=='C' else source
            for layout,limit in [('row',80),('column',70)]:
                with self.subTest(mode=mode,layout=layout):
                    plan={**options,'groupLayout':layout}
                    reason=f'目标 90 张非塔牌，当前布局 5 组容量合计最多 {limit} 张'
                    self.assertIn(reason,engine.preflight(mode,src,plan)[0])
                    with self.assertRaisesRegex(ValueError,reason):
                        engine.generate(mode,src,plan,5)
        options['a']=75
        self.assertEqual(engine.preflight('C',None,options),[])
        board=engine.generate('C',None,options,0)
        self.assertEqual(engine.validate_candidate('C',board,params=options),[])

    def test_automatic_capacity_uses_ordinary_tiles_and_range_endpoints(self):
        options={'normalStyle':'groups','groupCount':5,'layers':2,'b':0,'towerCount':0,
                 'rules':{'a':{'mode':'range','min':90,'max':600}}}
        self.assertIn('合计最多 80 张',engine.preflight('C',None,options)[0])
        options['rules']['a']['min']=75
        self.assertEqual(engine.preflight('C',None,options),[])
        options['rules']['a']['min']=90
        options['rules']['layers']={'mode':'range','min':2,'max':4}
        del options['layers']
        self.assertEqual(engine.preflight('C',None,options),[])
        del options['towerCount']
        options.update(layers=2,towerTiles=18)
        self.assertEqual(engine.preflight('C',None,options),[])

    def test_automatic_allocation_respects_both_members_and_odd_remainder(self):
        partners=[4,3,2,1,0]
        capacities=[6,10,3,10,7]
        for total in (29,30,31,32,33,34,35):
            for seed in range(10):
                counts=normal_layout._totals({},total,2,partners,capacities,random.Random(seed))
                self.assertEqual(sum(counts),total)
                self.assertEqual(counts,counts[::-1])
                self.assertTrue(all(2<=n<=cap for n,cap in zip(counts,capacities)))


if __name__=='__main__':
    unittest.main()
