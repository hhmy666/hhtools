import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from board_codec import decode, encode
from engine import VECTORS, validate
from tile_crop import Group, _groups, fit_errors, optimize
from tower_packing import _choices, _fit_outer_line


class TowerRowRetentionTests(unittest.TestCase):
    def test_fixed_row_keeps_full_towers_when_room_remains_for_ordinary_tiles(self):
        towers = [Group((x, 5), (x, 5), 12, 0, tuple(range(12)), 0) for x in (0, 4)]
        stacks = [Group((x, 1), (x, 1), 2, None, (), 0) for x in (0, 4)]
        gap = Group((2, 1), (2, 1), 1, None, (), 0)
        frame = (8, 8)

        # Layer eleven just touches the ordinary row. The twelfth layer displaces the two ordinary tiles in front of that tower.
        # A row still needs ordinary tiles outside it in order to be exterior.
        for normals, depths in [(stacks + [gap], [12, 12]), (stacks, [11, 11])]:
            with self.subTest(depths=depths):
                bits = [1 << (7*y + x) for (x, y) in (g.anchor for g in normals)]
                occupied = sum(bits)
                weights = [occupied, sum(bit for bit, g in zip(bits, normals) if g.count == 2)]
                line = []
                for g in towers:
                    options = _choices(g, 0, 0, occupied, 0, weights, frame, (9, 9), 8, 16, 4)
                    line.append([s for s in options if (s.x, s.y) == g.anchor and s.direction == 0])
                placements = list(_fit_outer_line(towers, line, 1, (0, 5), 0, 0, normals, bits,
                                                  occupied, 0, weights, 4, frame))
                self.assertEqual(len(placements), 1)
                _, plan, keep, _, _ = placements[0]
                self.assertTrue(keep)
                self.assertEqual([n for _, _, _, n in plan], depths)

    def test_n2016_keeps_every_tile_in_an_evenly_spaced_exterior_row(self):
        path = Path.home() / 'tileleveltemplate/Template/n2016_m.bytes'
        if not path.is_file():
            self.skipTest('本机未安装 n2016 模板')
        raw = path.read_bytes()
        source = decode(raw)
        cropped, report = optimize(source)
        board = decode(encode(cropped, 'n2016crop', raw))
        groups = _groups(board)
        towers = sorted((g for g in groups if g.direction is not None), key=lambda g: g.anchor)
        normals = [g for g in groups if g.direction is None]

        self.assertEqual(len(board['tiles']), 93)
        before = {(h['x'], h['y']) for h in source['towers']}
        after = {g.anchor for g in towers}
        self.assertEqual([t for t in cropped['tiles'] if (t['x'], t['y']) not in after],
                         [t for t in source['tiles'] if (t['x'], t['y']) not in before])
        self.assertEqual((report['rotationScope'], report['removed'], report['shortenedTowers']),
                         ('towerDirections', 0, 0))
        self.assertEqual([g.count for g in towers], [9, 9, 9])
        self.assertEqual(len({g.direction for g in towers}), 1)
        xs, ys = zip(*(g.anchor for g in towers))
        self.assertEqual(len(set(ys)), 1)
        self.assertEqual(xs[1] - xs[0], xs[2] - xs[1])
        self.assertGreaterEqual(ys[0], max(g.anchor[1] for g in normals) + 2)
        tips = [5*g.anchor[0] + VECTORS[g.direction][0]*(g.count-1) for g in towers]
        edges = [5*x for x in xs] + tips
        normal_center = min(g.anchor[0] for g in normals) + max(g.anchor[0] for g in normals)
        self.assertLessEqual(abs(min(edges) + max(edges) - 5*normal_center), 5)
        self.assertEqual(fit_errors(board), [])
        diagnostics = validate(board, source, check_groups=False, crop_projection=True)
        self.assertEqual([message for message in diagnostics if message.startswith('塔')], [])
