"""Player-policy rollouts with legacy A/B dealing and pre-click tower exchanges."""

from __future__ import annotations

import csv
from collections import Counter
from copy import copy
from dataclasses import dataclass
from functools import lru_cache
from math import exp, isfinite, log
from pathlib import Path
from random import Random
from statistics import fmean

if __package__:
    from .sim_core.geometry import A_TILE, B_TILE, build_geometry, footprint
    from .sim_core.legacy_materialization import (
        LegacyRandom, materialize_legacy_ab,
        parse_client_tile_config, parse_level_tile_config, select_legacy_pattern_pool,
    )
    from .sim_core.online_player_simulation import FEATURE_COUNT, FEATURE_VERSION, PlayerBoard, _State
    from .config_paths import discover_config, require_config
    from .first_attempt_calibration import calibrate
    from .report_metrics import aggregate_report_rows
    from .visible_targets import continuation_moves, route_context, route_moves
else:
    from sim_core.geometry import A_TILE, B_TILE, build_geometry, footprint
    from sim_core.legacy_materialization import (
        LegacyRandom, materialize_legacy_ab,
        parse_client_tile_config, parse_level_tile_config, select_legacy_pattern_pool,
    )
    from sim_core.online_player_simulation import FEATURE_COUNT, FEATURE_VERSION, PlayerBoard, _State
    from config_paths import discover_config, require_config
    from first_attempt_calibration import calibrate
    from report_metrics import aggregate_report_rows
    from visible_targets import continuation_moves, route_context, route_moves

CONFIG = discover_config()
CONFIG_FILES = ("config_client_game", "config_client_level_fuuu_dup", "config_client_tile", "config_client_level_tile")
QUANTILES = (0, .1, .25, .5, .75, .9, .95, .99, 1)
ASSETS = (502, 503, 506, 508, 515)
TOOL_COST = {502: 600, 503: 900, 506: 900, 508: 600, 708: 1200}
FIRST_ATTEMPT_GROUP = 0
UNLIMITED_EXPANSION = 708
STRUCTURE_LABELS = range(-23, -11)


def _pipe_numbers(value):
    return tuple(int(part) for part in value.split("|"))


def _local_config(config=None):
    config = require_config(config)
    signature = tuple((config / f"{name}.csv").stat().st_mtime_ns for name in CONFIG_FILES)
    return _read_config(config, signature)


@lru_cache(maxsize=1)
def _read_config(config, signature):
    def rows(name):
        with (config / f"{name}.csv").open(encoding="utf-8-sig", newline="") as source:
            return list(csv.DictReader(source))

    game = {row["Key"]: row["Value"] for row in rows("config_client_game")}
    fuuu = {}
    for row in rows("config_client_level_fuuu_dup"):
        try:
            fuuu[int(row["LevelFuuuDup"])] = (
                _pipe_numbers(row["TowerHelpGameProgressParam"]),
                _pipe_numbers(row["TowerHelpBagTileParam"]),
            )
        except (ValueError, KeyError, AttributeError):
            continue

    catalog = parse_client_tile_config((config / "config_client_tile.csv").read_text(encoding="utf-8-sig"))
    ranges = parse_level_tile_config((config / "config_client_level_tile.csv").read_text(encoding="utf-8-sig"))
    return (
        (_pipe_numbers(game["tower_help_game_progress_param"]), _pipe_numbers(game["tower_help_bag_tile_param"])),
        fuuu, ranges, catalog, game.get("tower_help_random_switch", "T") == "T",
        int(game.get("hide_tile_help_type", 1)), max(1, min(7, int(game.get("coreplay_stage_num", 7)))),
        game.get("prop_ingame_extraspace_switch") == "T",
    )


def _deal(board, params, level_index, catalog, ranges):
    slots = [tile.tile_id for tile in board.tiles]
    a = [i for i, label in enumerate(slots) if label == A_TILE]
    b = [i for i, label in enumerate(slots) if label == B_TILE]
    if len(a) % 3 or len(b) % 3:
        raise ValueError(f"{board.template_id} 的 A/B 占位数量无法分成完整三消组。")
    if a or b:
        pool = select_legacy_pattern_pool(
            level_index=level_index, level_tile_rows=ranges,
            available_tile_ids=catalog.available_tile_ids, normal_tile_ids=catalog.normal_tile_ids,
            dup_a_types=params.a_kinds if a else 0, dup_b_types=params.b_kinds if b else 0,
            dup_seed=params.seed,
        )
        deal = materialize_legacy_ab(
            pattern_pool=pool.pattern_pool, a_positions=a, b_positions=b,
            dup_a_types=params.a_kinds if a else 0, dup_b_types=params.b_kinds if b else 0,
            dup_seed=params.seed,
        )
        for index, label in deal.a_assignments + deal.b_assignments:
            slots[index] = label
    return _finish_labels(board, slots, catalog)


def _finish_labels(board, slots, catalog):
    if len(slots) != len(board.tiles):
        raise ValueError(f"{board.template_id} 的模拟牌面张数与模板不一致。")
    if any(label not in STRUCTURE_LABELS and not 1000 <= label < 9000 for label in slots):
        raise ValueError(f"{board.template_id} 包含当前模拟未覆盖的牌型。")
    structure_types = list(dict.fromkeys(label for label in slots if label in STRUCTURE_LABELS))
    if structure_types:
        used = set(slots)
        available = [label for label in catalog.normal_tile_ids if label not in used]
        if not available:
            available = list(catalog.normal_tile_ids)
        if not available:
            raise ValueError(f"{board.template_id} 的结构块在客户端基本图案池中没有可用图案。")
        # With no configured icon-specific player coefficients, the ordering
        # of the selected icons is immaterial to play. Keep the same
        # group identity and cycle the pool only when it is exhausted.
        remap = {label: available[index % len(available)] for index, label in enumerate(structure_types)}
        slots = [remap.get(label, label) for label in slots]
    if not slots or any(count % 3 for count in Counter(slots).values()):
        raise ValueError(f"{board.template_id} 初始化后有图案无法组成完整三消组。")
    return list(slots)


