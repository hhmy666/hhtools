"""Mature first entries. All decisions use the currently playable board and a fixed per-entry regime."""
from bisect import bisect_right
from collections import Counter
from functools import lru_cache, partial
from math import log

import simulation
from mature_cost_fit import residual_prediction
from mature_life_fit import reprice_life
from mature_play import MatureToolBehavior
from trial_slot_budget import _eligible_clicks, choose_slot_budget

MODEL_ID = 'first-play-v3-20261214'
BANDS = (500, 1000, 2001, 3001, 5001, 10001)


def eligible(entry):
    return (200 <= (entry.level_index or 0) <= 17000 and 1 <= entry.duplicate <= 10
            and not entry.seed_group and not entry.strategy_id)


def geometry(board):
    masks, _, _, _, _, towers = simulation._geometry(board)
    n = len(masks)
    return (sum(not x for x in masks) / n, sum(x.bit_count() for x in masks) / n,
            len(towers), len(board.tower_member_indices) / n,
            max(t.z for t in board.tiles), max(map(len, towers), default=0))


def policy(blend, shift):
    def adjust(values):
        return dict(values, plan_weight=min(.97, max(.03, values['plan_weight'] + shift)),
                    pressure_weight=min(.995, max(.4, values['pressure_weight'] + shift * .55)))
    return dict(adjust(blend), low_a=adjust(blend['low_a']))


def play(state, priorities, rng, tower_bias=None, **options):
    free = state.capacity - state.size
    if free in (2, 3):
        candidates = state.choices()
        if any(code & 1 for code in candidates.values()):
            # A visible match stays playable after spending one spare slot.
            other = {p: candidates[p] for p in _eligible_clicks(state, candidates) if not candidates[p] & 1}
            if other and rng.random() < state.defer_match[free - 2]:
                weights = simulation._click_weights(state, other, priorities, tower_bias, **options)
                state.slot_goal = None
                return rng.choices(tuple(other), weights)[0]
        options["candidates"] = candidates
    return choose_slot_budget(state, priorities, rng, tower_bias, profile_blend=state.planning, **options)


class Decisions(MatureToolBehavior):
    def __init__(self, *args, settings, duplicate, band, **kwargs):
        super().__init__(*args, **kwargs)
        i = duplicate - 1
        self.planning = policy(kwargs['fitted']['profile_blend'], settings['style'][i] + settings['position'][band])
        self.delay = settings['delay'][0 if duplicate <= 3 else 1 if duplicate <= 7 else 2]
        self.help_factor = settings['help'][i] * settings['prop_factor'][band]
        self.revive_odds = settings['revive'][i], settings['revive_factor'][band]

    def prepare_attempt(self, state, rng):
        super().prepare_attempt(state, rng)
        state.defer_match = self.delay
        state.planning = self.planning

    def prop(self, state, retry, rng, **options):
        if 1 <= state.capacity - state.size <= 3:
            options['odds_multiplier'] *= self.help_factor
        return super().prop(state, retry, rng, **options)

    def revival_tiles(self, state, revives, rng, *, odds_multiplier=1.0):
        odds = odds_multiplier * self.revive_odds[0] * self.revive_odds[1]
        return super().revival_tiles(state, revives, rng, odds_multiplier=odds)


def build_actions(factory, foundation, fitted, settings, life_rates, *, click_policy=play, **options):
    # Isolate State, click policy and first-attempt odds between simultaneous jobs.
    # Limit the number of copies of the large lazy player-priority tables.
    @lru_cache(maxsize=2)
    def action_engine(duplicate, band):
        runtime = factory()
        runtime.capture = click_policy is play
        runtime.Behavior = partial(Decisions, fitted=fitted, settings=settings, duplicate=duplicate, band=band)
        runtime._play_index = click_policy
        rate = settings['rates'][duplicate - 1][band]
        space = dict(foundation['unlimited_space'], probability=rate)
        return runtime.build_engine(dict(foundation, unlimited_space=space), **options)

    def run(board, entry, params, trials, entropy, baseline=None, progress=None, *,
            materialized_labels=None, on_full_bag=None):
        full = Counter()

        def observe(state, revives, moved):
            if revives == 0:
                full['first_full'] += 1
                full['first_revived'] += moved > 0
            elif revives == 1:
                full['repeat_full'] += 1
            if on_full_bag:
                on_full_bag(state, revives, moved)

        engine = action_engine(entry.duplicate, bisect_right(BANDS, entry.level_index))
        cur = engine(board, entry, params, trials, entropy, baseline, progress,
                     materialized_labels=materialized_labels, on_full_bag=observe)
        cur.update({k: full[k] / trials for k in ('first_full', 'first_revived', 'repeat_full')})
        row = dict(level_index=entry.level_index, models={'slot_budget': cur})
        return reprice_life(row, life_rates)['models']['slot_budget']
    return run


