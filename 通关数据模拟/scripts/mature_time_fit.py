"""Calibrate foreground phase times and naked win estimates on mature online cohorts."""

from math import log1p
from statistics import fmean

from mature_cohorts import mature_rows
from mature_cost_fit import fit_residual, residual_prediction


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


def fit_time(rows, penalty, official_share):
    if penalty is None:
        return official_share, None
    rows = list(mature_rows(rows))
    values = [time_inputs(row) for row in rows]
    residual = [float(row["mean_seconds"]) - (clock + official_share * (official - clock))
                for row, (clock, official, _) in zip(rows, values, strict=True)]
    return official_share, fit_residual([v for _, _, v in values], residual, penalty, scale=25)


def predict_time(row, model):
    share, fitted = model
    clock, official, features = time_inputs(row)
    anchor = clock + share * (official - clock)
    return max(0, anchor + (residual_prediction(features, fitted) if fitted else 0))


def select_time(rows, splits):
    options = ((None, 1), (.05, 0), (.15, .5), (.4, .85))
    errors = {option: [] for option in options}
    for train, held in splits(rows):
        for option in options:
            model = fit_time(train, *option)
            errors[option].extend(abs(predict_time(row, model) - float(row["mean_seconds"])) for row in held)
    scores = {option: fmean(points) for option, points in errors.items()}
    return fit_time(rows, *min(options, key=scores.get))


def naked_inputs(row):
    stats = row["models"]["slot_budget"]
    raw = stats["naked_win_rate"]
    official = row["models"]["baseline"]["naked_win_rate"]
    a, _, _, b = map(int, row["parameters"].split("|"))
    level = log1p(int(row["level_index"])) - log1p(1000)
    features = (raw, official, raw - official, a, b, a / row["tiles"], level, row["tower_fraction"],
                stats["first_full"], stats["mean_remaining_fraction"], stats["assisted_win_rate"],
                (raw - official) * level, (raw - official) * row["tower_fraction"])
    return raw, official, features


def fit_naked(rows, strength, share):
    if strength is None:
        return share, None
    rows = [row for row in mature_rows(rows) if int(row["naked_eligible"])]
    values = [naked_inputs(row) for row in rows]
    residual = [int(row["naked_wins"]) / int(row["naked_eligible"]) - (raw + share * (official - raw))
                for row, (raw, official, _) in zip(rows, values, strict=True)]
    return share, fit_residual([features for _, _, features in values], residual, strength, scale=.1)


def predict_naked(row, model):
    share, fit = model
    raw, official, features = naked_inputs(row)
    anchor = raw + share * (official - raw)
    return min(1, max(0, anchor + (residual_prediction(features, fit) if fit else 0)))


def select_naked(rows, splits):
    options = ((None, 1), (None, .5), (.05, .5), (.2, .5))
    errors = {option: [] for option in options}
    for train, held in splits(rows):
        observed = [(r, int(r["naked_wins"]) / int(r["naked_eligible"])) for r in held if int(r["naked_eligible"])]
        for option in options:
            model = fit_naked(train, *option)
            errors[option].extend(abs(predict_naked(row, model) - actual) for row, actual in observed)
    return fit_naked(rows, *min(options, key=lambda option: fmean(errors[option])))
