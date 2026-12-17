"""Static first-deal estimates. Standard library only, no identifiers as predictors."""
from collections import Counter, defaultdict
from functools import lru_cache
from hashlib import sha256
from itertools import combinations
from math import log
from statistics import mean

import simulation


def _stats(items):
    return [min(items, default=0), max(items, default=0),
            sum(items) / max(1, len(items)), sum(x*x for x in items) / max(1, len(items))]


@lru_cache(maxsize=24)
def _layout(board):
    masks, kids, faces, _, tower, towers = simulation._geometry(board)
    n = len(masks)
    initial = [i for i, mask in enumerate(masks) if not mask]
    blind = sum(sum(not cover for cover in face) < 2 for face in faces)
    counts = Counter(tile.z for tile in board.tiles)
    # Remove every clickable tile in waves. Accumulate shared blockers once.
    depths, closures, waves = [0]*n, [0]*n, []
    left = (1 << n) - 1
    while left:
        exposed = [i for i, mask in enumerate(masks) if left & (1 << i) and not mask & left]
        if not exposed:
            raise ValueError("牌面存在循环遮挡，无法估算揭牌顺序。")
        for i in exposed:
            depths[i] = len(waves)
            left ^= 1 << i
            closures[i] = 1 << i
            pending = masks[i]
            while pending:
                bit = pending & -pending
                closures[i] |= closures[bit.bit_length() - 1]
                pending ^= bit
        waves.append(len(exposed))
    fixed = [len(initial)/n, sum(x.bit_count() for x in masks)/n, len(towers),
             len(board.tower_member_indices)/n, max(counts), max(map(len, towers), default=0),
             len(initial), blind, len(waves), len(counts), *_stats(list(counts.values())),
             *_stats([x.bit_count() for x in masks]), *_stats(waves),
             *_stats([x.bit_count() for x in closures]), *_stats(list(map(len, kids))),
             *_stats(list(map(len, towers))), sum(tower[i] is not None for i in initial),
             sum(len(kids[i]) >= 2 for i in initial)]
    return initial, depths, fixed, tower, masks


