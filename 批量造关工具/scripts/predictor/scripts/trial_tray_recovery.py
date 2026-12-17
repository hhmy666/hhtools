"""Fit first tool use on boards with no recognizable triple route."""


import simulation


from trial_triple_sequences import visible_triples


def recovery_context(state):
    free = state.capacity - state.size
    if 1 <= free <= 2 and not simulation.visible_match_possible(state):
        if free == 1 or not visible_triples(state, state.choices()):
            return free
    return None
