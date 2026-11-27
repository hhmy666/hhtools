"""Offline mature-player rescue limits and visible-route perception."""

from collections import Counter, defaultdict
from functools import partial

from . import simulation
from .trial_slot_budget import ConsecutiveToolBehavior, _available_tools, choose_slot_budget, plan_shortest_triples


def usage_band(level):
    return 0 if level < 500 else 1 if level < 1000 else 2 if level <= 2000 else 3


def conditional_tool_rates(counts):
    return [sum(n for uses, n in counts.items() if uses >= k) / eligible if
            (eligible := sum(n for uses, n in counts.items() if uses >= k - 1)) else None
            for k in (1, 2, 3, 4)]


def open_tray_without_route(state):
    return (not state.towers and state.capacity - state.size == 3
            and plan_shortest_triples(state, state.choices())[0] is None)


class MatureToolBehavior(ConsecutiveToolBehavior):
    def __init__(self, *args, fitted, **kwargs):
        super().__init__(*args, fitted=fitted, **kwargs)
        training = fitted["mature_play"]
        self.correct_chain_odds = training.get("condition_chain_on_budget", False)
        self.protect_first_rescue = training.get("protect_first_rescue", False)
        self.open_tray_first_aid_rate = training.get("open_tray_first_aid_rate")
        self.stable_planning_style = fitted.get("profile_blend", {}).get("whole_attempt", False)
        self.pressure_transitions = {}
        if training.get("condition_chain_on_free_slots"):
            decisions = defaultdict(Counter)
            for row in fitted["consecutive_tool_fit"]["rows"]:
                key = (row["tower"], row["asset"], row["route"]), row["free"]
                decisions[key].update({int(action): count for action, count in row["counts"].items()})
            for (context, free), counts in decisions.items():
                prior = self.transitions[context]
                denominator = counts.total() + 24
                self.pressure_transitions[context, free] = tuple(
                    (counts[asset] + 24 * chance) / denominator
                    for asset, chance in zip(simulation.ASSETS, prior, strict=True))
        self.budgets = {int(band): {int(k): n for k, n in counts.items() if int(k) > 0}
                        for band, counts in training["use_counts"].items()}
        self.pooled_budget = Counter()
        for counts in self.budgets.values():
            self.pooled_budget.update(counts)
        if not self.pooled_budget:
            raise ValueError("Mature tool fit has no observed manual uses")

    def prepare_attempt(self, state, rng):
        counts = self.budgets.get(usage_band(state.level_index or 500), {})
        counts = counts if sum(counts.values()) >= 100 else self.pooled_budget
        # Conditional on this player using at least one tool. The first-use
        # decision is unchanged. This is a revealed-use budget, not inventory.
        state.tool_budget = rng.choices(tuple(counts), weights=tuple(counts.values()))[0]
        state.budget_distribution = counts
        state.items_used_so_far = 0
        state.rescue_active = False
        state.completed_rescue_episodes = 0
        if self.stable_planning_style:
            state.planning_preference = rng.random()

    def aid_budget_available(self, state):
        if self.protect_first_rescue:
            free = state.capacity - state.size
            if state.rescue_active and free >= 3:
                state.rescue_active = False
                state.completed_rescue_episodes += 1
            elif free in (1, 2) and not state.rescue_active:
                state.rescue_active = not any(code & 1 for code in state.choices().values())
            if not state.completed_rescue_episodes or not state.rescue_active:
                return True
        return state.items_used_so_far < state.tool_budget

    def prop(self, state, retry, rng, **options):
        if not self.aid_budget_available(state):
            return None
        if self.protect_first_rescue and state.rescue_active and not state.completed_rescue_episodes:
            return super().prop(state, retry, rng, first_aid=True)
        return super().prop(state, retry, rng, **options)

    def prop_options(self, state, retry, *, first_aid=False):
        weights, opportunities = super().prop_options(state, retry, first_aid=first_aid)
        if (self.open_tray_first_aid_rate is None or not first_aid or not opportunities
                or not open_tray_without_route(state)):
            return weights, opportunities
        available_weights = [weight * allowed for weight, allowed in zip(weights, _available_tools(state), strict=True)]
        total = sum(available_weights)
        return ([weight * self.open_tray_first_aid_rate / total for weight in available_weights], 1) if total else ((), 0)

    def follow_up_prop(self, state, previous, free_before, rng, **options):
        if not self.aid_budget_available(state):
            return None
        if self.correct_chain_odds and (not self.protect_first_rescue
                                        or (state.completed_rescue_episodes and state.rescue_active)):
            # Next-tool rates are estimated over players with and without a
            # remaining budget. Reapply them conditional on still having room
            # during this rescue sequence, without restoring rates on later turns.
            used = state.items_used_so_far
            counts = state.budget_distribution
            eligible = sum(n for k, n in counts.items() if k >= used)
            survives = sum(n for k, n in counts.items() if k > used)
            options["odds_multiplier"] *= eligible / survives
        return super().follow_up_prop(state, previous, free_before, rng, **options)

    def follow_up_rates(self, context, free):
        return self.pressure_transitions.get((context, free), self.transitions.get(context))


def trial_implementation(fitted):
    behavior = MatureToolBehavior if "mature_play" in fitted else ConsecutiveToolBehavior
    options = {key: fitted[key] for key in ("profile_blend",) if key in fitted}
    if perception := fitted.get("route_perception"):
        options["perception"] = perception
    policy = partial(choose_slot_budget, **options) if options else choose_slot_budget
    return behavior, policy
