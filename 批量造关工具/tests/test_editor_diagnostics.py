"""Checks shared editor geometry against known cover and support configurations."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import engine


def board(points, towers=()):
    return {'tiles': [dict(x=x, y=y, z=z, tile_id=-10) for x, y, z in points],
            'towers': [dict(x=x, y=y, direction=d) for x, y, d in towers]}


class EditorDiagnosticsTests(unittest.TestCase):
    def test_multiple_pairs_and_an_unsupported_upper_tile(self):
        template = board([(4, 5, 0), (4, 5, 1), (4, 5, 4), (10, 10, 3)])
        warnings = engine._editor_structure_warnings(template)
        self.assertEqual(len([s for s in warnings if '全遮盖' in s]), 2)
        self.assertEqual(len([s for s in warnings if '悬空' in s]), 2)
        self.assertIn('悬空：第 5 层 (4,5) 紧邻下层无牌面承接', warnings)
        self.assertIn('全遮盖：(4,5) 第 2 层与第 5 层的非塔牌完全重合', warnings)

    def test_intermediate_edge_contact_and_expanding_tower(self):
        points = [(4, 4, 0), (4, 4, 2), (6, 4, 0), (6, 4, 1)]
        for crop in [False, True]:
            with self.subTest(crop=crop):
                into = engine._editor_structure_warnings(board(points, [(6, 4, 1)]), crop)
                away = engine._editor_structure_warnings(board(points, [(6, 4, 3)]), crop)
                self.assertEqual(into, [])
                self.assertEqual(away, ['全遮盖：(4,4) 第 1 层与第 3 层的非塔牌完全重合',
                                        '悬空：第 3 层 (4,4) 紧邻下层无牌面承接'])

    def test_combined_obscuration_is_not_a_full_cover_pair(self):
        template = board([(4, 4, 0), (3, 4, 1), (5, 4, 1)])
        self.assertEqual(engine._editor_structure_warnings(template), [])
