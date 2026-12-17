"""Moves toward a triple with recognizable faces and enough room in the bag."""

from collections import defaultdict
from itertools import combinations


def route_moves(state, *, pattern=None):
    free = state.capacity - state.size
    if not 2 <= free <= 4 or not state.bag:
        return set()
    remaining = ~state.removed
    labels = state.board.labels
    known = sum(1 << pos for pos, cells in enumerate(state.exposed_cells)
                if cells >= 2 and remaining & (1 << pos))
    targets = defaultdict(list)
    for pos, label in enumerate(labels):
        if known & (1 << pos) and label in state.bag:
            targets[label].append(pos)
    for pos in state.stage_tops():
        if labels[pos] in state.bag:
            targets[labels[pos]].append(pos)

    first_moves = set()
    clickable = state.available | set(state.stage_tops())
    for label, slots in targets.items():
        if pattern is not None and label != pattern:
            continue
        need = 3 - state.bag[label]
        direct = [pos for pos in slots if pos in clickable]
        if len(slots) < need:
            continue
        if len(direct) >= need:
            if pattern is not None:
                first_moves.update(direct)
            continue
        masks = [1 << pos for pos in direct]
        for pos in slots:
            if pos in clickable:
                continue
            required = 1 << pos
            pending = state.board.blockers[pos] & remaining
            while pending:
                upper = pending & -pending
                required |= upper
                if required & ~known or required.bit_count() > free:
                    break
                pending = (pending ^ upper) | (state.board.blockers[upper.bit_length() - 1]
                                                & remaining & ~required)
            if not pending and required.bit_count() <= free:
                masks.append(required)
        shortest = free + 1
        routes = []
        for group in combinations(masks, need):
            required = group[0] if need == 1 else group[0] | group[1]
            length = required.bit_count()
            if length > free:
                continue
            if length < shortest:
                shortest, routes = length, [required]
            elif length == shortest:
                routes.append(required)
        for required in routes:
            first_moves.update(pos for pos in clickable if required & (1 << pos))
    return first_moves


def continuation_moves(state):
    """Follow a feasible visible triple for the last tile still in the tray."""
    if state.last_click not in state.bag_order:
        return set()
    return route_moves(state, pattern=state.board.labels[state.last_click])


def route_context(state):
    return state.capacity - state.size, state.progress() >= 50
