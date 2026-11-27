"""Fit first tool use on boards with no recognizable triple route."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

import simulation
from app import player_model
from fit_tower_choices import _family
from replay_check import reconstruct_replay, replay_cases
from sources import MODEL_RELEASE, ROOT, default_repository, repository_directory
from trial_triple_sequences import visible_triples


def compatibility():
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (
        Path(__file__), Path(__file__).with_name("trial_triple_sequences.py"), ROOT / MODEL_RELEASE,
    )}


def recovery_context(state):
    free = state.capacity - state.size
    if 1 <= free <= 2 and not simulation.visible_match_possible(state):
        if free == 1 or not visible_triples(state, state.choices()):
            return free
    return None


class RecoveryBehavior(simulation.Behavior):
    def __init__(self, *args, rates, **kwargs):
        super().__init__(*args, **kwargs)
        self.rates = rates

    def prop_options(self, state, retry, *, first_aid=False):
        weights, opportunities = super().prop_options(state, retry, first_aid=first_aid)
        rate = self.rates.get(recovery_context(state)) if first_aid and opportunities and not state.towers else None
        if rate is not None:
            # Keep the existing distribution of tool types and per-player odds.
            old_uses = sum(weights)
            if old_uses:
                return [weight * rate / old_uses for weight in weights], 1
        return weights, opportunities


def reserve_visible_triple(state, priorities, rng, tower_bias=None, **options):
    candidates = state.choices()
    weights = simulation._click_weights(state, candidates, priorities, tower_bias, **options)
    if not state.towers and state.capacity - state.size == 3:
        routes = visible_triples(state, candidates)
        if routes and all(length == 3 for length, _ in routes.values()):
            starts = set().union(*(positions for _, positions in routes.values()))
            weights = [weight if pos in starts else weight * .5 for pos, weight in zip(candidates, weights)]
    return rng.choices(tuple(candidates), weights=weights)[0]


def fit(paths, config, version, repository, *, last_date, excluded):
    model = player_model()
    behavior = simulation.Behavior(model.get("behavior", {}), first_aid_context=model.get("first_aid_context", ()),
                                   first_aid_trace=model.get("first_aid_trace", ()))
    counts = defaultdict(Counter)
    audit = Counter()
    families = set()
    for row, initial, luck in replay_cases(paths, repository, config, audit, levels=(300, 2000),
                                          client_version=version):
        family = _family(row["level_template_id"].lower().removeprefix("fixed"))
        if initial.towers or family in excluded or not row["event_date"] or row["event_date"] > last_date:
            continue
        pending = None
        stopped = False

        def before(step, state):
            nonlocal pending
            if stopped or step.asset == simulation.UNLIMITED_EXPANSION:
                return
            free = recovery_context(state)
            if free is not None and step.asset in (1, *simulation.ASSETS):
                weights, opportunities = behavior.prop_options(state, simulation.FIRST_ATTEMPT_GROUP, first_aid=True)
                if opportunities and sum(weights):
                    pending = free, step.asset != 1, min(1, sum(weights) / opportunities)

        def after(step, _state):
            nonlocal pending, stopped
            if pending is not None:
                free, used, predicted = pending
                counts[free].update(opportunities=1, expected=predicted, used=int(used))
                families.add(family)
                pending = None
            stopped |= step.asset not in (1, simulation.UNLIMITED_EXPANSION)

        result = reconstruct_replay(initial, luck, row["replay_info"], row["bag_tile_change_curve"],
                                    row["surface_normal_tile_change_curve"], before=before, observe=after)
        audit[result.status] += 1

    # Shrink each observed rate toward the existing rate in the same situations.
    prior = 100
    rates = {free: (row["used"] + prior * row["expected"] / row["opportunities"])
             / (row["opportunities"] + prior) for free, row in sorted(counts.items())}
    return {"version": 1, "compatibility": compatibility(), "rates": rates, "counts": counts,
            "training_families": sorted(families), "source": audit}


def load_fit(path):
    result = json.loads(path.read_text())
    if (result.get("version") != 1 or result.get("compatibility") != compatibility()
            or not isinstance(result.get("training_families"), list) or not result.get("rates")):
        raise ValueError("Recovery fit belongs to a different simulator revision or has no training observations")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("version")
    parser.add_argument("csv", type=Path, nargs="+")
    parser.add_argument("--repository", default=default_repository())
    parser.add_argument("--last-date", required=True)
    parser.add_argument("--exclude-families", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(fit(args.csv, args.config, args.version, repository_directory(args.repository),
                         last_date=args.last_date, excluded=set(json.loads(args.exclude_families.read_text()))), indent=2))


if __name__ == "__main__":
    main()
