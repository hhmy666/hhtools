"""Fit and test continuous visible triple choices without changing the default model."""


from collections import defaultdict

from itertools import combinations


def visible_triples(state, candidates):
    free = state.capacity - state.size
    playable = sum(1 << pos for pos in candidates)
    visible = playable
    for pos, cells in enumerate(state.exposed_cells):
        if cells >= 2 and not state.removed & (1 << pos):
            visible |= 1 << pos
    targets = defaultdict(list)
    for pos, label in enumerate(state.board.labels):
        bit = 1 << pos
        if not visible & bit:
            continue
        required = bit
        pending = 0 if playable & bit else state.board.blockers[pos] & ~state.removed
        while pending:
            blocker = pending & -pending
            required |= blocker
            if required & ~visible or required.bit_count() > free:
                break
            pending = (pending ^ blocker) | (state.board.blockers[blocker.bit_length() - 1]
                                             & ~state.removed & ~required)
        else:
            targets[label].append(required)
    result = {}
    for label, options in targets.items():
        need = 3 - state.bag[label]
        if not 1 <= need <= min(free, len(options)):
            continue
        shortest = free + 1
        starts = 0
        for group in combinations(options, need):
            required = 0
            for mask in group:
                required |= mask
            length = required.bit_count()
            if length > shortest or length > free:
                continue
            if length < shortest:
                shortest, starts = length, 0
            starts |= required & playable
        if starts:
            result[label] = shortest, {pos for pos in candidates if starts & (1 << pos)}
    return result
