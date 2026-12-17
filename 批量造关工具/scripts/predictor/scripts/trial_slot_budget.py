"""Offline click policy that plans whole triples within the free tray slots."""

from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations
from pathlib import Path

import simulation
from trial_combined_policy import CombinedBehavior


def _eligible_clicks(state, candidates):
    displaced = getattr(state, "displaced_click", None)
    if displaced is not None and displaced == state.last_click and len(candidates) > 1:
        if displaced in candidates and not candidates[displaced] & 1:
            return tuple(pos for pos in candidates if pos != displaced)
    return tuple(candidates)


def plan_shortest_triples(state, candidates, first_clicks=None):
    """Find the shortest guaranteed visible triple and its legal first moves.

    Before the last click every insertion costs at most one slot. Shared
    blockers cost one click, and unseen faces are never used as targets.
    """
    legal = tuple(candidates) if first_clicks is None else first_clicks
    labels = state.board.labels
    matches = defaultdict(set)
    for pos in legal:
        if candidates[pos] & 1:
            matches[labels[pos]].add(pos)
    if matches:
        return 1, dict(matches)

    free = state.capacity - state.size
    if free < 2:
        return None, {}
    playable = sum(1 << pos for pos in candidates)
    first_mask = sum(1 << pos for pos in legal)
    remaining = ~state.removed
    shortest = free
    targets = defaultdict(list)
    for pos in candidates:
        targets[labels[pos]].append(1 << pos)
    for label, options in targets.items():
        needed = 3 - state.bag[label]
        if needed <= free and len(options) >= needed and any(mask & first_mask for mask in options):
            shortest = min(shortest, needed)

    for pos, cells in enumerate(state.exposed_cells):
        if cells < 2 or state.tower_for[pos] is not None:
            continue
        bit = 1 << pos
        if not remaining & bit or playable & bit:
            continue
        label = labels[pos]
        if 3 - state.bag[label] > shortest:
            continue
        required = bit
        pending = state.board.blockers[pos] & remaining
        while pending:
            blocker = pending & -pending
            required |= blocker
            if required.bit_count() > shortest:
                break
            pending = (pending ^ blocker) | (state.board.blockers[blocker.bit_length() - 1]
                                             & remaining & ~required)
        else:
            targets[label].append(required)

    starts = {}
    for label, options in targets.items():
        needed = 3 - state.bag[label]
        if needed > shortest or needed > len(options):
            continue
        direct = [mask for mask in options if mask.bit_count() == 1]
        covered = [mask for mask in options if 1 < mask.bit_count() <= shortest]
        if shortest == needed and len(direct) >= needed:
            # All single-card options can start a direct route of this length.
            # A covered target could match the length only if another target covers it.
            moves = {mask.bit_length() - 1 for mask in direct if mask & first_mask}
            if moves:
                starts[label] = moves
        mask_starts = 0
        for index, blocked in enumerate(covered):
            for others in combinations(direct + covered[index + 1:], needed - 1):
                union = blocked
                for mask in others:
                    union |= mask
                length = union.bit_count()
                if length > shortest or not union & first_mask:
                    continue
                if length < shortest:
                    shortest = length
                    starts.clear()
                    mask_starts = 0
                mask_starts |= union & first_mask
        if mask_starts:
            starts.setdefault(label, set()).update(pos for pos in legal if mask_starts & (1 << pos))
    return (shortest, starts) if starts else (None, {})


def _exploration(state, legal, candidates):
    free = state.capacity - state.size
    if free > 1:
        # If any other move is available, don't put a second copy in the tray
        # without a feasible route that can collect its third card.
        legal = tuple(pos for pos in legal if not candidates[pos] & 2) or legal

    def opens(pos):
        released = state.released(pos) if pos in state.available else ()
        unknown = sum(state.exposed_cells[lower] < 2 for lower in released)
        return len(released), unknown, len(state.board.dependents[pos]) if pos in state.available else 0

    scores = {pos: opens(pos) for pos in legal}
    best = max(scores.values())
    return tuple(pos for pos, score in scores.items() if score == best)


