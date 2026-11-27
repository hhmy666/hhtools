"""Fit personal opening habits from corroborated Android first-attempt replays."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from math import exp, log
from pathlib import Path

from app import player_model
from fit_replay_behavior import REVIVAL_ACTIONS, STEP
from fit_tower_choices import _family
from replay_check import reconstruct_replay, replay_cases, verify_prefix
from simulation import (
    ASSETS, FEATURE_COUNT, FIRST_ATTEMPT_GROUP, UNLIMITED_EXPANSION,
    Behavior, _click_weights, _priority_tables, first_aid_trace_key, visible_route_weights,
)
from sources import default_repository, repository_directory

CLICK_FEATURES = (0, 1, 2, 3, 8, 11)


@dataclass
class Moments:
    actual: Counter = field(default_factory=Counter)
    expected: Counter = field(default_factory=Counter)
    count: Counter = field(default_factory=Counter)

    def add(self, key, actual, expected, count=1):
        self.actual[key] += actual
        self.expected[key] += expected
        self.count[key] += count

    def merge(self, other):
        for key, count in other.count.items():
            self.add(key, other.actual[key], other.expected[key], count)

    def log_odds(self, key, prior, limit):
        count, actual, expected = self.count[key], self.actual[key], self.expected[key]
        if not 0 < expected < count:
            return 0.0
        base = expected / count
        fitted = (actual + prior * base) / (count + prior)
        delta = log(fitted / (1 - fitted)) - log(base / (1 - base))
        return max(-limit, min(limit, delta))


@dataclass
class Evidence:
    clicks: tuple[Moments, Moments] = field(default_factory=lambda: (Moments(), Moments()))
    prop: Moments = field(default_factory=Moments)
    revive: Moments = field(default_factory=Moments)
    timing: Moments = field(default_factory=Moments)
    post_prop: Moments = field(default_factory=Moments)
    post_assets: Moments = field(default_factory=Moments)
    levels: Counter = field(default_factory=Counter)

    def merge(self, other):
        for own, incoming in zip(self.clicks, other.clicks, strict=True):
            own.merge(incoming)
        self.prop.merge(other.prop)
        self.revive.merge(other.revive)
        self.timing.merge(other.timing)
        self.post_prop.merge(other.post_prop)
        self.post_assets.merge(other.post_assets)
        self.levels.update(other.levels)


def _individual_profile(evidence, reference):
    coefficients = [list(row) for row in reference]
    for values, observed in zip(coefficients, evidence.clicks, strict=True):
        for index in CLICK_FEATURES:
            values[index] += observed.log_odds(index, 60, .8)
    return {
        "coefficients": coefficients[0],
        "pressure_coefficients": coefficients[1],
        "habits": {
            "prop_odds": exp(evidence.prop.log_odds(0, 100, log(4))),
            "revive_odds": exp(evidence.revive.log_odds(0, 12, log(4))),
            "tempo": exp(max(-.7, min(.7, evidence.timing.actual[0] / (12 + evidence.timing.count[0])))),
            **({"post_prop_odds": exp(evidence.post_prop.log_odds(0, 100, log(4))),
                "post_asset_biases": {str(asset): exp(evidence.post_assets.log_odds(asset, 12, log(3)))
                                      for asset in ASSETS}} if evidence.post_prop.count else {}),
        },
    }


def _group_reference(model):
    profiles = model["player_policies"]
    total = sum(profile.get("weight", 1.0) for profile in profiles)
    return tuple(tuple(sum(profile.get("weight", 1.0) * profile.get(key, profile["coefficients"])[index]
                           for profile in profiles) / total for index in range(FEATURE_COUNT))
                 for key in ("coefficients", "pressure_coefficients"))


def _prop_probability(behavior, state, first_aid):
    weights, opportunities = behavior.prop_options(state, FIRST_ATTEMPT_GROUP, first_aid=first_aid)
    return min(1.0, sum(weights) / opportunities) if opportunities else 0.0


def _after_aid_evidence(row, state, luck, behavior, evidence):
    has_used_aid = False
    audited_clicks = 0

    def record(step, board):
        nonlocal has_used_aid, audited_clicks
        is_tool = step.asset in ASSETS
        if (is_tool or step.asset == 1) and has_used_aid and board.size < board.capacity:
            weights, opportunities = behavior.prop_options(board, FIRST_ATTEMPT_GROUP)
            if opportunities:
                total = sum(weights)
                if 0 < total < opportunities:
                    evidence.post_prop.add(0, is_tool, total / opportunities)
                if is_tool and total > 0:
                    for asset, weight in zip(ASSETS, weights, strict=True):
                        evidence.post_assets.add(asset, asset == step.asset, weight / total)
                audited_clicks += step.asset == 1
        has_used_aid |= is_tool or step.asset in REVIVAL_ACTIONS

    result = reconstruct_replay(state, luck, row["replay_info"], row.get("bag_tile_change_curve") or "",
                                row.get("surface_normal_tile_change_curve") or "", before=record)
    return result.verified_aids, audited_clicks


def _replay_evidence(row, state, luck, behavior, priorities, tower_model, tower_factors, routes):
    evidence = Evidence()
    aid_contexts = defaultdict(Counter)
    replay = row["replay_info"]
    actions = [match for section in replay.split("|") if (match := STEP.fullmatch(section)) is not None]
    played = [match for match in actions if match[2] == "1"]
    mask = sum(1 << i for i, tower in enumerate(state.tower_for) if tower is not None)
    tower_bias = (mask, tower_model.get("bag_high_min", 5), tower_model.get("tower_low_max", 12),
                  tower_factors) if mask and tower_factors else None
    click = 0

    def observe(board, selected, _following):
        nonlocal click
        options = board.choices()
        if selected not in options:
            return
        pressure = int(board.capacity - board.size <= 2)
        chosen = options[selected]
        weights = _click_weights(board, options, priorities[pressure], tower_bias, visible_routes=routes)
        total_weight = sum(weights)
        for feature in CLICK_FEATURES:
            bit = 1 << feature
            chance = sum(weight for code, weight in zip(options.values(), weights) if code & bit) / total_weight
            if .001 < chance < .999:
                evidence.clicks[pressure].add(feature, bool(chosen & bit), chance)
        probability = _prop_probability(behavior, board, click > 0)
        if 0 < probability < 1:
            evidence.prop.add(0, 0, probability)
        if click:
            aid_contexts[first_aid_trace_key(board)]["opportunities"] += 1
        interval = int(played[click][1])
        typical = behavior.seconds(board.size, len(options), .5, finishes=bool(chosen & 1))
        if click and typical and 0 < interval < 120_000:
            evidence.timing.add(0, max(-1.1, min(1.1, log(interval / 1000 / typical))), 0)
        click += 1

    result = verify_prefix(
        state, luck, replay, row.get("bag_tile_change_curve") or "",
        row.get("surface_normal_tile_change_curve") or "", capture=False, observe=observe,
        include_unlimited_space=True,
    )
    if result.status not in ("complete", "first_aid") or result.verified < 8:
        return result, None, None
    first_aid = next((int(match[2]) for match in actions if int(match[2]) not in (1, UNLIMITED_EXPANSION)), None)
    if result.status == "first_aid" and first_aid in ASSETS and state.size < state.capacity:
        probability = _prop_probability(behavior, state, True)
        if 0 < probability < 1:
            evidence.prop.add(0, 1, probability)
        cell = aid_contexts[first_aid_trace_key(state)]
        cell["opportunities"] += 1
        cell[f"asset_{first_aid}"] += 1
    elif state.size >= state.capacity:
        accepted = result.status == "first_aid" and first_aid in REVIVAL_ACTIONS
        declined = result.status == "complete" and row.get("level_status") == "fail"
        probability = behavior._rate(behavior.revives.get(FIRST_ATTEMPT_GROUP))
        if accepted or declined:
            evidence.revive.add(0, accepted, probability)
    evidence.levels[int(row["level_index"]) // 250] += 1
    return result, evidence, aid_contexts


def _fit_batch(batch):
    version, config, path, repository, reference, excluded, last_date, after_aid, levels = batch
    model = player_model()
    behavior = Behavior(model.get("behavior", {}), first_aid_context=model.get("first_aid_context", ()))
    routes = visible_route_weights(model.get("visible_routes", {}))
    tower_model = model.get("tower_choices", {})
    factors = {(row["bag_high"], row["tower_low"]): exp(row["log_multiplier"])
               for row in tower_model.get("bias_by_context", ())}
    priorities = tuple(map(_priority_tables, reference))
    audit = Counter()
    people = defaultdict(Evidence)
    contexts = defaultdict(Counter)
    for row, state, luck in replay_cases((path,), repository, config, audit, levels=levels,
                                        client_version=version):
        uid = row["user_id"]
        player_fold = hashlib.sha256(uid.encode()).digest()[0] % 10
        if (not row.get("event_date") or row["event_date"] > last_date or player_fold == 0
                or _family(row["level_template_id"].lower().removeprefix("fixed")) in excluded
                or 1501 <= int(row["level_index"]) <= 1525):
            continue
        result, evidence, aid_contexts = _replay_evidence(row, state.fork() if after_aid else state, luck, behavior,
                                                       priorities, tower_model, factors, routes)
        audit[result.status] += 1
        if evidence is not None:
            if after_aid and result.status == "first_aid":
                aids, clicks = _after_aid_evidence(row, state, luck, behavior, evidence)
                audit["confirmed_aids"] += aids
                audit["after_aid_clicks"] += clicks
            people[uid].merge(evidence)
            for key, counts in aid_contexts.items():
                contexts[key].update(counts)
            audit["verified_replays"] += 1
            audit["verified_clicks"] += result.verified
    return audit, dict(people), dict(contexts)


def fit(inputs, repository, excluded, last_date, workers, *, after_aid=False, levels=(300, 2000)):
    model = player_model()
    reference = _group_reference(model)
    audit = Counter()
    people = defaultdict(Evidence)
    contexts = defaultdict(Counter)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        batches = ((*batch, repository, reference, excluded, last_date, after_aid, levels) for batch in inputs)
        for counts, profiles, aid_contexts in pool.map(_fit_batch, batches):
            audit.update(counts)
            for key, observations in aid_contexts.items():
                contexts[key].update(observations)
            for uid, evidence in profiles.items():
                people[uid].merge(evidence)
    audit["distinct_players"] = len(people)
    audit["repeated_players"] = sum(e.levels.total() > 1 for e in people.values())
    audit["players_with_prop_observation"] = sum(e.prop.actual[0] > 0 for e in people.values())
    audit["players_with_revive_opportunity"] = sum(e.revive.count[0] > 0 for e in people.values())
    if after_aid:
        audit["players_with_after_aid_evidence"] = sum(bool(e.post_prop.count) for e in people.values())
    return {"audit": dict(audit), "feature_version": model["feature_version"],
            "first_aid_trace": [{"free": free, "progress_band": band, "match_possible": match, **counts}
                                for (free, band, match), counts in sorted(contexts.items())],
            "profiles": [{**_individual_profile(evidence, reference), "level_bands": dict(evidence.levels)}
                         for evidence in people.values()]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", action="append", nargs=3,
                        metavar=("VERSION", "VERSION_CSV_DIR", "REPLAY_CSV"), required=True)
    parser.add_argument("--repository", type=Path, default=default_repository())
    parser.add_argument("--exclude-families", type=Path, required=True, help="JSON list of normalized template families")
    parser.add_argument("--last-date", required=True, help="Last eligible event date (YYYY-MM-DD)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--after-aid", action="store_true", help="fit optional habits from confirmed states after aids")
    parser.add_argument("--max-level", type=int, default=2000)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.max_level < 300:
        parser.error("max-level must be at least 300")
    excluded = set(json.loads(args.exclude_families.read_text(encoding="utf-8")))
    payload = fit([(version, Path(config), Path(path)) for version, config, path in args.batch],
                  repository_directory(args.repository),
                  excluded, args.last_date, args.workers, after_aid=args.after_aid, levels=(300, args.max_level))
    with args.output.open("w", encoding="utf-8") as target:
        json.dump(payload, target, ensure_ascii=False)
    print(json.dumps(payload["audit"]))


if __name__ == "__main__":
    main()
