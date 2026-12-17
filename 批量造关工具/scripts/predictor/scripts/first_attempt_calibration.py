"""Calibrate first-attempt predictions against observed Android outcomes."""

from __future__ import annotations


import math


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
