"""Fit manual tool-count distributions and visible-triple recognition from mature replays."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

import simulation
from app import player_model
from backtest_combined_calibration import normalized_family
from fit_consecutive_tools import fit as fit_rescue
from fit_replay_behavior import STEP
from mature_cohorts import MIN_MATURE_LEVEL
from mature_play import conditional_tool_rates, open_tray_without_route, usage_band
from replay_check import reconstruct_replay, replay_cases
from simulation import ASSETS
from sources import default_repository, repository_directory
from trial_combined_policy import load_combined_fit
from trial_slot_budget import SlotBudgetBehavior, plan_shortest_triples, visible_complexity


def collect(paths, config, version, repo, excluded, last_date, *, first_aid_behavior=None):
    usage, choices = defaultdict(Counter), defaultdict(Counter)
    audit, families = Counter(), set()
    first_aid = Counter()
    for row, initial, luck in replay_cases(paths, repo, config, audit, levels=(MIN_MATURE_LEVEL, 16500),
                                          client_version=version):
        family = normalized_family(row["level_template_id"])
        if family in excluded or not row["event_date"] or row["event_date"] > last_date:
            continue
        for_game = [STEP.fullmatch(step) for step in row["replay_info"].split("|")]
        bag = row["bag_tile_change_curve"] or ""
        if not for_game or not all(for_game) or row["level_status"] not in {"pass", "fail", "exit"}:
            continue
        actions = [int(step[2]) for step in for_game]
        if sum(asset == 1 for asset in actions) != len(bag):
            audit["click_count_mismatch"] += 1
            continue
        usage[usage_band(initial.level_index)][sum(asset in ASSETS for asset in actions)] += 1
        families.add(family)

        first_action_pending = True

        def before(step, state):
            nonlocal first_action_pending
            if first_aid_behavior and first_action_pending and step.asset != simulation.UNLIMITED_EXPANSION:
                first_action_pending = step.asset == 1
                if (step.asset in (1, *ASSETS) and state.removed and open_tray_without_route(state)):
                    weights, opportunities = first_aid_behavior.prop_options(state, simulation.FIRST_ATTEMPT_GROUP,
                                                                              first_aid=True)
                    if opportunities and sum(weights):
                        first_aid.update(eligible=1, used=int(step.asset in ASSETS),
                                         expected=sum(weights) / opportunities)
            free = state.capacity - state.size
            if step.asset != 1 or not 2 <= free <= 5:
                return
            candidates = state.choices()
            length, routes = plan_shortest_triples(state, candidates)
            if length not in (2, 3):
                return
            starts = set().union(*routes.values())
            if len(starts) == len(candidates):
                return
            picked = state.slot_for_identity[step.tile_numbers[0] - 1]
            band, sparse = visible_complexity(state, candidates)
            choices[band, sparse]["routed" if picked in starts else "other"] += 1

        check = reconstruct_replay(initial, luck, row["replay_info"], bag,
                                   row["surface_normal_tile_change_curve"] or "", before=before, max_branches=24)
        audit[check.status] += 1
    return usage, choices, families, audit, first_aid


def perception(choices):
    # A click outside a shortest route may also be deliberate. Use only the
    # excess over the least cluttered context as the rate of missed routes.
    def off_route(count):
        return (count["other"] + 10) / (count.total() + 20)

    result = {}
    for sparse in (False, True):
        simpler = min((off_route(count) for (band, group), count in choices.items()
                       if group == sparse and count.total() >= 100), default=1)
        for band in range(3):
            count = choices.get((band, sparse))
            if count and count.total() >= 100:
                result[f"{band}:{int(sparse)}"] = max(0, off_route(count) - simpler)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("version")
    parser.add_argument("csv", nargs="+", type=Path)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--exclude-families", type=Path, required=True)
    parser.add_argument("--last-date", required=True)
    parser.add_argument("--fit-open-tray-aid", action="store_true")
    parser.add_argument("--repository", default=default_repository())
    args = parser.parse_args()
    base = load_combined_fit(args.base)
    excluded = set(map(normalized_family, json.loads(args.exclude_families.read_text())))
    repo = repository_directory(args.repository)
    behavior = None
    if args.fit_open_tray_aid:
        model = player_model()
        behavior = SlotBudgetBehavior(model.get("behavior", {}), fitted=base,
                                      first_aid_context=model.get("first_aid_context", ()))
    usage, routes, families, audit, first_aid = collect(args.csv, args.config, args.version, repo, excluded,
                                                       args.last_date, first_aid_behavior=behavior)
    base["consecutive_tool_fit"] = fit_rescue(args.csv, args.config, args.version, repo, excluded, args.last_date)
    base["mature_play"] = {"use_counts": usage, "transitions": {k: conditional_tool_rates(v) for k, v in usage.items()},
                           "route_choices": {f"{k[0]}:{int(k[1])}": v for k, v in routes.items()}, "audit": audit}
    if (observed := first_aid["eligible"]) >= 100:
        expected = first_aid["expected"] / observed
        base["mature_play"]["open_tray_first_aid"] = first_aid
        base["mature_play"]["open_tray_first_aid_rate"] = (first_aid["used"] + 50 * expected) / (observed + 50)
    base["route_perception"] = perception(routes)
    base["training_families"] = sorted(set(base["training_families"]) | families
                                       | set(base["consecutive_tool_fit"]["families"]))
    print(json.dumps(base, indent=2))


if __name__ == "__main__":
    main()
