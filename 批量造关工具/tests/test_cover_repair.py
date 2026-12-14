"""Geometry, grouping and provenance of local batch repairs."""
from collections import Counter
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import board_codec
from cover_repair.geometry import analyze
from crop_cover_repair import repair


def source(tiles, heads=()):
    board = dict(tiles=[dict(x=x, y=y, z=z, tile_id=k) for x, y, z, k in tiles],
                 towers=[dict(x=x, y=y, direction=d) for x, y, d in heads])
    return board_codec.encode(board, 'original')


class CoverRepairTests(unittest.TestCase):
    def test_tower_shift_only_blocks_gap_with_positive_overlap(self):
        # The first member stays at the base even when its source Z is nonzero.
        raw = source([(4,4,0,-10),(4,4,2,-10),(6,4,1,-10)], [(6,4,1)])
        self.assertEqual(len(analyze(board_codec.decode(raw))['issues']), 1)
        for direction, expected in [(1, 0), (0, 1), (3, 1)]:
            with self.subTest(direction=direction):
                raw = source([(4, 4, 0, -10), (4, 4, 2, -10), (6, 4, 0, -10), (6, 4, 1, -10)], [(6, 4, direction)])
                self.assertEqual(len(analyze(board_codec.decode(raw))['issues']), expected)

    def test_tower_fallback_preserves_rank_grouping_and_roundtrip(self):
        heads = [(4, 12, 0), (8, 12, 0), (12, 12, 0)]
        tiles = [(x, y, z, -10) for (x, y, _), n in zip(heads, (2, 4, 2)) for z in range(n)]
        for x, kind in zip((2, 5, 8, 11, 14), (-11, -11, -11, -10, -10)):
            tiles.extend([(x, 2, 0, -10), (x, 2, 1, kind)])
        raw = source(tiles, heads)
        result = repair(board_codec.decode(raw), 'current', raw)
        self.assertEqual(result['status'], 'repaired', result)
        encoded = board_codec.encode(result['board'], 'current', raw, crop=True)
        self.assertEqual(board_codec.content_digest(encoded), result['content'])
        current = analyze(board_codec.decode(encoded))
        self.assertFalse(current['issues'])
        self.assertEqual(Counter(t['tile_id'] for t in current['tiles']), {-10: 12, -11: 3})
        self.assertEqual(Counter(t['tower_index'] for t in current['tiles'] if t['tower_index'] is not None),
                         {0: 3, 1: 4, 2: 3})

    def test_exhausted_budget_keeps_original_and_explains_grouping(self):
        raw = source([(4, 4, z, -10) for z in (0, 1)])
        board = board_codec.decode(raw)
        with patch('cover_repair.search.PHASE_NODES', 0):
            result = repair(board, 'current', raw)
        self.assertEqual(board, board_codec.decode(raw))
        self.assertEqual(result['status'], 'unrepairable')
        self.assertIn('预算', result['reason'])
        self.assertIn('未按三张成组', result['reason'])
