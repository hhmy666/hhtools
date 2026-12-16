"""Audit replay prefixes and check continuation from corroborated game states."""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from math import exp
from pathlib import Path
from random import Random

from app import player_model
from config_paths import require_config
from fit_replay_behavior import STEP, normalize_replay, replay_targets
from mature_cohorts import mature_level_range
from fuuu import enrich
from scenario_inputs import Entry, Parameters
from simulation import (
    Behavior, LegacyRandom, OldLuck, PlayerBoard, State, _deal, _geometry,
    _local_config, _priority_tables, _rollout, UNLIMITED_EXPANSION, visible_route_weights,
)
from sources import default_repository, read_template, repository_directory


@dataclass(frozen=True)
class Checkpoint:
    name: str
    clicks: int
    state: State
    luck: OldLuck | None


@dataclass(frozen=True)
class ReplayCheck:
    status: str
    verified: int
    checkpoints: tuple[Checkpoint, ...] = ()


@dataclass(frozen=True)
class ReplayStep:
    elapsed_ms: int
    asset: int
    tile_numbers: tuple[int, ...]
    tile_ids: tuple[int | None, ...] = ()


@dataclass(frozen=True)
class Reconstruction:
    status: str
    verified: int
    verified_aids: int = 0
    stopped_at: int | None = None
    stopped_asset: int | None = None


# These moves all transfer the recorded identities from the bag to staging.
BAG_TO_STAGE = frozenset((502, 507, 509, 510, 511, 512, 513, 514))
RECORDED_AIDS = BAG_TO_STAGE | {503, 506, 508, UNLIMITED_EXPANSION}


def _positions(state, numbers):
    if any(not 1 <= number <= len(state.slot_for_identity) for number in numbers):
        return ()
    return tuple(state.slot_for_identity[number - 1] for number in numbers)


def _recorded_aid(state, asset, positions):
    if asset in (508, UNLIMITED_EXPANSION):
        return not positions and state.apply_prop(asset, None)
    if not positions:
        return False
    if asset in BAG_TO_STAGE and all(pos in state.bag_order for pos in positions):
        for pos in positions:
            state._stage_bag_tile(pos)
    elif asset == 506 and all(not state.removed & (1 << pos) for pos in positions):
        for pos in positions:
            state._remove_from_board(pos)
            state._move_to_staging(pos)
    elif asset == 503:
        label = state.board.labels[positions[0]]
        if len(positions) + state.bag[label] != 3 or any(state.board.labels[pos] != label for pos in positions):
            return False
        staged = {pos: stack for stack in state.staging for pos in stack}
        if any(state.removed & (1 << pos) and pos not in staged for pos in positions):
            return False
        for pos in positions:
            if pos in staged:
                staged[pos].remove(pos)
            else:
                state._remove_from_board(pos)
        state.bag_order = [pos for pos in state.bag_order if state.board.labels[pos] != label]
        state.size -= state.bag.pop(label, 0)
    else:
        return False
    state.undo_candidate = None
    return True


def _common_length(paths):
    for index, values in enumerate(zip(*paths)):
        if len(set(values)) > 1:
            return index
    return min(map(len, paths))


def _coin_config(config):
    """Snapshot of the normal-stage coin path only, never used for prediction."""
    with (config / "config_client_game.csv").open(encoding="utf-8-sig", newline="") as src:
        game = {r["Key"]: r["Value"] for r in csv.DictReader(src)}
    if game.get("coin_tile_switch") != "T":
        return None
    try:
        start = int(game["level_coin_loop_start_level"])
        loop = tuple(map(int, game["level_coin_loop_range"].split("|")))
        unit = int(game["level_coin_tile_multiple_value"])
        preferred = tuple(map(int, game["coin_tile_first_replace_tile"].split("|")))
    except (ValueError, KeyError):
        return None
    if unit > 0 and loop and preferred:
        return start, loop, unit, preferred


