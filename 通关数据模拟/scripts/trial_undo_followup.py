"""Test whether remembering the last undo avoids repeating the same mistake."""

from unittest.mock import patch

import simulation


def track_last_undo():
    apply_prop = simulation.State.apply_prop

    def apply_with_undo_memory(state, asset, rng):
        applied = apply_prop(state, asset, rng)
        if applied:
            state.undone_click = state.last_click if asset == 502 else None
        return applied

    return patch.object(simulation.State, "apply_prop", apply_with_undo_memory)


def avoid_undo_reclick(state, priorities, rng, tower_bias=None, **options):
    candidates = state.choices()
    weights = simulation._click_weights(state, candidates, priorities, tower_bias, **options)
    previous = getattr(state, "undone_click", None)
    if (previous is not None and previous == state.last_click and not state.towers
            and state.capacity - state.size <= 4 and len(candidates) > 1
            and previous in state.stage_tops() and not candidates[previous] & 1):
        # A small residual chance preserves players who immediately change their mind.
        weights = [weight * .15 if pos == previous else weight for pos, weight in zip(candidates, weights)]
    return rng.choices(tuple(candidates), weights=weights)[0]
