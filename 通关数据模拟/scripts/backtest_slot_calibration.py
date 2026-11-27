"""Test bounded action-cost corrections on family-isolated first-attempt data."""

import argparse
import json
from collections import Counter, defaultdict
from math import log1p
from pathlib import Path
from statistics import fmean, pstdev

from backtest_combined_calibration import family, normalized_family, paired_interval, read, summary
from cost_model import solve
from mature_cohorts import mature_rows, maturity_band
from mature_cost_fit import predict_a_change, predict_joint, select_joint
from mature_life_fit import fit_life_rates, reprice_life
from mature_time_fit import predict_naked, predict_time, select_naked, select_time
from trial_combined_policy import load_combined_fit


PENALTIES = (1, 4, 16)
CORRECTION_LIMIT = 180
VARIANT = "slot_budget"


def key(row):
    return tuple(row[field] for field in ("cohort", "version", "level_id", "level_index", "template_id",
                                          "duplicate", "parameters"))


def merge(candidate, reference):
    if key(candidate) != key(reference) or any(candidate[field] != reference[field] for field in
            ("cohort", "n", "target_cost", "tiles", "tower_fraction", "mean_seconds", "naked_wins", "test_cost")):
        raise ValueError("Trial and reference cohorts do not match")
    return {**candidate, "models": {**reference["models"], **candidate["models"]}}


def join(candidates, references):
    lookup = {key(row): row for row in references}
    proposed = {key(row): row for row in candidates}
    if (lookup.keys() != proposed.keys() or len(candidates) != len(proposed)
            or len(references) != len(lookup)):
        raise ValueError("Trial and reference must contain exactly the same unique groups")
    return [merge(proposed[name], original) for name, original in lookup.items()]


def inputs(row, include_context=False):
    stats = row["models"][VARIANT]
    expansion = stats["mean_unlimited_space_cost"]
    raw = stats["simulated_mean_cost"] - expansion
    features = (raw, stats["mean_revive_cost"], stats["mean_tool_cost"] - expansion,
                stats["first_full"], stats["repeat_full"], row["tower_fraction"])
    if include_context:
        a, _, _, b = map(int, row["parameters"].split("|"))
        features += (log1p(int(row["level_index"])), a + b, row["tiles"], stats["high_pressure_count"] or 0,
                     stats["assisted_win_rate"], stats["naked_win_rate"] or 0, stats["failure_dead_end_progress"] or 0)
    return raw, expansion, features


def cost_error(row, prediction):
    return prediction - float(row["target_cost"])


def fit(rows, penalty, include_context=False):
    if penalty is None:
        return None
    rows = list(mature_rows(rows))
    # Standardize from the training fold only and shrink the intercept as well.
    values = [inputs(row, include_context) for row in rows]
    average = [fmean(col) for col in zip(*(x for _, _, x in values), strict=True)]
    scale = [pstdev(col) or 1 for col in zip(*(x for _, _, x in values), strict=True)]
    width = len(average) + 1
    matrix = [[0.0] * width for _ in range(width)]
    rhs = [0.0] * width
    for row, (raw, expansion, features) in zip(rows, values, strict=True):
        x = [1, *((value - center) / spread for value, center, spread in zip(features, average, scale, strict=True))]
        observed_expansion = float(row.get("observed_expansion", expansion))
        residual = -cost_error(row, raw + observed_expansion)
        residual = max(-CORRECTION_LIMIT * 2, min(CORRECTION_LIMIT * 2, residual))
        for i, value in enumerate(x):
            rhs[i] += value * residual
            for j, other in enumerate(x):
                matrix[i][j] += value * other
    for i in range(width):
        matrix[i][i] += len(rows) * penalty
    return average, scale, solve(matrix, rhs), include_context


def predict(row, model):
    if model is None:
        return row["models"][VARIANT]["simulated_mean_cost"]
    average, scale, coefficients, include_context = model
    raw, expansion, features = inputs(row, include_context)
    residual = coefficients[0] + sum(coef * max(-3, min(3, (value - center) / spread))
        for coef, value, center, spread in zip(coefficients[1:], features, average, scale, strict=True))
    limit = min(CORRECTION_LIMIT, .25 * raw)
    return raw + expansion + max(-limit, min(limit, residual))