def _coin_labels(initial, faces):
    # Client ReplaceTileGenerator takes entire source classes in TileNum order,
    # then truncates the last one. A price adjustment can change the quota.
    # Require every predicted coin to be witnessed and rule out the next triple.
    config = getattr(initial, "coin_rule", None)
    if not config or 9000 in initial.board.labels:
        return None
    start, loop, unit, preferred = config
    level = initial.level_index
    if level < start:
        return None
    quota = loop[(level - start) % len(loop)] // unit * 3
    coins = {i for i, t in faces.items() if t == 9000}
    if not coins or len(coins) != quota:
        return None
    labels = initial.board.labels.copy()
    by_id = [labels[pos] for pos in initial.slot_for_identity]
    remaining = list(range(len(labels)))
    chosen = []
    rng = LegacyRandom(1711286452 + initial.deal_seed)
    index = 0
    while remaining and len(chosen) < quota + 3:
        pattern = (preferred[index] if index < len(preferred)
                   else by_id[remaining[rng.get_random(len(remaining))]])
        chosen.extend(i for i in remaining if by_id[i] == pattern)
        remaining = [i for i in remaining if by_id[i] != pattern]
        index += 1
    if set(chosen[:quota]) != coins:
        return None
    if chosen[quota:] and not any(i in faces for i in chosen[quota:quota + 3]):
        return None
    for identity in coins:
        labels[initial.slot_for_identity[identity]] = 9000
    if any(n % 3 for n in Counter(labels).values()):
        return None
    return labels


def _rename_partial(initial, labels, faces):
    mapping, reverse = {}, {}
    for identity, face in faces.items():
        label = labels[initial.slot_for_identity[identity]]
        if mapping.setdefault(label, face) != face or reverse.setdefault(face, label) != label:
            return None
    reserved = set(labels) | set(reverse)
    unused = (i for i in range(-1, -2 * len(labels) - 2, -1) if i not in reserved)
    for label in labels:
        if label not in mapping:
            mapping[label] = next(unused) if label in reverse else label
    return [mapping[x] for x in labels]


def replay_board(initial, replay):
    """Offline only. Restore identities before the first shuffle, never invent unseen faces.

    A complete recording supersedes a mismatched deal. Partial recordings can
    rename whole equivalence classes only when the correspondence is bijective.
    """
    if not replay or "_" not in replay:
        return initial, None
    faces = {}
    labels = initial.board.labels
    for part in replay.split("|"):
        match = STEP.fullmatch(part)
        if not match or int(match[2]) not in RECORDED_AIDS | {1}:
            break
        for number, face in replay_targets(part):
            if face is None:
                continue
            if not 1 <= number <= len(labels):
                return initial, "invalid_identity"
            if faces.setdefault(number - 1, face) != face:
                return initial, "identity_pattern_conflict"
    if not faces:
        return initial, None
    if len(faces) == len(labels):
        if any(n % 3 for n in Counter(faces.values()).values()):
            return initial, "invalid_pattern_counts"
        restored = [faces[i] for i in initial.identity_at_slot]
    else:
        restored = _rename_partial(initial, labels, faces)
        if restored is None:
            replaced = _coin_labels(initial, faces)
            if replaced is not None:
                restored = _rename_partial(initial, replaced, faces)
            if restored is None:
                return initial, "partial_deal_conflict"
    state = initial.fork()
    state.board.labels[:] = restored
    state.recognizable_labels = Counter(x for x, cells in zip(restored, state.exposed_cells) if cells >= 2)
    return state, None


@dataclass(frozen=True)
class TrayClick:
    elapsed_ms: int
    number: int
    pattern: int
    before: tuple[int, ...]
    after: tuple[int, ...]
    capacity: int


def tray_prefix(replay, bag):
    """Corroborated tray-only evidence. Never supplies board positions or alternatives."""
    if not bag or not bag.isascii() or not bag.isdecimal():
        return
    tray, known, spent = {}, {}, set()
    elapsed = clicks = 0
    capacity = 7
    for part in (replay or "").split("|"):
        match = STEP.fullmatch(part)
        if not match:
            return
        elapsed += int(match[1])
        asset = int(match[2])
        targets = replay_targets(part)
        numbers = {n for n, _ in targets}
        if len(numbers) != len(targets) or 0 in numbers or numbers & spent:
            return
        for n, face in targets:
            if face is not None and known.setdefault(n, face) != face:
                return
        if asset in (508, UNLIMITED_EXPANSION) and not targets and capacity == 7:
            capacity = 8
        elif asset in BAG_TO_STAGE and numbers and numbers <= tray.keys():
            for n in numbers:
                del tray[n]
        elif asset == 503 and numbers and not numbers & tray.keys():
            faces = {known.get(n) for n in numbers}
            if len(faces) != 1 or None in faces:
                return
            matching = {n for n, face in tray.items() if face in faces}
            if len(matching) + len(numbers) != 3:
                return
            spent.update(matching | numbers)
            for n in matching:
                del tray[n]
        elif asset == 506 and numbers and not numbers & tray.keys():
            continue
        elif asset == 1 and len(numbers) == 1 and clicks < len(bag) and len(tray) < capacity:
            n, _ = targets[0]
            if n in tray or n not in known:
                return
            before = tuple(tray.values())
            tray[n] = face = known[n]
            triple = {k for k, v in tray.items() if v == face}
            if len(triple) == 3:
                spent.update(triple)
                for k in triple:
                    del tray[k]
            if len(tray) != int(bag[clicks]):
                return
            clicks += 1
            yield TrayClick(elapsed, n, face, before, tuple(tray.values()), capacity)
        else:
            return


