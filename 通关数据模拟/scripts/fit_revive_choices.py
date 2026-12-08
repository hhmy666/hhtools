"""Measure revival decisions at full bags using corroborated replay states."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from fit_replay_behavior import REVIVAL_ACTIONS, STEP, normalize_replay
from fit_tower_choices import _family
from replay_check import reconstruct_replay, replay_cases
from simulation import UNLIMITED_EXPANSION, revival_context
from sources import default_repository, repository_directory


def _reported_decisions(replay, bag, status):
    actions = [STEP.fullmatch(part) for part in normalize_replay(replay).split("|")]
    if (any(action is None for action in actions) or not bag.isascii() or not bag.isdecimal()
            or sum(int(action[2]) == 1 for action in actions) != len(bag) or max(bag) > "8"):
        return
    capacity, click, size, repeated = 7, 0, None, False
    for action in actions:
        asset = int(action[2])
        if asset == 1:
            size = int(bag[click])
            click += 1
        elif asset in (508, UNLIMITED_EXPANSION):
            capacity = 8
        else:
            if asset in REVIVAL_ACTIONS:
                if size == capacity:
                    yield repeated, True
                repeated = True
            size = None
    if status == "fail" and size == capacity:
        yield repeated, False


def collect(batches, repository, exclude, last_date):
    audit = Counter()
    decisions = defaultdict(Counter)
    bases = defaultdict(Counter)
    reported = defaultdict(Counter)
    for version, config, paths in batches:
        for row, state, luck in replay_cases(paths, repository, config, audit, levels=(300, 2000),
                                            client_version=version):
            family = _family(row["level_template_id"].lower().removeprefix("fixed"))
            if family in exclude or not row.get("event_date") or row["event_date"] > last_date:
                continue
            for repeated, accepted in _reported_decisions(row["replay_info"], row["bag_tile_change_curve"] or "",
                                                           row.get("level_status")):
                reported[repeated][accepted] += 1
            revives = 0
            final = None
            events = []

            def before(step, board):
                nonlocal revives
                if step.asset not in REVIVAL_ACTIONS:
                    return
                if board.size == board.capacity and step.tile_numbers:
                    events.append((revival_context(board, revives), len(step.tile_numbers)))
                revives += 1

            def observe(_step, board):
                nonlocal final
                final = revival_context(board, revives) if board.size == board.capacity else None

            outcome = reconstruct_replay(state, luck, row["replay_info"], row["bag_tile_change_curve"] or "",
                                         row["surface_normal_tile_change_curve"] or "", before=before, observe=observe)
            if outcome.status == "complete" and row.get("level_status") == "fail" and final is not None:
                events.append((final, 0))
            for context, moved in events:
                decisions[context][moved] += 1
                bases[context[1]].update([moved])
                audit["revived" if moved else "declined"] += 1
    results = []
    for (late, repeated, capacity), counts in sorted(decisions.items()):
        if counts.total() < 50:
            continue
        baseline = bases[repeated]
        population = reported[repeated]
        if not all((population[True], population[False], baseline[0], baseline.total() - baseline[0])):
            continue
        # Add a small prior from full bags at the same rescue number.
        prior = 50
        opportunities = counts.total() + prior
        accepts = counts.total() - counts[0] + prior * (1 - baseline[0] / baseline.total())
        confirmed_odds = (baseline.total() - baseline[0]) / baseline[0]
        population_odds = population[True] / population[False]
        adjusted_odds = accepts / (opportunities - accepts) * population_odds / confirmed_odds
        results.append(dict(late=late, repeated=repeated, capacity=capacity,
                            opportunities=opportunities, uses=opportunities * adjusted_odds / (1 + adjusted_odds),
                            moves={n: total for n, total in counts.items() if n}, observations=counts.total()))
    return {"contexts": results, "audit": dict(audit),
            "reported": [{"repeated": repeated, "accepted": counts[True], "declined": counts[False]}
                         for repeated, counts in sorted(reported.items())]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", nargs="+", action="append", required=True, metavar="VERSION_DIR_REPLAYS")
    parser.add_argument("--repository", default=default_repository())
    parser.add_argument("--exclude-families", type=Path, required=True)
    parser.add_argument("--last-date", required=True)
    args = parser.parse_args()
    batches = [(version, Path(config), tuple(map(Path, paths))) for version, config, *paths in args.batch]
    exclude = set(json.loads(args.exclude_families.read_text(encoding="utf-8")))
    print(json.dumps(collect(batches, repository_directory(args.repository), exclude, args.last_date), indent=2))


if __name__ == "__main__":
    main()
