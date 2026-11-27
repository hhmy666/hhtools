"""Compare real and simulated decisions from the same verified tray and board."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from copy import deepcopy
from functools import partial
from math import exp
from multiprocessing import Pool
from pathlib import Path
from random import Random
from statistics import fmean

from app import player_model
from audit_tray_pressure import aligned_actions, first_full_click
from replay_check import replay_cases, verify_prefix
from simulation import (ASSETS, FIRST_ATTEMPT_GROUP, UNLIMITED_EXPANSION, Behavior, _click_weights,
                        _priority_tables, _rollout, _visible_dead_ends, visible_match_possible,
                        visible_route_weights)
from sources import default_repository, repository_directory
from visible_targets import continuation_moves, route_moves


def _breakdown(state, selected, profiles, tower_bias, visible_routes):
    free = state.capacity - state.size
    candidates = state.choices()
    if len(candidates) < 2 or selected not in candidates:
        return {}
    probabilities = []
    for priorities, _ in profiles:
        weights = _click_weights(state, candidates, priorities[free <= 2], tower_bias, visible_routes=visible_routes)
        total = sum(weights)
        probabilities.append([weight / total for weight in weights])
    mass = dict(zip(candidates, map(fmean, zip(*probabilities))))
    groups = {
        'triple': {pos for pos, flags in candidates.items() if flags & 1},
        'route': route_moves(state),
        'continue': continuation_moves(state),
        'dead_end': _visible_dead_ends(state, candidates),
        'matching_bag': {pos for pos in candidates if state.bag[state.board.labels[pos]] > 0},
        'opens_two': {pos for pos in candidates if len(state.released(pos)) >= 2},
    }
    return {f'{free}:{key}': (selected in moves, sum(mass[pos] for pos in moves))
            for key, moves in groups.items() if 0 < len(moves) < len(candidates)}


def _future_unlimited_expansion(actions, checkpoint):
    clicks = 0
    for action in actions:
        if action == '1':
            clicks += 1
        elif action == str(UNLIMITED_EXPANSION) and clicks >= checkpoint:
            return clicks - checkpoint
    return None


def _aid_choice(state, profiles, behavior, used):
    weights, opportunities = behavior.prop_options(state, FIRST_ATTEMPT_GROUP, first_aid=True)
    total = sum(weights)
    expected = 0.0
    if total and opportunities:
        applicability = [bool(weight and state.fork().apply_prop(asset, Random(0)))
                         for asset, weight in zip(ASSETS, weights, strict=True)]
        supported = sum(weight for applies, weight in zip(applicability, weights) if applies)
        chances = min(1.0, total / opportunities)
        expected = supported / total * fmean(
            behavior._adjust_odds(chances, (profile.get('habits') or {}).get('prop_odds', 1.0))
            for _, profile in profiles
        )
    return f'{state.capacity - state.size}:aid:match={visible_match_possible(state)}', (used, expected)


def _case(case, *, catalog, trials, behavior, tower, factors, routes):
    row, initial, luck, actions, bag = case
    mask = sum(1 << pos for pos, membership in enumerate(initial.tower_for) if membership is not None)
    tower_bias = (mask, tower.get('bag_high_min', 5), tower.get('tower_low_max', 12), factors) if mask and factors else None
    entropy = int.from_bytes(hashlib.sha256(f"{row['user_id']}:{row['event_time']}".encode()).digest()[:8], 'big')
    rng = Random(entropy)
    profiles = rng.sample(catalog, trials)
    seed = rng.getrandbits(64)
    full = first_full_click(actions, bag)
    decisions = []
    checkpoints = {}

    def observe(state, selected, _):
        clicks = len(decisions)
        free = state.capacity - state.size
        if clicks == 10:
            checkpoints['ten'] = clicks, state.fork(), deepcopy(luck)
        if free == 2 and 'two_free' not in checkpoints:
            checkpoints['two_free'] = clicks, state.fork(), deepcopy(luck)
        counts = {}
        if 1 <= free <= 4:
            counts = _breakdown(state, selected, profiles, tower_bias, routes)
            key, values = _aid_choice(state, profiles, behavior, False)
            counts[key] = values
        decisions.append(counts)

    check = verify_prefix(initial, luck, row['replay_info'], bag, row['surface_normal_tile_change_curve'],
                          capture=False, observe=observe, include_unlimited_space=True)
    verified = check.verified
    cutoff = min(full, verified) if full is not None else verified
    choices = defaultdict(Counter)
    for choice in decisions[:cutoff]:
        for key, (observed, probability) in choice.items():
            choices[key].update(total=1, observed=int(observed), expected=probability)
    if check.status == 'first_aid' and 1 <= initial.capacity - initial.size <= 4 and verified == cutoff:
        asset = next(int(action) for action in actions if action not in ('1', str(UNLIMITED_EXPANSION)))
        if asset in ASSETS:
            key, (observed, probability) = _aid_choice(initial, profiles, behavior, True)
            choices[key].update(total=1, observed=int(observed), expected=probability)

    restarts = Counter()
    for key, (clicks, state, saved_luck) in checkpoints.items():
        if clicks >= cutoff:
            continue
        expansion_at = _future_unlimited_expansion(actions, clicks)
        predicted = 0

        def on_full(_state, revives, _moved):
            nonlocal predicted
            predicted += revives == 0

        for i, (priorities, profile) in enumerate(profiles):
            _rollout(state.fork(), priorities, Random(seed + i), behavior, deepcopy(saved_luck), tower_bias,
                     expansion_at=expansion_at, visible_routes=routes, habits=profile.get('habits'),
                     on_full_bag=on_full)
        restarts[f'{key}:games'] += 1
        restarts[f'{key}:observed'] += full is not None
        restarts[f'{key}:expected'] += predicted / trials
    return 'tower' if mask else 'no_tower', choices, restarts


def _init_worker(compare):
    global _compare
    _compare = compare


def _compare_in_worker(case):
    return _compare(case)


def run(paths, config, version, repository, *, per_group, trials, workers):
    model = player_model()
    catalog = [(tuple(map(_priority_tables, (profile['coefficients'],
                                            profile.get('pressure_coefficients') or profile['coefficients']))), profile)
               for profile in model['player_policies']]
    if per_group < 1 or not 1 <= trials <= len(catalog) or workers < 1:
        raise ValueError('invalid replay, player, or worker count')
    behavior = Behavior(model.get('behavior', {}), first_aid_context=model.get('first_aid_context', ()),
                        first_aid_trace=model.get('first_aid_trace', ()))
    tower = model.get('tower_choices', {})
    factors = {(row['bag_high'], row['tower_low']): exp(row['log_multiplier'])
               for row in tower.get('bias_by_context', ())}
    routes = visible_route_weights(model.get('visible_routes', {}))
    compare = partial(_case, catalog=catalog, trials=trials, behavior=behavior, tower=tower,
                      factors=factors, routes=routes)
    groups = defaultdict(list)
    audit = Counter()
    for row, state, luck in replay_cases(paths, repository, config, audit, levels=(1, 16500), client_version=version):
        if row['level_status'] not in ('pass', 'fail') or not row['surface_normal_tile_change_curve']:
            continue
        bag = row['bag_tile_change_curve'] or ''
        actions = aligned_actions(row['replay_info'], bag)
        if actions is not None:
            groups[bool(state.towers)].append((row, state, luck, actions, bag))
    rng = Random(960)
    cases = [case for rows in groups.values() for case in rng.sample(rows, min(per_group, len(rows)))]
    clicks = defaultdict(lambda: defaultdict(Counter))
    restarts = defaultdict(Counter)
    with Pool(workers, initializer=_init_worker, initargs=(compare,)) as pool:
        for group, choices, simulations in pool.imap(_compare_in_worker, cases, chunksize=16):
            for key, counts in choices.items():
                clicks[group][key].update(counts)
            restarts[group].update(simulations)
    return dict(source=audit, clicks=clicks, restart=restarts)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    parser.add_argument('version')
    parser.add_argument('csv', type=Path, nargs='+')
    parser.add_argument('--repository', default=default_repository())
    parser.add_argument('--per-group', type=int, default=200)
    parser.add_argument('--trials', type=int, default=24)
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    print(json.dumps(run(args.csv, args.config, args.version, repository_directory(args.repository),
                         per_group=args.per_group, trials=args.trials, workers=args.workers), indent=2))