def _future_clicks_possible(state, steps, start):
    """Check all known locations through the next possible exchange, without guessing it."""
    removed = state.removed
    for i in range(start, min(start + 24, len(steps))):
        step = steps[i]
        if step.asset != 1 or len(step.tile_numbers) != 1:
            break
        positions = _positions(state, step.tile_numbers)
        if not positions:
            break
        pos = positions[0]
        if removed & (1 << pos):
            # A staged tile may be replayed, and removing it can expose another.
            return True
        if state.board.blockers[pos] & ~removed:
            return False
        if state.tower_for[pos] is not None:
            break
        removed |= 1 << pos
    return True


def local_clicks(initial, luck, replay, bag, surface):
    """Identity, position and release count only. Never infer unseen TileIds.

    Stop before an unobserved exchange or intervention. No local click
    promotes a partial recording to a completed board reconstruction.
    """
    try:
        shown = tuple(map(int, surface.split("-")))
    except ValueError:
        return
    if len(shown) != len(bag):
        return
    state = initial.fork()
    for i, (part, click) in enumerate(zip(replay.split("|"), tray_prefix(replay, bag))):
        match = STEP.fullmatch(part)
        if not match or int(match[2]) != 1:
            return
        positions = _positions(state, (click.number,))
        if not positions or positions[0] not in state.available:
            return
        pos = positions[0]
        if luck and luck.switch and state.covered_tower_top(pos) is not None:
            return
        prior = len(state.available)
        state._remove_from_board(pos)
        if len(state.available) != shown[i]:
            return
        yield click, pos, len(state.available) - prior + 1


def _advance(branches, step, luck, expected_bag, expected_surface):
    next_branches = []
    failure = "aid_mismatch"
    for state, path in branches:
        positions = _positions(state, step.tile_numbers)
        if len(positions) != len(step.tile_numbers) or len(set(positions)) != len(positions):
            failure = "invalid_identity"
            continue
        if step.asset != 1:
            if _recorded_aid(state, step.asset, positions):
                next_branches.append((state, path + [None]))
            continue
        pos = positions[0]
        if state.size >= state.capacity or (pos not in state.available and pos not in state.stage_tops()):
            failure = "not_clickable"
            continue
        top = state.covered_tower_top(pos) if luck is not None and luck.switch else None
        choices = ((state, None),) if top is None else ((state, True), (state.fork(), False))
        last_identity = None
        for alternative, help_branch in choices:
            if help_branch is not None:
                alternative.old_luck_swap(pos, luck, observed_help=help_branch)
                identity = alternative.identity_at_slot[top]
                if identity == last_identity:
                    continue
                last_identity = identity
            # TileNum is attached to the clicked tile even when the next
            # hidden tile in its tower exchanges locations.
            alternative.play(pos, None)
            if alternative.size != expected_bag:
                failure = "bag_mismatch"
            elif len(alternative.available) != expected_surface:
                failure = "surface_mismatch"
            else:
                next_branches.append((alternative, path + [help_branch]))
    return next_branches, failure


