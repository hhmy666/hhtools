"""Calibrate foreground phase times and naked win estimates on mature online cohorts."""

from math import log1p


from mature_cost_fit import residual_prediction


def time_inputs(row):
    stats = row["models"]["slot_budget"]
    clock = stats["simulated_mean_duration_seconds"]
    phases = tuple(stats[f"mean_{phase}_seconds"] for phase in ("search", "match", "tool", "revive"))
    opening_and_end = max(0, clock - sum(phases))
    clicks = stats["mean_clicks"]
    matches = stats["mean_triple_clicks"]
    official = row["models"]["baseline"]["mean_duration_seconds"]
    level = log1p(int(row["level_index"])) - log1p(1000)
    return clock, official, (*phases, opening_and_end, clicks - matches, matches, matches / max(1, clicks),
                            stats["mean_remaining_fraction"], stats["first_full"], row["tower_fraction"], level,
                            (official - clock) * level, official - clock)


def predict_time(row, model):
    share, fitted = model
    clock, official, features = time_inputs(row)
    anchor = clock + share * (official - clock)
    return max(0, anchor + (residual_prediction(features, fitted) if fitted else 0))
