"""Compare continuations after 0, 3, 6 or 12 recorded clicks from a two-slot tray."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from math import exp
from multiprocessing import Pool
from pathlib import Path
from random import Random

from app import player_model
from audit_tray_choices import _aid_choice, _compare_in_worker, _init_worker
from audit_tray_pressure import aligned_actions, first_full_click
from fit_replay_behavior import REVIVAL_ACTIONS
from mature_cohorts import MIN_MATURE_LEVEL
from mature_play import trial_implementation
from replay_check import reconstruct_replay, replay_cases
from simulation import (Behavior, TOOL_COST, UNLIMITED_EXPANSION, _click_weights, _priority_tables, _rollout,
                        visible_match_possible, visible_route_weights)
from sources import default_repository, repository_directory
from trial_combined_policy import CombinedBehavior, action_weights, choose_combined, load_combined_fit, track_displaced_click
from trial_slot_budget import SlotBudgetBehavior, choose_slot_budget, slot_weights
from trial_tray_recovery import RecoveryBehavior, load_fit, reserve_visible_triple
from trial_triple_sequences import SequencePolicy, compatibility, visible_triples
from trial_undo_followup import avoid_undo_reclick, track_last_undo


HANDOFFS = (0, 3, 6, 12)
HORIZONS = (3, 6, 12, 24)


def _no_visible_triple(state):
    return not visible_match_possible(state) and not visible_triples(state, state.choices())


def recovery_click_features(state, positions):
    """Measure what the player knows about each move before revealing tiles."""
    features = {}
    for pos in positions:
        released = state.released(pos) if pos in state.available else ()
        names = set()
        if state.bag[state.board.labels[pos]] == 1:
            names.add("makes_pair")
        if released:
            names.add("releases_tile")
        if len(released) >= 2:
            names.add("releases_two")
        if any(state.exposed_cells[lower] < 2 for lower in released):
            names.add("releases_unknown")
        features[pos] = names
    return features


def _cost_in_replay(row, actions):
    # These replays do not include a per-attempt record of life entitlement.
    try:
        revives = int(row["level_revive_count"])
    except (KeyError, TypeError, ValueError):
        return None
    assets = [int(action) for action in actions]
    if revives != sum(asset in REVIVAL_ACTIONS for asset in assets):
        return None
    return sum(TOOL_COST.get(asset, 0) for asset in assets) + 900 * revives


def _record_choices(counts, decisions, profiles, bias, routes, *, policy=None):
    # At each step use the verified human board for all possible clicks.
    for offset, (state, selected) in decisions.items():
        candidates = state.choices()
        features = recovery_click_features(state, candidates)
        # Score whether each move actually reveals a way to survive the next
        # click. The policy never sees this result when choosing its move.
        if not state.towers and state.capacity - state.size == 2:
            for pos in candidates:
                after = state.fork()
                after.play(pos, None)
                if after.capacity - after.size >= 2 or visible_match_possible(after):
                    features[pos].add("safe_next_click")
        prefix = f"choice_{offset + 1}:"
        counts[prefix + "clicks"] += 1
        if not state.towers and state.capacity - state.size == 2:
            counts[prefix + "has_safe_next_click"] += any("safe_next_click" in names for names in features.values())
        masses = Counter()
        draw = Random(960)
        for priorities, _ in profiles:
            active_priorities = priorities[state.size >= state.capacity - 2]
            if getattr(policy, "func", policy) is choose_slot_budget:
                opts = getattr(policy, "keywords", {})
                by_pos, _ = slot_weights(state, active_priorities, bias, visible_routes=routes,
                                         miss_draw=draw.random, **opts)
                weights = [by_pos.get(pos, 0) for pos in candidates]
            elif policy is choose_combined:
                weights = list(action_weights(state, active_priorities, bias, visible_routes=routes).values())
            else:
                weights = _click_weights(state, candidates, active_priorities, bias, visible_routes=routes)
            total = sum(weights) * len(profiles)
            for pos, weight in zip(candidates, weights):
                for name in features[pos]:
                    masses[name] += weight / total
        for name, probability in masses.items():
            counts[prefix + f"human:{name}"] += name in features[selected]
            counts[prefix + f"bot:{name}"] += probability


@dataclass
class Recovery:
    """Follow the first observed two-slot-or-less position without a visible triple."""

    start: int | None = None
    outcome: str | None = None
    observed: int = 0

    def observe(self, state, clicks):
        self.observed = clicks
        if self.outcome is not None:
            return
        free = state.capacity - state.size
        if self.start is not None:
            if not free:
                self.outcome = "full"
            elif free >= 3 or state.won:
                self.outcome = "relieved"
            elif clicks - self.start >= 3:
                self.outcome = "still_pressured"
        elif not free or state.won:
            self.outcome = "ended_before_danger"
        elif clicks <= 12 and free <= 2 and _no_visible_triple(state):
            self.start = clicks

    def counts(self):
        if self.start is None:
            return {"no_observed_entry": 1, "entry_window_observed": int(
                self.observed >= 12 or self.outcome == "ended_before_danger")}
        return {"entered": 1, "at_anchor": int(self.start == 0), self.outcome or "unresolved": 1}


def _record_recovery(counts, name, recovery, weight=1):
    for key, value in recovery.counts().items():
        counts[f"{name}:{key}"] += value * weight


def _record_horizons(result, kind, offset, first_full, weight=1):
    if first_full is None:
        return
    for horizon in HORIZONS:
        if first_full + offset <= horizon:
            result[f"{kind}:full_{horizon}"] += weight
    result[f"{kind}:full_end"] += weight


def _trace(row, initial, luck, *, route_recovery=False, danger_anchor=False, anchor_free=2):
    snapshots = {}
    tray = {}
    decisions = {}
    first_asset = None
    action_index = 0
    clicks = 0
    manual_aid = False
    anchor = None
    replay_luck = deepcopy(luck)
    recovery = Recovery()
    handoffs = (0,) if danger_anchor else HANDOFFS

    def before(step, state):
        nonlocal anchor, first_asset
        free = state.capacity - state.size
        if (step.asset == 1 or danger_anchor) and not manual_aid and free > 0:
            if anchor is None:
                at_anchor = (free <= 2 and _no_visible_triple(state)) if danger_anchor else free == anchor_free
                if at_anchor:
                    anchor = clicks
                    if route_recovery:
                        recovery.observe(state, 0)
            if anchor is not None and clicks - anchor in handoffs:
                if (clicks - anchor) not in snapshots:
                    snapshots[clicks - anchor] = (clicks, state.fork(), deepcopy(replay_luck))
                    if danger_anchor:
                        first_asset = (step.asset, action_index)
        if step.asset == 1:
            pos = state.slot_for_identity[step.tile_numbers[0] - 1]
            if danger_anchor and anchor is not None and 0 <= clicks - anchor < 3 and not manual_aid:
                decisions[clicks - anchor] = (state.fork(), pos)
            if replay_luck is not None and replay_luck.switch and state.covered_tower_top(pos) is not None:
                replay_luck.helps(state.progress(), state.size)

    def after(step, state):
        nonlocal clicks, manual_aid, action_index
        action_index += 1
        if step.asset == 1:
            clicks += 1
            if anchor is not None:
                tray[clicks - anchor] = (state.size, state.capacity)
        elif step.asset != UNLIMITED_EXPANSION:
            manual_aid = True
        if route_recovery and step.asset == 1 and anchor is not None and clicks - anchor <= 15:
            recovery.observe(state, clicks - anchor)

    check = reconstruct_replay(initial, luck, row["replay_info"], row["bag_tile_change_curve"],
                               row["surface_normal_tile_change_curve"], before=before, observe=after)
    return check, snapshots, tray, recovery, decisions, first_asset


def _case(case, *, catalog, trials, behavior, tower, factors, routes, route_recovery=False, danger_anchor=False,
          anchor_free=2, policy=None):
    row, initial, luck, actions = case
    reconstruction, snapshots, tray, human_recovery, decisions, first_asset = _trace(
        row, initial, luck, route_recovery=route_recovery, danger_anchor=danger_anchor, anchor_free=anchor_free)
    group = "tower" if initial.towers else "no_tower"
    result = {name: Counter() for name in ("diagnostics", *HANDOFFS)}
    result["diagnostics"][reconstruction.status] += 1
    if 0 not in snapshots:
        return group, result
    start = snapshots[0][0]
    if danger_anchor:
        anchor_board = snapshots[0][1]
        group += f":free_{anchor_board.capacity - anchor_board.size}"
    full = first_full_click(actions, row["bag_tile_change_curve"])
    if full is not None and full <= start:
        return group, result
    entropy = int.from_bytes(hashlib.sha256(f"{row['user_id']}:{row['event_time']}".encode()).digest()[:8], "big")
    rng = Random(entropy)
    profiles = rng.sample(catalog, trials)
    seeds = [rng.getrandbits(64) for _ in profiles]
    mask = sum(1 << i for i, membership in enumerate(initial.tower_for) if membership is not None)
    bias = (mask, tower.get("bag_high_min", 5), tower.get("tower_low_max", 12), factors) if mask and factors else None
    anchored_fulls = []

    for forced, (prior_clicks, state, saved_luck) in snapshots.items():
        if full is not None and full <= prior_clicks:
            continue
        counts = result[forced]
        counts["games"] += 1
        counts["starts_at_one_free"] += state.capacity - state.size == 1
        counts["starts_at_three_or_more_free"] += state.capacity - state.size >= 3
        counts["capacity_8"] += state.capacity == 8
        counts[f"outcome:{row['level_status']}"] += 1
        real_cost = None
        prefix_cost = 0
        if danger_anchor:
            asset, action_index = first_asset
            counts[f"first_asset:{asset}"] += 1
            _, (_, aid_probability) = _aid_choice(state, [(p, {"habits": h}) for p, h in profiles],
                                                  behavior, asset != 1)
            counts["bot:first_aid_expected"] += aid_probability
            _record_choices(counts, decisions, profiles, bias, routes, policy=policy)
            real_cost = _cost_in_replay(row, actions)
            prefix_cost = sum(TOOL_COST.get(int(action), 0) for action in actions[:action_index])
            if real_cost is not None:
                counts["cost:games"] += 1
                counts["cost:human_total"] += real_cost
        simulated_cost = prefix_cost
        _record_horizons(counts, "human", 0, None if full is None else full - start)
        if route_recovery and forced == 0:
            _record_recovery(counts, "human", human_recovery)
        for step, (size, capacity) in tray.items():
            if forced < step <= HORIZONS[-1] and (full is None or start + step <= full):
                counts[f"human:observed_{step}"] += 1
                counts[f"human:one_free_{step}"] += size == capacity - 1
        for index, ((priorities, habits), seed) in enumerate(zip(profiles, seeds, strict=True)):
            first_full = None
            recovery = Recovery() if route_recovery and forced == 0 else None
            if recovery is not None:
                recovery.observe(state, 0)

            def observe(current, clicks):
                nonlocal first_full
                if first_full is not None:
                    return
                if recovery is not None and clicks <= 15:
                    recovery.observe(current, clicks)
                if current.size == current.capacity:
                    first_full = clicks
                step = forced + clicks
                if step <= HORIZONS[-1]:
                    counts[f"bot:observed_{step}"] += 1 / trials
                    counts[f"bot:one_free_{step}"] += (current.size == current.capacity - 1) / trials

            trial = _rollout(state.fork(), priorities, Random(seed), behavior, deepcopy(saved_luck), bias,
                             visible_routes=routes, habits=habits, on_click=observe, prior_clicks=prior_clicks)
            if real_cost is not None:
                _, tools, revives = trial.costs()
                simulated_cost += (tools + revives) / trials
            if recovery is not None:
                _record_recovery(counts, "bot", recovery, 1 / trials)
            if forced == 0:
                anchored_fulls.append(first_full)
            _record_horizons(counts, "bot", forced, first_full, 1 / trials)
            _record_horizons(counts, "anchor_bot", 0, anchored_fulls[index], 1 / trials)
        if real_cost is not None:
            counts["cost:bot_total"] += simulated_cost
            counts["cost:absolute_error"] += abs(real_cost - simulated_cost)
    return group, result


def _init_policy_worker(compare, policy):
    if policy is not None:
        import simulation
        simulation._play_index = policy
        if policy is avoid_undo_reclick:
            track_last_undo().start()
        elif getattr(policy, "func", policy) in (choose_combined, choose_slot_budget):
            track_displaced_click().start()
    _init_worker(compare)


def run(paths, config, version, repository, *, per_group, trials, workers, policy=None,
        route_recovery=False, danger_anchor=False, recovery_rates=None, anchor_free=2, combined_fit=None):
    model = player_model()
    catalog = [(tuple(map(_priority_tables, (profile["coefficients"],
                                            profile.get("pressure_coefficients") or profile["coefficients"]))),
                profile.get("habits")) for profile in model["player_policies"]]
    if per_group < 1 or workers < 1 or not 1 <= trials <= len(catalog):
        raise ValueError("invalid replay, player or worker count")
    behavior_factory = Behavior if recovery_rates is None else partial(RecoveryBehavior, rates=recovery_rates)
    if combined_fit is not None:
        behavior_class = CombinedBehavior
        if policy is choose_slot_budget:
            behavior_class = SlotBudgetBehavior
            if "consecutive_tool_fit" in combined_fit:
                behavior_class, policy = trial_implementation(combined_fit)
        behavior_factory = partial(behavior_class, fitted=combined_fit)
    behavior = behavior_factory(model.get("behavior", {}), first_aid_context=model.get("first_aid_context", ()),
                                first_aid_trace=model.get("first_aid_trace", ()))
    tower = model.get("tower_choices", {})
    factors = {(row["bag_high"], row["tower_low"]): exp(row["log_multiplier"])
               for row in tower.get("bias_by_context", ())}
    routes = visible_route_weights(model.get("visible_routes", {}))
    compare = partial(_case, catalog=catalog, trials=trials, behavior=behavior, tower=tower,
                      factors=factors, routes=routes, route_recovery=route_recovery or danger_anchor,
                      danger_anchor=danger_anchor, anchor_free=anchor_free, policy=policy)
    groups = defaultdict(list)
    audit = Counter()
    for row, state, luck in replay_cases(paths, repository, config, audit, levels=(MIN_MATURE_LEVEL, 16500),
                                         client_version=version):
        if row["level_status"] not in ("pass", "fail", "exit"):
            continue
        bag = row["bag_tile_change_curve"] or ""
        actions = aligned_actions(row["replay_info"], bag)
        if actions is not None and row["surface_normal_tile_change_curve"]:
            groups[bool(state.towers)].append((row, state, luck, actions))
    rng = Random(960)
    cases = [case for rows in groups.values() for case in rng.sample(rows, min(per_group, len(rows)))]
    results = defaultdict(lambda: defaultdict(Counter))
    with Pool(workers, initializer=_init_policy_worker, initargs=(compare, policy)) as pool:
        for group, batch in pool.imap(_compare_in_worker, cases, chunksize=8):
            for offset, counts in batch.items():
                results[group][offset].update(counts)
    return {"source": audit, "sequences": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("version")
    parser.add_argument("csv", type=Path, nargs="+")
    parser.add_argument("--repository", default=default_repository())
    parser.add_argument("--per-group", type=int, default=1100)
    parser.add_argument("--trials", type=int, default=24)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--route-recovery", action="store_true")
    parser.add_argument("--danger-anchor", action="store_true", help="start on the same verified no-triple board")
    parser.add_argument("--anchor-free", type=int, choices=(2, 3, 4, 5), default=2)
    parser.add_argument("--sequence-fit", type=Path)
    parser.add_argument("--recovery-fit", type=Path, help="trial fitted first tool use in high-pressure boards")
    parser.add_argument("--reserve-triple", action="store_true", help="trial preserving a playable three-click path")
    parser.add_argument("--avoid-undo-reclick", action="store_true", help="trial remembering the last undone click")
    parser.add_argument("--combined", type=Path, help="trial midgame choices and fitted recovery together")
    parser.add_argument("--slot-budget", type=Path, help="plan visible triples and trial one-slot rescue decisions")
    args = parser.parse_args()
    if sum(bool(value) for value in (args.sequence_fit, args.reserve_triple, args.avoid_undo_reclick,
                                    args.combined, args.slot_budget)) > 1:
        parser.error("Choose one click policy")
    policy = None
    if args.sequence_fit:
        model = json.loads(args.sequence_fit.read_text())
        if model.get("version") != 1 or any(model.get(key) != digest for key, digest in compatibility().items()):
            parser.error("Sequence fit belongs to a different simulator revision")
        policy = SequencePolicy({int(free): tuple(weights) for free, weights in model["multipliers"].items()})
    if args.reserve_triple:
        policy = reserve_visible_triple
    if args.avoid_undo_reclick:
        policy = avoid_undo_reclick
    if trial_fit := args.combined or args.slot_budget:
        if args.recovery_fit:
            parser.error("--combined has its own recovery fit")
        policy = choose_slot_budget if args.slot_budget else choose_combined
    recovery_rates = ({int(free): rate for free, rate in load_fit(args.recovery_fit)["rates"].items()}
                      if args.recovery_fit else None)
    print(json.dumps(run(args.csv, args.config, args.version, repository_directory(args.repository),
                         per_group=args.per_group, trials=args.trials, workers=args.workers,
                         policy=policy, route_recovery=args.route_recovery, danger_anchor=args.danger_anchor,
                         recovery_rates=recovery_rates, anchor_free=args.anchor_free,
                         combined_fit=load_combined_fit(trial_fit) if trial_fit else None),
                     indent=2))


if __name__ == "__main__":
    main()
