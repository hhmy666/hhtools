import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import engine
from board_codec import decode, encode


class TowerRegionTests(unittest.TestCase):
    def test_distinct_regions_and_budget_conflicts(self):
        sides = ['top','left','right','bottom']
        conflict = {'towerRegions':sides,'towerCount':3}
        self.assertIn('每个位置至少一座',' '.join(engine.preflight('C',None,conflict)))
        for regions in (None,'left',['center','center'],['outside']):
            self.assertTrue(engine.preflight('C',None,{'towerRegions':regions}))
        corners = ['topLeft','topRight','bottomLeft','bottomRight']
        self.assertTrue(engine.preflight('C',None,{'towerRegions':corners,'towerCount':4,'towerTiles':18}))
        # Two opposite side pairs may differ in height, unlike four corner partners.
        p = {'towerRegions':sides,'towerTiles':18}
        b = engine.generate('C',None,p,0)
        towers = engine._parts(b)[1]
        self.assertEqual(len(towers),4)
        self.assertEqual({engine._sector(x,y,17,19) for x,y,h,d in towers},set(sides))
        for axis in ('x','y'):
            self.assertEqual({(*engine._mirror(x,y,(16,18),axis),h,engine._direction(d,axis))
                              for x,y,h,d in towers},set(towers))
        self.assertFalse(engine._regional_tower_policy(towers[:-1],tuple(sides),None,17,19))

    def test_complete_visual_half_and_independent_axes_through_codec(self):
        self.assertFalse(engine._regional_tower_policy([(8,12,10,0)],('bottom',),None,17,19))
        self.assertTrue(engine._regional_tower_policy([(8,13,10,0)],('bottom',),None,17,19))
        p = {'towerRegions':['bottom'],'symmetry':'y','towerCount':2,'towerTiles':18}
        original_raw = encode(engine.generate('C',None,p,0),'tower-source')
        original = decode(original_raw)
        for mode,source in [('C',None),('A',original),('B',original)]:
            with self.subTest(mode=mode):
                self.assertEqual(engine.preflight(mode,source,p),[])
                b = engine.generate(mode,source,p,0)
                n,t = engine._parts(b)
                self.assertIn('y',engine._normal_symmetries(n))
                self.assertEqual({(16-x,y,h,engine._direction(d,'x')) for x,y,h,d in t},set(t))
                self.assertTrue(all(engine._rect(*stack,client)[1]>=10 for stack in t for client in (True,False)))
                self.assertFalse(engine._symmetries(n,t))
                reread = decode(encode(b,'tower-regions',original_raw if source else None))
                self.assertEqual(engine.validate(reread),[])
                self.assertEqual(engine.validate_candidate(mode,reread,source,params=p,lineage=b),[])
                old = dict(symmetry='y',towerRegion='bottom')
                self.assertTrue(engine.validate_candidate(mode,reread,source,params=old,lineage=b))

    def test_half_axis_and_center_heading(self):
        cfg = {'towerRegions':['left'],'symmetry':'x','towerCount':2}
        b = engine.generate('C',None,cfg,0)
        _,tops = engine._parts(b)
        self.assertEqual({(x,18-y,h,engine._direction(d,'y')) for x,y,h,d in tops},set(tops))
        self.assertTrue(all(engine._rect(*stack,c)[2]<=9 for stack in tops for c in (True,False)))
        for direction in range(4):
            cfg = {'a':69,'towerRegions':['center'],'towerCount':1,'towerTiles':5,'symmetry':'center',
                   'towerDirection':direction}
            self.assertFalse(engine.preflight('C',None,cfg))
            self.assertEqual(engine._parts(engine.generate('C',None,cfg,1))[1],[(8,9,5,direction)])
        auto = {'towerRegions':[],'symmetry':'center','towerCount':1,'towerTiles':5}
        self.assertFalse(engine.validate_candidate('C',engine.generate('C',None,auto,1),params=auto))
        self.assertTrue(engine.preflight('C',None,{k:v for k,v in auto.items() if k!='towerRegions'}))

    def test_four_corners_and_center_leave_room_for_four_ordinary_groups(self):
        regions = ['topLeft','topRight','center','bottomLeft','bottomRight']
        p = {'towerRegions':regions,'normalStyle':'groups','groupLayout':'sides','groupCount':4}
        self.assertEqual(engine.preflight('C',None,p),[])
        for seed in range(3):
            b = engine.generate('C',None,p,seed)
            n,t = engine._parts(b)
            self.assertEqual(len(t),5)
            self.assertEqual({engine._sector(x,y,17,19) for x,y,h,d in t},set(regions))
            corners = [stack for stack in t if stack[:2]!=(8,9)]
            self.assertEqual(len(corners),4)
            for axis in ('x','y'):
                self.assertEqual({(*engine._mirror(x,y,(16,18),axis),h,engine._direction(d,axis))
                                  for x,y,h,d in corners},set(corners))
            self.assertEqual(engine.validate_candidate('C',b,params=p),[])

    def test_locked_source_rechecks_regions_and_auto_accepts_own_axis(self):
        orig = engine.generate('C',None,{'towerRegions':['top'],'towerCount':2},0)
        self.assertTrue(engine.preflight('B',orig,{'towerRegions':['bottom'],'lockTowers':True}))
        # No user-selected region: a retained off-center group may use its own axis.
        self.assertTrue(engine._regional_tower_policy([(3,5,4,0),(9,5,4,0)],(),0,17,19))


if __name__=='__main__':
    unittest.main()
