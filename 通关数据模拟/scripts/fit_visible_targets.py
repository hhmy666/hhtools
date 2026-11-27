"""Fit visible match-route choices on corroborated Android replays."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from math import exp, log
from pathlib import Path

from app import player_model
from fit_player_habits import _group_reference
from fit_tower_choices import _family
from replay_check import reconstruct_replay, replay_cases
from simulation import _click_weights, _priority_tables, visible_route_weights
from sources import default_repository, repository_directory
from visible_targets import continuation_moves, route_context, route_moves


def _fit(rows):
    offset = 0.0
    for _ in range(8):
        gradient, curvature = 16 * offset, 16.0
        for (bucket, selected), count in rows.items():
            odds = bucket / (100 - bucket) * exp(offset)
            probability = odds / (1 + odds)
            gradient += count * (probability - selected)
            curvature += count * probability * (1 - probability)
        offset = max(-1.4, min(1.4, offset - gradient / curvature))
    return exp(offset)


def _loss(rows, multiplier):
    losses = []
    for (bucket, selected), count in rows.items():
        odds = bucket / (100 - bucket) * multiplier
        probability = odds / (1 + odds)
        losses.append(-count * log(probability if selected else 1 - probability))
    return sum(losses)


def _fold(value):
    return hashlib.sha256(value.encode()).digest()[0] % 5


def collect(batches, repository, excluded, latest, *, selector=route_moves, levels=(300, 2000)):
    model = player_model()
    reference = tuple(map(_priority_tables, _group_reference(model)))
    weights = visible_route_weights(model.get("visible_routes", {}))
    tower = model.get("tower_choices", {})
    tower_factors = {(row["bag_high"], row["tower_low"]): exp(row["log_multiplier"])
                     for row in tower.get("bias_by_context", ())}
    observations = defaultdict(Counter)
    audit = Counter()
    for version, config, paths in batches:
        for row, state, luck in replay_cases(paths, repository, config, audit, levels=levels,
                                            client_version=version):
            family = _family(row["level_template_id"].lower().removeprefix("fixed"))
            user_fold, family_fold = _fold(row["user_id"]), _fold(family)
            paired = "validation" if user_fold == family_fold == 0 else "training" if user_fold and family_fold else None
            if not paired or family in excluded or not row.get("event_date") or row["event_date"] > latest:
                continue

            lookback = None
            evidence = []
            tower_mask = sum(1 << pos for pos, membership in enumerate(state.tower_for) if membership is not None)
            bias = (tower_mask, tower.get("bag_high_min", 5), tower.get("tower_low_max", 12), tower_factors)

            def observe(step, board):
                nonlocal lookback
                if lookback is not None and step.asset == 1:
                    context, bucket, identities = lookback
                    evidence.append((context, bucket, step.tile_numbers[0] in identities))
                lookback = None
                targets = selector(board)
                if targets:
                    options = board.choices()
                    existing = _click_weights(board, options, reference[int(board.capacity - board.size <= 2)],
                                              bias, visible_routes=weights)
                    chance = sum(w for pos, w in zip(options, existing) if pos in targets) / sum(existing)
                    if .005 <= chance <= .995:
                        lookback = (route_context(board), max(1, min(99, round(100 * chance))),
                                    {board.identity_at_slot[pos] + 1 for pos in targets})

            result = reconstruct_replay(state, luck, row["replay_info"], row["bag_tile_change_curve"] or "",
                                        row["surface_normal_tile_change_curve"] or "", observe=observe)
            if result.verified < 8 or not evidence:
                continue
            audit[paired + "_replays"] += 1
            for context, bucket, selected in evidence:
                observations[context, paired][bucket, selected] += 1
    return observations, audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", nargs="+", action="append", required=True, metavar="VERSION_DIR_REPLAYS")
    parser.add_argument("--repository", default=default_repository())
    parser.add_argument("--exclude-families", type=Path, required=True)
    parser.add_argument("--last-date", required=True)
    parser.add_argument("--max-level", type=int, default=2000)
    parser.add_argument("--continue-pattern", action="store_true", help="fit continuation of the last unfinished pattern")
    args = parser.parse_args()
    batches = [(version, Path(config), tuple(map(Path, paths))) for version, config, *paths in args.batch]
    excluded = set(json.loads(args.exclude_families.read_text(encoding="utf-8")))
    if args.max_level < 300:
        parser.error("max-level must be at least 300")
    observations, audit = collect(batches, repository_directory(args.repository), excluded, args.last_date,
                                  selector=continuation_moves if args.continue_pattern else route_moves,
                                  levels=(300, args.max_level))
    results = []
    for context in sorted({key for key, cohort in observations if cohort == "training"}):
        fitted = _fit(observations[context, "training"])
        validation = observations[context, "validation"]
        results.append(dict(free=context[0], late=context[1], multiplier=fitted,
                            training=observations[context, "training"].total(), validation=validation.total(),
                            baseline_loss=_loss(validation, 1.0), fitted_loss=_loss(validation, fitted)))
    print(json.dumps({"cells": results, "audit": dict(audit)}, indent=2))


if __name__ == "__main__":
    main()
