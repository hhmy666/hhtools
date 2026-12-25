import os
import copy
from pathlib import Path
import sys
import unittest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / 'scripts'))
import engine
from board_codec import decode, encode, integer, message
from codec.wire import parse_fields

REAL = SPECIAL = Path(os.environ.get('BATCH_TEST_FIXTURES') or TOOL / 'tests/fixtures')


def board(points,towers=()):
    return {'tiles':[dict(x=x,y=y,z=z,tile_id=-10) for x,y,z in points],
            'towers':[dict(x=x,y=y,direction=d) for x,y,d in towers]}


class GeometryTests(unittest.TestCase):
    def test_structure_group_input(self):
        for invalid in [None, [], 1, '1,0', '-1', '²', '10000']:
            with self.subTest(value=invalid), self.assertRaisesRegex(ValueError, '非负整数'):
                engine.structure_targets({'tiles': []}, dict(structureMode='custom', structureGroups=invalid))
        for groups in ['1', '，'.join(['1'] * 12)]:
            targets = engine.structure_targets({'tiles': []}, dict(structureMode='custom', structureGroups=groups))
            self.assertEqual(list(targets.values()), [3] * 12)


    def test_center_ring_visible_area_respects_pairs_at_top(self):
        params=dict(a=24,b=0,towerCount=0,towerTiles=0,layers=4,baseArea=24,
                    normalStyle='ring',symmetry='center')
        source=engine.generate('C',None,params,0)
        for floor,delta in [(1,0),(4,0),(4,4)]:
            plan=dict(params,layerTargets=[{'layer':floor,'visibleDelta':delta}])
            errors=engine.preflight('B',source,plan)
            if delta:
                self.assertIn('顶层可见面积须为 8 的倍数',errors[0])
            else:
                self.assertEqual(errors,[])

    def test_group_sum_constrains_tower_draw_for_every_seed(self):
        params=dict(a=48,b=0,towerCount=2,towerRatioRange=[15,35],towerRegions=['bottom'],
                    layers=6,symmetry='x',normalStyle='groups',groupLayout='row',groupCount=3,
                    groupTiles=[8,20,8],baseArea=24)
        self.assertEqual(engine.preflight('C',None,params),[])
        for seed in range(5):
            generated=engine.generate('C',None,params,seed)
            self.assertEqual(engine.metrics(generated)['towerTiles'],12)
            self.assertEqual(engine.validate_candidate('C',generated,params=params),[])
        self.assertIn('各组张数合计 36',engine.preflight('C',None,dict(params,towerRatioRange=[30,35]))[0])

    def test_source_free_base_rules_match_after_encoding(self):
        for policy,area in [('keep',24),('increase',32),('decrease',16)]:
            with self.subTest(policy=policy):
                rule={'mode':policy}
                if policy!='keep':
                    rule['value']=8
                params=dict(a=24,b=0,towerCount=0,towerTiles=0,layers=4,symmetry='center',
                            normalStyle='ring',rules={'baseArea':rule})
                self.assertEqual(engine.preflight('C',None,params),[])
                generated=engine.generate('C',None,params,0)
                recovered=decode(encode(generated,'ringBase'))
                self.assertEqual(engine.metrics(recovered)['layerAreas']['0'],area)
                self.assertEqual(engine.validate_candidate('C',recovered,params=params),[])

    def test_overall_span_includes_horizontal_tower_projection(self):
        layout=board([(8,9,z) for z in range(9)],[(8,9,3)])
        metric=engine.metrics(layout)
        self.assertEqual((metric['width'],metric['height']),(4,2))
        goals={(-1,'width'):4,(-1,'height'):2}
        self.assertEqual(engine._goal_values(*engine._parts(layout),goals),goals)

    def test_edited_board_checks_requested_axis_tower_direction_and_area_trend(self):
        row=board([(4,9,0),(6,9,0),(12,9,0),(5,9,1),(11,9,1),(13,9,1)])
        self.assertIn('对称方式',' '.join(engine.validate_candidate('C',row,params={'symmetry':'x'})))
        tower=board([(8,9,z) for z in range(6)],[(8,9,0)])
        self.assertIn('塔方向',' '.join(engine.validate_candidate('C',tower,params={'towerDirection':3})))
        layer=board([(7,9,0),(9,9,0),(8,9,1)])
        self.assertIn('逐层趋势',' '.join(engine.validate_candidate('C',layer,params={'layerTrend':'increase'})))

    def test_support_uses_immediate_layer_and_positive_partial_area(self):
        good = board([(7,9,0),(9,9,0),(8,9,1)])
        self.assertEqual(engine.validate(good),[])
        for bad,reason in [([(7,9,0),(9,9,0),(8,9,2)],'承接'),
                           ([(7,9,0),(9,9,0),(7,9,1)],'完全重合'),
                           ([(7,9,0),(8,9,0),(9,9,0)],'同层')]:
            self.assertIn(reason,' '.join(engine.validate(board(bad))))

    def test_symmetry_center_and_tower_contract(self):
        plain = board([(7,9,0),(9,9,0),(8,9,1)])
        self.assertEqual(engine.validate(plain),[])
        for tile in plain['tiles']:
            tile['x']+=1
        self.assertIn('中心偏差',' '.join(engine.validate(plain)))
        asymmetric = board([(5,8,0),(9,10,0),(11,9,0)])
        self.assertIn('对称',' '.join(engine.validate(asymmetric)))
        legal = board([(8,9,z) for z in range(6)],[(8,9,0)])
        self.assertEqual(engine.validate(legal),[])
        bad = copy.deepcopy(legal)
        bad['tiles'][2]['z']=6
        self.assertIn('层不连续',' '.join(engine.validate(bad)))
        overflow = board([(8,1,z) for z in range(15)],[(8,1,0)])
        self.assertIn('展开越界',' '.join(engine.validate(overflow)))
        collision = board([(8,9,z) for z in range(5)]+[(8,7,0)],[(8,9,0)])
        self.assertIn('展开与普通牌相交',' '.join(engine.validate(collision)))

    def test_tower_minimum_uses_final_count_and_each_individual_height(self):
        def towers_at(spec):
            positions = [(x,y,z) for x,y,height in spec for z in range(height)]
            return board(positions,[(x,y,0) for x,y,height in spec])
        good = [[(8,9,6)], [(8,6,3),(8,12,6)], [(4,9,2),(8,9,5),(12,9,2)]]
        for spec in good:
            with self.subTest(spec=spec):
                self.assertEqual(engine.validate(towers_at(spec)),[])
        bad = [[(8,9,3)], [(8,6,2),(8,12,4)], [(4,9,1),(8,9,4),(12,9,1)]]
        for spec,minimum in zip(bad,(4,3,2)):
            with self.subTest(spec=spec):
                layout = towers_at(spec)
                for mode in ('A','B','C'):
                    diagnostics = engine.validate_candidate(mode,layout,layout,{'metricVersion':3})
                    self.assertIn(f'每座至少 {minimum} 层',' '.join(diagnostics))

    def test_d4_including_direction_and_delta_geometry(self):
        original = board([(5,9,z) for z in range(5)]+[(10,11,0)],[(5,9,2)])
        for matrix in engine.MATRICES:
            changed=copy.deepcopy(original)
            for record in changed['tiles']+changed['towers']:
                x,y=engine._transform(record['x'],record['y'],matrix)
                record['x'],record['y']=x+15,y+12
                if 'direction' in record:
                    v=engine._transform(0,1,matrix)
                    record['direction']=engine.VECTORS.index(v)
            changed['tiles'].reverse()
            self.assertEqual(engine.fingerprint(original),engine.fingerprint(changed))
            self.assertEqual(engine.metrics(changed,original)['outlineDelta'],0)
        changed['towers'][0]['direction']=(changed['towers'][0]['direction']+1)%4
        self.assertNotEqual(engine.fingerprint(original),engine.fingerprint(changed))

    def test_initial_highlights_and_union_area(self):
        b=board([(7,8,0),(9,8,0),(8,8,1)])
        m=engine.metrics(b)
        self.assertEqual(m['metricVersion'],4)
        self.assertEqual(m['highlightCount'],1)
        self.assertEqual(m['visibleAreas'],{'0':4,'1':4})
        b=board([(8,8,0),(7,8,1),(9,8,1)])
        self.assertEqual(engine.metrics(b)['jointFullCover'],1)