def features(board, labels, position, duplicate, strategy, params):
    initial, depths, fixed, tower, masks = _layout(board)
    n = len(labels)
    a, seed, luck, b = map(int, str(params).split('|'))
    groups = defaultdict(list)
    shallow = defaultdict(list)
    edge = Counter()
    for i, face in enumerate(labels):
        groups[face].append(depths[i])
        count = masks[i].bit_count()
        if count <= 3:
            shallow[face].append(masks[i] | (1 << i))
        if count == 1:
            edge[face] += 1
    third = [sorted(v)[2] for v in groups.values() if len(v) >= 3]
    freq = Counter(labels)
    visible = Counter(labels[i] for i in initial)
    best = []
    for label, positions in shallow.items():
        if len(positions) >= 3:
            best.append(3 if visible[label] >= 3 else min(
                (i | j | k).bit_count() for i, j, k in combinations(positions, 3)))
    kinds = a+b
    return [
        duplicate, position, log(position), int(bool(board.towers)), n, a, seed, luck, b,
        strategy, n/kinds, kinds, duplicate*a, luck*duplicate, n*a, len(freq), max(freq.values()),
        len(visible), sum(v//3 for v in visible.values()), sum(v == 1 for v in visible.values()),
        sum(v >= 2 for v in visible.values()), len({labels[i] for i in initial if tower[i] is not None}),
        sum(v*v for v in visible.values()), sum(v*v for v in freq.values())/n,
        mean(third) if third else n, max(third, default=0), sum(i <= 1 for i in third),
        sum(i <= 2 for i in third), *fixed, min(best, default=10),
        *(sum(v <= k for v in best) for k in (4, 5, 6)),
        sum(visible[label]*count for label, count in edge.items()),
        sum(visible[label] >= 2 for label in edge), len(shallow), len(initial)/n,
        n/max(1, len(initial)), len(initial)/kinds, kinds*n, a/n, b/n, int(luck == 100), int(seed == 0),
    ]


def _predict(x, ensemble):
    total, trees = ensemble
    for tree in trees:
        node = tree[0]
        while len(node) != 1:
            feature, threshold, left, right = node
            node = tree[left if x[feature] <= threshold else right]
        total += node[0]
    return total


def static_estimate(x, family, artifact):
    # A family seen by the new estimator uses only its held-out fold.
    selected = None
    if family in artifact['families']:
        selected = int(sha256(family.encode()).hexdigest()[:10], 16) % 4
    return [mean(_predict(x, estimator) for i, estimator in enumerate(models)
                 if selected is None or selected == i) if models else None
            for models in artifact['models']]


def correct(x, prior, m, fits):
    """Residuals use action statistics only, preserving absent rate denominators."""
    import first_play
    row = dict(duplicate=x[0], level_index=x[1], parameters='|'.join(str(int(v)) for v in x[5:9]),
               tiles=x[4], tower=x[3], geo=x[28:34])
    if m['naked_win_rate'] is None:
        m = dict(m, naked_win_rate=prior[1]/100)
    raw, common, _ = first_play.inputs(row, m)
    raw[3] = m.get('failure_dead_end_progress_percent')
    fields = common + raw + list(prior) + [x[i] for i in (6, 7, 9, 16, 24, 30, 31, 49, 65, 66, 68, 72)]
    predictions = []
    for value, reference, fit in zip(raw, prior, fits, strict=True):
        if fit is None:
            predictions.append(None)
            continue
        centers, slopes, bias, _ = fit
        base = .7 * (value if value is not None else reference) + .3 * reference
        adjustment = sum((v-center)*slope for v, center, slope
                         in zip(fields, centers, slopes, strict=True) if v is not None)
        predictions.append(base + bias + adjustment)
    return predictions


def _pressure_policy(coefficients):
    from math import exp
    import first_play
    from trial_slot_budget import _eligible_clicks, plan_shortest_triples

    def choose(state, priorities, rng, tower_bias=None, **options):
        free = state.capacity - state.size
        if free not in (1, 2, 3) or rng.random() >= .18:
            return first_play.play(state, priorities, rng, tower_bias, **options)
        candidates = state.choices()
        legal = _eligible_clicks(state, candidates)
        _, plans = plan_shortest_triples(state, candidates)
        route = set().union(*plans.values())
        labels = state.board.labels
        last = labels[state.last_click] if state.last_click is not None else -1
        weights = []
        for pos in legal:
            code = candidates[pos]
            count = state.bag[labels[pos]]
            inputs = [*((code >> i) & 1 for i in (0, 1, 2, 3, 5, 7, 8, 11, 12)),
                      pos in route, state.tower_for[pos] is not None, labels[pos] == last,
                      len(state.released(pos)) >= 2, count == 1 and pos not in route,
                      count == 2 and free <= 2, pos in route and free <= 2]
            weights.append(exp(sum(w*x for w, x in zip(coefficients, inputs, strict=True))))
        state.slot_goal = None
        return rng.choices(legal, weights)[0]
    return choose


MODEL_ID = 'first-play-six-20261215'


def eligible(board, entry, params, baseline, materialized_labels):
    # Outside the validated rules, keep the exact existing engine.
    return (200 <= (entry.level_index or 0) <= 10000 and 1 <= entry.duplicate <= 10
            and not entry.seed_group and not entry.strategy_id and entry.fuuu in (1, 2, 3, 4)
            and not baseline and materialized_labels is None and params.a_kinds + params.b_kinds > 0
            and not any(tile.has_debuff_index for tile in board.tiles))


def adjust(result, x, family, artifact, secondary):
    prior = static_estimate(x, family, artifact)
    sources = {}
    if 'orig' in artifact['fits']:
        sources['orig'] = dict(result, naked_win_rate=result['simulated_naked_win_rate'],
                               failure_dead_end_progress_percent=result['simulated_failure_dead_end_progress_percent'])
    if secondary is not None:
        sources['r6'] = secondary
    estimates = {name: correct(x, prior, sources[name], fit) for name, fit in artifact['fits'].items()}
    keys = ('mean_cost', 'naked_win_rate', 'mean_duration_seconds', 'failure_dead_end_progress_percent')
    for j, key in enumerate(keys):
        weight = artifact['weights'][j]
        if not weight or result.get(key) is None:
            continue
        scale = 100 if j == 1 else 1
        value = result[key]*scale*(1-weight) + estimates[artifact['modes'][j]][j]*weight
        if j == 0:
            value = max(value, result['mean_unlimited_space_cost'])
            result.update(entry_cost_model=MODEL_ID, cost_source='正式模型 · 首局行为与发牌结构联合估计')
        if j in (1, 3):
            value = min(100, value)
        result[key] = max(0, value)/scale
    if artifact['weights'][3] and result['failure_dead_end_progress_percent'] is not None:
        result['failure_dead_end_progress'] = result['failure_dead_end_progress_percent']/100
    result['forecast_model'] = MODEL_ID
    result['forecast_metrics'] = [k for k, w in zip(keys, artifact['weights']) if w and result.get(k) is not None]
    return result
