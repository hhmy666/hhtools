"""Offline trial of resource-by-resource first-attempt cost calibration."""

import argparse
import json
from collections import defaultdict
from math import expm1, isclose, log1p
from pathlib import Path
from random import Random
from statistics import fmean

from cost_model import solve
from fit_tower_choices import _family
from mature_cohorts import mature_rows

SCALE = 100.0


def observed(row):
    return (
        200 * row["normal_life"] + 100 * row["unlimited_life"],
        600 * (row["undo"] + row["space"]) + 900 * (row["propeller"] + row["magnet"]),
        900 * row["revive"],
        1200 * row["unlimited_space"],
        row["mean_seconds"],
    )


def baseline(row):
    return row.get("simulations", {}).get("baseline", row)


def raw(row):
    simulation = baseline(row)
    expansion = simulation["mean_unlimited_space_cost"]
    return (
        simulation["mean_life_cost"], simulation["mean_tool_cost"] - expansion,
        simulation["mean_revive_cost"], expansion,
        simulation.get("simulated_mean_duration_seconds", simulation["mean_duration_seconds"]),
    )


def _transform(value):
    return log1p(max(0, value) / SCALE)


def _features(row):
    sim = baseline(row)
    a, _, _, b = map(int, row["parameters"].split("|"))
    life, tools, revival, expansion, seconds = raw(row)
    return (
        sim["naked_win_rate"] or 0, sim.get("assisted_win_rate", sim.get("safety_win", 0)),
        sim.get("failure_dead_end_progress", sim.get("dead_end")) or 0,
        min(sim.get("high_pressure_count", sim.get("pressure")) or 0, 16) / 16,
        row["tiles"] / 150, (a + b) / 15, float(bool(row.get("towers", row.get("tower_fraction", 0)))),
        *map(_transform, (seconds, life, tools, revival, expansion)),
    )


def fit(rows, penalty=8.0):
    rows = list(mature_rows(rows))
    targets = [observed(row) for row in rows]
    if any(not isclose(sum(target[:4]), row["target_cost"], abs_tol=1e-5)
           for row, target in zip(rows, targets, strict=True)):
        raise ValueError("首局消耗分项与 Redash 总额不一致。")
    features = [_features(row) for row in rows]
    columns = list(zip(*features))
    bounds = [(min(column), max(column)) for column in columns]
    design = [(1.0, *values) for values in features]
    size = len(design[0])
    matrix = [[sum(x[i] * x[j] for x in design) + (penalty if i == j and i > 0 else 0)
               for j in range(size)] for i in range(size)]
    raw_values = list(map(raw, rows))
    coefficients = []
    for idx, column in enumerate(zip(*targets)):
        delta = [_transform(goals) - _transform(prior[idx]) for goals, prior in zip(column, raw_values)]
        coefficients.append(solve(matrix, [sum(x[i] * y for x, y in zip(design, delta)) for i in range(size)]))
    return bounds, coefficients


def predict(row, fitted):
    bounds, coefficients = fitted
    vector = (1.0, *(min(high, max(low, x)) for x, (low, high) in zip(_features(row), bounds, strict=True)))
    return tuple(max(0.0, SCALE * expm1(_transform(raw_value) + sum(a * b for a, b in zip(beta, vector))))
                 for raw_value, beta in zip(raw(row), coefficients, strict=True))


def compare(rows, fitted, blend):
    groups = defaultdict(list)
    for row in rows:
        old = baseline(row)
        result = predict(row, fitted)
        targets = row["target_cost"], row["mean_seconds"]
        old_metrics = old["mean_cost"], old["mean_duration_seconds"]
        new_metrics = sum(result[:4]), result[4]
        family = row.get("family") or _family(row["template_id"].lower().removeprefix("fixed"))
        for metric, old_value, new_value, target in zip(("cost", "time"), old_metrics, new_metrics, targets):
            change = (1 - blend) * old_value + blend * new_value
            groups[metric].append((family, abs(old_value - target), abs(change - target), row["n"]))
    output = {}
    for metric, records in groups.items():
        by_family = defaultdict(list)
        for family, old, new, _ in records:
            by_family[family].append(new - old)
        differences = [(sum(values), len(values)) for values in by_family.values()]
        rng = Random(7153)
        draws = []
        for _ in range(2000):
            total, count = map(sum, zip(*rng.choices(differences, k=len(differences))))
            draws.append(total / count)
        draws.sort()
        output[metric] = {
            "baseline_mae": fmean(old for _, old, _, _ in records),
            "trial_mae": fmean(new for _, _, new, _ in records),
            "baseline_weighted_mae": sum(old * n for _, old, _, n in records) / sum(n for _, _, _, n in records),
            "trial_weighted_mae": sum(new * n for _, _, new, n in records) / sum(n for _, _, _, n in records),
            "paired_ci95": [draws[50], draws[1949]],
        }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("training", type=Path)
    parser.add_argument("holdout", type=Path, nargs="+")
    parser.add_argument("--blend", type=float, default=.5)
    args = parser.parse_args()
    if not 0 <= args.blend <= 1:
        parser.error("--blend must be between 0 and 1")

    def load(path):
        with path.open(encoding="utf-8") as source:
            return [row for line in source if "error" not in (row := json.loads(line))]

    training = load(args.training)
    if not training:
        parser.error("no usable training rows")
    fitted = fit(training)
    for path in args.holdout:
        batches = defaultdict(list)
        for row in load(path):
            batches[row.get("cohort_source", path.name)].append(row)
        for name, rows in batches.items():
            print(json.dumps({"batch": name, "groups": len(rows), "players": sum(row["n"] for row in rows),
                              **compare(rows, fitted, args.blend)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
