import unittest

from replay_check import ReplayStep, _prove_suffix, local_clicks, reconstruct_replay
from simulation import OldLuck
from test_simulation import FixedDraw, state_for


class ProofTests(unittest.TestCase):
    def test_conflict_cannot_create_training_board(self):
        board = state_for((1, 1, 1, 2, 2, 2), (0,) * 6, ((),) * 6)
        raw = '10#1:1_9000|20#1:2_541|10#515'
        self.assertEqual(reconstruct_replay(board, None, raw, '12', '5-4').status,
                         'partial_deal_conflict')
        clicks = list(local_clicks(board, None, raw, '12', '5-4'))
        self.assertEqual([(c.pattern, pos) for c, pos, _ in clicks], [(9000, 0), (541, 1)])
        self.assertEqual(len(list(local_clicks(board, None, raw, '12', '5-3'))), 1)
        self.assertEqual(board.removed, 0)

    def test_proof_must_exhaust_competing_paths(self):
        state = state_for((1000, 1001, 1000, 1002, 1001, 1000), (2, 0, 0, 16, 0, 0),
                          ((), (0,), (), (), (3,), ()), ((1, 0), (4, 3)),
                          (0, 0, None, 1, 1, None))
        luck = OldLuck(FixedDraw(0), (100,), (100,) * 8, 100, 0, True, 1)
        steps = [ReplayStep(10, 1, (2,)), ReplayStep(40, 1, (4,))]
        def solve(limit, n):
            return _prove_suffix([(state.fork(), [])], steps[:n], 0, 0, '12'[:n],
                                 (4, 3)[:n], luck, limit)
        self.assertIsNone(solve(1, 2))
        self.assertIsNone(solve(100, 1))
        self.assertEqual(len(solve(100, 2)), 1)
        self.assertEqual(list(local_clicks(state, luck, '1#1:2_44', '1', '4')), [])
