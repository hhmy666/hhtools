"""Fit and test continuous visible triple choices without changing the default model."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from math import exp, log
from pathlib import Path

from app import player_model
from fit_player_habits import _group_reference
from fit_tower_choices import _family
from fit_visible_targets import _fold
from replay_check import reconstruct_replay, replay_cases
from simulation import _click_weights, _priority_tables, visible_route_weights
from sources import MODEL_RELEASE, ROOT, default_repository, repository_directory


def compatibility():
    return {
        "sequence_code": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "runtime_manifest": hashlib.sha256((ROOT / MODEL_RELEASE).read_bytes()).hexdigest(),
    }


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


def _features(state, candidates, routes, goal):
    free = state.capacity - state.size
    starts = set().union(*(positions for _, positions in routes.values()))
    spare_room = any(length < free for length, _ in routes.values())
    continuation = routes.get(goal, (0, set()))[1]
    return {pos: (int(pos in continuation)
                  | int(bool(starts) and not spare_room and pos not in starts) << 1
                  | int(bool(flags & 1)) << 2)
            for pos, flags in candidates.items()}


def _next_goal(state, routes, selected, previous):
    label = state.board.labels[selected]
    if previous in routes and selected in routes[previous][1]:
        if previous != label or state.bag[label] < 2:
            return previous
        return None
    if state.bag[label] == 2:
        return None
    return min((key for key, (_, moves) in routes.items() if selected in moves),
               key=lambda key: (routes[key][0], -state.bag[key], key != label, key), default=None)


@dataclass(frozen=True)
class SequencePolicy:
    coefficients: dict

    def __call__(self, state, priorities, rng, tower_bias=None, *, visible_routes=None,
                 target_weights=None, continuation_weights=None):
        candidates = state.choices()
        weights = _click_weights(state, candidates, priorities, tower_bias, visible_routes=visible_routes,
                                 target_weights=target_weights, continuation_weights=continuation_weights)
        free = state.capacity - state.size
        if free <= 4:
            goal = getattr(state, "triple_goal", None)
            if goal is None and state.last_click is not None and state.last_click in state.bag_order:
                goal = state.board.labels[state.last_click]
            routes = visible_triples(state, candidates)
            features = _features(state, candidates, routes, goal)
            multipliers = self.coefficients.get(free, (1.0,) * 8)
            weights = [weight * multipliers[features[pos]] for pos, weight in zip(candidates, weights)]
            choice = rng.choices(tuple(candidates), weights=weights)[0]
            state.triple_goal = _next_goal(state, routes, choice, goal)
            return choice
        state.triple_goal = None
        return rng.choices(tuple(candidates), weights=weights)[0]


def _multiplier(parameters):
    return tuple(exp(sum(value for bit, value in enumerate(parameters) if code & (1 << bit)))
                 for code in range(8))


def _fit(rows):
    parameters = [0.0] * 3
    for _ in range(9):
        for bit in range(3):
            multiplier = _multiplier(parameters)
            gradient, curvature = 80 * parameters[bit], 80.0
            for (masses, picked), count in rows.items():
                adjusted = [prob * factor for prob, factor in zip(masses, multiplier)]
                chance = sum(mass for code, mass in enumerate(adjusted) if code & (1 << bit)) / sum(adjusted)
                gradient += count * (chance - bool(picked & (1 << bit)))
                curvature += count * chance * (1 - chance)
            parameters[bit] = max(-1.4, min(1.4, parameters[bit] - gradient / curvature))
    return _multiplier(parameters)


def _loss(rows, multipliers):
    return -sum(count * log(masses[picked] * multipliers[picked]
                            / sum(p * m for p, m in zip(masses, multipliers)))
                for (masses, picked), count in rows.items())


def collect(version, config, paths, repository, excluded, last_date):
    model = player_model()
    reference = tuple(map(_priority_tables, _group_reference(model)))
    routes = visible_route_weights(model.get("visible_routes", {}))
    observations = defaultdict(Counter)
    audit = Counter()
    training_families = set()
    for row, initial, luck in replay_cases(paths, repository, config, audit, levels=(300, 2000),
                                          client_version=version):
        family = _family(row["level_template_id"].lower().removeprefix("fixed"))
        if initial.towers or family in excluded or not row["event_date"] or row["event_date"] > last_date:
            continue
        user_fold, family_fold = _fold(row["user_id"]), _fold(family)
        fold = "validation" if user_fold == family_fold == 0 else "training" if user_fold and family_fold else None
        if fold is None:
            continue
        goal = None
        seen = False

        def before(step, state):
            nonlocal goal, seen
            free = state.capacity - state.size
            if step.asset != 1:
                return
            if not 1 <= free <= 4:
                goal = None
                return
            choice = state.slot_for_identity[step.tile_numbers[0] - 1]
            candidates = state.choices()
            alternatives = visible_triples(state, candidates)
            if goal is None and state.last_click is not None and state.last_click in state.bag_order:
                goal = state.board.labels[state.last_click]
            features = _features(state, candidates, alternatives, goal)
            goal = _next_goal(state, alternatives, choice, goal)
            if len(set(features.values())) < 2:
                return
            weights = _click_weights(state, candidates, reference[free <= 2], visible_routes=routes)
            masses = [0.0] * 8
            for pos, weight in zip(candidates, weights):
                masses[features[pos]] += weight
            total = sum(masses)
            bucket = tuple(max(.0001, round(mass / total, 4)) if mass else 0.0 for mass in masses)
            observations[fold, free][bucket, features[choice]] += 1
            seen = True

        result = reconstruct_replay(initial, luck, row["replay_info"], row["bag_tile_change_curve"] or "",
                                    row["surface_normal_tile_change_curve"] or "", before=before)
        audit[result.status] += 1
        audit[f"{fold}_replays"] += seen
        if seen and fold == "training":
            training_families.add(family)
    fitted = {free: _fit(observations["training", free]) for free in range(1, 5)}
    validation = {free: [rows.total(), _loss(rows, (1,) * 8), _loss(rows, fitted[free])]
                  for free in fitted if (rows := observations["validation", free])}
    return {"version": 1, **compatibility(), "multipliers": fitted, "validation": validation,
            "training_families": sorted(training_families), "source": audit}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("version")
    parser.add_argument("csv", nargs="+", type=Path)
    parser.add_argument("--repository", default=default_repository())
    parser.add_argument("--exclude-families", required=True, type=Path)
    parser.add_argument("--last-date", required=True)
    args = parser.parse_args()
    excluded = set(json.loads(args.exclude_families.read_text()))
    print(json.dumps(collect(args.version, args.config, args.csv, repository_directory(args.repository),
                             excluded, args.last_date), indent=2))


if __name__ == "__main__":
    main()