def visible_complexity(state, candidates):
    visible = Counter(state.board.labels[pos] for pos in candidates)
    kinds = len(visible)
    sparse = sum(count == 1 for count in visible.values()) * 2 >= kinds
    return (0 if kinds <= 5 else 1 if kinds <= 8 else 2), sparse


def slot_weights(state, priorities, tower_bias=None, *, perception=None, miss_draw=None, profile_blend=None,
                 candidates=None, **options):
    if candidates is None:
        candidates = state.choices()
    legal = _eligible_clicks(state, candidates)
    length, routes = plan_shortest_triples(state, candidates, legal)
    goal = getattr(state, "slot_goal", None)
    if perception and length in (2, 3) and goal not in routes and miss_draw:
        band, sparse = visible_complexity(state, candidates)
        if miss_draw() < perception.get(f"{band}:{int(sparse)}", 0):
            routes = {}
    if routes:
        choices = tuple(pos for pos in legal if any(pos in starts for starts in routes.values()))
        if goal in routes:
            choices = tuple(pos for pos in choices if pos in routes[goal])
    else:
        choices = _exploration(state, legal, candidates)
    codes = {pos: candidates[pos] for pos in choices}
    free = state.capacity - state.size
    if profile_blend is not None and free >= 3:
        baseline = {pos: candidates[pos] for pos in legal}
        baseline_weights = simulation._click_weights(state, baseline, priorities, tower_bias, **options)
        total = sum(baseline_weights)
        a_kinds = getattr(state, "a_kinds", profile_blend["a_base"])
        low_a = profile_blend.get("low_a")
        if low_a is not None and a_kinds <= low_a["max_a"]:
            profile_blend = {**profile_blend, **low_a}
        excess = max(0, a_kinds - profile_blend["a_base"])
        base_weight = profile_blend["plan_weight"]
        slope = profile_blend["a_slope"]
        if free <= 4:
            base_weight = profile_blend.get("pressure_weight", base_weight)
            slope = profile_blend.get("pressure_a_slope", slope)
        plan_weight = max(0, base_weight - slope * excess)
        if goal in routes:
            plan_weight = base_weight
        elif free >= 5 and profile_blend.get("whole_attempt"):
            # Keep a player's tendency to plan intact across the easy phases.
            # Higher A still raises the chance of relying on the profile.
            plan_weight = float(state.planning_preference < plan_weight)
        weights = {pos: weight / total for pos, weight in zip(baseline, baseline_weights, strict=True)}
        planned = {pos: weights[pos] for pos in choices}
        total = sum(planned.values())
        weights = {pos: (1 - plan_weight) * mass for pos, mass in weights.items()}
        for pos, mass in planned.items():
            weights[pos] += plan_weight * mass / total
        return weights, routes
    if len(choices) == 1:
        return {choices[0]: 1.0}, routes
    if not routes and state.capacity - state.size == 1:
        # Every insertion fills the tray here. Pair weights have no meaning.
        codes = {pos: code & ~2 for pos, code in codes.items()}
    weights = simulation._click_weights(state, codes, priorities, tower_bias, **options)
    return dict(zip(codes, weights, strict=True)), routes


def choose_slot_budget(state, priorities, rng, tower_bias=None, **options):
    weights, routes = slot_weights(state, priorities, tower_bias, miss_draw=rng.random, **options)
    selected = next(iter(weights)) if len(weights) == 1 else rng.choices(tuple(weights), tuple(weights.values()))[0]
    goal = getattr(state, "slot_goal", None)
    if state.bag[state.board.labels[selected]] == 2:
        state.slot_goal = None
    elif goal in routes and selected in routes[goal]:
        state.slot_goal = goal
    else:
        state.slot_goal = next((label for label, starts in routes.items() if selected in starts), None)
    return selected


