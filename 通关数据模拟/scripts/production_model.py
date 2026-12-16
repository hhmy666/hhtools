"""Production entry for the frozen mature policy and bounded output calibration."""

import hashlib
import importlib.util
import json
import sys
from collections import Counter
from functools import partial
from pathlib import Path
from uuid import uuid4

MODELS = Path(__file__).resolve().parents[1] / 'resources' / 'models'


def _frozen_engine_module():
    # Give every engine its own module globals. Trial policy substitution never
    # changes another engine's click function or State class, even concurrently.
    name = '_frozen_mature_' + uuid4().hex
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name('simulation.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[name]
    return module


def _track_displaced(runtime):
    move_to_stage = runtime.State._stage_bag_tile

    def remember(state, position):
        move_to_stage(state, position)
        if position == state.last_click:
            state.displaced_click = position

    runtime.State._stage_bag_tile = remember

def _initialize_worker(config_directory, control, search_boards):
    from app import player_model
    global _worker_engine, _control, _search_boards
    _search_boards = search_boards
    _control = control
    _worker_engine = build_production_engine(player_model(), config_directory=config_directory)


def _evaluate_component(name, args):
    return _worker_engine.components[name](*args, progress=_control.check if _control else None)


def evaluate_candidate(args, screen):
    _control.check()
    if args[0] is None:
        args = (_search_boards[args[1].template_id], *args[1:])
    if screen:
        from forecast_run import METRICS
        result = _worker_engine.search_engine(*args, progress=_control.check)
        return {key: result.get(key) for key in METRICS}, None
    rank = {}
    result = _worker_engine(*args, progress=_control.check, ranking=rank)
    return result, rank


def job_pool(config_directory, control=None, workers=3, search_boards=None):
    from concurrent.futures import ProcessPoolExecutor
    from multiprocessing import get_context
    return ProcessPoolExecutor(max_workers=workers, mp_context=get_context('spawn'),
                               initializer=_initialize_worker, initargs=(config_directory, control, search_boards))


def build_production_engine(payload, *, config_directory=None, target_weights=None, continuation_weights=None):
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import simulation
    from sources import verify_model_release
    from backtest_combined_calibration import normalized_family
    from mature_life_fit import reprice_life
    from mature_play import trial_implementation
    from mature_time_fit import predict_time
    from robust_calibration import predict_cost
    import entry_cost

    verify_model_release()
    base = (MODELS / 'production-calibration.json').read_bytes()
    production = json.loads(base)
    adjustment = json.loads((MODELS / 'entry-cost.json').read_bytes())
    if (adjustment.get('model_id') != entry_cost.MODEL_ID
            or adjustment.get('base_sha256') != hashlib.sha256(base).hexdigest()):
        raise ValueError('首局消耗校准与基础模型不匹配，请恢复同一次提交中的模型。')
    if (production.get('version') != 1 or production.get('model_id') != payload.get('production_model')
            or not all(production.get('acceptance', {}).get('gates', {}).values())
            or not production.get('acceptance', {}).get('gates')):
        raise ValueError('正式模型版本或验收记录不完整，请恢复同次提交中的模型。')
    fitted = json.loads((MODELS / 'production-behavior.json').read_text())
    foundation = {key: value for key, value in payload.items() if key != 'production_model'}
    # All consumers get the same embedded baseline used during validation.
    components = {
        'behavior': 'replay-behavior-model', 'cost_calibration': 'online-cost-model',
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
    _track_displaced(runtime)
    actions = runtime.build_engine(foundation, config_directory=config_directory,
                                    target_weights=target_weights, continuation_weights=continuation_weights)

    def reference(board, entry, params, trials, entropy, baseline=None, progress=None, *,
                 materialized_labels=None, on_full_bag=None, previous_task=None):
        if previous_task is None:
            previous = baseline_engine(
                board, entry, params, trials, entropy, baseline, materialized_labels=materialized_labels,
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
        if previous_task is not None:
            previous = previous_task.result()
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
        entry_cost.apply(row, entry, current, adjustment, family, fold)
        return current

    import first_play

    component = json.loads((MODELS / 'first-play.json').read_bytes())
    if component.get('model_id') != first_play.MODEL_ID or component.get('anchor') != adjustment['model_id']:
        raise ValueError('首局行为模型和消耗校准版本不一致，请恢复同一次提交中的模型。')

    def make_runtime():
        module = _frozen_engine_module()
        _track_displaced(module)
        return module

    play = first_play.build_actions(
        make_runtime, foundation, fitted, component['settings'], production['life_rates'],
        config_directory=config_directory, target_weights=target_weights, continuation_weights=continuation_weights)

    def estimate(board, entry, params, trials, entropy, baseline=None, progress=None, *,
                 materialized_labels=None, on_full_bag=None, pool=None):
        if not first_play.eligible(entry):
            return reference(board, entry, params, trials, entropy, baseline, progress,
                             materialized_labels=materialized_labels, on_full_bag=on_full_bag)
        args = (board, entry, params, trials, entropy, baseline)
        if pool and materialized_labels is None and on_full_bag is None:
            previous = pool.submit(_evaluate_component, 'baseline', args)
            current_task = pool.submit(_evaluate_component, 'actions', args)
            anchor = reference(*args, previous_task=previous,
                               progress=(lambda n, total: progress(2 * (n - trials), 3 * trials))
                               if progress else None)
            current = current_task.result()
            if progress:
                progress(3 * trials, 3 * trials)
        else:
            anchor = reference(*args,
                               progress=(lambda n, total: progress(n, 3 * trials)) if progress else None,
                               materialized_labels=materialized_labels)
            current = play(*args, progress=(lambda n, total: progress(2 * trials + n, 3 * trials))
                           if progress else None, materialized_labels=materialized_labels,
                           on_full_bag=on_full_bag)
        family = normalized_family(board.template_id)
        row = dict(duplicate=entry.duplicate, level_index=entry.level_index, parameters=str(params),
                   tower=bool(board.towers), tiles=len(board.tiles), geo=first_play.geometry(board))
        if not entry.level_id:
            # There is no ID lookup in the model. Reconstruct the same aggregate anchor
            # for a new template with an explicit position, without inventing a level ID.
            model = entry_cost.select_model(adjustment, family, production['family_fold'].get(family))
            anchor['mean_cost'] = entry_cost.predict(dict(row, metrics=anchor), model)
        return first_play.apply(row, current, anchor, component, family)

    import deal_forecast
    learned = json.loads((MODELS / 'first-play-six.json').read_bytes())
    if learned['model_id'] != deal_forecast.MODEL_ID or learned['base'] != first_play.MODEL_ID:
        raise ValueError('发牌结构模型与首局模型不配套。')
    _, _, deal_ranges, catalog, *_ = simulation._local_config(config_directory)
    auxiliary = first_play.build_actions(
        make_runtime, foundation, fitted, learned['policy'], production['life_rates'],
        config_directory=config_directory, target_weights=target_weights,
        continuation_weights=continuation_weights,
        click_policy=deal_forecast._pressure_policy(learned['choice']))

    def predict(board, entry, params, trials, entropy, baseline=None, progress=None, *,
                materialized_labels=None, on_full_bag=None, pool=None, ranking=None):
        active = deal_forecast.eligible(board, entry, params, baseline, materialized_labels)
        report = (lambda n, total: progress(n, 4 * trials)) if active and progress else progress
        pending = None
        if active and pool and on_full_bag is None:
            pending = pool.submit(_evaluate_component, 'pressure',
                                  (board, entry, params, trials, entropy, baseline))
        result = estimate(board, entry, params, trials, entropy, baseline, report,
                          materialized_labels=materialized_labels, on_full_bag=on_full_bag, pool=pool)
        if ranking is not None and not learned['use_search']:
            # Capture before adjust mutates the four output heads.
            ranking.update(mean_cost=result.get('mean_cost'), naked_win_rate=result.get('naked_win_rate'))
        if not active or 'simulated_naked_win_rate' not in result:
            if active and progress:
                progress(4 * trials, 4 * trials)
            return result
        if pending:
            extra = pending.result()
            if progress:
                progress(4 * trials, 4 * trials)
        else:
            report = (lambda n, total: progress(3 * trials + n, 4 * trials)) if progress else None
            extra = auxiliary(board, entry, params, trials, entropy, baseline, report)
        labels = simulation._deal(board, params, entry.level_index, catalog, deal_ranges)
        x = deal_forecast.features(board, labels, entry.level_index, entry.duplicate, entry.fuuu, params)
        return deal_forecast.adjust(result, x, normalized_family(board.template_id), learned, extra)

    predict.components = {'baseline': baseline_engine, 'actions': play, 'pressure': auxiliary}
    predict.search_engine = predict if learned['use_search'] else estimate
    return predict
