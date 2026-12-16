"""Robust joint absolute and within-level cost fitting, with family-held-out selection."""

from collections import defaultdict
from math import log1p, fsum
from statistics import fmean, pvariance
from decimal import Decimal, localcontext
from fractions import Fraction

from cost_model import solve
from mature_cohorts import mature_rows


def comparable_changes(rows, *, same_seed=False):
    """Find adjacent A changes and optionally hold Seed fixed as well."""
    blocks = defaultdict(dict)
    for index, row in enumerate(rows):
        a, seed, luck, b = map(int, row["parameters"].split("|"))
        key = (row["cohort"], row["version"], row["level_id"], row["level_index"], row["template_id"], luck, b)
        if same_seed:
            key += (seed,)
        existing = blocks[key].get(a)
        if existing is None or int(row["n"]) > int(rows[existing]["n"]):
            blocks[key][a] = index
    pairs = []
    for items in blocks.values():
        indexes = [index for _, index in sorted(items.items())]
        pairs.extend(zip(indexes, indexes[1:]))
    return pairs


def vector(row, stacked=False):
    stats = row["models"]["slot_budget"]
    level = log1p(int(row["level_index"])) - log1p(1000)
    tower = float(row["tower"])
    a, _, _, b = map(int, row["parameters"].split("|"))
    tools = stats["mean_tool_cost"] - stats["mean_unlimited_space_cost"]
    features = (stats["mean_life_cost"], tools, stats["mean_revive_cost"], stats["mean_unlimited_space_cost"],
            stats["naked_win_rate"] or 0, stats["assisted_win_rate"], stats["first_full"],
            stats["mean_first_full_progress"] or 0, stats["mean_full_bags"], stats["mean_remaining_fraction"],
            stats["high_pressure_count"] or 0, stats["simulated_mean_duration_seconds"] or 0,
            row["tiles"], tower, row["tower_fraction"], a, b, level,
            tower * level, tools * level, stats["mean_revive_cost"] * level)
    if not stacked:
        return features
    official = row["models"]["baseline"]
    difference = official["mean_cost"] - raw_cost(row)
    a_density = a / row["tiles"]
    return (*features, a_density, a * tower, a * level, a * stats["mean_remaining_fraction"],
            official["mean_cost"], official["naked_win_rate"] or 0, difference,
            difference * tower, difference * level)


def raw_cost(row):
    return row["models"]["slot_budget"]["simulated_mean_cost"]


def _population_scale(column):
    # Round once after the square root. Older pstdev implementations round
    # the variance to binary64 first, changing frozen training weights.
    variance = pvariance(map(Fraction, column))
    with localcontext() as ctx:
        ctx.prec = 60
        return float((Decimal(variance.numerator) / variance.denominator).sqrt()) or 1


def fit_residual(vectors, residual, penalty, *, pairs=(), pair_weight=0, scale=100):
    n = len(vectors)
    columns = list(zip(*vectors, strict=True))
    means = [fmean(col) for col in columns]
    scales = [_population_scale(col) for col in columns]
    bounds = [(min(col), max(col)) for col in columns]
    design = [(1.0, *((x - mean) / spread for x, mean, spread in zip(values, means, scales, strict=True)))
              for values in vectors]
    equations = [(x, y, 1.0) for x, y in zip(design, residual, strict=True)]
    if pairs and pair_weight:
        weight = pair_weight * n / len(pairs)
        equations += [(tuple(b - a for a, b in zip(design[low], design[high], strict=True)),
                       residual[high] - residual[low], weight) for low, high in pairs]
    size = len(design[0])
    beta = [0] * size
    # Approximate absolute error with a smoothly weighted ridge objective.
    for _ in range(5):
        matrix = [[0.0] * size for _ in range(size)]
        rhs = [0.0] * size
        for x, y, base_weight in equations:
            error = y - fsum(a * b for a, b in zip(x, beta, strict=True))
            weight = base_weight / max(scale, abs(error))
            for i, value in enumerate(x):
                v = value * weight
                rhs[i] += v * y
                for j in range(i + 1):
                    matrix[i][j] += v * x[j]
        for i in range(size):
            matrix[i][i] += n * penalty / scale
            for j in range(i):
                matrix[j][i] = matrix[i][j]
        beta = solve(matrix, rhs)
    return means, scales, bounds, beta