def _available_tools(state):
    return (bool(state.bag_order), bool(state.bag_order), bool(state.available),
            state.can_expand and state.capacity < 8, state.removed.bit_count() + 1 < len(state.board.labels))


class SlotBudgetBehavior(CombinedBehavior):
    def prop_options(self, state, retry, *, first_aid=False):
        free = state.capacity - state.size
        if free not in (1, 2):
            return super().prop_options(state, retry, first_aid=first_aid)
        candidates = state.choices()
        if any(code & 1 for code in candidates.values()):
            return (), 0
        if free == 2 and plan_shortest_triples(state, candidates, _eligible_clicks(state, candidates))[0]:
            return (), 0

        weights, _ = simulation.Behavior.prop_options(self, state, retry, first_aid=first_aid)
        if not weights:
            return (), 0
        if free == 1 and not state.towers:
            # Observed next actions on verified one-slot boards (1 missing event).
            weights = (71, 93, 54, 3, 23)
            rate = 244 / 447
        elif not state.towers:
            rate = .292
        else:
            rate = self.aid_rates.get((True, free), .292)
        weights = [weight * possible for weight, possible in zip(weights, _available_tools(state), strict=True)]
        total = sum(weights)
        return ([weight * rate / total for weight in weights], 1) if total else ((), 0)


class ConsecutiveToolBehavior(SlotBudgetBehavior):
    def __init__(self, *args, fitted, **kwargs):
        super().__init__(*args, fitted=fitted, **kwargs)
        fit = fitted["consecutive_tool_fit"]
        if fit["policy_sha256"] != sha256(Path(__file__).read_bytes()).hexdigest():
            raise ValueError("Consecutive tool fit belongs to a different tray policy")
        contexts = defaultdict(Counter)
        pooled = defaultdict(Counter)
        for row in fit["rows"]:
            key = row["asset"], row["route"]
            counts = {int(action): count for action, count in row["counts"].items()}
            contexts[(row["tower"], *key)].update(counts)
            pooled[key].update(counts)
        self.transitions = {}
        for key, counts in contexts.items():
            prior = pooled[key[1:]]
            total = sum(counts.values()) + 24
            self.transitions[key] = tuple((counts[a] + 24 * prior[a] / prior.total()) / total for a in simulation.ASSETS)
        self.repeat_rescue = {(row["tower"], row["free"]): row["counts"] for row in fit.get("repeat_rescue", ())}

    def prop_options(self, state, retry, *, first_aid=False):
        weights, opportunities = super().prop_options(state, retry, first_aid=first_aid)
        if first_aid or not opportunities:
            return weights, opportunities
        counts = self.repeat_rescue.get((bool(state.towers), state.capacity - state.size))
        if not counts:
            return weights, opportunities
        # A player who has already spent a tool or accepted a revive makes a
        # different decision the next time they encounter a dead end.
        available = _available_tools(state)
        observations = sum(counts.values())
        return [possible * (counts.get(str(asset), 0) + 24 * base / opportunities) / (observations + 24)
                for asset, base, possible in zip(simulation.ASSETS, weights, available, strict=True)], 1

    def follow_up_prop(self, state, previous, free_before, rng, *, odds_multiplier, asset_biases):
        if free_before not in (1, 2):
            return None
        candidates = state.choices()
        has_route = plan_shortest_triples(state, candidates, _eligible_clicks(state, candidates))[0] is not None
        context = bool(state.towers), previous, has_route
        probabilities = self.follow_up_rates(context, state.capacity - state.size)
        if probabilities is None:
            return None
        weights = [p * possible for p, possible in zip(probabilities, _available_tools(state), strict=True)]
        if rng.random() >= self._adjust_odds(sum(weights), odds_multiplier):
            return None
        if asset_biases:
            weights = [weight * asset_biases.get(str(asset), 1.0)
                       for asset, weight in zip(simulation.ASSETS, weights, strict=True)]
        return rng.choices(simulation.ASSETS, weights=weights)[0]

    def follow_up_rates(self, context, free):
        return self.transitions.get(context)
