"""Property checks against an explicit recount after each possible click."""
import random
import unittest
from collections import Counter

import simulation
from test_simulation import state_for


def recount(state, choices):
    labels = state.board.labels
    out = {}
    for pos, code in choices.items():
        next_bag = state.bag.copy()
        next_bag[labels[pos]] = (next_bag[labels[pos]] + 1) % 3
        free = state.capacity - sum(next_bag.values())
        faces = Counter(labels[i] for i in choices if i != pos)
        if pos in state.available:
            faces.update(labels[i] for i in state.released(pos) if state.exposed_cells[i] >= 2)
        out[pos] = min(2, sum(3 - next_bag[x] <= min(free, count) for x, count in faces.items()))
    return out


class RouteCountTests(unittest.TestCase):
    def test_partial_visibility_staging_and_candidate_subsets(self):
        rng = random.Random(20261215)
        for _ in range(500):
            labels = [rng.randrange(6) for _ in range(16)]
            owners = [rng.randrange(8) for _ in range(8)]
            children = [tuple(i + 8 for i, x in enumerate(owners) if x == j) for j in range(8)]
            state = state_for(labels, [0]*8 + [1 << x for x in owners], children + [()]*8)
            state.exposed_cells = [4]*8 + [rng.randrange(4) for _ in range(8)]
            state.capacity = rng.choice([7, 8])
            for _ in range(rng.randrange(state.capacity)):
                label = rng.randrange(6)
                if state.bag[label] < 2:
                    state.bag[label] += 1
            state.size = sum(state.bag.values())
            choices = {i: int(state.bag[labels[i]] == 2) for i in range(9) if rng.random() < .75}
            self.assertEqual(simulation._visible_match_routes(state, choices), recount(state, choices))