def splits(rows):
    grouped = defaultdict(list)
    for row in mature_rows(rows):
        grouped[family(row)].append(row)
    if len(grouped) < 5:
        raise ValueError("Need at least five independent template families")
    folds = [[] for _ in range(5)]
    for name in sorted(grouped, key=lambda name: (-len(grouped[name]), name)):
        min(folds, key=len).extend(grouped[name])
    for index, held in enumerate(folds):
        yield [row for other, fold in enumerate(folds) if other != index for row in fold], held


def select(rows, include_context=False):
    rows = list(mature_rows(rows))
    options = (None, *PENALTIES)
    error = dict.fromkeys(options, 0.0)
    for train, held in splits(rows):
        for penalty in options:
            model = fit(train, penalty, include_context)
            error[penalty] += sum(abs(cost_error(row, predict(row, model))) for row in held)
    selected = min(options, key=error.get)
    return fit(rows, selected, include_context), selected, {str(k): v / len(rows) for k, v in error.items()}


def cross_fit(rows, include_context=False, joint=False, *, additional=(), stacked=False):
    rows = list(mature_rows(rows))
    predictions = {}
    fold_models = {}
    forecast = predict_joint if joint else predict
    for train, held in splits(rows):
        if stacked:
            model, _, _ = select_joint(train, splits, stacked=True)
        else:
            model, _, _ = select_joint(train, splits) if joint else select(train, include_context)
        predictions.update((key(row), forecast(row, model)) for row in held)
        for row in held:
            fold_models[family(row)] = model
    if len(predictions) != len(rows):
        raise ValueError("Duplicate groups in the calibration cross-validation data")
    # Predict both versions of a parameter pair with the same outer model.
    # This also excludes other duplicates of the identical template family.
    extra = {}
    for row in mature_rows(additional):
        name = family(row)
        if name not in fold_models:
            continue
        extra[key(row)] = forecast(row, fold_models[name])
    return predictions, extra


