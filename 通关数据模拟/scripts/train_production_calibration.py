"""Reproduce family and batch holdouts before exporting production calibration."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from statistics import fmean

from backtest_slot_calibration import family, key, splits
from backtest_combined_calibration import normalized_family
import mature_cost_fit
import mature_time_fit
from mature_cohorts import maturity_band
from robust_calibration import predict_cost, wrap_joint


def fit_outputs(training):
    joint, option, selection = mature_cost_fit.select_joint(training, splits, stacked=True)
    return {'cost': wrap_joint(joint, training), 'time': mature_time_fit.select_time(training, splits),
            'selected_joint': option, 'training_groups': len(training),
            'training_families': sorted({family(row) for row in training}), 'selection': selection}


def summarize(rows, predictions):
    if not rows:
        return {'groups': 0}
    targets = [float(row['target_cost']) for row in rows]
    result = {'groups': len(rows), 'players': sum(int(row['n']) for row in rows)}
    for name, values in (
        ('official', [row['models']['baseline']['mean_cost'] for row in rows]),
        ('raw_actions', [row['models']['slot_budget']['simulated_mean_cost'] for row in rows]),
        ('production', [predictions[key(row)] for row in rows]),
    ):
        result[name] = fmean(abs(value - target) for value, target in zip(values, targets, strict=True))
    if all(row.get('test_cost') is not None for row in rows):
        result['value_test'] = fmean(abs(float(row['test_cost']) - target)
                                   for row, target in zip(rows, targets, strict=True))
    return result


def run(data):
    rows, development, pairs = data['rows'], data['dev'], data['pairs']
    pool = development + rows
    if len({key(row) for row in pool}) != len(pool):
        raise ValueError('Calibration groups must be unique')
    folds, family_fold, estimates, times = [], {}, {}, {}
    for training, held in splits(pool):
        assert not {family(r) for r in training} & {family(r) for r in held}
        output = fit_outputs(training)
        index = len(folds)
        for row in held:
            family_fold[family(row)] = index
            estimates[key(row)] = predict_cost(row, output['cost'])
            times[key(row)] = mature_time_fit.predict_time(row, output['time'])
        folds.append(output)

    batch_estimates, batches = {}, {}
    for cohort in sorted({row['cohort'] for row in rows}):
        held = [row for row in rows if row['cohort'] == cohort]
        excluded = {family(row) for row in held}
        training = [row for row in pool if row['cohort'] != cohort and family(row) not in excluded]
        assert not {family(row) for row in training} & excluded
        output = fit_outputs(training)
        predicted = {key(row): predict_cost(row, output['cost']) for row in held}
        batch_estimates.update(predicted)
        batches[cohort] = {**summarize(held, predicted), 'training_groups': len(training),
                          'training_families': len(output['training_families']),
                          'held_families': sorted(excluded)}

    groups = defaultdict(list)
    for row in rows:
        band = maturity_band(int(row['level_index']))
        for name in ('all', row['cohort'], f"{row['cohort']}:{'tower' if row['tower'] else 'no_tower'}",
                     band, f"{band}:{'tower' if row['tower'] else 'no_tower'}"):
            groups[name].append(row)
    for row in development:
        band = maturity_band(int(row['level_index']))
        groups[f"development:{band}:{'tower' if row['tower'] else 'no_tower'}"].append(row)
    for name, excluded in data.get('exclusions', {}).items():
        excluded = set(map(normalized_family, excluded))
        groups[name] = [row for row in rows if row['cohort'] == 'date_holdout' and family(row) not in excluded]

    pair_errors = defaultdict(list)
    directions = defaultdict(int)
    for low, high in pairs:
        if family(low) != family(high):
            raise ValueError('Both A-only alternatives must belong to one family')
        index = family_fold[family(low)]
        output = folds[index]
        if family(low) in output['training_families']:
            raise ValueError('A-only family leaked into training')
        expected = float(high['target_cost']) - float(low['target_cost'])
        predictions = {
            'production': tuple(predict_cost(row, output['cost']) for row in (low, high)),
            'official': tuple(row['models']['baseline']['mean_cost'] for row in (low, high)),
            'value_test': tuple(float(row['test_cost']) for row in (low, high)),
        }
        for name, (a, b) in predictions.items():
            delta = b - a
            pair_errors[name].append(abs(delta - expected))
            directions[name] += (delta > 0) - (delta < 0) == (expected > 0) - (expected < 0)

    report = {
        'family_holdout': {name: summarize(group, estimates) for name, group in groups.items()},
        'batch_holdout': {**batches, 'all': summarize(rows, batch_estimates)},
        'pairs': {'groups': len(pairs), 'mae': {name: fmean(values) for name, values in pair_errors.items()},
                  'direction_correct': dict(directions)},
        'time_mae_seconds': fmean(abs(times[key(row)] - float(row['mean_seconds'])) for row in rows),
        'direct_naked_mae_pp': fmean(100 * abs(row['models']['slot_budget']['naked_win_rate'] -
                                      int(row['naked_wins']) / int(row['naked_eligible'])) for row in rows),
        'frozen_components': data['frozen_components'],
        'frozen_process': data['frozen_process'],
    }
    for name, group in groups.items():
        if not name.startswith('development:') and name not in report['batch_holdout']:
            report['batch_holdout'][name] = summarize(group, batch_estimates)
    gates = {
        'A_all': report['family_holdout']['all']['production'] <= 167,
        'A_high_tower': report['family_holdout']['3,001+:tower']['production'] <= 180,
        'A_oct': report['family_holdout']['oct']['production'] <= 157,
        'B_oct': report['batch_holdout']['oct']['production'] <= 191.82,
        'B_all': report['batch_holdout']['all']['production'] <= 200,
        'C_error': report['pairs']['mae']['production'] <= 180,
        'C_direction': report['pairs']['direction_correct']['production'] >= 37,
    }
    report['gates'] = gates
    print(json.dumps({'gates': gates, 'A': report['family_holdout']['all'],
                      'B': report['batch_holdout']['all'], 'pairs': report['pairs']}, ensure_ascii=False), flush=True)
    if not all(gates.values()):
        raise ValueError('Production release gates failed')
    artifact = {'version': 1, 'model_id': 'mature-robust-20261127', 'calibration_revision': 2,
                'engine_source_commit': '5cf28f7',
                'training_groups': len(pool), 'full': fit_outputs(pool), 'folds': folds,
                'family_fold': family_fold, 'life_rates': data['life_rates'],
                'acceptance': report, 'frozen_engine': data['frozen_engine']}
    return artifact, report


def fast_residual(vectors, residual, penalty, *, pairs=(), pair_weight=0, scale=100):
    """Same five ridge IRLS steps as mature_cost_fit, with optional NumPy acceleration."""
    import numpy as np
    values = np.asarray(vectors, dtype=float)
    means, scales = values.mean(axis=0), values.std(axis=0)
    scales[scales == 0] = 1
    design = np.column_stack((np.ones(len(values)), (values - means) / scales))
    targets, weights = np.asarray(residual), np.ones(len(values))
    if pairs and pair_weight:
        differences = np.asarray([design[high] - design[low] for low, high in pairs])
        changes = np.asarray([targets[high] - targets[low] for low, high in pairs])
        design, targets = np.vstack((design, differences)), np.r_[targets, changes]
        weights = np.r_[weights, np.full(len(pairs), pair_weight * len(values) / len(pairs))]
    beta = np.zeros(design.shape[1])
    for _ in range(5):
        weight = weights / np.maximum(scale, np.abs(targets - design @ beta))
        matrix = design.T @ (weight[:, None] * design) + np.eye(len(beta)) * len(values) * penalty / scale
        beta = np.linalg.solve(matrix, design.T @ (weight * targets))
    bounds = list(zip(values.min(axis=0).tolist(), values.max(axis=0).tolist()))
    return means.tolist(), scales.tolist(), bounds, beta.tolist()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('data', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--numpy', action='store_true')
    args = parser.parse_args()
    if args.numpy:
        mature_cost_fit.fit_residual = fast_residual
        mature_time_fit.fit_residual = fast_residual
    artifact, report = run(json.loads(args.data.read_text()))
    artifact['validation_sha256'] = hashlib.sha256(args.data.read_bytes()).hexdigest()
    args.output.write_text(json.dumps(artifact, ensure_ascii=False, indent=2))
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