def _prove_suffix(branches, steps, start, clicks, bag, shown, luck, budget):
    """Depth first proof when a wide frontier would overflow.

    Never pick the first solution. If the work budget runs out, retain the
    original frontier and its conservative common prefix. Two solutions already
    prove ambiguity, but cannot establish a longer common prefix.
    """
    pending = [(pair, start, clicks) for pair in branches]
    answer = []
    while pending and budget:
        pair, i, count = pending.pop()
        if i == len(steps):
            if count == len(bag):
                answer.append(pair)
                if len(answer) == 2:
                    return None
            continue
        step = steps[i]
        if step.asset == 1:
            if len(step.tile_numbers) != 1 or count >= len(bag):
                return None
        elif step.asset not in RECORDED_AIDS:
            return None
        budget -= 1
        moves, _ = _advance([pair], step, luck,
                            int(bag[count]) if step.asset == 1 else None,
                            shown[count] if step.asset == 1 else None)
        for move in moves:
            if len(moves) == 1 or _future_clicks_possible(move[0], steps, i + 1):
                pending.append((move, i + 1, count + (step.asset == 1)))
    return answer if not pending and answer else None


def reconstruct_replay(initial, luck, replay, bag, surface, *, observe=None, before=None, max_branches=96):
    """Confirm the shared action prefix using recorded identities and both count histories.

    The observer receives post-action states during a second, linear pass.
    An unresolved swap or an unsupported action ends that shared prefix.
    """
    try:
        shown = tuple(map(int, surface.split("-")))
    except ValueError:
        return Reconstruction("missing_surface_history", 0)
    if not bag.isascii() or not bag.isdecimal() or len(bag) != len(shown):
        return Reconstruction("unaligned_histories", 0)
    if max(bag) > "8":
        return Reconstruction("expanded_bag", 0)
    if luck is not None and luck.switch and luck.hidden_type not in (1, 2):
        return Reconstruction("unsupported_tower_mode", 0)
    if max_branches < 1:
        raise ValueError("max_branches must be positive")

    initial, error = replay_board(initial, replay)
    if error:
        return Reconstruction(error, 0)
    steps = []
    elapsed = 0
    status = "complete"
    for raw in (replay or "").split("|"):
        match = STEP.fullmatch(raw)
        if match is None:
            status = "invalid_action"
            break
        interval, asset = map(int, match.groups())
        elapsed += interval
        targets = replay_targets(raw)
        steps.append(ReplayStep(elapsed, asset, tuple(n for n, _ in targets), tuple(t for _, t in targets)))

    branches = [(initial.fork(), [])]
    clicks = 0
    stop = None
    for index, step in enumerate(steps):
        if step.asset != 1 and step.asset not in RECORDED_AIDS:
            status = "unsupported_aid"
            break
        if step.asset == 1 and (clicks == len(bag) or len(step.tile_numbers) != 1):
            status = "invalid_click"
            break
        next_branches, failure = _advance(
            branches, step, luck, int(bag[clicks]) if step.asset == 1 else None,
            shown[clicks] if step.asset == 1 else None)
        if not next_branches:
            status = failure
            break
        if len(next_branches) > 1 and index + 1 < len(steps):
            compatible = [(candidate, path) for candidate, path in next_branches
                          if _future_clicks_possible(candidate, steps, index + 1)]
            if compatible:
                next_branches = compatible
        if len(next_branches) > max_branches:
            if status == "complete" and max_branches >= 96:
                solution = _prove_suffix(next_branches, steps, index + 1,
                                         clicks + (step.asset == 1), bag, shown, luck,
                                         max_branches * 48)
                if solution:
                    branches = solution
                    break
            branches = next_branches
            status = "tower_search_limit"
            break
        branches = next_branches
        clicks += step.asset == 1
    else:
        if status == "complete" and clicks != len(bag):
            status = "truncated"
        if status != "complete":
            stop = len(steps) + 1
    if status != "complete" and stop is None:
        stop = index + 1

    paths = [path for _, path in branches]
    common_length = _common_length(paths)
    if common_length < len(paths[0]) and status == "complete":
        status = "ambiguous_tower"
        stop = common_length + 1
    prefix = steps[:common_length]
    if observe is not None or before is not None:
        state = initial.fork()
        for step, help_branch in zip(prefix, paths[0]):
            positions = _positions(state, step.tile_numbers)
            if before is not None:
                before(step, state)
            if step.asset == 1:
                if help_branch is not None:
                    state.old_luck_swap(positions[0], luck, observed_help=help_branch)
                state.play(positions[0], None)
            else:
                _recorded_aid(state, step.asset, positions)
            if observe is not None:
                observe(step, state)
    verified = sum(step.asset == 1 for step in prefix)
    asset = steps[stop - 1].asset if stop and stop <= len(steps) else None
    return Reconstruction(status, verified, common_length - verified, stop, asset)