@dataclass
class OldLuck:
    rng: LegacyRandom
    progress_factors: tuple[int, ...]
    bag_factors: tuple[int, ...]
    duplicate_luck: int
    dda: int
    switch: bool
    hidden_type: int

    def helps(self, progress, bag_size):
        progress_factor = self.progress_factors[min(len(self.progress_factors) - 1,
                                                    progress // (100 // len(self.progress_factors)))]
        bag_factor = self.bag_factors[bag_size] if bag_size < len(self.bag_factors) else 100
        tower = min(100, max(0, progress_factor * bag_factor * self.duplicate_luck // 10000))
        return self.rng.get_random(100) <= tower + self.dda


class State(_State):
    def __init__(self, board, towers, tower_for, stage_count, *, can_expand=True):
        super().__init__(board)
        self.towers = towers
        self.tower_for = tower_for
        self.slot_for_identity = list(range(len(board.labels)))
        self.identity_at_slot = list(range(len(board.labels)))
        self.bag_order = []
        self.undo_candidate = None
        self.staging = [[] for _ in range(stage_count)]
        self.capacity = 7
        self.can_expand = can_expand
        self.pressure_count = 0
        self.first_dead_end = None

    def stage_tops(self):
        return [stack[-1] for stack in self.staging if stack]

    def released(self, index):
        if not self.board.dependents[index]:
            return ()
        remaining = ~self.removed
        upper = 1 << index
        return tuple(lower for lower in self.board.dependents[index]
                     if remaining & (1 << lower) and self.board.blockers[lower] & remaining == upper)

    def progress(self):
        eliminated = self.removed.bit_count() - self.size - sum(map(len, self.staging))
        return max(0, 100 * eliminated // len(self.board.labels))

    @property
    def won(self):
        return super().won and not any(self.staging)

    def record_pressure(self):
        if self.size != self.capacity - 1:
            return
        self.pressure_count += 1
        if self.first_dead_end is None and not any(
            self.bag[self.board.labels[index]] == 2 for index in (*self.available, *self.stage_tops())
        ):
            self.first_dead_end = self.progress()

    def swap(self, first, second):
        if first == second:
            return
        labels = self.board.labels
        for pos, other in ((first, second), (second, first)):
            if self.exposed_cells[pos] >= 2:
                self._change_recognizable(labels[pos], -1)
                self._change_recognizable(labels[other], 1)
        labels[first], labels[second] = labels[second], labels[first]
        before, after = self.identity_at_slot[first], self.identity_at_slot[second]
        self.identity_at_slot[first], self.identity_at_slot[second] = after, before
        self.slot_for_identity[before], self.slot_for_identity[after] = second, first

    def fork(self):
        branch = copy(self)
        branch.board = PlayerBoard(self.board.labels.copy(), self.board.blockers, self.board.dependents,
                                   self.board.face_covers, self.board.positions)
        branch.available = self.available.copy()
        branch.exposed_cells = self.exposed_cells.copy()
        branch.recognizable_labels = self.recognizable_labels.copy()
        branch.slot_for_identity = self.slot_for_identity.copy()
        branch.identity_at_slot = self.identity_at_slot.copy()
        branch.bag = self.bag.copy()
        branch.bag_order = self.bag_order.copy()
        branch.staging = [stack.copy() for stack in self.staging]
        return branch

    def covered_tower_top(self, index):
        tower = self.tower_for[index]
        if tower is None:
            return None
        remaining = ~self.removed
        return next((pos for pos in self.towers[tower]
                     if pos != index and remaining & (1 << pos) and pos not in self.available), None)

    def old_luck_swap(self, index, luck, *, observed_help=None):
        if not luck.switch:
            return
        top = self.covered_tower_top(index)
        if top is None:
            return
        tower = self.tower_for[index]
        remaining = ~self.removed
        helps = luck.helps(self.progress(), self.size) if observed_help is None else observed_help
        labels = self.board.labels
        visible = Counter(labels[pos] for pos in (self.available - {index}) if self.tower_for[pos] != tower)
        visible.update(labels[pos] for pos in self.stage_tops())
        hidden_tower = []
        hidden_board = []
        for pos in reversed(self.slot_for_identity):
            if not remaining & (1 << pos) or pos in self.available:
                continue
            if self.tower_for[pos] is not None:
                hidden_tower.append(pos)
            elif luck.hidden_type == 2 and self.exposed_cells[pos] == 0:
                hidden_board.append(pos)
        hidden = hidden_tower + hidden_board

        if helps:
            # The client increments the clicked label only if already in the bag.
            bag = self.bag.copy()
            if bag[labels[index]]:
                bag[labels[index]] += 1
            target = next((pos for pos in hidden if bag[labels[pos]] == 2), None)
            if target is None:
                target = next((pos for pos in hidden if bag[labels[pos]] + visible[labels[pos]] >= 2), None)
        else:
            target = next((pos for pos in hidden if not self.bag[labels[pos]] and not visible[labels[pos]]), None)
            if target is None:
                target = next((pos for pos in hidden if not self.bag[labels[pos]]), None)
        if target is not None:
            self.swap(top, target)

    def _record_insertion(self, index, old_count):
        label = self.board.labels[index]
        if old_count == 2:
            self.bag_order = [pos for pos in self.bag_order if self.board.labels[pos] != label]
        else:
            stop = next((i + 1 for i in range(len(self.bag_order) - 1, -1, -1)
                         if self.board.labels[self.bag_order[i]] == label), len(self.bag_order))
            self.bag_order.insert(stop, index)

    def _insert_into_bag(self, index):
        label = self.board.labels[index]
        if self.bag[label] == 2:
            del self.bag[label]
            self.size -= 2
        else:
            self.bag[label] += 1
            self.size += 1

    def play(self, index, luck):
        label = self.board.labels[index]
        old_count = self.bag[label]
        if luck is not None:
            self.old_luck_swap(index, luck)
        if index in self.available:
            self._remove_from_board(index)
        else:
            stack = next(stack for stack in self.staging if stack and stack[-1] == index)
            stack.pop()
        self._insert_into_bag(index)
        self._record_insertion(index, old_count)
        self.last_click = index
        self.undo_candidate = index if old_count != 2 else None
        self.record_pressure()

    def _move_to_staging(self, position):
        min(self.staging, key=len).append(position)

    def _stage_bag_tile(self, pos):
        self.bag_order.remove(pos)
        label = self.board.labels[pos]
        self.bag[label] -= 1
        if not self.bag[label]:
            del self.bag[label]
        self.size -= 1
        self._move_to_staging(pos)

    def revive(self, tiles=3):
        # Ordinary bag spring intervention. The actual offer may vary by player/config.
        for _ in range(min(tiles, self.size)):
            self._stage_bag_tile(self.bag_order[-1])
        self.undo_candidate = None

    def _remove_from_board(self, index):
        self.available.discard(index)
        self.available.update(self.released(index))
        self.removed |= 1 << index
        self.visible_area -= self.exposed_cells[index]
        if self.exposed_cells[index] >= 2:
            self._change_recognizable(self.board.labels[index], -1)
        self.exposed_cells[index] = 0
        for lower in self.board.dependents[index]:
            if self.removed & (1 << lower):
                continue
            before = self.exposed_cells[lower]
            after = sum(not (cover & ~self.removed) for cover in self.board.face_covers[lower])
            self.visible_area += after - before
            self.exposed_cells[lower] = after
            if before < 2 <= after:
                self._change_recognizable(self.board.labels[lower], 1)

    def apply_prop(self, asset, rng):
        previous = self.undo_candidate
        self.undo_candidate = None
        if asset == 502:
            if not self.bag_order:
                return False
            self._stage_bag_tile(previous if previous in self.bag_order else self.bag_order[-1])
            return True
        if asset in (508, UNLIMITED_EXPANSION):
            if not self.can_expand or self.capacity >= 8:
                return False
            self.capacity += 1
            return True
        if asset == 515:
            # Replay evidence does not identify the configured shuffle subtype.
            live = [index for index in range(len(self.board.labels)) if not self.removed & (1 << index)]
            if len(live) < 2:
                return False
            for i in range(len(live) - 1, 0, -1):
                self.swap(live[i], live[rng.randrange(i + 1)])
            return True
        if asset == 506:
            if not self.available:
                return False
            initial = sorted(self.available)
            for _ in range(3):
                if not initial:
                    initial = sorted(self.available)
                    if not initial:
                        break
                chosen = max(initial, key=lambda index: len(self.released(index)))
                initial.remove(chosen)
                self._remove_from_board(chosen)
                self._move_to_staging(chosen)
            return True
        if asset == 503:
            remaining = ~self.removed
            board_order = [i for i in self.slot_for_identity if remaining & (1 << i)]
            ordered = list(reversed(self.bag_order)) + sorted(self.available) + self.stage_tops() + board_order
            if not ordered:
                return False
            labels = self.board.labels
            label = labels[ordered[0]]
            for _ in range(3 - self.bag[label]):
                visible = max((i for i in self.available if labels[i] == label), default=None)
                core = visible if visible is not None else next((i for i in board_order if labels[i] == label), None)
                if core is not None:
                    board_order.remove(core)
                    self._remove_from_board(core)
                else:
                    for stack in reversed(self.staging):
                        found = next((pos for pos in reversed(stack) if labels[pos] == label), None)
                        if found is not None:
                            stack.remove(found)
                            break
            self.bag_order = [i for i in self.bag_order if self.board.labels[i] != label]
            self.size -= self.bag.pop(label, 0)
            return True
        return False

    def choices(self):
        stage = self.stage_tops()
        if not stage and self.capacity == 7:
            return super().options()
        labels = self.board.labels
        candidates = sorted(self.available) + stage
        clickable = Counter(labels[pos] for pos in candidates)
        free = self.capacity - self.size
        remaining = ~self.removed
        positions = self.board.positions
        last = positions[self.last_click] if self.last_click is not None else None
        diverse = len(set(self.recognizable_labels) | {labels[index] for index in stage}) >= 8
        crowded = self.visible_area + 4 * len(stage) >= 64
        options = {}
        for pos in candidates:
            label = labels[pos]
            count = self.bag[label]
            affordable = clickable[label] >= 3 - count and free >= 3 - count
            dependents = self.board.dependents[pos] if pos in self.available else ()
            released = self.released(pos) if dependents else ()
            releases_target = approaches_target = False
            if free >= 2:
                for lower in dependents:
                    if self.exposed_cells[lower] < 2 or not self.bag[labels[lower]]:
                        continue
                    covers = (self.board.blockers[lower] & remaining).bit_count()
                    releases_target |= covers == 1
                    approaches_target |= covers == 2
            near = last is not None and abs(positions[pos][0] - last[0]) + abs(positions[pos][1] - last[1]) <= 4
            options[pos] = (
                int(count == 2)
                | int(count == 1) << 1
                | int(count == 0 and clickable[label] >= 3) << 2
                | int(bool(released)) << 3
                | int(free == 1 and count != 2) << 4
                | int(free <= 3 and affordable) << 5
                | int(free == 2 and count != 2 and not affordable) << 6
                | int(count < 2 and any(self.exposed_cells[lower] >= 2 and labels[lower] == label
                                         for lower in released)) << 7
                | int(near) << 8
                | int(diverse and count == 2) << 9
                | int(crowded and count == 0 and affordable) << 10
                | int(releases_target) << 11
                | int(approaches_target) << 12
            )
        return options


def visible_match_possible(state):
    """Check whether currently clickable tiles can complete a group in the free space."""
    labels = state.board.labels
    counts = Counter(labels[i] for i in (*state.available, *state.stage_tops()))
    free = state.capacity - state.size
    return any(3 - state.bag[label] <= min(free, count) for label, count in counts.items())


def _first_aid_weights(rows):
    by_context = {(row["bag"], row["match_possible"]): row for row in rows}
    weights = {}
    for bag in {key[0] for key in by_context}:
        without = by_context.get((bag, False))
        with_match = by_context.get((bag, True))
        if not without or not with_match or min(without["opportunities"], with_match["opportunities"]) < 250:
            continue
        total = without["opportunities"] + with_match["opportunities"]
        for match, row in ((False, without), (True, with_match)):
            values = []
            for asset in map(str, ASSETS):
                conditional = row.get(asset, 0) / row["opportunities"]
                marginal = (without.get(asset, 0) + with_match.get(asset, 0)) / total
                # Preserve the surface-specific rate, softening ratios for rare actions.
                ratio = (conditional + .0007) / (marginal + .0007)
                values.append(max(.2, min(4, ratio)) * (1 if match else 1.8))
            weights[bag, match] = tuple(values)
    return weights


def first_aid_trace_key(state):
    return state.capacity - state.size, min(3, int(state.progress() // 25)), visible_match_possible(state)


def revival_context(state, revives):
    return state.progress() >= 50, revives > 0, state.capacity


class Behavior:
    """Replay-based context distributions for timing and intervention decisions."""

    def __init__(self, payload, *, first_aid_context=(), first_aid_trace=()):
        self.click_timing = {(x["bag"], x["surface"]): x["quantiles"]
                             for x in payload.get("click_intervals_ms", ())}
        self.props = {(x["bag"], x["surface"], x["retry"]): x for x in payload.get("prop_trigger", ())}
        self.first_aid_weights = _first_aid_weights(first_aid_context)
        self.first_aid_bags = {bag for bag, _ in self.first_aid_weights}
        self.first_aid_trace = {(row["free"], row["progress_band"], row["match_possible"]): row
                                for row in first_aid_trace if row["opportunities"] >= 250}
        self.revives = {x["retry"]: x for x in payload.get("revive_accept", ())}
        self.revive_contexts = {(row["late"], row["repeated"], row["capacity"]): row
                                for row in payload.get("revive_context", ())}
        self.first_timing = {(x["bag"], x["surface"], x["finishes"]): x["quantiles"]
                             for x in payload.get("first_attempt_timing_ms", ())}
        self.overhead = {row["phase"]: row["quantiles"]
                         for row in payload.get("foreground_overhead_ms", ())}
        time_ratio = payload.get("foreground_time_ratio")
        self.foreground_time_ratio = (time_ratio if isinstance(time_ratio, (int, float))
                                      and isfinite(time_ratio) and time_ratio > 0 else None)

    @staticmethod
    def _rate(row):
        return row["uses"] / row["opportunities"] if row and row["opportunities"] > 0 else 0.0

    @staticmethod
    def _adjust_odds(probability, multiplier):
        return probability * multiplier / (1 - probability + probability * multiplier)

    @staticmethod
    def _surface(visible_count):
        return 0 if visible_count <= 8 else 1 if visible_count <= 15 else 2

    def seconds(self, bag, visible_count, percentile, *, finishes=None):
        surface = self._surface(visible_count)
        row = (self.first_timing.get((bag, surface, finishes))
               or self.first_timing.get((bag, -1, finishes))
               or self.click_timing.get((bag, surface)) or self.click_timing.get((bag, -1)))
        return self._sample_seconds(row, percentile)

    @staticmethod
    def _sample_seconds(row, percentile):
        if row is None or len(row) != len(QUANTILES) - 2:
            return 0.0
        values = (max(0, row[0] / 2), *row, row[-1])
        for upper in range(1, len(QUANTILES)):
            if percentile <= QUANTILES[upper]:
                fraction = (percentile - QUANTILES[upper - 1]) / (QUANTILES[upper] - QUANTILES[upper - 1])
                return (values[upper - 1] + fraction * (values[upper] - values[upper - 1])) / 1000
        return row[-1] / 1000

    def phase_seconds(self, phase, rng):
        if phase not in self.overhead:
            return 0.0
        return self._sample_seconds(self.overhead[phase], rng.random())

    def elapsed_seconds(self, duration, won, rng):
        if not self.overhead:
            return duration * (self.foreground_time_ratio or 1)
        return int(duration + self.phase_seconds("first_click", rng)
                   + self.phase_seconds("end_win" if won else "end_fail", rng))

    def prop_options(self, state, retry, *, first_aid=False):
        count = len(state.available) + len(state.stage_tops())
        bag = state.size
        row = self.props.get((bag, self._surface(count), retry)) or self.props.get((bag, -1, retry))
        if not row or row.get("opportunities", 0) <= 0:
            return (), 0
        weights = [row.get(f"asset_{asset}", 0) for asset in ASSETS]
        if first_aid and bag in self.first_aid_bags and bag < state.capacity:
            adjustment = self.first_aid_weights[bag, visible_match_possible(state)]
            weights = [weight * multiplier for weight, multiplier in zip(weights, adjustment, strict=True)]
        if first_aid and self.first_aid_trace:
            observed = self.first_aid_trace.get(first_aid_trace_key(state))
            if observed is not None:
                prior = 250
                chances = [(observed.get(f"asset_{asset}", 0) + prior * weight / row["opportunities"])
                           for asset, weight in zip(ASSETS, weights, strict=True)]
                return chances, observed["opportunities"] + prior
        return weights, row["opportunities"]

    def prop(self, state, retry, rng, *, first_aid=False, odds_multiplier=1.0, asset_biases=None):
        weights, opportunities = self.prop_options(state, retry, first_aid=first_aid)
        if not opportunities:
            return None
        total = sum(weights)
        threshold = (total if odds_multiplier == 1.0 else opportunities * self._adjust_odds(
            min(1.0, total / opportunities), odds_multiplier))
        if rng.random() * opportunities >= threshold:
            return None
        if asset_biases:
            weights = [weight * asset_biases.get(str(asset), 1.0)
                       for asset, weight in zip(ASSETS, weights, strict=True)]
        return rng.choices(ASSETS, weights=weights)[0]

    def revive(self, retry, rng, *, odds_multiplier=1.0):
        probability = self._rate(self.revives.get(retry))
        return rng.random() < self._adjust_odds(probability, odds_multiplier)

    def revival_tiles(self, state, revives, rng, *, odds_multiplier=1.0):
        context = self.revive_contexts.get(revival_context(state, revives)) if self.revive_contexts else None
        if context is None:
            return 3 if self.revive(FIRST_ATTEMPT_GROUP, rng, odds_multiplier=odds_multiplier) else 0
        if rng.random() >= self._adjust_odds(self._rate(context), odds_multiplier):
            return 0
        if context.get("moves"):
            counts = context["moves"]
            return int(rng.choices(tuple(counts), weights=tuple(counts.values()))[0])
        return 3


def _geometry(template):
    graph = build_geometry(template)
    faces = [footprint(tile) for tile in template.tiles]
    blockers = tuple(sum(1 << i for i in group) for group in graph.direct_blockers)
    face_masks = tuple(
        tuple(sum(1 << upper for upper in group if cell in faces[upper]) for cell in sorted(faces[index]))
        for index, group in enumerate(graph.direct_blockers)
    )
    dependents = tuple(tuple(sorted(group)) for group in graph.direct_blocked_tiles)
    positions = tuple((tile.x, tile.y) for tile in template.tiles)
    tower_for = tuple(tile.tower_index for tile in template.tiles)
    # Z ties follow the reverse serialization scan of PrepareCurTowerTopTile.
    towers = tuple(tuple(sorted(tower.member_indices, key=lambda i: (template.tiles[i].z, i), reverse=True))
                   for tower in template.towers)
    return blockers, dependents, face_masks, positions, tower_for, towers


def _priority_tables(coefficients):
    if len(coefficients) != FEATURE_COUNT or any(not isfinite(x) or abs(x) > 20 for x in coefficients):
        raise ValueError("玩家策略权重格式无效。")

    def table(values):
        weights = [1.0]
        for alpha in values:
            factor = exp(alpha)
            weights.extend(weight * factor for weight in weights[:])
        return tuple(weights)

    return table(coefficients[:7]), table(coefficients[7:])


def _sample_policy_indexes(weights, trials, rng):
    population = range(len(weights))
    rank = sorted(population, key=lambda i: log(-log(max(rng.random(), 1e-300))) - log(weights[i]))
    indexes = rank[:trials]
    if trials > len(rank):
        indexes.extend(rng.choices(population, weights=weights, k=trials - len(rank)))
    rng.shuffle(indexes)
    return indexes


def _level_profile_weights(profiles, weights, level_index):
    """Reweight a shared research pool from observed positions, with a global fallback."""
    if level_index is None:
        return weights
    band = max(1, min(7, level_index // 250))
    shares = []
    for profile in profiles:
        counts = profile.get("level_bands", {})
        total = sum(counts.values())
        local = sum(count * max(0, 1 - abs(min(7, int(rung)) - band) / 2)
                    for rung, count in counts.items())
        shares.append(local / total if total else None)
    observed = [share for share in shares if share is not None]
    if not observed or (mean := fmean(observed)) <= 0:
        return weights
    return [weight if share is None else weight * (.5 + .5 * min(3, share / mean))
            for weight, share in zip(weights, shares, strict=True)]


DEAD_END_WEIGHT = (1.0, exp(-4), exp(-2), exp(-1))


def visible_route_weights(model):
    if model.get("version") != 1:
        return {}
    return {(row["bag_bucket"], row["late"]): tuple(row["weights"]) for row in model.get("click_weights", ())}


def _visible_dead_ends(state, candidates):
    """Find pressure moves with no visible match before the last slot fills."""
    free = state.capacity - state.size
    if not 1 <= free <= 3:
        return set()
    if free == 1:
        return {pos for pos, code in candidates.items() if not code & 1} if any(
            code & 1 for code in candidates.values()
        ) else set()

    labels = state.board.labels
    bag = state.bag
    visible = Counter(labels[pos] for pos in candidates)
    left = free - 1
    ready_labels = {label for label, count in visible.items() if 3 - bag[label] <= min(left, count)}
    dead_ends = set()
    for pos, code in candidates.items():
        chosen = labels[pos]
        if code & 1 or len(ready_labels) > (chosen in ready_labels):
            continue
        if 2 - bag[chosen] <= min(left, visible[chosen] - 1):
            continue
        # The simulated player may identify a face already showing at least
        # half its area. Fully hidden faces contribute no known match.
        reveals = Counter(labels[lower] for lower in state.released(pos) if state.exposed_cells[lower] >= 2)
        if any(3 - bag[label] - (label == chosen) <= min(left, visible[label] + count - (label == chosen))
               for label, count in reveals.items()):
            continue
        dead_ends.add(pos)
    return dead_ends if len(dead_ends) < len(candidates) else set()


def _visible_match_routes(state, candidates):
    labels = state.board.labels
    surface = Counter(labels[pos] for pos in candidates)
    free = state.capacity - state.size
    # All choices have one of two remaining capacities. Count unchanged
    # routes once, then update only the selected and newly released faces.
    initial = {}
    routes = {}
    bag = state.bag
    for pos, code in candidates.items():
        chosen = labels[pos]
        matches = bool(code & 1)
        free_after = free + 2 if matches else free - 1
        if free_after not in initial:
            initial[free_after] = {face for face, count in surface.items()
                                   if 3 - bag[face] <= min(free_after, count)}
        ready = initial[free_after]
        available = len(ready) - (chosen in ready)
        if available < 2:
            revealed = {}
            if pos in state.available and state.board.dependents[pos]:
                for lower in state.released(pos):
                    if state.exposed_cells[lower] >= 2:
                        label = labels[lower]
                        revealed[label] = revealed.get(label, 0) + 1
            needed = 3 if matches else 2 - bag[chosen]
            available += needed <= min(free_after, surface[chosen] - 1 + revealed.pop(chosen, 0))
            for label, count in revealed.items():
                if label not in ready and 3 - bag[label] <= min(free_after, surface[label] + count):
                    available += 1
        routes[pos] = min(2, available)
    return routes


def _click_weights(state, candidates, priorities, tower_bias=None, *, visible_routes=None, target_weights=None,
                   continuation_weights=None):
    low, high = priorities
    weights = [low[code & 127] * high[code >> 7] for code in candidates.values()]
    dead_ends = _visible_dead_ends(state, candidates)
    if dead_ends:
        risk_weight = DEAD_END_WEIGHT[state.capacity - state.size]
        weights = [weight * risk_weight if pos in dead_ends else weight
                   for pos, weight in zip(candidates, weights)]
    if tower_bias is not None:
        mask, bag_high_min, tower_low_max, factors = tower_bias
        remaining = mask & ~state.removed
        factor = factors.get((state.size >= bag_high_min, remaining.bit_count() <= tower_low_max), 1.0)
        weights = [weight * factor if remaining & (1 << pos) else weight
                   for pos, weight in zip(candidates, weights)]
    if visible_routes and 2 <= state.capacity - state.size <= 4:
        multipliers = visible_routes.get((state.size // 2, state.progress() >= 50))
        if multipliers is not None:
            routes = _visible_match_routes(state, candidates)
            weights = [weight * multipliers[routes[pos]] for pos, weight in zip(candidates, weights)]
    if target_weights and 2 <= state.capacity - state.size <= 4:
        multiplier = target_weights.get(route_context(state), 1)
        if multiplier != 1:
            moves = route_moves(state)
            weights = [weight * multiplier if pos in moves else weight for pos, weight in zip(candidates, weights)]
    if continuation_weights and 2 <= state.capacity - state.size <= 4:
        multiplier = continuation_weights.get(route_context(state), 1)
        if multiplier != 1:
            moves = continuation_moves(state)
            weights = [weight * multiplier if pos in moves else weight for pos, weight in zip(candidates, weights)]
    return weights


def _play_index(state, priorities, rng, tower_bias=None, *, visible_routes=None, target_weights=None,
                continuation_weights=None):
    candidates = state.choices()
    weights = _click_weights(state, candidates, priorities, tower_bias,
                             visible_routes=visible_routes, target_weights=target_weights,
                             continuation_weights=continuation_weights)
    return rng.choices(tuple(candidates), weights=weights)[0]


@dataclass(frozen=True)
class Trial:
    won: bool
    pressure: int
    dead_end: int | None
    seconds: float
    props: int
    revives: int
    assets: tuple[int, ...] = ()
    failed: bool = False
    full_bags: int = 0
    first_full_progress: float | None = None
    remaining_fraction: float = 0.0
    clicks: int = 0
    triple_clicks: int = 0
    search_seconds: float = 0.0
    match_seconds: float = 0.0
    tool_seconds: float = 0.0
    revive_seconds: float = 0.0

    def costs(self, *, unlimited_life=False):
        life = (100 if unlimited_life else 200) if self.failed else 0
        return life, sum(TOOL_COST.get(asset, 0) for asset in self.assets), 900 * self.revives


def _rollout(state, priorities, rng, behavior, luck, tower_bias=None, *, expansion_at=None, visible_routes=None,
             habits=None, target_weights=None, continuation_weights=None, on_full_bag=None,
             on_click=None, prior_clicks=0):
    duration = 0.0
    assets = []
    revives = clicks = 0
    triple_clicks = 0
    search_seconds = match_seconds = tool_seconds = revive_seconds = 0.0
    failed = False
    expanded = False
    aid_seed = rng.getrandbits(64)
    aid_rng = Random(aid_seed)
    timing = Random(rng.getrandbits(64))
    tempo = timing.random() if behavior.click_timing else None
    individual = habits or {}
    prop_odds = individual.get("prop_odds", 1.0)
    revive_odds = individual.get("revive_odds", 1.0)
    click_tempo = individual.get("tempo", 1.0)
    follow_up_prop = getattr(behavior, "follow_up_prop", None)
    prepare_attempt = getattr(behavior, "prepare_attempt", None)
    if prepare_attempt is not None:
        # Separate budget draw leaves click and tool streams reproducible.
        prepare_attempt(state, Random(aid_seed ^ 0x7D7A7C8B5697C831))
    full_bags = 0
    first_full_progress = None
    for _ in range(len(state.board.labels) * 3 + 12):
        if state.won:
            break
        if clicks == expansion_at and not expanded and state.apply_prop(UNLIMITED_EXPANSION, aid_rng):
            assets.append(UNLIMITED_EXPANSION)
            expanded = True
        if state.size >= state.capacity:
            full_bags += 1
            if first_full_progress is None:
                first_full_progress = state.progress() / 100
            revival_tiles = behavior.revival_tiles(state, revives, aid_rng, odds_multiplier=revive_odds) if revives < 3 else 0
            if on_full_bag is not None:
                on_full_bag(state, revives, revival_tiles)
            if revival_tiles:
                state.revive(revival_tiles)
                revives += 1
                seconds = behavior.phase_seconds("revive", timing)
                revive_seconds += seconds
                duration += seconds
            else:
                failed = True
                break
        elif not state.available and not state.stage_tops():
            break
        if len(assets) < 10 and behavior.props:
            used_manual_aid = len(assets) > expanded or revives > 0
            asset = behavior.prop(
                state, FIRST_ATTEMPT_GROUP, aid_rng,
                first_aid=clicks + prior_clicks > 0 and not used_manual_aid,
                odds_multiplier=individual.get("post_prop_odds", prop_odds) if used_manual_aid else prop_odds,
                asset_biases=individual.get("post_asset_biases") if used_manual_aid else None,
            )
            while asset is not None:
                free_before = state.capacity - state.size
                if not state.apply_prop(asset, aid_rng):
                    break
                assets.append(asset)
                if prepare_attempt is not None:
                    state.items_used_so_far += asset in ASSETS
                seconds = behavior.phase_seconds("tool", timing)
                tool_seconds += seconds
                duration += seconds
                if state.won or follow_up_prop is None or len(assets) >= 10:
                    break
                asset = follow_up_prop(state, asset, free_before, aid_rng,
                                       odds_multiplier=individual.get("post_prop_odds", prop_odds),
                                       asset_biases=individual.get("post_asset_biases"))
            if state.won:
                break
        selected = _play_index(state, priorities[state.size >= state.capacity - 2], rng, tower_bias,
                               visible_routes=visible_routes, target_weights=target_weights,
                               continuation_weights=continuation_weights)
        finishes = state.bag[state.board.labels[selected]] == 2
        triple_clicks += finishes
        if tempo is not None:
            visible = len(state.available) + len(state.stage_tops())
            percentile = tempo if timing.random() < .65 else timing.random()
            if clicks + prior_clicks or not behavior.overhead:
                seconds = click_tempo * behavior.seconds(state.size, visible, percentile, finishes=finishes)
                if finishes:
                    match_seconds += seconds
                else:
                    search_seconds += seconds
                duration += seconds
        state.play(selected, luck)
        clicks += 1
        if on_click is not None:
            on_click(state, clicks)
    duration = behavior.elapsed_seconds(duration, state.won, timing)
    remaining = len(state.board.labels) - state.removed.bit_count() + state.size + sum(map(len, state.staging))
    return Trial(state.won, state.pressure_count, state.first_dead_end, duration,
                 len(assets), revives, tuple(assets), failed, full_bags, first_full_progress,
                 remaining / len(state.board.labels), clicks, triple_clicks,
                 search_seconds, match_seconds, tool_seconds, revive_seconds)


def build_engine(model_payload, *, config_directory=None, target_weights=None, continuation_weights=None):
    if model_payload.get("production_model"):
        if __package__:
            from .production_model import build_production_engine
        else:
            from production_model import build_production_engine
        return build_production_engine(model_payload, config_directory=config_directory,
                                       target_weights=target_weights, continuation_weights=continuation_weights)
    if model_payload.get("feature_version") != FEATURE_VERSION:
        raise ValueError("玩家点击模型与当前模拟特征版本不一致。")
    profiles = model_payload.get("player_policies", ())
    weights = [float(profile.get("weight", 1)) for profile in profiles]
    if not weights or any(not isfinite(weight) or weight <= 0 for weight in weights):
        raise ValueError("玩家点击模型缺少有效的玩家风格。")

    @lru_cache(maxsize=None)
    def policy(i):
        profile = profiles[i]
        regular = _priority_tables(profile["coefficients"])
        pressure = profile.get("pressure_coefficients")
        return regular, _priority_tables(pressure) if pressure is not None else regular

    behavior = Behavior(model_payload.get("behavior", {}),
                        first_aid_context=model_payload.get("first_aid_context", ()),
                        first_aid_trace=model_payload.get("first_aid_trace", ()))
    tower_model = model_payload.get("tower_choices", {})
    tower_factors = {(row["bag_high"], row["tower_low"]): exp(row["log_multiplier"])
                     for row in tower_model.get("bias_by_context", ())}
    route_model = model_payload.get("visible_routes", {})
    route_weights = visible_route_weights(route_model)
    default, fuuu, ranges, catalog, tower_on, hidden_type, stage_count, can_expand = _local_config(config_directory)
    expansion = model_payload.get("unlimited_space", {})
    expansion_probability = expansion.get("probability", 0) if can_expand else 0
    activation_counts = expansion.get("activation_counts", (1, 0))
    activation_total = sum(activation_counts)

    @lru_cache(maxsize=8)
    def geometry(template):
        return _geometry(template)

    @lru_cache(maxsize=32)
    def sampling_weights(level_index):
        if not model_payload.get("weight_player_profiles_by_level"):
            return weights
        return _level_profile_weights(profiles, weights, level_index)

    def estimate(board, entry, params, trials, entropy, baseline=None, progress=None, *, materialized_labels=None,
                 on_full_bag=None):
        if trials <= 0:
            raise ValueError("模拟局数必须大于 0。")
        if entry.seed_group is not None and entry.seed_group > 0:
            raise ValueError(f"{board.template_id} 使用分组 Seed，当前局面复现仅支持普通 Seed。")
        if any(tile.has_debuff_index for tile in board.tiles):
            raise ValueError(f"{board.template_id} 包含特殊牌效果，当前局面复现不支持。")
        level_index = getattr(entry, "level_index", None)
        strategy = getattr(entry, "fuuu", None)
        factors = fuuu.get(strategy, default)
        if not 0 < len(factors[0]) < 100 or len(factors[1]) < 7:
            factors = default
        dda = 0 if baseline is None else baseline
        try:
            labels = (
                _deal(board, params, level_index or 300, catalog, ranges)
                if materialized_labels is None
                else _finish_labels(board, materialized_labels, catalog)
            )
        except ValueError as exc:
            raise ValueError(f"{board.template_id} 初始牌面无法复现：{exc}") from exc
        blockers, dependents, face_masks, positions, tower_for, towers = geometry(board)
        enabled = tower_on and bool(towers)
        tower_mask = sum(1 << index for index, tower in enumerate(tower_for) if tower is not None)
        tower_bias = (tower_mask, tower_model.get("bag_high_min", 5), tower_model.get("tower_low_max", 12),
                      tower_factors) if tower_mask and tower_factors else None

        def initial():
            player_board = PlayerBoard(labels.copy(), blockers, dependents, face_masks, positions)
            state = State(player_board, towers, tower_for, stage_count, can_expand=can_expand)
            state.level_index = level_index
            state.a_kinds = params.a_kinds
            luck = OldLuck(LegacyRandom(1611232022 + params.seed), *factors, params.luck,
                           dda, enabled, hidden_type) if enabled else None
            return state, luck

        rng = Random(entropy)
        expansion_rng = Random(entropy ^ 0xFCC743C0172DB028)
        indexes = _sample_policy_indexes(sampling_weights(level_index), trials, rng)
        distinct_players = len(set(indexes))
        simulations = []
        naked_wins = 0
        for completed, i in enumerate(indexes, 1):
            choices = policy(i)
            entropy_i = rng.getrandbits(64)
            state, luck = initial()
            expansion_at = None
            if expansion_probability and expansion_rng.random() < expansion_probability:
                expansion_at = int(expansion_rng.randrange(activation_total) >= activation_counts[0])
            played = _rollout(state, choices, Random(entropy_i), behavior, luck, tower_bias,
                              expansion_at=expansion_at, visible_routes=route_weights, habits=profiles[i].get("habits"),
                              target_weights=target_weights, continuation_weights=continuation_weights,
                              on_full_bag=on_full_bag)
            simulations.append(played)
            naked_wins += played.won and not played.props and not played.revives
            if progress is not None and (completed % 50 == 0 or completed == trials):
                progress(completed, trials)

        mean_props = fmean(t.props for t in simulations)
        mean_revives = fmean(t.revives for t in simulations)
        notes = []
        if enabled:
            notes.append("塔换牌使用本地旧 L 配置。个人历史胜率和 IAP 保护没有接入。")
            if baseline is None:
                notes.append("未提供个人历史 DDA，按本地默认增量 0 模拟。")
        if tower_bias:
            notes.append("点塔倾向由真实有塔回放校准，会随背包压力和剩余塔牌变化。")
        notes.append("背包快满时，点击会考虑眼前还能否凑出一组，且保留冒险选择。")
        if behavior.props or behavior.revives:
            notes.append("按回放分布模拟撤回、磁铁、抓钩、扩容、洗牌和复活。未识别道具、洗牌子类型、复活报价和玩家库存未接入。")
        if behavior.first_aid_weights:
            notes.append("首次道具选择考虑背包余量及当前高亮牌能否凑成三消。")
        if route_weights:
            notes.append("背包接近满时，点击会考虑保留多少条可见的三消路线。")
        if expansion_probability:
            notes.append("按安卓首局历史比例抽样无限扩容，实际加一格时计入消耗。")
        if behavior.overhead:
            notes.append("前台时长按单次进入的首步等待、局内行动与结算前余量估计。")
        if behavior.first_timing:
            notes.append("局内点击时长参考安卓首局，按背包、表面牌数和本次点击是否三消区分。")
        elif not behavior.overhead and behavior.foreground_time_ratio is not None:
            notes.append("时长使用既有回放间隔与前台总时长校正比例估计。客户端会计入开局等待及复活/放弃选择弹窗的前台停留，最终胜负结果弹窗不计入；目前无法单独复现这些停留，也未模拟同一玩家重复进入的累计时长。")
        if getattr(entry, "strategy_id", None):
            notes.append("此副本按配置和模板开局，未复现依赖个人局内历史的结构降难干预。")
        # Reporting only: no changes to draws, policies, dealing or rollout.
        costs = [trial.costs() for trial in simulations]
        expansions = sum(UNLIMITED_EXPANSION in trial.assets for trial in simulations)
        report = aggregate_report_rows({
            'uid': i, 'day': 0, 'level_index': level_index, 'entries': 1, 'wins': int(t.won),
            'first_entries_no_unlimited': int(UNLIMITED_EXPANSION not in t.assets),
            'naked_wins': int(t.won and not t.props and not t.revives),
            'seconds': t.seconds if behavior.click_timing else None,
            'cost': sum(costs[i]),
            'pressure': t.pressure, 'dead_end': t.dead_end,
        } for i, t in enumerate(simulations))
        notes.append("每个副本独立使用首局行为。人均消耗包含这次进入内的生命、道具和复活。")
        features = {
            "assisted_win_rate": sum(t.won for t in simulations) / trials,
            "mean_prop_uses": mean_props,
            "mean_revives": mean_revives,
            **{key: value for key, value in report.items() if key != "report_mean_cost"},
            "player_styles": distinct_players,
            "naked_wins": naked_wins,
            "fuuu_strategy_id": strategy,
            "mean_cost": report['report_mean_cost'],
            "mean_life_cost": fmean(cost[0] for cost in costs),
            "mean_tool_cost": fmean(cost[1] for cost in costs),
            "mean_unlimited_space_cost": TOOL_COST[UNLIMITED_EXPANSION] * expansions / trials,
            "mean_revive_cost": fmean(cost[2] for cost in costs),
            "mean_full_bags": fmean(t.full_bags for t in simulations),
            "mean_first_full_progress": (fmean(values) if (values := [t.first_full_progress for t in simulations
                                             if t.first_full_progress is not None]) else None),
            "mean_remaining_fraction": fmean(t.remaining_fraction for t in simulations),
            "mean_clicks": fmean(t.clicks for t in simulations),
            "mean_triple_clicks": fmean(t.triple_clicks for t in simulations),
            "mean_search_seconds": fmean(t.search_seconds for t in simulations),
            "mean_match_seconds": fmean(t.match_seconds for t in simulations),
            "mean_tool_seconds": fmean(t.tool_seconds for t in simulations),
            "mean_revive_seconds": fmean(t.revive_seconds for t in simulations),
            "cost_source": "按本次模拟记录逐项折算",
            "notes": notes,
        }
        calibrate(
            features, model_payload.get("first_attempt_calibration", {}),
            pattern_count=params.a_kinds + params.b_kinds,
            tile_count=len(labels), tower_fraction=tower_mask.bit_count() / len(labels),
        )
        residual = route_model.get("cost_residual")
        if route_weights and residual:
            cost = features["mean_cost"]
            inputs = {
                "calibrated_cost": cost,
                "naked_win_rate": features["naked_win_rate"] or 0,
                "assisted_win_rate": features["assisted_win_rate"],
                "high_pressure_count": features["high_pressure_count"] or 0,
                "tile_count": len(labels),
                "tower_fraction": tower_mask.bit_count() / len(labels),
                "dead_end_progress": features["failure_dead_end_progress"] or 0,
                "a_kinds": params.a_kinds,
                "b_kinds": params.b_kinds,
            }
            adjustment = residual["intercept"] + sum(
                inputs[name] * weight for name, weight in residual["coefficients"].items())
            features["mean_cost"] = max(features["mean_unlimited_space_cost"], cost + adjustment)
            features["cost_source"] = "模拟逐项消耗经线上首局校准"
        return features

    return estimate
