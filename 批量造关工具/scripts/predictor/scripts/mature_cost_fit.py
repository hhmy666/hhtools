"""Robust joint absolute and within-level cost fitting, with family-held-out selection."""


from math import log1p, fsum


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


def residual_prediction(values, model):
    means, scales, bounds, beta = model
    x = [(min(high, max(low, val)) - mean) / spread for val, mean, spread, (low, high) in
         zip(values, means, scales, bounds, strict=True)]
    return beta[0] + fsum(coef * val for coef, val in zip(beta[1:], x, strict=True))


def _cost_anchor(row, share):
    raw = raw_cost(row)
    return raw + share * (row["models"]["baseline"]["mean_cost"] - raw) if share else raw


def predict_joint(row, model):
    if model is None:
        return raw_cost(row)
    share, stacked, fit = model
    anchor = _cost_anchor(row, share)
    if fit is None:
        return anchor
    return max(row["models"]["slot_budget"]["mean_unlimited_space_cost"],
               anchor + residual_prediction(vector(row, stacked), fit))
