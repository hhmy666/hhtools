"""Production entry for the frozen mature policy and bounded output calibration."""

import importlib.util
import json
import re
import sys
from collections import Counter
from functools import partial
from pathlib import Path
from uuid import uuid4

MODELS = Path(__file__).resolve().parent / 'models'


def _family(template):
    template = re.sub(r"^(?:aipuzzle|newv[0-9]+|lesst|not|nt)+", "", template.lower())
    return re.sub(r"(?:v[0-9]+|s[0-9]+)+$", "", template)


def normalized_family(template):
    name = _family(template)
    while name.startswith("fixed"):
        name = _family(name.removeprefix("fixed"))
    return name


def _frozen_engine_module():
    # Give every engine its own module globals. Trial policy substitution never
    # changes another engine's click function or State class, even concurrently.
    name = f'{__package__}._frozen_mature_{uuid4().hex}'
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name('simulation.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[name]
    return module


def build_production_engine(payload, *, config_directory=None, target_weights=None, continuation_weights=None):
    from . import simulation
    from .release import verify_model_release
    from .mature_life_fit import reprice_life
    from .mature_play import trial_implementation
    from .mature_time_fit import predict_time
    from .robust_calibration import predict_cost

    verify_model_release()
    production = json.loads((MODELS / 'production-calibration.json').read_text())
    if (production.get('version') != 1 or production.get('model_id') != payload.get('production_model')
            or not all(production.get('acceptance', {}).get('gates', {}).values())
            or not production.get('acceptance', {}).get('gates')):
        raise ValueError('正式模型版本或验收记录不完整，请恢复同次提交中的模型。')
    fitted = json.loads((MODELS / 'production-behavior.json').read_text())
    foundation = {key: value for key, value in payload.items() if key != 'production_model'}
    # All consumers get the same embedded baseline used during validation.
    components = {
        'behavior': 'replay-behavior-model',
        'tower_choices': 'tower-choice-model', 'first_attempt_calibration': 'first-attempt-calibration',
        'first_aid_context': 'first-aid-context', 'unlimited_space': 'unlimited-space',
        'visible_routes': 'visible-routes',
    }
    for key, filename in components.items():
        value = json.loads((MODELS / (filename + '.json')).read_text())
        foundation[key] = value['training'] if key == 'first_aid_context' else value
    baseline_engine = simulation.build_engine(foundation, config_directory=config_directory,
                                       target_weights=target_weights, continuation_weights=continuation_weights)
    runtime = _frozen_engine_module()
    behavior, policy = trial_implementation(fitted)
    runtime.Behavior = partial(behavior, fitted=fitted)
    runtime._play_index = policy
    move_to_stage = runtime.State._stage_bag_tile

    def remember(state, position):
        move_to_stage(state, position)
        if position == state.last_click:
            state.displaced_click = position

    runtime.State._stage_bag_tile = remember
    actions = runtime.build_engine(foundation, config_directory=config_directory,
                                    target_weights=target_weights, continuation_weights=continuation_weights)

    def estimate(board, entry, params, trials, entropy, baseline=None, progress=None, *,
                 materialized_labels=None, on_full_bag=None):
        previous = baseline_engine(board, entry, params, trials, entropy, baseline,
                            materialized_labels=materialized_labels,
                            progress=(lambda n, total: progress(n, total * 2)) if progress else None)
        full = Counter()

        def observe(state, revives, moved):
            if revives == 0:
                full['first_full'] += 1
                full['first_revived'] += moved > 0
            elif revives == 1:
                full['repeat_full'] += 1
            if on_full_bag is not None:
                on_full_bag(state, revives, moved)

        current = actions(board, entry, params, trials, entropy, baseline,
                          materialized_labels=materialized_labels, on_full_bag=observe,
                          progress=(lambda n, total: progress(total + n, total * 2)) if progress else None)
        current.update({name: full[name] / trials for name in ('first_full', 'first_revived', 'repeat_full')})
        row = {'level_index': entry.level_index or 300, 'template_id': board.template_id,
               'parameters': str(params), 'tiles': len(board.tiles), 'tower': bool(board.towers),
               'tower_fraction': len(board.tower_member_indices) / len(board.tiles),
               'models': {'baseline': previous, 'slot_budget': current}}
        row = reprice_life(row, production['life_rates'])
        current = row['models']['slot_budget']
        family = normalized_family(board.template_id)
        fold = production['family_fold'].get(family)
        calibration = production['folds'][fold] if fold is not None else production['full']
        current['mean_cost'] = predict_cost(row, calibration['cost'])
        current['mean_duration_seconds'] = predict_time(row, calibration['time'])
        current['cost_source'] = '正式模型：冻结局内动作与稳健融合校准'
        current['production_model'] = production['model_id']
        current['calibration_mode'] = 'family_holdout' if fold is not None else 'full_training'
        return current

    return estimate
