"""Compare a sequence policy and the shipped model on fixed online first-attempt cohorts."""

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter, defaultdict
from contextlib import nullcontext
from functools import lru_cache, partial
from itertools import combinations
from multiprocessing import Pool
from pathlib import Path
from unittest.mock import patch

import simulation
from app import player_model
from fit_tower_choices import _family
from fuuu import enrich
from mature_cohorts import mature_rows
from mature_play import trial_implementation
from scenario_inputs import Entry, Parameters
from sources import default_repository, read_template, repository_directory
from trial_combined_policy import CombinedBehavior, choose_combined, load_combined_fit, track_displaced_click
from trial_slot_budget import SlotBudgetBehavior, choose_slot_budget
from trial_tray_recovery import RecoveryBehavior, load_fit, reserve_visible_triple
from trial_triple_sequences import SequencePolicy, compatibility
from trial_undo_followup import avoid_undo_reclick, track_last_undo


METRICS = ("mean_cost", "simulated_mean_cost", "mean_duration_seconds", "naked_win_rate",
           "mean_tool_cost", "mean_revive_cost", "mean_life_cost", "mean_unlimited_space_cost")
CALIBRATION_INPUTS = ("assisted_win_rate", "high_pressure_count", "failure_dead_end_progress",
                      "simulated_mean_duration_seconds", "mean_full_bags", "mean_first_full_progress",
                      "mean_remaining_fraction", "mean_clicks", "mean_triple_clicks", "mean_search_seconds",
                      "mean_match_seconds", "mean_tool_seconds", "mean_revive_seconds")


@lru_cache(maxsize=None)
def _level_config(config):
    with (config / "config_level.csv").open(encoding="utf-8-sig") as stream:
        return {row["LevelId"]: row for row in csv.DictReader(stream)}


def _init(configs, repository, trials, fitted, aid_model, recovery_trials, undo_trial, combined_trial, slot_trial):
    global _configs, _repository, _trials, _variants
    _configs, _repository, _trials = configs, repository, trials
    model = player_model()
    _variants = {}
    for version, config in configs.items():
        baseline = simulation.build_engine(model, config_directory=config)
        if undo_trial:
            _variants[version] = [("baseline", baseline, None), ("undo", baseline, avoid_undo_reclick)]
            continue
        if combined_trial or slot_trial:
            behavior = SlotBudgetBehavior if slot_trial else CombinedBehavior
            policy = choose_slot_budget if slot_trial else choose_combined
            if slot_trial and "consecutive_tool_fit" in fitted:
                behavior, policy = trial_implementation(fitted)
            with patch.object(simulation, "Behavior", partial(behavior, fitted=fitted)):
                combined = simulation.build_engine(model, config_directory=config)
            candidate = ("slot_budget" if slot_trial else "combined", combined, policy)
            _variants[version] = [candidate] if slot_trial else [("baseline", baseline, None), candidate]
            continue
        if recovery_trials:
            rates = {int(free): rate for free, rate in fitted["rates"].items()}
            with patch.object(simulation, "Behavior", partial(RecoveryBehavior, rates=rates)):
                recovery = simulation.build_engine(model, config_directory=config)
            _variants[version] = [("baseline", baseline, None), ("reserve", baseline, reserve_visible_triple),
                                  ("recovery", recovery, None)]
            continue
        policy = SequencePolicy({int(free): tuple(weights) for free, weights in fitted["multipliers"].items()})
        _variants[version] = [("baseline", baseline, None), ("sequence", baseline, policy)]
        if aid_model is not None:
            if aid_model.get("feature_version") != model.get("feature_version"):
                raise ValueError("First-aid fit uses a different simulator feature version")
            aids = simulation.build_engine({**model, "first_aid_trace": aid_model["first_aid_trace"]},
                                           config_directory=config)
            _variants[version].extend([("aid", aids, None), ("combined", aids, policy)])


def _evaluate(row, *, shared_players=False):
    config = _configs[row["version"]]
    template = row["template_id"]
    duplicate = int(row["duplicate"])
    parameters = Parameters(*map(int, row["parameters"].split("|")))
    meta = _level_config(config).get(row["level_id"], {})
    if meta.get("TemplateId") != template or meta.get(f"DupPara{duplicate}") != str(parameters):
        return {"error": "config_mismatch"}
    if any(meta.get(name) not in (None, "", "0")
           for name in ("RandomSeed_groupID", "randomSeed_groupID", "StrategyGroupId")):
        return {"error": "dynamic_config"}
    try:
        board = read_template(template, _repository)
        entry, notice = enrich(Entry(template, duplicate, parameters, level_id=row["level_id"],
                                     level_index=int(row["level_index"])), config)
    except (ValueError, OSError):
        return {"error": "board_unavailable"}
    if notice or (row.get("template_hash") and row["template_hash"] != board.sha256):
        return {"error": "snapshot_not_verified"}
    if any(tile.has_debuff_index for tile in board.tiles):
        return {"error": "unsupported_tile_effect"}
    identity = entry.template_id + entry.level_id
    if not shared_players:
        identity += str(parameters)
    seed = int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8], "big")
    results = {}
    for name, engine, policy in _variants[row["version"]]:
        full = Counter()

        def observe(_, revives, moved):
            if revives == 0:
                full["full_0"] += 1
                full["revived_0"] += moved > 0
            elif revives == 1:
                full["full_1"] += 1

        if getattr(policy, "func", policy) in (choose_combined, choose_slot_budget):
            undo_memory = track_displaced_click()
        else:
            undo_memory = track_last_undo() if policy is avoid_undo_reclick else nullcontext()
        with patch.object(simulation, "_play_index", policy or simulation._play_index), undo_memory:
            run = engine(board, entry, parameters, _trials, seed, on_full_bag=observe)
        results[name] = {**{metric: run[metric] for metric in METRICS},
                         "first_full": full["full_0"] / _trials,
                         "first_revived": full["revived_0"] / _trials,
                         "repeat_full": full["full_1"] / _trials}
        if any(getattr(variant, "func", variant) in (choose_combined, choose_slot_budget)
               for _, _, variant in _variants[row["version"]]):
            results[name].update({key: run.get(key) for key in CALIBRATION_INPUTS})
    return {**{key: row[key] for key in ("level_id", "level_index", "template_id", "duplicate", "parameters",
                                         "target_cost", "mean_seconds", "naked_eligible", "naked_wins", "n")},
            "tower": bool(board.towers), "test_cost": row.get("test_cost"), "test_n": row.get("test_n"),
            "tiles": len(board.tiles), "tower_fraction": len(board.tower_member_indices) / len(board.tiles),
            "version": row["version"], "cohort": row.get("cohort"),
            **{key: row[key] for key in ("observed_life", "observed_tool", "observed_revive", "observed_expansion")
               if key in row},
            "models": results}