def residual_prediction(values, model):
    means, scales, bounds, beta = model
    x = [(min(high, max(low, val)) - mean) / spread for val, mean, spread, (low, high) in
         zip(values, means, scales, bounds, strict=True)]
    return beta[0] + fsum(coef * val for coef, val in zip(beta[1:], x, strict=True))


def _cost_anchor(row, share):
    raw = raw_cost(row)
    return raw + share * (row["models"]["baseline"]["mean_cost"] - raw) if share else raw


def fit_joint(rows, penalty, pair_weight, baseline_share=0, *, stacked=False):
    if penalty is None:
        return (baseline_share, stacked, None) if baseline_share else None
    rows = list(mature_rows(rows))
    residual = [float(row["target_cost"]) - _cost_anchor(row, baseline_share) for row in rows]
    model = fit_residual([vector(row, stacked) for row in rows], residual, penalty,
                         pairs=comparable_changes(rows, same_seed=stacked), pair_weight=pair_weight)
    return baseline_share, stacked, model


def predict_joint(row, model):
    if model is None:
        return raw_cost(row)
    share, stacked, fit = model
    anchor = _cost_anchor(row, share)
    if fit is None:
        return anchor
    return max(row["models"]["slot_budget"]["mean_unlimited_space_cost"],
               anchor + residual_prediction(vector(row, stacked), fit))


def predict_a_change(low, high, low_estimate, high_estimate):
    """Keep the simulated direction when estimating a paired A-only change."""
    action_change = raw_cost(high) - raw_cost(low)
    fitted_change = high_estimate - low_estimate
    if action_change and fitted_change * action_change <= 0:
        # A separately fitted level offset may reverse a physical comparison.
        # Keep the original paired difference and the new common level.
        midpoint = (low_estimate + high_estimate) / 2
        return midpoint - action_change / 2, midpoint + action_change / 2
    return low_estimate, high_estimate


def select_joint(rows, splits, *, stacked=False):
    options = ((None, 0, 0), (.05, 0, 0), (.05, .4, 0), (.2, .4, 0), (.8, .4, 0))
    if stacked:
        options += ((None, 0, 1), (.08, 0, .5), (.08, .3, .5), (.25, .3, .5),
                    (.25, 1, .5), (.25, .3, .8), (.5, 1, .8), (.18, .6, .2))
    absolute, delta = {key: [] for key in options}, {key: [] for key in options}
    wrong_direction = {key: [] for key in options}
    for train, held in splits(rows):
        targets = [float(row["target_cost"]) for row in held]
        pairs = comparable_changes(held, same_seed=stacked)
        for key in options:
            model = fit_joint(train, *key, stacked=stacked)
            errors = [predict_joint(row, model) - y for row, y in zip(held, targets, strict=True)]
            absolute[key].extend(map(abs, errors))
            delta[key].extend(abs(errors[high] - errors[low]) for low, high in pairs)
            for low, high in pairs:
                actual = targets[high] - targets[low]
                predicted = actual + errors[high] - errors[low]
                if actual:
                    wrong_direction[key].append(predicted * actual <= 0)
    scores = {key: fmean(absolute[key]) + (.4 * fmean(delta[key]) if delta[key] else 0)
              + (40 * fmean(wrong_direction[key]) if stacked and wrong_direction[key] else 0)
              for key in options}
    best = min(options, key=scores.get)
    return fit_joint(rows, *best, stacked=stacked), best, {"absolute_plus_delta_cv": {str(k): v for k, v in scores.items()},
        "matched_changes": len(delta[best]), "absolute_mae": fmean(absolute[best]),
        "change_mae": fmean(delta[best]) if delta[best] else None,
        "direction_accuracy": 1 - fmean(wrong_direction[best]) if wrong_direction[best] else None}