def evaluation(rows, pairs, dev, exclusions, include_context=False, joint=False, stacked=False):
    audit = Counter()
    rows = list(mature_rows(rows, audit))
    dev = list(mature_rows(dev, audit))
    pairs = [pair for pair in pairs if len(list(mature_rows(pair, audit))) == 2]
    pair_families = {family(row) for pair in pairs for row in pair}
    test_families = {family(row) for row in rows} | pair_families
    if any(family(row) in test_families for row in dev):
        raise ValueError("Independent calibration development data share template families with validation")
    forecast = predict_joint if joint else predict
    select_model = ((lambda rows: select_joint(rows, splits, stacked=stacked)) if joint
                    else (lambda rows: select(rows, include_context)))
    independent, penalty, selection_error = select_model(dev)
    oof, pair_oof = cross_fit([*dev, *rows], include_context, joint, additional=(
        row for pair in pairs for row in pair), stacked=stacked)
    calibrated_time = {}
    calibrated_naked = {}
    if stacked:
        for train, held in splits([*dev, *rows]):
            time_model = select_time(train, splits)
            naked_model = select_naked(train, splits)
            calibrated_time.update((key(row), predict_time(row, time_model)) for row in held)
            calibrated_naked.update((key(row), predict_naked(row, naked_model))
                                    for row in held if int(row["naked_eligible"]))
    pair_train = [row for row in (*dev, *rows) if family(row) not in pair_families]
    pair_model, pair_penalty, pair_cv = select_model(pair_train)
    calibration = "joint_calibration" if joint else "bounded_calibration"

    def predictions(row, model):
        metrics = row["models"]
        result = {"official": metrics["baseline"]["mean_cost"], "previous_trial": metrics["combined"]["mean_cost"],
                  "official_actions": metrics["baseline"]["simulated_mean_cost"],
                  "previous_actions": metrics["combined"]["simulated_mean_cost"],
                  "slot_actions": metrics[VARIANT]["simulated_mean_cost"],
                  "slot_old_calibration": metrics[VARIANT]["mean_cost"],
                  calibration: forecast(row, model)}
        if row["test_cost"] is not None:
            result["value_test"] = float(row["test_cost"])
        return result

    cohorts = defaultdict(list)
    for row in rows:
        cohort = row["cohort"] or "unknown"
        band = maturity_band(int(row["level_index"]))
        tower = "tower" if row["tower"] else "no_tower"
        for name in ("all", cohort, f"{cohort}:{tower}", band, f"{band}:{tower}"):
            cohorts[name].append(row)
        if cohort == "date_holdout":
            for name, excluded in exclusions:
                if family(row) not in excluded:
                    cohorts[name].append(row)

    outputs = {}
    for name, group in cohorts.items():
        errors = defaultdict(list)
        diagnostics = defaultdict(list)
        for row in group:
            current = predictions(row, independent)
            current["family_oof"] = oof[key(row)]
            for variant, value in current.items():
                errors[variant].append((cost_error(row, value), int(row["n"])))
            if stacked:
                diagnostics["time_family_oof_seconds_mae"].append(
                    abs(calibrated_time[key(row)] - float(row["mean_seconds"])))
                if key(row) in calibrated_naked:
                    actual = int(row["naked_wins"]) / int(row["naked_eligible"])
                    diagnostics["naked_family_oof_mae_pp"].append(
                        100 * abs(calibrated_naked[key(row)] - actual))
            for variant, simulated in row["models"].items():
                if eligible := int(row["naked_eligible"]):
                    diagnostics[variant + "_naked_mae_pp"].append(
                        100 * abs(simulated["naked_win_rate"] - int(row["naked_wins"]) / eligible))
                diagnostics[variant + "_seconds_mae"].append(
                    abs(simulated["mean_duration_seconds"] - float(row["mean_seconds"])))
                for component, metric in (("life", "mean_life_cost"), ("tool", "mean_tool_cost"),
                                          ("revive", "mean_revive_cost")):
                    if f"observed_{component}" in row:
                        diagnostics[variant + f"_{component}_mae"].append(
                            abs(simulated[metric] - float(row[f"observed_{component}"])))
        outputs[name] = {"groups": len(group), "players": sum(int(row["n"]) for row in group), **summary(errors),
                         "diagnostics": {k: {"n": len(v), "mae": fmean(v)} for k, v in diagnostics.items()},
                         "calibration_delta_ci95": paired_interval(group, predictions, independent,
                                                                  "slot_actions", calibration),
                         "action_delta_ci95": paired_interval(group, predictions, independent,
                                                             "previous_actions", "slot_actions")}
        if stacked:
            def official_vs_fold(row, unused):
                return {"official": row["models"]["baseline"]["mean_cost"], "family_oof": oof[key(row)]}

            outputs[name]["oof_vs_official_ci95"] = paired_interval(
                group, official_vs_fold, None, "official", "family_oof")
    development_bands = defaultdict(lambda: defaultdict(list))
    for row in dev:
        band = maturity_band(int(row["level_index"]))
        tower = "tower" if row["tower"] else "no_tower"
        current = predictions(row, independent)
        current[calibration] = oof[key(row)]
        for name in (band, f"{band}:{tower}"):
            for variant, value in current.items():
                development_bands[name][variant].append((cost_error(row, value), int(row["n"])))

    errors = defaultdict(list)
    directions = Counter()
    for low, high in pairs:
        expected = float(high["target_cost"]) - float(low["target_cost"])
        a, b = predictions(low, pair_model), predictions(high, pair_model)
        if key(low) in pair_oof and key(high) in pair_oof:
            a["family_oof"], b["family_oof"] = pair_oof[key(low)], pair_oof[key(high)]
            if stacked:
                a["family_oof_a_change"], b["family_oof_a_change"] = predict_a_change(
                    low, high, a["family_oof"], b["family_oof"])
        for name in a.keys() & b.keys():
            change = b[name] - a[name]
            errors[name].append((change - expected, min(int(low["n"]), int(high["n"]))))
            directions[name] += (change > 0) - (change < 0) == (expected > 0) - (expected < 0)
    return {"cohorts": outputs, "pairs": {"groups": len(pairs), "error": summary(errors),
            "directions": directions, "groups_by_variant": {k: len(v) for k, v in errors.items()},
            "calibration_penalty": pair_penalty, "training_cv": pair_cv},
            "development_bands_oof": {name: {"groups": len(points["official"]), **summary(points)}
                                      for name, points in development_bands.items()},
            "development_groups": len(dev),
            "development_penalty": penalty, "development_family_cv_mae": selection_error,
            "include_context": include_context, "excluded": audit}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--behavior", type=Path, required=True)
    for name in ("candidate", "reference", "pairs", "pair-reference", "development", "development-reference"):
        parser.add_argument(f"--{name}", nargs="+" if name in ("candidate", "reference") else None,
                            type=Path, required=True)
    parser.add_argument("--historical-exclusion", action="append", nargs=2, default=[])
    parser.add_argument("--include-context", action="store_true", help="also consider level position and simulated outcomes")
    parser.add_argument("--joint", action="store_true", help="use robust absolute plus within-level change calibration")
    parser.add_argument("--stacked", action="store_true",
                        help="stack the action estimate with the formal baseline and fit phase timing in each fold")
    parser.add_argument("--components", type=Path, help="match a fixed set of groups with measured cost components")
    parser.add_argument("--life-rate-training", type=Path,
                        help="use empirical mature normal and unlimited life debits from a separate JSON array")
    args = parser.parse_args()
    fit_data = load_combined_fit(args.behavior)
    audit = Counter()
    rows = join(list(mature_rows((row for path in args.candidate for row in read(path)), audit)),
                list(mature_rows((row for path in args.reference for row in read(path)))))
    candidate = read(args.pairs)
    references = read(args.pair_reference)
    if len(candidate) != len(references):
        parser.error("Paired trial is incomplete")
    pairs = [tuple(join(trial["rows"], ref["rows"])) for trial, ref in zip(candidate, references, strict=True)]
    validation_rows = [*rows, *(row for pair in pairs for row in pair)]
    if set(map(family, validation_rows)) & set(map(normalized_family, fit_data["training_families"])):
        parser.error("Behavior fit overlaps the evaluation families")
    exclusions = []
    for name, path in args.historical_exclusion:
        data = json.loads(Path(path).read_text())
        exclusions.append((name, set(map(normalized_family, data["training_families"] if isinstance(data, dict) else data))))
    development = join(list(mature_rows(read(args.development), audit)),
                       list(mature_rows(read(args.development_reference))))
    life_rates = None
    if args.life_rate_training:
        excluded = set(map(family, (*validation_rows, *development)))
        life_rates = fit_life_rates(json.loads(args.life_rate_training.read_text()), excluded, family)
        rows = [reprice_life(row, life_rates) for row in rows]
        development = [reprice_life(row, life_rates) for row in development]
        pairs = [tuple(reprice_life(row, life_rates) for row in pair) for pair in pairs]
    result = evaluation(rows, pairs, development, exclusions, args.include_context,
                        args.joint or args.stacked, args.stacked)
    if args.components:
        observed = {key(row): row for row in mature_rows(read(args.components), audit)}
        comparison = {key(row): row for row in (*rows, *development) if key(row) in observed}
        matched = join(list(comparison.values()), list(observed.values()))
        result["measured_components"] = {field: {"groups": len(matched), **{
            variant: fmean(abs(row["models"][variant][metric] - float(row[field])) for row in matched)
            for variant in ("baseline", VARIANT)}}
            for field, metric in (("observed_life", "mean_life_cost"), ("observed_tool", "mean_tool_cost"),
                                  ("observed_revive", "mean_revive_cost"))}
    if life_rates:
        result["unlimited_life_debit_rates"] = life_rates
    result["excluded"] = audit + result["excluded"]
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
