"""Refit first-attempt cost on new simulated traces, using template-family splits."""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from random import Random
from statistics import fmean

from first_attempt_calibration import FEATURES, _train, corrected_value, features
from fit_tower_choices import _family
from trial_combined_policy import fingerprints, load_combined_fit

BLEND_OPTIONS = (0, .25, .5, .75, 1)


def normalized_family(template):
    name = _family(template)
    while name.startswith("fixed"):
        name = _family(name.removeprefix("fixed"))
    return name


def family(row):
    return normalized_family(row["template_id"])


def point(row, variant):
    simulated = row["models"][variant]
    a, _, _, b = map(int, row["parameters"].split("|"))
    context = features(simulated, a + b, row["tiles"], row["tower_fraction"])
    context["first_full"] = simulated["first_full"]
    raw = simulated["simulated_mean_cost"] - simulated["mean_unlimited_space_cost"]
    return context, raw


def fit(rows, evaluation_families):
    families = {family(row) for row in rows}
    overlap = families & evaluation_families
    if overlap:
        raise ValueError(f"Calibration and evaluation share {len(overlap)} template families")
    if len(families) < 15:
        raise ValueError("Calibration requires at least 15 distinct development template families")
    folds = {name: index % 5 for index, name in enumerate(sorted(families))}
    alternatives = (FEATURES["mean_cost"], (*FEATURES["mean_cost"], "tower_fraction", "first_full"))
    fitted = {}
    for variant in ("baseline", "combined"):
        points = []
        predictions = []
        for row in rows:
            context, raw = point(row, variant)
            target = float(row["target_cost"]) - float(row["observed_expansion"])
            points.append((folds[family(row)], context, raw, target))
            simulated = row["models"][variant]
            predictions.append(simulated["mean_cost"] - simulated["mean_unlimited_space_cost"])
        errors = {}
        blend_errors = {}
        for keys in alternatives:
            fold_errors = defaultdict(list)
            for holdout in range(5):
                fold_model = _train([p for p in points if p[0] != holdout], keys)
                for (fold, context, raw, target), old in zip(points, predictions, strict=True):
                    if fold == holdout:
                        new = corrected_value(raw, context, fold_model)
                        for weight in BLEND_OPTIONS:
                            fold_errors[weight].append(abs(old + weight * (new - old) - target))
            blend_errors[keys] = {weight: fmean(values) for weight, values in fold_errors.items()}
            errors[keys] = blend_errors[keys][1]
        best = min(errors, key=errors.get)
        blend = min(blend_errors[best], key=blend_errors[best].get)
        fitted[variant] = {**_train(points, best), "family_holdout_mae_excluding_expansion": errors[best],
                           "refit_weight": blend, "blended_family_holdout_mae": blend_errors[best][blend]}
    return {"fingerprints": fingerprints(), "training_families": sorted(families),
            "training_groups": len(rows), "models": fitted}


def score(row, fitted, variant):
    context, raw = point(row, variant)
    known_expansion = row["models"][variant]["mean_unlimited_space_cost"]
    return corrected_value(raw, context, fitted["models"][variant]) + known_expansion


def estimate(row, fitted=None):
    result = {name: float(row["models"][name]["mean_cost"]) for name in ("baseline", "combined")}
    result.update({f"{name}_actions": row["models"][name]["simulated_mean_cost"]
                   for name in ("baseline", "combined")})
    if fitted is not None:
        for name in ("baseline", "combined"):
            result[f"{name}_refit"] = refit = score(row, fitted, name)
            weight = fitted["models"][name]["refit_weight"]
            result[f"{name}_blend"] = result[name] + weight * (refit - result[name])
    if row.get("test_cost") is not None:
        result["value_test"] = float(row["test_cost"])
    return result


def summary(observations):
    return {name: {"mae": fmean(abs(delta) for delta, _ in points),
                   "bias": fmean(delta for delta, _ in points),
                   "weighted_mae": sum(abs(delta) * n for delta, n in points) / sum(n for _, n in points)}
            for name, points in observations.items()}


