"""Fit the next tool decision from verified first attempts outside the evaluation families."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from backtest_combined_calibration import normalized_family
from replay_check import reconstruct_replay, replay_cases
from fit_replay_behavior import REVIVAL_ACTIONS
from simulation import ASSETS
from sources import default_repository, repository_directory
from trial_combined_policy import load_combined_fit
from trial_slot_budget import _eligible_clicks, plan_shortest_triples


def fit(paths, config, version, repository, excluded, last_date):
    groups = defaultdict(Counter)
    repeat_rescue = defaultdict(Counter)
    audit = Counter()
    families = set()
    for row, initial, luck in replay_cases(paths, repository, config, audit, levels=(300, 2000),
                                          client_version=version):
        family = normalized_family(row["level_template_id"])
        if family in excluded or not row["event_date"] or row["event_date"] > last_date:
            continue
        previous, previous_free, received_aid = None, None, False

        def before(step, state):
            nonlocal previous, previous_free, received_aid
            free = state.capacity - state.size
            chained = previous in ASSETS and previous_free in (1, 2) and free > 0
            repeated = received_aid and previous not in ASSETS and free in (1, 2)
            if (chained or repeated) and step.asset in (1, *ASSETS):
                candidates = state.choices()
                if candidates:
                    route, _ = plan_shortest_triples(state, candidates, _eligible_clicks(state, candidates))
                    if chained:
                        groups[(bool(state.towers), previous, route is not None, free)][step.asset] += 1
                        families.add(family)
                    elif route is None:
                        repeat_rescue[bool(state.towers), free][step.asset] += 1
                        families.add(family)
            received_aid |= step.asset in ASSETS or step.asset in REVIVAL_ACTIONS
            previous, previous_free = step.asset, free

        check = reconstruct_replay(initial, luck, row["replay_info"], row["bag_tile_change_curve"] or "",
                                   row["surface_normal_tile_change_curve"] or "", before=before, max_branches=24)
        audit[check.status] += 1
    return {"last_date": last_date, "families": sorted(families), "audit": audit,
            "policy_sha256": hashlib.sha256(Path(__file__).with_name("trial_slot_budget.py").read_bytes()).hexdigest(),
            "rows": [dict(tower=tower, asset=asset, route=route, free=free, counts=counts)
                     for (tower, asset, route, free), counts in sorted(groups.items())],
            "repeat_rescue": [dict(tower=tower, free=free, counts=counts)
                              for (tower, free), counts in sorted(repeat_rescue.items())]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("version")
    parser.add_argument("csv", nargs="+", type=Path)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--exclude-families", type=Path, required=True)
    parser.add_argument("--last-date", required=True)
    parser.add_argument("--repository", default=default_repository())
    args = parser.parse_args()
    base = load_combined_fit(args.base)
    excluded = set(map(normalized_family, json.loads(args.exclude_families.read_text())))
    result = fit(args.csv, args.config, args.version, repository_directory(args.repository), excluded, args.last_date)
    base["consecutive_tool_fit"] = result
    base["training_families"] = sorted(set(base["training_families"]) | set(result["families"]))
    print(json.dumps(base, indent=2))


if __name__ == "__main__":
    main()
