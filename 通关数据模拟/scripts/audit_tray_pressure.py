"""Compare the first full tray and revival decisions against Android replays."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from random import Random

from app import player_model
from fit_replay_behavior import STEP, normalize_replay
from fit_revive_choices import _reported_decisions
from replay_check import replay_cases
from scenario_inputs import Entry, Parameters
from simulation import build_engine
from sources import default_repository, read_template, repository_directory


def aligned_actions(replay, bag):
    steps = [STEP.fullmatch(part) for part in normalize_replay(replay).split('|')]
    if any(step is None for step in steps) or not bag.isascii() or not bag.isdecimal():
        return None
    actions = [step[2] for step in steps]
    if actions.count('1') != len(bag) or max(bag) > '8':
        return None
    return actions


def first_full_click(actions, bag):
    capacity = 7
    clicks = 0
    for action in actions:
        if action in ('508', '708'):
            capacity = 8
        elif action == '1':
            size = int(bag[clicks])
            clicks += 1
            if size == capacity:
                return clicks
    return None


def sample_replays(path, version, config, repository, per_group):
    groups = defaultdict(list)
    audit = Counter()
    for row, state, _ in replay_cases([path], repository, config, audit, levels=(1, 16500), client_version=version):
        if row['level_status'] not in ('pass', 'fail'):
            continue
        replay, bag = row['replay_info'], row['bag_tile_change_curve'] or ''
        actions = aligned_actions(replay, bag)
        if actions is None:
            continue
        first_full = first_full_click(actions, bag) is not None
        decisions = tuple(_reported_decisions(replay, bag, row['level_status']))
        groups[bool(state.towers)].append((row, first_full, decisions))
    rng = Random(325)
    return {group: rng.sample(rows, min(len(rows), per_group)) for group, rows in groups.items()}


def run(path, config, version, repository, per_group, trials):
    model = player_model()
    groups = sample_replays(path, version, config, repository, per_group)
    engine = build_engine(model, config_directory=config)
    out = {}
    for group, cases in sorted(groups.items()):
        observed, simulated = Counter(), Counter()
        for row, first_full, decisions in cases:
            observed['plays'] += 1
            observed['first_full'] += first_full
            observed['first_repeat_full_resolved'] += any(repeat for repeat, _ in decisions)
            for repeat, accepted in decisions:
                name = 'repeat' if repeat else 'first'
                observed[f'{name}_resolved'] += 1
                observed[f'{name}_revived'] += accepted

            def record(_state, revives, moved):
                simulated['first_full'] += revives == 0
                simulated['first_repeat_full'] += revives == 1
                name = 'repeat' if revives else 'first'
                simulated[f'{name}_resolved'] += 1
                simulated[f'{name}_revived'] += moved > 0

            template = row['level_template_id']
            params = Parameters(*map(int, row['level_dup_para'].split('|')))
            board = read_template(template, repository)
            entry = Entry(template, int(row['level_dup_para_id']), params, level_id=row['level_id'],
                          level_index=int(row['level_index']), fuuu=int(row.get('level_fuuu_dup') or '1'))
            entropy = int.from_bytes(hashlib.sha256(f"{row['user_id']}:{row['event_time']}".encode()).digest()[:8], 'big')
            engine(board, entry, params, trials, entropy, baseline=int(row.get('tower_help_dda_param') or '0'),
                   on_full_bag=record)
            simulated['plays'] += trials
        out['tower' if group else 'no_tower'] = dict(observed=observed, simulated=simulated)
    return out


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path)
    parser.add_argument('config', type=Path)
    parser.add_argument('version')
    parser.add_argument('--repository', default=default_repository())
    parser.add_argument('--per-group', type=int, default=200)
    parser.add_argument('--trials', type=int, default=32)
    args = parser.parse_args()
    if args.per_group < 1 or args.trials < 1:
        parser.error('per-group and trials must be positive')
    print(json.dumps(run(args.csv, args.config, args.version, repository_directory(args.repository),
                         args.per_group, args.trials), indent=2))