def verify_prefix(state, luck, replay, bag, surface, *, capture=True, observe=None,
                  include_unlimited_space=False):
    """Validate click identities and both histories before the first manual intervention."""
    try:
        shown = tuple(int(value) for value in surface.split("-"))
    except ValueError:
        return ReplayCheck("missing_surface_history", 0)
    if not bag.isascii() or not bag.isdecimal() or len(bag) != len(shown):
        return ReplayCheck("unaligned_histories", 0)
    max_capacity = 8 if include_unlimited_space else state.capacity
    if max(bag) > str(max_capacity):
        return ReplayCheck("expanded_bag", 0)

    checkpoints = {}
    verified = 0

    def mark(name):
        if capture and name not in checkpoints:
            checkpoints[name] = Checkpoint(name, verified, deepcopy(state), deepcopy(luck))

    def finish(status):
        return ReplayCheck(status, verified, tuple(checkpoints.values()))

    state, error = replay_board(state, replay)
    if error:
        return finish(error)
    actions = normalize_replay(replay).split("|")
    mark("start")
    for action_index, action in enumerate(actions):
        match = STEP.fullmatch(action)
        if match is None:
            return finish("invalid_action")
        if include_unlimited_space and int(match[2]) == UNLIMITED_EXPANSION:
            if not state.apply_prop(UNLIMITED_EXPANSION, Random(0)):
                return finish("expansion_mismatch")
            continue
        if match[2] != "1":
            return finish("first_aid")
        _, _, token = action.partition(":")
        if not token.isdecimal() or not 1 <= int(token) <= len(state.slot_for_identity) or verified >= len(bag):
            return finish("invalid_click")
        position = state.slot_for_identity[int(token) - 1]
        if position not in state.available or state.size >= state.capacity:
            return finish("not_clickable")
        if observe is not None:
            observe(state, position, actions[action_index + 1] if action_index + 1 < len(actions) else None)
        state.play(position, luck)
        if state.size != int(bag[verified]):
            return finish("bag_mismatch")
        if len(state.available) != shown[verified]:
            return finish("surface_mismatch")
        verified += 1
        if state.won or state.size >= state.capacity:
            continue
        if state.progress() >= 35:
            mark("midgame")
        if state.size >= state.capacity - 2:
            mark("high_pressure")
    return finish("complete" if verified == len(bag) else "truncated")


def continue_from(checkpoint, priorities, rng, behavior, tower_bias=None, *, visible_routes=None):
    return _rollout(deepcopy(checkpoint.state), priorities, rng, behavior,
                    deepcopy(checkpoint.luck), tower_bias, visible_routes=visible_routes)


