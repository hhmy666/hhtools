"""First-aid and revival behavior used by the bundled policy."""

from collections import defaultdict
from itertools import combinations

from . import simulation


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


def recovery_context(state):
    free = state.capacity - state.size
    if 1 <= free <= 2 and not simulation.visible_match_possible(state):
        if free == 1 or not visible_triples(state, state.choices()):
            return free
    return None


class CombinedBehavior(simulation.Behavior):
    def __init__(self, *args, fitted, **kwargs):
        super().__init__(*args, **kwargs)
        self.aid_rates = {(row["tower"], row["free"]): row["rate"] for row in fitted["aid"]}
        self.revive_factors = {(row["tower"], row["repeated"]): row["factor"] for row in fitted["revive"]}

    def prop_options(self, state, retry, *, first_aid=False):
        weights, opportunities = super().prop_options(state, retry, first_aid=first_aid)
        if first_aid and opportunities and (total := sum(weights)):
            rate = self.aid_rates.get((bool(state.towers), recovery_context(state)))
            if rate is not None:
                return [weight * rate / total for weight in weights], 1
        return weights, opportunities

    def revival_tiles(self, state, revives, rng, *, odds_multiplier=1.0):
        factor = self.revive_factors.get((bool(state.towers), revives > 0), 1.0)
        return super().revival_tiles(state, revives, rng, odds_multiplier=odds_multiplier * factor)