def _best_pairs(rows):
    groups = defaultdict(list)
    for row in rows:
        if row.get("test_cost") is not None and int(row.get("test_n") or 0) > 0:
            groups[row["version"], row["level_id"], row["level_index"], row["template_id"]].append(row)
    for cohort in groups.values():
        options = []
        for one, other in combinations(cohort, 2):
            a = tuple(map(int, one["parameters"].split("|")))
            b = tuple(map(int, other["parameters"].split("|")))
            if a[0] == b[0] or a[1:] != b[1:]:
                continue
            sample = min(int(row[key]) for row in (one, other) for key in ("n", "test_n"))
            low, high = (one, other) if a[0] < b[0] else (other, one)
            options.append((sample, low, high))
        if options:
            _, low, high = max(options, key=lambda item: item[0])
            yield low, high


def _evaluate_pair(pair):
    results = tuple(_evaluate(row, shared_players=True) for row in pair)
    for result in results:
        if "error" in result:
            return result
    return {"template_id": pair[0]["template_id"], "rows": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=Path)
    parser.add_argument("policy", type=Path)
    parser.add_argument("--config", nargs=2, action="append", required=True, metavar=("VERSION", "DIR"))
    parser.add_argument("--version", help="version for rows without a version")
    parser.add_argument("--repository", default=default_repository())
    parser.add_argument("--exclude-families", type=Path)
    parser.add_argument("--calibration-training", action="store_true",
                        help="rerun development rows with the fixed policy, excluding all evaluation families")
    parser.add_argument("--aid-model", type=Path)
    trial = parser.add_mutually_exclusive_group()
    trial.add_argument("--recovery-trials", action="store_true", help="test preserving triples and first aid separately")
    trial.add_argument("--undo-trial", action="store_true", help="test remembering undo on the same recovery cohort")
    trial.add_argument("--combined-trial", action="store_true", help="test all midgame and recovery changes together")
    trial.add_argument("--slot-budget-trial", action="store_true", help="test only the new tray policy against saved results")
    parser.add_argument("--paired", action="store_true", help="match changes in A count and reuse sampled players")
    parser.add_argument("--trials", type=int, default=1000)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    combined_fit = args.combined_trial or args.slot_budget_trial
    if args.calibration_training and (not combined_fit or not args.exclude_families or args.paired):
        parser.error("--calibration-training requires a combined policy and a separate evaluation-family exclusion list")
    configs = {key: Path(path) for key, path in args.config}
    if args.recovery_trials or args.undo_trial or combined_fit:
        if args.aid_model:
            parser.error("--aid-model is only supported for the sequence policy benchmarks")
        model = load_combined_fit(args.policy) if combined_fit else load_fit(args.policy)
    else:
        model = json.loads(args.policy.read_text())
        if model.get("version") != 1 or not isinstance(model.get("training_families"), list):
            parser.error("Unsupported sequence policy or missing training-family provenance")
        if any(model.get(key) != digest for key, digest in compatibility().items()):
            parser.error("Sequence fit belongs to a different simulator revision")
    aids = json.loads(args.aid_model.read_text()) if args.aid_model else None
    if aids is not None and (aids.get("feature_version") != simulation.FEATURE_VERSION or
                             not isinstance(aids.get("first_aid_trace"), list)):
        parser.error("First-aid fit uses a different feature version or lacks a first-aid trace")
    excluded = set() if args.calibration_training else set(model["training_families"])
    if args.exclude_families:
        excluded.update(json.loads(args.exclude_families.read_text()))
    repository = repository_directory(args.repository)
    rows = []
    audit = Counter()
    with args.rows.open() as stream:
        for row in mature_rows(map(json.loads, stream), audit):
            row.setdefault("version", args.version)
            if row["version"] not in configs:
                parser.error(f"No snapshot for {row['version']}")
            if _family(row["template_id"].lower().removeprefix("fixed")) in excluded:
                audit["train_family"] += 1
            else:
                rows.append(row)
    evaluate, cases = (_evaluate_pair, list(_best_pairs(rows))) if args.paired else (_evaluate, rows)
    with Pool(args.workers, initializer=_init,
              initargs=(configs, repository, args.trials, model, aids, args.recovery_trials,
                        args.undo_trial, args.combined_trial, args.slot_budget_trial)) as pool:
        for result in pool.imap(evaluate, cases, chunksize=1):
            if error := result.get("error"):
                audit[error] += 1
            else:
                print(json.dumps(result), flush=True)
    print(json.dumps({"audit": audit}), file=sys.stderr)


if __name__ == "__main__":
    main()