def replay_cases(paths, repository, config, audit, *, levels=(1, 10000), client_version=None):
    levels = mature_level_range(*levels)
    default, fuuu, ranges, catalog, switch, hidden, stages, can_expand = _local_config(config)
    with (config / "config_level.csv").open(encoding="utf-8-sig", newline="") as source:
        metadata = {row["LevelId"]: row for row in csv.DictReader(source)}

    @lru_cache(maxsize=512)
    def board(template, level_index, params):
        source = read_template(template, repository)
        if any(tile.has_debuff_index for tile in source.tiles):
            raise ValueError("unsupported_tile_effect")
        return _deal(source, params, level_index, catalog, ranges), _geometry(source)

    coin_rule = _coin_config(config)
    seen = set()
    for path in paths:
        with path.open(encoding="utf-8-sig", newline="") as source:
            for row in csv.DictReader(source):
                if client_version is not None and row.get("client_version") != client_version:
                    audit["client_version_mismatch"] += 1
                    continue
                if (row.get("product") != "tile01g" or row.get("level_play_count") != "1"
                        or row.get("level_value_test", "0") not in ("0", "")):
                    continue
                try:
                    level = int(row["level_index"])
                    if not levels[0] <= level <= levels[1]:
                        continue
                    template, level_id = row["level_template_id"], row["level_id"]
                    replay = normalize_replay(row["replay_info"])
                    duplicate = int(row["level_dup_para_id"])
                    params = Parameters(*map(int, row["level_dup_para"].split("|")))
                except (KeyError, ValueError, TypeError):
                    audit["invalid_metadata"] += 1
                    continue
                key = (row.get("user_id"), level_id, row.get("level_start_time"), replay)
                if not key[0] or not replay or key in seen:
                    continue
                seen.add(key)
                audit["eligible"] += 1
                level_config = metadata.get(level_id, {})
                if level_config.get("TemplateId") != template or level_config.get(f"DupPara{duplicate}") != str(params):
                    audit["config_mismatch"] += 1
                    continue
                if (any(level_config.get(key) not in (None, "", "0") for key in
                        ("RandomSeed_groupID", "randomSeed_groupID"))
                        or row.get("strategy_effective_list") not in (None, "", "[]", "0")
                        or (level_config.get("StrategyGroupId") not in (None, "", "0")
                            and "strategy_effective_list" not in row)):
                    audit["unverified_dynamic_configuration"] += 1
                    continue
                try:
                    labels, (blockers, dependents, masks, positions, tower_for, towers) = board(template, level, params)
                    strategy = row.get("level_fuuu_dup")
                    dda = int(row.get("tower_help_dda_param") or 0)
                    if towers and strategy in (None, ""):
                        entry, note = enrich(Entry(template, duplicate, params, level_id, level_index=level), config)
                        if note:
                            audit["unknown_tower_profile"] += 1
                            continue
                        strategy = entry.fuuu
                    factors = fuuu.get(int(strategy or 0), default)
                except (OSError, ValueError, TypeError):
                    audit["board_unavailable"] += 1
                    continue
                state = State(PlayerBoard(labels.copy(), blockers, dependents, masks, positions), towers, tower_for,
                              stages, can_expand=can_expand)
                state.level_index = level
                state.a_kinds = params.a_kinds
                state.coin_rule = coin_rule
                state.deal_seed = params.seed
                luck = (OldLuck(LegacyRandom(1611232022 + params.seed), *factors, params.luck, dda, switch, hidden)
                        if towers and switch else None)
                yield row, state, luck


def audit_reconstruction(paths, repository, config, *, levels=(1, 10000), client_version=None):
    audit = Counter()
    groups = defaultdict(Counter)
    for row, state, luck in replay_cases(paths, repository, config, audit, levels=levels,
                                        client_version=client_version):
        stats = groups["tower" if state.towers else "no_tower"]
        replay, bag, surface = (row.get(field) or "" for field in
                                ("replay_info", "bag_tile_change_curve", "surface_normal_tile_change_curve"))
        before = verify_prefix(state.fork(), deepcopy(luck), replay, bag, surface,
                               capture=False, include_unlimited_space=True)
        after = reconstruct_replay(state, luck, replay, bag, surface)
        # These sets overlap. Do not add them up as full board supervision.
        if after.status == "partial_deal_conflict":
            stats["local_geometry_clicks"] += sum(
                1 for _ in local_clicks(state, luck, replay, bag, surface))
        stats["tray_clicks"] += sum(1 for _ in tray_prefix(replay, bag))
        stats["replays"] += 1
        stats["baseline_clicks"] += before.verified
        stats["reconstructed_clicks"] += after.verified
        stats["baseline_complete"] += before.status == "complete"
        stats["reconstructed_complete"] += after.status == "complete"
        stats["confirmed_aids"] += after.verified_aids
        stats["continued_past_prefix"] += after.verified > before.verified
        stats["shorter_than_prefix"] += after.verified < before.verified
        stats[f"status:{after.status}"] += 1
        if after.stopped_at:
            stats[f"stop:{after.status}:asset={after.stopped_asset}:step={after.stopped_at}"] += 1
        if "_" in replay:
            local = sum(1 for _ in tray_prefix(replay, bag))
            stats["tray_only_verified_clicks"] += max(0, local - after.verified)
            stats["tray_history_covered"] += bool(bag) and local == len(bag)
    return {"source": dict(audit), "boards": dict(groups)}


