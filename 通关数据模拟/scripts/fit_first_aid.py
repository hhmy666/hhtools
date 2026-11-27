"""Fit the choice to use a first prop from verified Android replay prefixes."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from config_paths import require_config
from fit_replay_behavior import STEP
from fit_tower_choices import _family
from replay_check import replay_cases, verify_prefix
from simulation import ASSETS, visible_match_possible
from sources import default_repository, repository_directory


def _fold(value):
    return hashlib.sha256(value.encode()).digest()[0] % 5


def fit(paths, repository, config, *, excluded_families=()):
    """Keep only aggregate counts, with held-out roots and players."""
    audit = Counter()
    buckets = {name: defaultdict(Counter) for name in ("training", "heldout")}
    families = {_family(name) for name in excluded_families}
    for row, state, luck in replay_cases(paths, repository, config, audit, levels=(300, 2000)):
        family = _family(row["level_template_id"])
        level = int(row["level_index"])
        if family in families or 1501 <= level <= 1525:
            continue
        if any(int(row.get(key) or 0) for key in (
            "pre_prop_use_count", "unlimited_ingame_extra_space_time", "extra_space_booster_num",
        )):
            continue
        player_fold, family_fold = _fold(row["user_id"]), _fold(family)
        if bool(player_fold) != bool(family_fold):
            continue
        subset = "training" if player_fold else "heldout"
        observations = defaultdict(Counter)

        def observe(board, _selected, _following):
            if 4 <= board.size < board.capacity:
                observations[board.size, visible_match_possible(board)]["opportunities"] += 1

        replay = row["replay_info"]
        check = verify_prefix(
            state, luck, replay, row["bag_tile_change_curve"],
            row["surface_normal_tile_change_curve"], capture=False, observe=observe,
        )
        if check.status not in ("complete", "first_aid") or check.verified < 8:
            continue
        if check.status == "first_aid" and 4 <= state.size < state.capacity:
            action = STEP.fullmatch(replay.split("|")[check.verified])
            asset = int(action[2])
            if asset in ASSETS:
                bucket = observations[state.size, visible_match_possible(state)]
                bucket["opportunities"] += 1
                bucket[str(asset)] += 1
        for key, counts in observations.items():
            buckets[subset][key].update(counts)
        audit[subset] += 1

    return {
        "audit": dict(audit),
        **{name: [{"bag": bag, "match_possible": match, **counts}
                  for (bag, match), counts in sorted(cells.items())]
           for name, cells in buckets.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replays", nargs="+", type=Path)
    parser.add_argument("--repository", type=Path, default=default_repository())
    parser.add_argument("--config", type=Path)
    parser.add_argument("--exclude-family", action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    model = fit(
        args.replays, repository_directory(args.repository), require_config(args.config),
        excluded_families=args.exclude_family,
    )
    args.output.write_text(json.dumps(model, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
