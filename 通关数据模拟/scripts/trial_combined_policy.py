"""Offline simulator with earlier route preservation and recovery choices."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from unittest.mock import patch

import simulation
from app import player_model
from fit_revive_choices import _reported_decisions
from fit_tower_choices import _family
from replay_check import reconstruct_replay, replay_cases
from sources import MODEL_RELEASE, ROOT, default_repository, repository_directory
from trial_tray_recovery import recovery_context
from trial_triple_sequences import visible_triples


def track_displaced_click():
    move_to_stage = simulation.State._stage_bag_tile

    def remember(state, pos):
        move_to_stage(state, pos)
        if pos == state.last_click:
            state.displaced_click = pos

    return patch.object(simulation.State, "_stage_bag_tile", remember)


def action_weights(state, priorities, tower_bias=None, **options):
    candidates = state.choices()
    weights = dict(zip(candidates, simulation._click_weights(state, candidates, priorities, tower_bias, **options),
                       strict=True))
    displaced = getattr(state, "displaced_click", None)
    if displaced == state.last_click and displaced in candidates and len(candidates) > 1:
        if not candidates[displaced] & 1:
            weights[displaced] = 0.0

    free = state.capacity - state.size
    if not 2 <= free <= 5 or any(code & 1 for code in candidates.values()):
        return weights

    labels = state.board.labels
    recognizable = Counter(state.recognizable_labels)
    # Movable staging tiles are visible despite having left their original slot.
    recognizable.update(labels[pos] for pos in state.stage_tops())
    route_starts = set()
    shortest = free + 1
    if free <= 4:
        routes = visible_triples(state, candidates)
        if routes:
            shortest = min(length for length, _ in routes.values())
            route_starts = set().union(*(starts for length, starts in routes.values() if length == shortest))

    remaining = ~state.removed
    for pos, code in candidates.items():
        label = labels[pos]
        if code & 2 and recognizable[label] < 2:
            weights[pos] *= .25
        if pos in state.available:
            releases = state.released(pos)
            hidden = any(state.exposed_cells[lower] < 2 for lower in releases)
            # Either open multiple cards now, or open one card that covers
            # a deeper stack. Use geometry even if its face cannot be read.
            deep = any(state.board.dependents[lower] for lower in releases)
            tower = state.tower_for[pos] is not None and state.covered_tower_top(pos) is not None
            weights[pos] *= (1.65 if len(releases) >= 2 else 1.0)
            if hidden or tower or deep:
                weights[pos] *= 1.25
            if not releases and free >= 3 and any(
                (state.board.blockers[lower] & remaining).bit_count() == 2
                for lower in state.board.dependents[pos] if remaining & (1 << lower)
            ):
                weights[pos] *= 1.12
        if route_starts:
            if pos in route_starts:
                weights[pos] *= 1.55
            elif shortest == free:
                weights[pos] *= .45
    return weights


def choose_combined(state, priorities, rng, tower_bias=None, **options):
    weights = action_weights(state, priorities, tower_bias, **options)
    return rng.choices(tuple(weights), weights=tuple(weights.values()))[0]


def fingerprints():
    paths = [Path(__file__), ROOT / MODEL_RELEASE]
    paths.extend(Path(__file__).with_name(name) for name in (
        "fit_revive_choices.py", "replay_check.py", "trial_tray_recovery.py", "trial_triple_sequences.py",
    ))
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def load_combined_fit(path):
    result = json.loads(path.read_text())
    if result.get("fingerprints") != fingerprints() or not result.get("training_families"):
        raise ValueError("Combined policy fit does not match this simulator or lacks training families")
    return result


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


def fit_behavior(paths, config, version, repository, excluded, last_date):
    model = player_model()
    behavior = simulation.Behavior(model.get("behavior", {}), first_aid_context=model.get("first_aid_context", ()),
                                   first_aid_trace=model.get("first_aid_trace", ()))
    aids = defaultdict(Counter)
    revives = defaultdict(Counter)
    audit = Counter()
    families = set()
    for row, initial, luck in replay_cases(paths, repository, config, audit, levels=(300, 2000),
                                          client_version=version):
        family = _family(row["level_template_id"].lower().removeprefix("fixed"))
        if family in excluded or not row["event_date"] or row["event_date"] > last_date:
            continue
        tower = bool(initial.towers)
        bag, surface = row["bag_tile_change_curve"] or "", row["surface_normal_tile_change_curve"] or ""
        for repeated, accepted in _reported_decisions(row["replay_info"], bag, row["level_status"]):
            revives[tower, repeated].update(opportunities=1, used=int(accepted))
            families.add(family)

        stopped = False

        def before(step, state):
            nonlocal stopped
            if stopped or step.asset == simulation.UNLIMITED_EXPANSION:
                return
            stopped = step.asset != 1
            free = recovery_context(state)
            if free is None or step.asset not in (1, *simulation.ASSETS):
                return
            weights, opportunities = behavior.prop_options(state, simulation.FIRST_ATTEMPT_GROUP, first_aid=True)
            if opportunities and sum(weights):
                aids[tower, free].update(opportunities=1, used=int(stopped),
                                         expected=min(1.0, sum(weights) / opportunities))
                families.add(family)

        check = reconstruct_replay(initial, luck, row["replay_info"], bag, surface, before=before, max_branches=24)
        audit[check.status] += 1

    aid_rows = []
    for (tower, free), counts in sorted(aids.items()):
        n = counts["opportunities"]
        if n >= 40:
            rate = (counts["used"] + 100 * counts["expected"] / n) / (n + 100)
            aid_rows.append(dict(tower=tower, free=free, rate=rate, **counts))

    base = behavior._rate(behavior.revives.get(simulation.FIRST_ATTEMPT_GROUP))
    revive_rows = []
    if 0 < base < 1:
        for (tower, repeated), counts in sorted(revives.items()):
            n = counts["opportunities"]
            if n >= 100:
                rate = (counts["used"] + 250 * base) / (n + 250)
                factor = (rate / (1 - rate)) / (base / (1 - base))
                revive_rows.append(dict(tower=tower, repeated=repeated, rate=rate,
                                        factor=min(1.25, max(.8, factor)), **counts))
    return {"fingerprints": fingerprints(), "training_families": sorted(families), "last_date": last_date,
            "aid": aid_rows, "revive": revive_rows, "audit": audit}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("version")
    parser.add_argument("csv", type=Path, nargs="+")
    parser.add_argument("--repository", default=default_repository())
    parser.add_argument("--last-date", required=True)
    parser.add_argument("--exclude-families", type=Path, required=True)
    args = parser.parse_args()
    excluded = set(json.loads(args.exclude_families.read_text()))
    print(json.dumps(fit_behavior(args.csv, args.config, args.version, repository_directory(args.repository),
                                  excluded, args.last_date), indent=2))


if __name__ == "__main__":
    main()
