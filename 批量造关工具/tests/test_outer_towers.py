import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import engine
from board_codec import decode, encode


class OutsideTowerTests(unittest.TestCase):
    def test_outer_envelope_of_disjoint_stacks_and_unfolded_tower(self):
        # A diamond-shaped arrangement leaves its center and corners empty.
        normal = {(8,4,0),(4,9,0),(12,9,0),(8,14,0)}
        self.assertTrue(engine._perimeter_error(normal,[(8,9,3,0)]))
        self.assertFalse(engine._perimeter_error(normal,[(3,4,2,0)]))
        self.assertFalse(engine._perimeter_error(normal,[(3,4,7,1)]))
        self.assertTrue(engine._perimeter_error(normal,[(3,4,7,3)]))

    def test_disabled_setting_preserves_existing_layout_and_checked_export_detects_interior(self):
        params = dict(towerRegions=['top','left','center','right','bottom'],towerCount=5,towerTiles=18)
        old = engine.generate('C',None,params,0)
        self.assertEqual(old,engine.generate('C',None,dict(params,towerOutsideNormal=False),0))
        strict = dict(params,towerOutsideNormal=True)
        self.assertTrue(any('外轮廓' in error for error in engine.validate_candidate('C',old,params=strict)))

    def test_four_corners_and_center_export_and_read_back(self):
        params = dict(towerRegions=['topLeft','topRight','center','bottomLeft','bottomRight'],
                      towerOutsideNormal=True,normalStyle='groups',groupLayout='sides',groupCount=4,
                      towerCount=5,towerTiles=18,centerTowerDirection=0)
        self.assertEqual(engine.preflight('C',None,params),[])
        board = decode(encode(engine.generate('C',None,params,0),'outercorners'))
        self.assertEqual(engine.validate_candidate('C',board,params=params),[])
        normal,towers = engine._parts(board)
        corners = engine._perimeter_towers(towers,params['towerRegions'],17,19)
        self.assertEqual(len(corners),4)
        self.assertFalse(engine._perimeter_error(normal,corners))
        self.assertTrue(engine._perimeter_error(normal,[t for t in towers if t not in corners]))

    def test_invalid_outside_configurations(self):
        for values in (dict(towerRegions=['center']),dict(towerRegion='auto'),
                       dict(towerRegions=[],towerCount=0),dict(towerRegions=[],layers=0),
                       dict(towerRegions=[],towerOutsideNormal='false')):
            errors = engine.preflight('C',None,{'towerOutsideNormal':True,**values})
            self.assertIn('沿非塔外圈',' '.join(errors))
