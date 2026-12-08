"""Read-only full calibration benchmark; never changes templates/configuration/models.

Run with the same history/template/options before and after a scheduler change.
Each sample computes all ten duplicates, each shortlisted Seed and the source
board, using the normal production entry point. References compare complete
result rows, not just the recommended parameter or rounded total consumption.
"""

import argparse
import base64
import cProfile
import hashlib
import json
import os
import pickle
import pstats
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import AppState, build_consumption_calibration
from services.calibration_control import CalibrationCancellation
from services.profile_service import ProfileService
from services import player_rollout_workers as workers


def profile_rollout(profile, row, trials, destination):
    from player_engine.scenario_inputs import Entry, Parameters
    from services.import_service import load_template_id
    from services.consumption_calibration_service import _legacy_seed_config_context, _whole_board_labels
    from services.parameter_recommendation_service import parse_dup_param
    from services.player_consumption_estimate import _label_id, load_player_consumption_estimator

    context, reason = _legacy_seed_config_context(profile, "csv")
    if context is None:
        raise RuntimeError(reason)
    board = load_template_id(profile, row["canonical_template_id"]).level
    parameter = parse_dup_param(row["duplicates"][0]["original_dup"])
    position, level_id = row["seed_simulation_level_index"], row["history_level_id"]
    labels, _ = _whole_board_labels(board, (), parameter, level_index=position,
                                    config_context=context, candidate=False)
    estimator = load_player_consumption_estimator(context["config_directory"], parallel=False)
    entry, _ = estimator.resolve_fuuu(Entry(board.template_id, 1, None, level_id=level_id, level_index=position),
                                      context["config_directory"])
    entropy = int.from_bytes(hashlib.sha256(f"{level_id}:{position}:1".encode()).digest()[:8], "big")
    params = Parameters(parameter.a, int(parameter.seed), int(parameter.luck), parameter.b)
    profiler = cProfile.Profile()
    outcome = profiler.runcall(estimator.rollout, board, entry, params, trials, entropy,
                              materialized_labels=tuple(map(_label_id, labels)))
    profiler.dump_stats(str(destination))
    payload = (str(context["config_directory"]), board, entry, params, trials, entropy, tuple(map(_label_id, labels)))
    start = time.perf_counter()
    for _ in range(1000):
        pickle.loads(pickle.dumps((payload, outcome), protocol=pickle.HIGHEST_PROTOCOL))
    print(json.dumps({"input_pickle_bytes": len(pickle.dumps(payload)),
                      "result_pickle_bytes": len(pickle.dumps(outcome)),
                      "pickle_roundtrip_1000_seconds": round(time.perf_counter() - start, 4)}), flush=True)
    pstats.Stats(profiler).strip_dirs().sort_stats("tottime").print_stats(5)
    pstats.Stats(profiler).strip_dirs().sort_stats("cumtime").print_stats(10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--template", action="append", required=True)
    parser.add_argument("--trials", type=int, default=300)
    parser.add_argument("--workers", type=int, nargs="+", default=[4, 6, 8, 10])
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--profile-only", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    state = AppState(ProfileService(root / "运行数据/settings.json"))
    selection = state.resolve_parameter_templates({"template_ids": args.template})
    profile, manifests, kwargs, _ = state._prepare_consumption_calibration({
        "selection_id": selection["selection_id"],
        "history_file": {"name": args.history.name,
                         "data_base64": base64.b64encode(args.history.read_bytes()).decode()},
        "config_set_id": "csv", "level_start": 300, "level_end": 600,
        "optimize_all_duplicate_seeds": True, "player_trials": args.trials,
        "first_duplicate_structure_deduction_count": 2,
    })
    reference = args.reference.read_text() if args.reference.exists() else None
    if args.profile_only:
        if not reference or not args.profile:
            parser.error("--profile-only requires an existing --reference and --profile")
        profile_rollout(profile, json.loads(reference)[0], args.trials, args.profile)
        return
    timings = defaultdict(list)
    print(json.dumps({"trials_per_board": args.trials, "templates": args.template,
                      "logical_cores": os.cpu_count(), "load": os.getloadavg(),
                      "reference_exists": reference is not None}), flush=True)
    for repeat in range(args.repeat):
        # Reverse the second round so thermal/order effects do not favour one size.
        for count in args.workers if repeat % 2 == 0 else reversed(args.workers):
            workers.shutdown_rollout_workers()
            phase_seconds = defaultdict(float)
            phase, last, updates = "preparing", time.perf_counter(), 0

            def progress(value):
                nonlocal phase, last, updates
                now = time.perf_counter()
                phase_seconds[phase] += now - last
                phase, last = value.get("phase", phase), now
                updates += 1

            start = time.perf_counter()
            with patch.object(workers, "worker_count", return_value=count):
                result = build_consumption_calibration(
                    profile, manifests, **kwargs, cancellation=CalibrationCancellation(),
                    progress_callback=progress,
                )
            elapsed = time.perf_counter() - start
            phase_seconds[phase] += time.perf_counter() - last
            rows = json.dumps(result["rows"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if not result["rows"]:
                raise RuntimeError(f"No completed level: {result.get('skipped_items')}")
            if reference is None:
                args.reference.write_text(rows)
                reference = rows
            if rows != reference:
                raise AssertionError("Full result rows differ from the baseline")
            timings[count].append(elapsed)
            print(json.dumps({"repeat": repeat + 1, "workers": count, "seconds": round(elapsed, 3),
                              "levels": len(result["rows"]), "duplicates": sum(len(r["duplicates"]) for r in result["rows"]),
                              "seed_counts": [[len(d["search_evidence"].get("player_simulated_seeds", [])) for d in r["duplicates"]] for r in result["rows"]],
                              "identical": True, "sha256": hashlib.sha256(rows.encode()).hexdigest(),
                              "phase_seconds": {k: round(v, 3) for k, v in phase_seconds.items()},
                              "progress_updates": updates, "load": os.getloadavg()}), flush=True)
    workers.shutdown_rollout_workers()
    medians = {count: round(statistics.median(values), 3) for count, values in timings.items()}
    print(json.dumps({"median_seconds": medians, "best_workers": min(medians, key=medians.get)}), flush=True)
    if args.profile:
        profile_rollout(profile, result["rows"][0], args.trials, args.profile)


if __name__ == "__main__":
    main()