class GenerationTests(unittest.TestCase):
    def test_scratch_seed_and_requested_shape(self):
        opts={'a':72,'b':18,'layers':4,'towerCount':2,'towerRatio':20,
              'symmetry':'x','baseArea':96,'layerTrend':'decrease','towerRegion':'bottom'}
        result = engine.generate('C',None,opts,123)
        self.assertEqual(result,engine.generate('C',None,opts,123))
        m=engine.metrics(result)
        self.assertEqual((m['count'],m['a'],m['b'],m['towerTiles'],m['layers']),(90,72,18,18,4))
        areas=list(m['layerAreas'].values())
        self.assertEqual(areas,sorted(areas,reverse=True))
        self.assertEqual(areas[0],96)
        self.assertEqual(engine.validate(result),[])
        self.assertIn('x',engine._symmetries(*engine._parts(result)))
        self.assertTrue(all(t['y']>9 for t in result['towers']))

    def test_center_random_and_conflicts(self):
        p={'a':72,'rules':{'b':{'mode':'random','min':13,'max':20}},
           'symmetry':'center','towerCount':4,'towerRatioMin':15,'towerRatioMax':20}
        for seed in range(3):
            b=engine.generate('C',None,p,seed)
            m=b['_metrics']
            self.assertIn(m['b'],[15,18])
            self.assertTrue(15<=m['towerRatio']<20)
            self.assertIn('center',engine._symmetries(*engine._parts(b)))
        for p in ({'a':17},{'towerCount':1,'symmetry':'center'},{'towerCount':0,'towerTiles':18},
                  {'layers':0,'a':90,'b':0,'towerCount':0},{'towerTiles':24,'towerRatio':80}):
            with self.assertRaises(ValueError):
                engine.generate('C',None,p,0)

    @unittest.skipUnless((REAL/'hr0029_m.bytes').is_file() and (REAL/'ntxkd021_m.bytes').is_file(), "Optional project fixture unavailable")
    def test_real_sources_twelve_candidates_and_lineage(self):
        for file in ('hr0029_m.bytes','ntxkd021_m.bytes'):
            raw=(REAL/file).read_bytes()
            source=decode(raw)
            for mode in ('A','B'):
                fingerprints=set()
                for seed in range(12):
                    variant=engine.generate(mode,source,{},seed)
                    metrics=variant['_metrics']
                    indices=[t['index'] for t in variant['tiles']]
                    self.assertEqual(sorted(indices),list(range(len(source['tiles']))))
                    decoded=decode(encode(variant,'test',raw))
                    self.assertEqual(engine.validate_candidate(mode,decoded,source,lineage=variant),[])
                    self.assertGreater(metrics['outlineDelta'],0)
                    if mode=='A':
                        self.assertGreater(metrics['highlightDelta'],0)
                        self.assertGreater(metrics['retainedPositions'],len(indices)*.45)
                    fingerprints.add(engine.fingerprint(decoded))
                self.assertEqual(len(fingerprints),12)

    @unittest.skipUnless((REAL/'hr0029_m.bytes').is_file(), "Optional project fixture unavailable")
    def test_counts_and_ordinary_only(self):
        src=decode((REAL/'hr0029_m.bytes').read_bytes())
        m=engine.metrics(src)
        result=engine.generate('B',src,{'quantityMode':'ordinaryOnly','rules':{
            'b':{'mode':'increase','value':18}}},29)['_metrics']
        self.assertEqual(result['towerTiles'],m['towerTiles'])
        self.assertEqual((result['a'],result['b'],result['count']),(m['a'],m['b']+18,m['count']+18))
        result=engine.generate('B',src,{'quantityMode':'preserveTotal','a':m['a']-9},29)['_metrics']
        self.assertEqual(result['b'],m['b']+9)
        self.assertEqual(result['count'],m['count'])

    @unittest.skipUnless((REAL/'hr0029_m.bytes').is_file(), "Optional project fixture unavailable")
    def test_zero_ratio_and_half_open_clear_towers_with_conserved_total(self):
        src=decode((REAL/'hr0029_m.bytes').read_bytes())
        for cfg in ({'towerRatio':0},{'towerRatioMin':0,'towerRatioMax':1}):
            for mode in ('A','B'):
                out=engine.generate(mode,src,dict(cfg,quantityMode='preserveTotal'),13)
                self.assertEqual(out['towers'],[])
                self.assertEqual(out['_metrics']['count'],len(src['tiles']))
                self.assertEqual(engine.validate(out,src),[])
        with self.assertRaises(ValueError):
            engine.generate('B',src,{'towerRatio':0,'rules':{'towerCount':{'mode':'keep'}}},0)

    def test_tower_depth_conflicts_preflight_and_old_source_locks(self):
        for count,amount in [(0,1),(1,3),(2,5),(3,5),(7,13)]:
            cfg = {'towerCount':count,'towerTiles':amount}
            with self.subTest(cfg=cfg):
                self.assertTrue(engine.preflight('C',None,cfg))
                with self.assertRaises(ValueError):
                    engine.generate('C',None,cfg,0)
                cfg['rules'] = {'a':{'mode':'random','min':0,'max':600}}
                self.assertTrue(engine.preflight('C',None,cfg))
        legacy = board([(8,9,z) for z in range(3)],[(8,9,0)])
        lock = {'lockTowers':True}
        self.assertIn('源塔已锁定',' '.join(engine.preflight('B',legacy,lock)))
        with self.assertRaisesRegex(ValueError,'每座至少 4 层'):
            engine.generate('A',legacy,lock,0)
        cfg = {'rules':{'towerCount':{'mode':'random','min':2,'max':6}},
               'towerTiles':6,'towerRatioRange':[6,7]}
        for seed in range(8):
            built = engine.generate('C',None,cfg,seed)
            self.assertIn(built['_metrics']['towerCount'],(2,3))
            self.assertEqual(built['_metrics']['towerTiles'],6)

    def test_single_sided_actual_ratio_and_numeric_rule_intersection(self):
        full = {'a':6,'b':0,'towerCount':1,'layers':0,'towerRatioMin':99.5}
        built = engine.generate('C',None,full,1)
        self.assertEqual(built['_metrics']['towerTiles'],6)
        self.assertTrue(engine.preflight('C',None,dict(full,towerRatioMax=100)))
        # In a scratch plan, the numerical tower budget starts at 20% of
        # the configured total. Adding three tower tiles to six gives 9/30.
        cfg = {'a':30,'b':0,'rules':{'towerTiles':{'mode':'increase','value':3}},
               'towerRatioMin':29.9,'towerRatioMax':30.1}
        self.assertEqual(engine.preflight('C',None,cfg),[])
        built = engine.generate('C',None,cfg,1)
        self.assertEqual(built['_metrics']['towerTiles'],9)
        self.assertEqual(engine.validate_candidate('C',built,params=cfg),[])

    def test_n6226_four_singleton_towers_and_low_ratio_regeneration(self):
        # The four corner markers on historical N0037 were single-level towers.
        towers = [(2,13,1,0),(2,16,1,3),(8,16,2,2),(14,13,1,0),(14,16,1,1)]
        corners = board([(x,y,z) for x,y,h,d in towers for z in range(h)],
                        [(x,y,d) for x,y,h,d in towers])
        issue = ' '.join(engine.validate(decode(encode(corners,'old37'))))
        for x,y,h,_ in towers:
            if h == 1:
                self.assertIn(f'({x},{y}) 1 层',issue)
        path = Path.home()/'tileleveltemplate/Template/n6226_m.bytes'
        if not path.is_file():
            return
        raw = path.read_bytes()
        source = decode(raw)
        cfg = {'quantityMode':'combined','layerTargets':[{'layer':1}],
               'rules':{'towerRatio':{'mode':'random','min':0,'max':10}}}
        self.assertEqual(engine.preflight('A',source,cfg),[])
        for seed in (15994713067929188166,0,1,2,3):
            candidate = engine.generate('A',source,cfg,seed)
            metric = candidate['_metrics']
            self.assertEqual(metric['metricVersion'],4)
            self.assertLessEqual(metric['towerTiles'],10)
            count = len(candidate['towers'])
            self.assertTrue(all(h >= (4 if count==1 else 3 if count==2 else 2)
                                for _,_,h,_ in engine._parts(candidate)[1]))
            readback = decode(encode(candidate,'new37',raw))
            self.assertEqual(engine.validate_candidate('A',readback,source,params=cfg,lineage=candidate),[])

    def test_new_and_moved_safety_region(self):
        for seed in range(12):
            out=engine.generate('C',None,{},seed)
            self.assertTrue(all(2<=t['x']<=14 and 2<=t['y']<=16 for t in out['tiles']+out['towers']))
        original=board([(1,9,0),(8,9,0),(15,9,0),(2,9,1),(8,8,1),(14,9,1)])
        for i,t in enumerate(original['tiles']):
            t['index']=i
        self.assertEqual(engine.validate(original,original),[])
        for mutation in ('type','identity','move'):
            bad=copy.deepcopy(original)
            if mutation=='type':
                bad['tiles'][0]['tile_id']=-11
            elif mutation=='identity':
                bad['tiles'][0]['index']=1
            else:
                bad['tiles'][0]['y']=10
            self.assertIn('安全区',' '.join(engine.validate(bad,original)))
        self.assertIn('安全区',' '.join(engine.validate(original)))

    @unittest.skipUnless((REAL/'hr0029_m.bytes').is_file(), "Optional project fixture unavailable")
    def test_hr0029_seeds_a_evidence_and_tower_marker_conservation(self):
        src=decode((REAL/'hr0029_m.bytes').read_bytes())
        baseline=engine.metrics(src)
        a=engine.generate('A',src,{},1)
        m=a['_metrics']
        self.assertGreaterEqual(m['outlineDelta'],15)
        self.assertGreaterEqual(m['alignedHighlightDelta'],4)
        self.assertGreaterEqual(m['revealDelta'],5)
        self.assertEqual(sum(m['revealWaves']),len(a['tiles']))
        self.assertEqual(sum(m['sourceRevealWaves']),len(src['tiles']))
        self.assertEqual(m['revealPaired'][0]['candidate'],m['highlightCount'])
        self.assertTrue(engine.validate_candidate('A',a,src,params={'aMinReveal':100}))
        p={'quantityMode':'ordinaryOnly','rules':{'b':{'mode':'increase','value':18}}}
        out=engine.generate('B',src,p,0)
        m=out['_metrics']
        self.assertEqual((m['towerA'],m['towerB'],m['ordinaryB']),
                         (baseline['towerA'],baseline['towerB'],baseline['ordinaryB']+18))
        anchors={engine._xy(t) for t in out['towers']}
        self.assertTrue(all(t.get('index') is not None for t in out['tiles'] if engine._xy(t) in anchors))
        forged=copy.deepcopy(out)
        t1=next(t for t in forged['tiles'] if engine._xy(t) in anchors)
        t2=next(t for t in forged['tiles'] if engine._xy(t) not in anchors and t['tile_id']==-11)
        t1['tile_id'],t2['tile_id']=t2['tile_id'],t1['tile_id']
        self.assertIn('塔内',' '.join(engine.validate_candidate('B',forged,src,params=p)))

    @unittest.skipUnless((REAL/'ntxkd021_m.bytes').is_file(), "Optional project fixture unavailable")
    def test_index_locks_and_source_relative_width_height_visible_area(self):
        src=decode((REAL/'ntxkd021_m.bytes').read_bytes())
        original=engine.metrics(src)
        for cfg in ({'widthDelta':-2,'heightDelta':2},
                    {'layerTargets':[{'layer':3,'widthDelta':-2,'heightDelta':2,'visibleDelta':4}]},
                    {'layerTargets':[{'layer':6,'visibleDelta':-8}]},
                    {'lockedIndices':[4,12,16]}):
            out=engine.generate('B',src,cfg,0)
            self.assertFalse(engine.validate_candidate('B',out,src,params=cfg))
            for k in ('width','height'):
                if k+'Delta' in cfg:
                    self.assertEqual(out['_metrics'][k],original[k]+cfg[k+'Delta'])
            for layer in cfg.get('layerTargets',[]):
                z=str(layer['layer']-1)
                for k,metric in [('width','layerWidths'),('height','layerHeights'),('visible','visibleAreas')]:
                    if k+'Delta' in layer:
                        self.assertEqual(out['_metrics'][metric][z],original[metric][z]+layer[k+'Delta'])
            if cfg.get('lockedIndices'):
                for i in cfg['lockedIndices']:
                    t=next(t for t in out['tiles'] if t.get('index')==i)
                    self.assertEqual(engine._point(t),engine._point(src['tiles'][i]))
                    self.assertEqual(t['tile_id'],src['tiles'][i]['tile_id'])
                tampered=copy.deepcopy(out)
                next(t for t in tampered['tiles'] if t.get('index')==4).pop('index')
                self.assertIn('锁定',' '.join(engine.validate_candidate('B',tampered,src,params=cfg)))

    def test_single_layer_with_ordinary_cards_requires_stacking(self):
        params={'a':21,'b':0,'layers':1,'towerCount':0}
        self.assertIn('至少 2',' '.join(engine.preflight('C',None,params)))
        with self.assertRaisesRegex(ValueError,'上层堆叠'):
            engine.generate('C',None,params,2)
        source=board([(x,y,0) for x in range(2,15,2) for y in (7,9,11)])
        candidate=engine.generate('B',source,{},11)
        self.assertEqual(candidate['_metrics']['layers'],2)
        self.assertEqual(engine.validate_candidate('B',candidate,source),[])

    def test_exposed_corner_cards_block_edits_and_replacements(self):
        candidate=board([(3,9,0),(13,9,0),(7,9,0),(9,9,0),(8,8,1),(8,10,1)])
        for i in (0,2,4):
            candidate['tiles'][i]['tile_id']=engine.B
        before=engine.validate_candidate('C',candidate)
        self.assertIn('2 张孤立非塔 A/B',' '.join(before))
        self.assertIn('(3,9)',' '.join(before))
        self.assertIn('(13,9)',' '.join(before))
        for i in (0,1):
            candidate['tiles'][i]['z']=2
        # The same two tiles now need support below; the exposed top is legal.
        invalid=' '.join(engine.validate(candidate))
        self.assertIn('承接',invalid)
        self.assertNotIn('孤立',invalid)

    def test_protected_only_preflight_explains_movable_budget(self):
        source=board([(7,9,0),(9,9,0),(8,9,1)])
        for tile in source['tiles']:
            tile['tile_id']=1005
        self.assertEqual(engine.metrics(source)['movableTiles'],0)
        self.assertIn('3/3',' '.join(engine.preflight('B',source,{})))
        self.assertEqual(engine.preflight('B',source,{'a':6}),[])
        real=Path.home()/'tileleveltemplate/Template/tempzm0035v2_m.bytes'
        if real.is_file():
            real_source=decode(real.read_bytes())
            self.assertEqual(engine.metrics(real_source)['protectedTiles'],54)
            issue=' '.join(engine.preflight('B',real_source,{}))
            self.assertIn('54/54',issue)
            self.assertIn('增加普通 A/B',issue)
            self.assertIn('更换源模板',issue)

    def test_b_requires_reveal_change_even_when_tiles_move(self):
        def unit(x,y):
            return [(x-1,y,0),(x+1,y,0),(x,y,1)]
        source=board(unit(5,9)+unit(11,9))
        rearranged=board(unit(5,6)+unit(11,12))
        self.assertEqual(engine.validate(rearranged),[])
        compared=engine.metrics(rearranged,source)
        self.assertEqual(compared['sourceRevealWaves'],compared['revealWaves'])
        self.assertEqual(compared['revealTimingChanged'],0)
        self.assertIn('揭露',' '.join(engine.validate_candidate('B',rearranged,source)))

    @unittest.skipUnless((REAL/'hr0029_m.bytes').is_file(), "Optional project fixture unavailable")
    def test_explicit_quantity_and_index_change_report_after_edit(self):
        src=decode((REAL/'hr0029_m.bytes').read_bytes())
        cfg={'quantityMode':'ordinaryOnly','rules':{'b':{'mode':'increase','value':18}}}
        out=engine.generate('B',src,cfg,0)
        self.assertEqual(out['_metrics']['addedTiles'],18)
        self.assertEqual(out['_metrics']['removedTiles'],0)
        self.assertEqual(out['_metrics']['convertedTiles'],0)
        forged=copy.deepcopy(out)
        converted=[t for t in forged['tiles'] if t['tile_id']==-11][:3]
        for t in converted:
            t['tile_id']=-10
        errors=engine.validate_candidate('B',forged,src,params=cfg)
        self.assertIn('实际 15',' '.join(errors))
        switched=engine.generate('B',src,{'quantityMode':'preserveTotal','b':18},0)
        self.assertEqual((switched['_metrics']['convertedTiles'],switched['_metrics']['addedTiles'],
                          switched['_metrics']['removedTiles']),(18,0,0))
        single=board([(8,9,z) for z in range(3)],[(8,9,0)])
        for i,t in enumerate(single['tiles']):
            t['index']=i
        changed=copy.deepcopy(single)
        changed['towers'][0]['direction']=1
        self.assertEqual(engine.metrics(changed,single)['movedTiles'],3)

    def test_preflight_separates_hard_conflicts_from_search(self):
        for cfg in ({'towerCount':0,'towerTiles':18,'rules':{'a':{'mode':'random','min':0,'max':600}}},
                    {'towerCount':1,'symmetry':'center'}, {'towerCount':0,'towerTiles':18},
                    {'a':13},{'a':180,'b':0,'towerCount':0,'layers':1}):
            self.assertTrue(engine.preflight('C',None,cfg))
        self.assertEqual(engine.preflight('C',None,{'towerCount':4,'symmetry':'center',
                         'towerRatioMin':15,'towerRatioMax':20}),[])
        self.assertEqual(engine.preflight('C',None,{'rules':{'a':{'mode':'random','min':0,'max':90}}}),[])

    def test_protected_cards_keep_type_coordinates_index_and_unknown_fields(self):
        # Default to a local fixture with three fixed faces. A real puzzle
        # can also be supplied explicitly for an additional integration run.
        import os
        sample=os.environ.get('BATCH_PUZZLE_FIXTURE')
        if sample:
            raw=Path(sample).read_bytes()
        else:
            puzzle=engine.generate('C',None,dict(a=72,b=0,towerCount=0,towerTiles=0),1)
            for tile in puzzle['tiles'][:3]:
                tile['tile_id']=1001
            raw=encode(puzzle,'protected')
        # Add opaque future-schema data to an already protected marker,
        # then compare bytes after generation, sorting and decode/encode.
        initial=decode(raw)
        marked=next(t['index'] for t in initial['tiles'] if t['protected'])
        tile_index=-1
        pieces=[]
        for field in parse_fields(raw):
            if field.number==6:
                tile_index+=1
                if tile_index==marked:
                    pieces.append(message(6,field.value+integer(11,314159)))
                    continue
            pieces.append(field.raw)
        raw=b''.join(pieces)
        src=decode(raw)
        locked=[t for t in src['tiles'] if t['protected']]
        self.assertTrue(locked)
        for mode in ('A','B'):
            out=engine.generate(mode,src,{},1)
            indexed={t.get('index'):t for t in out['tiles']}
            for tile in locked:
                actual=indexed[tile['index']]
                self.assertEqual(tuple(actual[k] for k in ('x','y','z','tile_id')),
                                 tuple(tile[k] for k in ('x','y','z','tile_id')))
            emitted=encode(out,'new',raw)
            decoded=decode(emitted)
            self.assertEqual(engine.validate(decoded),[])
            records=[field for field in parse_fields(emitted) if field.number==6]
            original=src['tiles'][marked]
            found=next(t['index'] for t in decoded['tiles']
                       if all(t[k]==original[k] for k in ('x','y','z','tile_id')))
            self.assertIn(integer(11,314159),[f.raw for f in parse_fields(records[found].value)])


if __name__=='__main__':
    unittest.main()
