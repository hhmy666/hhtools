"""Calibrate first-attempt predictions against observed Android outcomes."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path
from statistics import fmean

if __package__:
    from .cost_model import solve
    from .mature_cohorts import mature_rows
else:
    from cost_model import solve
    from mature_cohorts import mature_rows

SCALE = 100
REGULARIZATION = .3
FEATURES = {
    "mean_cost": ("naked_win_rate", "loss_rate", "tool_cost", "revive_cost"),
    "mean_duration_seconds": (
        "foreground_time", "pattern_count", "naked_win_rate", "tile_count", "tower_fraction",
        "pressure_count", "dead_end_progress",
    ),
}


def features(metrics, pattern_count, tile_count, tower_fraction):
    return {
        "naked_win_rate": metrics["naked_win_rate"] or 0,
        "loss_rate": 1 - metrics["assisted_win_rate"],
        "tool_cost": math.log1p((metrics["mean_tool_cost"] - metrics.get("mean_unlimited_space_cost", 0)) / SCALE),
        "revive_cost": math.log1p(metrics["mean_revive_cost"] / SCALE),
        "foreground_time": math.log1p((metrics["mean_duration_seconds"] or 0) / SCALE),
        "pattern_count": pattern_count / 14,
        "tile_count": tile_count / 150,
        "tower_fraction": tower_fraction,
        "pressure_count": min(metrics["high_pressure_count"] or 0, 15) / 15,
        "dead_end_progress": metrics["failure_dead_end_progress"] or 0,
    }


def corrected_value(raw, context, model):
    if raw is None:
        return None
    values = []
    for name, (low, high) in zip(model["features"], model["bounds"], strict=True):
        value = context[name]
        if not math.isfinite(value):
            return raw
        values.append(min(high, max(low, value)))
    change = sum(a * b for a, b in zip(model["coefficients"], [1, *values], strict=True))
    return max(0.0, SCALE * math.expm1(math.log1p(raw / SCALE) + change))


def calibrate(metrics, model, *, pattern_count, tile_count, tower_fraction):
    if model.get("version") != 1:
        return
    context = features(metrics, pattern_count, tile_count, tower_fraction)
    for metric in FEATURES:
        if metrics[metric] is not None and metric in model["models"]:
            raw = metrics[metric]
            known_cost = metrics.get("mean_unlimited_space_cost", 0) if metric == "mean_cost" else 0
            metrics[metric] = corrected_value(raw - known_cost, context, model["models"][metric]) + known_cost
            metrics[f"simulated_{metric}"] = raw
    if "simulated_mean_cost" in metrics:
        metrics["cost_source"] = "模拟逐项消耗经线上首局校准"


def _train(points, keys):
    size = 1 + len(keys)
    matrix = [[0.0] * size for _ in range(size)]
    target = [0.0] * size
    vectors = [[context[key] for key in keys] for _, context, _, _ in points]
    for (_, _, raw, observed), vector in zip(points, vectors, strict=True):
        x = [1.0, *vector]
        residual = math.log1p(observed / SCALE) - math.log1p(raw / SCALE)
        for i, value in enumerate(x):
            target[i] += value * residual
            for j, other in enumerate(x):
                matrix[i][j] += value * other
    for i in range(1, size):
        matrix[i][i] += REGULARIZATION
    return {
        "features": keys,
        "bounds": [[min(column), max(column)] for column in zip(*vectors)],
        "coefficients": solve(matrix, target),
    }


def _fold(template):
    family = re.sub(r"^(?:aipuzzle|fixed|lesst|not|newv[0-9]+|nt)+", "", template.lower())
    family = re.sub(r"(?:v[0-9]+|s[0-9]+)+$", "", family)
    return int.from_bytes(hashlib.sha256(family.encode()).digest()[:4], "big") % 5


def fit(rows):
    rows = list(mature_rows(rows))
    points = {metric: [] for metric in FEATURES}
    for row in rows:
        a, _, _, b = map(int, row["parameters"].split("|"))
        metrics = {**row, "assisted_win_rate": row["safety_win"], "high_pressure_count": row["pressure"],
                   "failure_dead_end_progress": row["dead_end"]}
        context = features(metrics, a + b, row["tiles"], row["tower_fraction"])
        group = _fold(row["template_id"])
        cost = (200 * row["normal_life"] + 100 * row["unlimited_life"] + row["tools"] + row["revives"]) / row["n"]
        points["mean_cost"].append((group, context, row["mean_cost"], cost))
        points["mean_duration_seconds"].append((group, context, row["mean_duration_seconds"], row["seconds"] / row["n"]))
    models = {}
    for metric, grouped in points.items():
        keys = FEATURES[metric]
        errors = []
        for fold in range(5):
            train = _train([point for point in grouped if point[0] != fold], keys)
            errors.extend(abs(corrected_value(raw, context, train) - observed)
                          for group, context, raw, observed in grouped if group == fold)
        models[metric] = {
            **_train(grouped, keys),
            "raw_mae": fmean(abs(raw - observed) for _, _, raw, observed in grouped),
            "grouped_holdout_mae": fmean(errors),
        }
    return {
        "version": 1,
        "groups": len(rows),
        "observed_player_rows": sum(row["n"] for row in rows),
        "level_range": [min(row["level_index"] for row in rows), max(row["level_index"] for row in rows)],
        "models": models,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmark", type=Path, help="JSONL with online first-attempt totals and matched simulator results")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with args.benchmark.open(encoding="utf-8") as source:
        rows = [row for line in source if "error" not in (row := json.loads(line))]
    if len(rows) < 30 or len({_fold(row["template_id"]) for row in rows}) < 5:
        parser.error("at least 30 matched groups across all five template folds are required")
    args.output.write_text(json.dumps(fit(rows), indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
