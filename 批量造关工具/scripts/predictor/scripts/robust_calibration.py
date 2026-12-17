"""Bound learned residuals to a fixed action/baseline prior using training support."""


from mature_cohorts import maturity_band
from mature_cost_fit import predict_joint, raw_cost

MIN_BAND_GROUPS = 64
BASELINE_SHARE = .5
HIGH_TOWER_BASELINE_BLEND = .5


def band(row):
    return maturity_band(int(row['level_index']))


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
