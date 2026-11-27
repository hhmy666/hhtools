"""Bound learned residuals to a fixed action/baseline prior using training support."""

from collections import Counter

from mature_cohorts import maturity_band
from mature_cost_fit import predict_joint, raw_cost

MIN_BAND_GROUPS = 64
BASELINE_SHARE = .5
HIGH_TOWER_BASELINE_BLEND = .5


def band(row):
    return maturity_band(int(row['level_index']))


def wrap_joint(joint, training):
    return {
        'version': 1,
        'joint': joint,
        'band_groups': dict(Counter(band(row) for row in training)),
        'minimum_band_groups': MIN_BAND_GROUPS,
        'baseline_share': BASELINE_SHARE,
        'relative_residual_limit': .5,
        'absolute_residual_floor': 200,
        'high_tower_baseline_blend': HIGH_TOWER_BASELINE_BLEND,
    }


def predict_cost(row, model):
    raw = raw_cost(row)
    anchor = raw + model['baseline_share'] * (row['models']['baseline']['mean_cost'] - raw)
    minimum = row['models']['slot_budget']['mean_unlimited_space_cost']
    if model['band_groups'].get(band(row), 0) < model['minimum_band_groups']:
        estimate = anchor
    else:
        proposed = predict_joint(row, model['joint'])
        limit = max(model['absolute_residual_floor'], model['relative_residual_limit'] * anchor)
        estimate = anchor + max(-limit, min(limit, proposed - anchor))
    estimate = max(minimum, estimate)
    if int(row['level_index']) > 3000 and row['tower']:
        share = model.get('high_tower_baseline_blend', 0)
        estimate += share * (row['models']['baseline']['mean_cost'] - estimate)
    return max(minimum, estimate)
