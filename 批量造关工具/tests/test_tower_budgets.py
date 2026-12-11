from pathlib import Path
from itertools import product
import random
import tempfile
import unittest

from benchmark_workflow import engine, queued
from board_codec import decode, encode, integer, message


def source_with_protected_head(params,xy):
    board = engine.generate('C',None,params,0)
    return decode(marked_tower_bytes(board,{xy}))


def marked_tower_bytes(board,anchors):
    data = encode(board,'source')
    for head in board['towers']:
        if (head['x'],head['y']) in anchors:
            row = integer(1,head['x'])+integer(2,head['y'])+integer(3,head['direction'])
            data = data.replace(message(7,row),message(7,row+message(17,b'opaque')))
    assert {t[:2] for t in engine._protected_heads(decode(data))}==anchors
    return data


class TowerBudgetTests(unittest.TestCase):
    groups = dict(normalStyle='groups', groupLayout='row', groupCount=2, groupTiles=[8,10],
                  layers=4, b=0, towerCount=1)

    def test_two_protected_orbits_reserve_space_for_each_other(self):
        pair = dict(towerRegions=['top'],towerCount=2)
        original = engine.generate('C',None,dict(pair,a=36,b=0,layers=4,towerTiles=7),9)
        raw = marked_tower_bytes(original,{(8,3),(8,7)})
        source = decode(raw)
        for n in (10,15):
            invalid = dict(pair,towerTiles=n)
            self.assertIn('9 张',''.join(engine.preflight('B',source,invalid)))
            with self.assertRaisesRegex(ValueError,'9 张'):
                engine.generate('B',source,invalid,0)
        variable = dict(pair,rules={'towerTiles':dict(mode='random',min=7,max=15)})
        self.assertEqual(engine.preflight('B',source,variable),[])
        observed = set()
        for seed in range(12):
            board = engine.generate('B',source,variable,seed)
            actual = decode(encode(board,'collision',raw))
            towers = engine._parts(actual)[1]
            self.assertEqual(set(engine._protected_heads(actual)),{(8,3,2),(8,7,0)})
            self.assertEqual(engine.validate_candidate('B',board,source,params=variable),[])
            observed.add(sum(t[2] for t in towers))
        self.assertEqual(observed,{7,8,9})

    def test_joint_height_allocation_matches_brute_force_with_independent_pairs(self):
        orbits = (((8,3,2),),((8,7,0),),((2,3,2),),((2,7,0),))
        sizes,limits = (1,1,1,1,2),(7,7,6,6,5)
        _,mask = engine._joint_heights(orbits,3,sizes,limits)
        expected = set()
        for heights in product(*(range(3,cap+1) for cap in limits)):
            if all(engine._separate_orbits(o,heights[i],orbits[j],heights[j])
                   for i,o in enumerate(orbits) for j in range(i)):
                expected.add(sum(s*h for s,h in zip(sizes,heights)))
        self.assertEqual({n for n in range(mask.bit_length()) if mask >> n & 1},expected)
        for n in expected:
            heights = engine._place_head_heights(orbits,3,sizes,limits,n,random.Random(n))
            self.assertEqual(sum(s*h for s,h in zip(sizes,heights)),n)
            self.assertTrue(all(engine._separate_orbits(o,heights[i],orbits[j],heights[j])
                                for i,o in enumerate(orbits) for j in range(i)))

    def test_center_ring_intersects_independent_tower_parity_across_range_cutoff(self):
        base = dict(a=51,b=0,normalStyle='ring',symmetry='center',towerCount=2,towerRegions=['topLeft','topRight'])
        for end in (127,128):
            invalid = dict(base,rules={'towerTiles':dict(mode='random',min=0,max=end)})
            self.assertIn('偶数张非塔牌',''.join(engine.preflight('C',None,invalid)))
            for params in (dict(invalid,a=54),dict(invalid,towerCount=1,towerRegions=['center'])):
                self.assertEqual(engine.preflight('C',None,params),[])
                board = engine.generate('C',None,params,1)
                self.assertEqual(engine.validate_candidate('C',board,params=params),[])

    def test_random_counts_respect_single_center_capacity_by_direction(self):
        base = dict(a=72,b=0,layers=4,towerRegions=['center'],
                    rules={'towerCount':dict(mode='random',min=1,max=2)})
        for amount,direction,counts in [(48,None,{2}),(42,1,{2}),(42,0,{1,2})]:
            params = dict(base,towerTiles=amount,centerTowerDirection=direction)
            self.assertEqual(engine.preflight('C',None,params),[])
            self.assertEqual({engine._plan('C',None,params,random.Random(i))[3]
                              for i in range(32)},counts)
            for seed in range(8):
                board = decode(encode(engine.generate('C',None,params,seed),'center'))
                towers = engine._parts(board)[1]
                self.assertIn(len(towers),counts)
                self.assertEqual(sum(t[2] for t in towers),amount)
                self.assertEqual(engine.validate_candidate('C',board,params=params),[])

    def test_protected_head_requires_a_compatible_direction_or_a_mirror_partner(self):
        source = source_with_protected_head(dict(a=36,b=0,towerCount=3,towerTiles=8,symmetry='x'),(8,5))
        self.assertEqual(engine._protected_heads(source),((8,5,2),))
        wrong = dict(towerCount=1,towerTiles=4,towerDirection=0)
        for region in ({'towerRegions':['top']},{'towerRegion':'top'}):
            params = dict(wrong,**region)
            for rules in ({},{'a':dict(mode='random',min=36,max=600)}):
                self.assertIn('扩展字段',''.join(engine.preflight('B',source,dict(params,rules=rules))))
            with self.assertRaisesRegex(ValueError,'扩展字段'):
                engine.generate('B',source,params,0)
        for params in [dict(wrong,towerRegions=['top'],towerDirection=None),
                       dict(wrong,towerRegions=['top'],towerDirection=2),
                       dict(wrong,towerRegions=['top','bottom'],towerCount=2,towerTiles=6)]:
            self.assertEqual(engine.preflight('B',source,params),[])
            board = engine.generate('B',source,params,0)
            self.assertEqual(engine._protected_heads(board),((8,5,2),))
            self.assertEqual(engine.validate_candidate('B',board,source,params=params),[])
        variable = dict(towerRegions=[],towerTiles=6,towerDirection=0,
                        rules={'towerCount':dict(mode='random',min=1,max=2)})
        self.assertEqual(engine.preflight('B',source,variable),[])
        self.assertEqual({engine._plan('B',source,variable,random.Random(i))[3] for i in range(32)},{2})

    def test_protected_center_uses_independent_direction(self):
        params = dict(towerRegions=['top','center'],towerCount=2,towerTiles=8,
                      towerDirection=0,centerTowerDirection=1)
        source = source_with_protected_head(params,(8,9))
        for preferred in (None,1):
            allowed = dict(params,centerTowerDirection=preferred)
            self.assertEqual(engine.preflight('B',source,allowed),[])
            self.assertEqual(engine._protected_heads(engine.generate('B',source,allowed,0)),((8,9,1),))
        self.assertIn('方向',''.join(engine.preflight('B',source,dict(params,centerTowerDirection=3))))

    def test_protected_anchor_height_uses_both_projections_and_keeps_other_tower_capacity(self):
        source = source_with_protected_head(dict(a=36,b=0,towerCount=3,towerTiles=8,symmetry='x'),(8,5))
        params = dict(towerCount=1,towerRegions=['top'],towerDirection=2)
        # At 15 layers the editor projection still fits, but the client extends past y=10.
        self.assertLess(engine._rect(8,5,15,2,False)[3],10)
        self.assertGreater(engine._rect(8,5,15,2,True)[3],10)
        for rules in ({},{'a':dict(mode='random',min=36,max=600)}):
            invalid = dict(params,towerTiles=15,rules=rules)
            self.assertIn('14 张',''.join(engine.preflight('B',source,invalid)))
            with self.assertRaisesRegex(ValueError,'14 张'):
                engine.generate('B',source,invalid,0)
        for setting in (dict(towerTiles=14),dict(rules={'towerTiles':dict(mode='random',min=14,max=15)})):
            allowed = dict(params,**setting)
            self.assertEqual(engine.preflight('B',source,allowed),[])
            for seed in range(8):
                board = engine.generate('B',source,allowed,seed)
                self.assertEqual(engine._parts(board)[1],[(8,5,14,2)])
        # The same protected stack on a full canvas can pass the previous half boundary.
        unrestricted = dict(params,towerRegions=[],towerTiles=15)
        self.assertEqual(engine.preflight('B',source,unrestricted),[])
        self.assertEqual(engine._parts(engine.generate('B',source,unrestricted,0))[1],[(8,5,15,2)])
        multiple = dict(params,a=72,towerCount=3,towerTiles=60)
        self.assertEqual(engine.preflight('B',source,multiple),[])
        for seed in range(8):
            board = engine.generate('B',source,multiple,seed)
            towers = engine._parts(board)[1]
            self.assertEqual(sum(t[2] for t in towers),60)
            self.assertLessEqual(next(t[2] for t in towers if t[:2]==(8,5)),14)
            self.assertEqual(engine.validate_candidate('B',board,source,params=multiple),[])

    def test_protected_pair_spends_equal_heights_and_accepts_remainders_with_a_third_tower(self):
        source = source_with_protected_head(dict(a=36,b=0,towerCount=2,towerTiles=8,towerRegions=['top']),(4,2))
        pair = dict(towerCount=2,towerRegions=['top'])
        for rules in ({},{'a':dict(mode='random',min=36,max=600)}):
            invalid = dict(pair,towerTiles=9,rules=rules)
            self.assertIn('等高镜像组',''.join(engine.preflight('B',source,invalid)))
            with self.assertRaisesRegex(ValueError,'等高镜像组'):
                engine.generate('B',source,invalid,0)
        wide = dict(pair,rules={'layers':dict(mode='random',min=2,max=18),
                                'towerTiles':dict(mode='random',min=6,max=30)})
        for ratio in ({'towerRatio':25},{'towerRatioRange':[24,26]}):
            self.assertIn('等高镜像组',''.join(engine.preflight('B',source,dict(wide,**ratio))))
        self.assertEqual(engine.preflight('B',source,dict(wide,towerRatio=28)),[])
        variable = dict(pair,rules={'towerTiles':dict(mode='random',min=8,max=10)})
        self.assertEqual(engine.preflight('B',source,variable),[])
        observed = set()
        for seed in range(12):
            board = engine.generate('B',source,variable,seed)
            towers = engine._parts(board)[1]
            self.assertEqual({t[:2] for t in towers},{(4,2),(12,2)})
            self.assertEqual(towers[0][2],towers[1][2])
            self.assertEqual(engine.validate_candidate('B',board,source,params=variable),[])
            observed.add(sum(t[2] for t in towers))
        self.assertEqual(observed,{8,10})
        # Both stacks project inward. Sixteen layers can touch, seventeen would overlap.
        boundary = dict(pair,a=72,towerTiles=32)
        self.assertEqual(engine.preflight('B',source,boundary),[])
        self.assertEqual([t[2] for t in engine._parts(engine.generate('B',source,boundary,0))[1]],[16,16])
        self.assertIn('32 张',''.join(engine.preflight('B',source,dict(boundary,towerTiles=34))))
        third = dict(pair,towerCount=3,towerTiles=9)
        self.assertEqual(engine.preflight('B',source,third),[])
        board = engine.generate('B',source,third,0)
        self.assertEqual(sum(t[2] for t in engine._parts(board)[1]),9)
        self.assertEqual(engine.validate_candidate('B',board,source,params=third),[])

    def test_wide_tile_range_filters_impossible_heights_before_placement(self):
        for setting in ({}, {'towerRegions':[]}):
            params = dict(self.groups, rules={'a':dict(mode='random', min=24, max=3999)}, **setting)
            self.assertEqual(engine.preflight('C',None,params),[])
            projections = [engine._plan('C',None,params,random.Random(i))[:6] for i in range(80)]
            limit = engine._tower_height_bound(params,None,True)
            self.assertLess(limit,100)
            self.assertTrue(all(6<=height<=limit and ordinary==18 and a==ordinary+height
                                for a,_,_,_,height,ordinary in projections))
            self.assertGreater(len({p[4] for p in projections}),1)
            self.assertIn('画布', ''.join(engine.preflight('C',None,dict(params,a=3999))))
        with tempfile.TemporaryDirectory() as folder:
            report, hashes = queued(Path(folder),1,3,params)
            self.assertEqual((report['status'],report['done'],len(set(hashes))),('completed',3,3))

    def test_bounded_orbits_can_spend_last_two_tiles(self):
        sizes = (1,2,4)
        for limits in ((2,3,4),(3,2,4),(4,4,4)):
            expected = {a+2*b+4*c for a in range(2,limits[0]+1) for b in range(2,limits[1]+1)
                        for c in range(2,limits[2]+1)}
            mask = engine._height_amounts(2,sizes,limits)
            self.assertEqual({n for n in range(mask.bit_length()) if mask >> n & 1},expected)
        for seed in range(20):
            heights=engine._tower_heights(sizes,2,27,4,random.Random(seed))
            self.assertEqual(sum(a*b for a,b in zip(sizes,heights)),27)
            self.assertTrue(all(2<=n<=4 for n in heights))

    def test_only_legacy_towers_need_axis_compatible_with_group_budgets(self):
        old = dict(self.groups, a=24, towerDirection=0)
        self.assertIn('共同对称', ''.join(engine.preflight('C',None,old)))
        for p in (dict(old,towerRegions=[]),dict(old,towerDirection=1)):
            self.assertEqual(engine.preflight('C',None,p),[])
            board = decode(encode(engine.generate('C',None,p,0),'sharedAxis'))
            self.assertEqual(engine.validate_candidate('C',board,params=p),[])

    def test_legacy_integer_percentages_round_individually(self):
        base = dict(a=180,b=0,layers=5,towerCount=4,towerRegions=[])
        legacy = dict(base,rules={'towerRatio':dict(mode='random',min=21,max=22)})
        for amount,seed in [(38,2),(39,0),(40,2)]:
            p = dict(base,towerTiles=amount)
            board = decode(encode(engine.generate('C',None,p,seed),'percent'))
            errors = engine.validate_candidate('C',board,params=legacy)
            if amount==39:
                self.assertIn('百分比', ''.join(errors))
                self.assertEqual(engine.edit_errors(board),[])
            else:
                self.assertEqual(errors,[])
            self.assertEqual(engine.validate_candidate('C',board,params=dict(base,towerRatioRange=[21,23])),[])