def inputs(row, m):
    d = int(row['duplicate'])
    x = log(int(row['level_index']) / 1000)
    a, _, _, b = map(int, row['parameters'].split('|'))
    win = m['naked_win_rate']
    raw = m['simulated_mean_cost']
    seconds = m['simulated_mean_duration_seconds']
    first = m.get('mean_first_full_progress')
    dead = m.get('failure_dead_end_progress_percent')
    done = 1 - m['mean_remaining_fraction']
    tower = int(row['tower'])
    ex = m['mean_unlimited_space_cost'] / 1200
    bags = m['mean_full_bags']
    n = row['tiles']
    # Fallback is a predictor only. A missing failure observation stays missing.
    z = dead if dead is not None else 100 * (first if first is not None else done)
    base = [raw, 100 * win, seconds, z]
    features = [
        *(float(d == k) for k in range(1, 11)), x, d*x, win, win*d, x*win, raw, x*raw,
        ex, tower, tower*x, n, a, b, m['mean_revives'], m['mean_life_cost'], bags,
        first or 0, done, m['assisted_win_rate'], seconds, m['mean_clicks'], z, win*win,
        win*tower, done*win, x*x, n*win, a*n, b*n, d*n, d*done, d*bags, win*ex,
        bags*ex, seconds*win, raw*win, m['mean_search_seconds'], m['mean_match_seconds'],
        m['mean_tool_seconds'], m['mean_revive_seconds'], m['mean_prop_uses'],
        m['mean_clicks'] - 3*m['mean_triple_clicks'], m.get('high_pressure_count') or 0,
        *(v for u in row['geo'] for v in (u, u*win)),
    ]
    interactions = [v for k in range(1, 11) for v in (float(d == k)*win, float(d == k)*raw)]
    return base, features, features + interactions


def forecast(row, metrics, anchor, models):
    base, common, detailed = inputs(row, metrics)
    raw, win, duration, progress = base
    cost = raw + (residual_prediction(common, models['cost']) +
                  residual_prediction(detailed, models['cost_by_dup'])) / 2
    share = .25 if row['duplicate'] <= 3 else .60
    cost = max(metrics['mean_unlimited_space_cost'], anchor + share * (cost - anchor))
    win = min(100, max(0, win + residual_prediction(common, models['win'])))
    duration = max(0, duration + residual_prediction(detailed, models['duration']))
    if metrics.get('failure_dead_end_progress_percent') is None:
        progress = None
    else:
        progress = min(100, max(0, progress + residual_prediction(common, models['dead'])))
    return cost, win, duration, progress


def apply(row, metrics, anchor, artifact, family):
    fold = artifact['family_fold'].get(family)
    model = artifact['full'] if fold is None else artifact['folds'][fold]
    if metrics.get('naked_win_rate') is None:
        # Preserve the null denominator for very small all-expansion samples.
        return anchor
    cost, win, seconds, dead = forecast(row, metrics, anchor['mean_cost'], model)
    metrics.update(
        prior_mean_cost=anchor['mean_cost'], mean_cost=cost,
        simulated_naked_win_rate=metrics['naked_win_rate'], naked_win_rate=win / 100,
        simulated_failure_dead_end_progress_percent=metrics.get('failure_dead_end_progress_percent'),
        failure_dead_end_progress_percent=dead,
        failure_dead_end_progress=None if dead is None else dead / 100,
        mean_duration_seconds=seconds, production_model=anchor['production_model'],
        entry_cost_model=MODEL_ID, cost_source='正式模型 · 首局行为与分副本校准',
        calibration_mode='family_holdout' if fold is not None else anchor['calibration_mode'])
    return metrics
