import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import engine
from board_codec import decode, encode


class CenterDirectionTests(unittest.TestCase):
    regions = ['top', 'left', 'center', 'right', 'bottom']
    base = dict(towerRegions=regions, towerCount=5, towerTiles=18)

    def test_single_axis_center_stack_and_outer_stack_through_export(self):
        for side,outer_options in [('top',(0,2)),('left',(1,3))]:
            for center_direction in range(4):
                for seed in range(12):
                    outer_direction = outer_options[seed%2]
                    params = dict(towerRegions=[side,'center'],towerCount=2,towerTiles=8,
                                  centerTowerDirection=center_direction,towerDirection=outer_direction)
                    with self.subTest(side=side,center=center_direction,seed=seed):
                        self.assertEqual(engine.preflight('C',None,params),[])
                        board = decode(encode(engine.generate('C',None,params,seed),'twoTowers'))
                        towers = engine._parts(board)[1]
                        self.assertEqual(len(towers),2)
                        self.assertEqual(sum(t[2] for t in towers),8)
                        by_region = {engine._sector(x,y,17,19):(x,y,d) for x,y,_,d in towers}
                        self.assertEqual(by_region[side][2],outer_direction)
                        self.assertEqual(by_region['center'][2],center_direction)
                        if center_direction not in outer_options:
                            self.assertEqual(by_region['center'][:2],(8,9))
                        self.assertEqual(engine.validate_candidate('C',board,params=params),[])

    def test_only_unpaired_canvas_center_has_direction_exemption(self):
        regions=('top','center')
        self.assertTrue(engine._regional_tower_policy([(8,3,4,0),(8,9,4,1)],regions,0,17,19,1))
        for outer,center in [((8,3,4,1),(8,9,4,1)),((8,3,4,0),(8,8,4,1))]:
            self.assertFalse(engine._regional_tower_policy([outer,center],regions,None,17,19,1))

    def test_five_towers_across_seeds(self):
        for direction in (0, 1, 2, 3, None):
            params = dict(self.base)
            if direction is not None:
                params['centerTowerDirection'] = direction
            self.assertEqual(engine.preflight('C', None, params), [])
            for seed in range(12):
                with self.subTest(direction=direction, seed=seed):
                    generated = engine.generate('C', None, params, seed)
                    board = decode(encode(generated, 'center-direction'))
                    towers = engine._parts(board)[1]
                    self.assertEqual(len(towers), 5)
                    self.assertEqual(sum(t[2] for t in towers), 18)
                    center, = [t for t in towers if t[:2] == (8, 9)]
                    if direction is not None:
                        self.assertEqual(center[3], direction)
                    outside = set(towers) - {center}
                    for axis in ('x', 'y'):
                        self.assertEqual({(*engine._mirror(x, y, (16, 18), axis),
                                           h, engine._direction(d, axis)) for x, y, h, d in outside}, outside)
                    self.assertEqual(engine.validate_candidate('C', board, params=params), [])

    def test_locked_source_and_changed_center_direction(self):
        params = dict(self.base, centerTowerDirection=1)
        source = engine.generate('C', None, params, 0)
        locked = dict(params, lockTowers=True)
        self.assertEqual(engine.preflight('B', source, locked), [])
        changed = dict(locked, centerTowerDirection=3)
        self.assertIn('锁定', ''.join(engine.preflight('B', source, changed)))
        self.assertTrue(engine.validate_candidate('C', source, params=changed))
        with self.assertRaisesRegex(ValueError, '锁定'):
            engine.generate('B', source, changed, 0)

    def test_center_only_and_legacy_settings(self):
        source_params = dict(towerRegions=['center'], towerCount=1, towerTiles=5, towerDirection=2)
        for override in ({}, {'centerTowerDirection': 1}):
            params = dict(source_params, **override)
            expected = params.get('centerTowerDirection', 2)
            self.assertEqual(engine._parts(engine.generate('C', None, params, 1))[1], [(8, 9, 5, expected)])
        for value in (True, '1', 4, -1):
            self.assertTrue(engine.preflight('C', None, dict(self.base, centerTowerDirection=value)))
