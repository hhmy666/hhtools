"""Family-isolated correction of mature first-entry cost only."""
from math import log

from mature_cost_fit import residual_prediction

MODEL_ID = 'entry-cost-20261214'


def features(row):
    d = int(row['duplicate'])
    m = row['metrics']
    win, prior = m['naked_win_rate'], m['mean_cost']
    pos = log(int(row['level_index']) / 1000)
    tower = int(row['tower'])
    a, _, _, b = map(int, row['parameters'].split('|'))
    return [
        *(float(d == z) for z in range(1, 11)),
        pos, win, prior, m['simulated_mean_cost'] - prior, tower,
        pos * pos, d * pos, pos * win, pos * prior, pos * tower, win * d,
        a, b, row['tiles'], m['mean_remaining_fraction'],
        m.get('mean_first_full_progress') or 0, m['mean_revive_cost'],
        m['mean_life_cost'], m['mean_full_bags'],
    ]


def select_model(artifact, family, legacy_fold):
    if legacy_fold is not None:
        return artifact['legacy_folds'][legacy_fold]
    fold = artifact['family_fold'].get(family)
    return artifact['full'] if fold is None else artifact['folds'][fold]


def predict(row, model):
    m = row['metrics']
    prior = m['mean_cost']
    duplicate = int(row['duplicate'])
    if model['counts'][duplicate - 1] < 15:
        return prior
    residual = residual_prediction(features(row), model['weights'])
    limit = .30 * prior
    return max(m['mean_unlimited_space_cost'], prior + min(limit, max(-limit, residual)))


def apply(row, entry, current, artifact, family, legacy_fold):
    # A missing position uses 300 in the older predictor. Never train or route
    # a duplicate-specific adjustment on that placeholder or a pasted row ID.
    if (not entry.level_id or (entry.level_index or 0) < 200
            or not 1 <= entry.duplicate <= 10 or entry.seed_group or entry.strategy_id):
        return
    model = select_model(artifact, family, legacy_fold)
    current['prior_mean_cost'] = current['mean_cost']
    current['mean_cost'] = predict(dict(row, duplicate=entry.duplicate, metrics=current), model)
    current['entry_cost_model'] = MODEL_ID
    current['cost_source'] = '正式模型 · 成熟期首局分副本校准'
    if family in artifact['family_fold']:
        current['calibration_mode'] = 'family_holdout'