def paired_interval(rows, select, fitted, reference, candidate):
    families = defaultdict(list)
    for row in rows:
        expected = float(row["target_cost"])
        values = select(row, fitted)
        families[family(row)].append(abs(values[candidate] - expected) - abs(values[reference] - expected))
    points = [(sum(values), len(values)) for values in families.values()]
    rng = Random(5277)
    differences = []
    for _ in range(2000):
        totals, sizes = zip(*rng.choices(points, k=len(points)))
        differences.append(sum(totals) / sum(sizes))
    differences.sort()
    return [differences[50], differences[1949]]


def evaluate(rows, pairs, fitted=None, historical_exclusions=()):
    groups = defaultdict(lambda: defaultdict(list))
    group_rows = defaultdict(list)
    for row in rows:
        cohort = row["cohort"] or "unknown"
        names = [cohort, f"{cohort}:{'tower' if row['tower'] else 'no_tower'}", "all"]
        if cohort == "date_holdout":
            names.extend(name for name, excluded in historical_exclusions if family(row) not in excluded)
        for group in names:
            group_rows[group].append(row)
            expected = float(row["target_cost"])
            for name, prediction in estimate(row, fitted).items():
                groups[group][name].append((prediction - expected, int(row["n"])))
    pair_errors = defaultdict(list)
    directions = defaultdict(int)
    for pair in pairs:
        low, high = pair["rows"]
        target = float(high["target_cost"]) - float(low["target_cost"])
        low_predictions, high_predictions = estimate(low, fitted), estimate(high, fitted)
        for name in low_predictions.keys() & high_predictions.keys():
            change = high_predictions[name] - low_predictions[name]
            pair_errors[name].append((change - target, min(int(low["n"]), int(high["n"]))))
            directions[name] += (change > 0) - (change < 0) == (target > 0) - (target < 0)
    costs = ("baseline", "combined_refit" if fitted is not None else "combined")
    return {"cohorts": {group: {"groups": len(group_rows[group]),
                                "players": sum(int(row["n"]) for row in group_rows[group]),
                                "final_delta_ci95": paired_interval(group_rows[group], estimate, fitted, *costs),
                                "action_delta_ci95": paired_interval(group_rows[group], estimate, fitted,
                                                                    "baseline_actions", "combined_actions"),
                                **summary(values)} for group, values in groups.items()},
            "pairs": {"groups": len(pairs), "error": summary(pair_errors), "direction_correct": directions}}


def read(path):
    with path.open(encoding="utf-8") as source:
        return [json.loads(line) for line in source]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--behavior", type=Path, required=True)
    parser.add_argument("--evaluation", type=Path, nargs="+", required=True)
    parser.add_argument("--pairs", type=Path, required=True)
    parser.add_argument("--training", type=Path)
    parser.add_argument("--historical-exclusion", action="append", nargs=2, metavar=("NAME", "JSON"), default=[])
    args = parser.parse_args()
    behavior = load_combined_fit(args.behavior)
    rows = [row for path in args.evaluation for row in read(path)]
    pairs = read(args.pairs)
    families = {family(row) for row in rows} | {family(row) for pair in pairs for row in pair["rows"]}
    if families.intersection(map(normalized_family, behavior["training_families"])):
        parser.error("Combined behavior and evaluation share a template family")
    exclusions = []
    for name, path in args.historical_exclusion:
        loaded = json.loads(Path(path).read_text())
        names = loaded["training_families"] if isinstance(loaded, dict) else loaded
        exclusions.append((name, set(map(normalized_family, names))))
    fitted = fit(read(args.training), families) if args.training else None
    print(json.dumps({"fit": fitted, **evaluate(rows, pairs, fitted, exclusions)}, indent=2))


if __name__ == "__main__":
    main()