def audit_replays(paths, repository, config, model, *, trials=32, max_takeovers=120, levels=(1, 10000)):
    audit = Counter()
    counts = defaultdict(Counter)
    catalog = model["player_policies"]
    profiles = Random(391).sample(catalog, trials)
    priorities = [(_priority_tables(p["coefficients"]),
                   _priority_tables(p.get("pressure_coefficients") or p["coefficients"])) for p in profiles]
    behavior = Behavior(model.get("behavior", {}), first_aid_context=model.get("first_aid_context", ()))
    route_weights = visible_route_weights(model.get("visible_routes", {}))
    tower_model = model.get("tower_choices", {})
    factors = {(r["bag_high"], r["tower_low"]): exp(r["log_multiplier"]) for r in tower_model.get("bias_by_context", ())}
    rng = Random(671)
    sampler = Random(753)
    verified_counts = Counter()
    samples = defaultdict(list)
    for row, state, luck in replay_cases(paths, repository, config, audit, levels=levels):
        group = "tower" if state.towers else "no_tower"
        outcome = row.get("level_status")
        seen = verified_counts[group]
        slot = seen if seen < max_takeovers else sampler.randrange(seen + 1)
        capture = slot < max_takeovers and outcome in ("pass", "fail")
        result = verify_prefix(state, luck, row["replay_info"], row.get("bag_tile_change_curve") or "",
                               row.get("surface_normal_tile_change_curve") or "", capture=capture)
        audit[f"{group}:{result.status}"] += 1
        if result.status not in ("complete", "first_aid"):
            audit[f"{group}:first_mismatch_click_{min(result.verified + 1, 21)}"] += 1
        if result.status not in ("complete", "first_aid") or result.verified < 8 or outcome not in ("pass", "fail"):
            continue
        verified_counts[group] += 1
        if not capture:
            continue
        # Do not treat a replay with an action after the verified clicks as a
        # recorded naked win, even when the client reports a pass.
        naked = (outcome == "pass" and result.status == "complete"
                 and not any(int(row.get(name) or 0) for name in ("prop_use_count", "level_revive_count")))
        collection = samples[group]
        if slot == len(collection):
            collection.append((result, naked))
        else:
            collection[slot] = result, naked
    for group, collection in samples.items():
        for result, naked in collection:
            state = result.checkpoints[0].state
            mask = sum(1 << i for i, tower in enumerate(state.tower_for) if tower is not None)
            tower_bias = (mask, tower_model.get("bag_high_min", 5), tower_model.get("tower_low_max", 12),
                          factors) if mask and factors else None
            rng_seed = rng.getrandbits(64)
            start_wins = 0
            for point in result.checkpoints:
                stats = counts[f"{group}:{point.name}"]
                stats["replays"] += 1
                stats["observed_naked_wins"] += naked
                wins = 0
                for index, policy in enumerate(priorities):
                    trial = continue_from(point, policy, Random(rng_seed + index), behavior, tower_bias,
                                          visible_routes=route_weights)
                    wins += trial.won and not (trial.props or trial.revives)
                stats["simulations"] += len(priorities)
                stats["simulated_naked_wins"] += wins
                if point.name == "start":
                    start_wins = wins
                stats["start_simulated_naked_wins"] += start_wins
    return {"audit": dict(audit), "takeovers": dict(counts)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replays", type=Path, nargs="+")
    parser.add_argument("--template-dir", default=default_repository())
    parser.add_argument("--config-dir", type=Path)
    parser.add_argument("--min-level", type=int, default=1)
    parser.add_argument("--max-level", type=int, default=10000)
    parser.add_argument("--trials", type=int, default=32)
    parser.add_argument("--max-takeovers", type=int, default=120, help="maximum replay count per board group")
    parser.add_argument("--reconstruct", action="store_true", help="audit the recorded action path, including supported aids")
    parser.add_argument("--client-version", help="limit reconstruction to the version of the supplied configuration")
    args = parser.parse_args()
    repository, config = repository_directory(args.template_dir), require_config(args.config_dir)
    levels = args.min_level, args.max_level
    if args.reconstruct:
        print(json.dumps(audit_reconstruction(args.replays, repository, config, levels=levels,
                                              client_version=args.client_version), ensure_ascii=False, indent=2))
        return
    model = player_model()
    if not 1 <= args.trials <= len(model.get("player_policies", ())) or args.max_takeovers < 1:
        parser.error("invalid number of profiles or replays")
    print(json.dumps(audit_replays(args.replays, repository, config,
                                   model, trials=args.trials, max_takeovers=args.max_takeovers,
                                   levels=levels), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
