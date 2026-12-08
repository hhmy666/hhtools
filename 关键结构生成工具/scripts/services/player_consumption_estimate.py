"""Compare a source board and several Seed candidates with paired player samples."""

import hashlib
import json
from dataclasses import dataclass
from functools import partial
from math import isfinite
from pathlib import Path
from typing import Callable

from player_engine.fuuu import enrich
from player_engine.mature_cohorts import MIN_MATURE_LEVEL
from player_engine.production_model import MODELS
from player_engine.scenario_inputs import Entry, Parameters
from player_engine.simulation import build_engine
from puzzle_core.search import STRUCTURE_ID_TO_TYPE


DEFAULT_PLAYER_TRIALS = 100
MAX_PLAYER_TRIALS = 20_000
STRUCTURE_TYPES_TO_ID = {name: tile_id for tile_id, name in STRUCTURE_ID_TO_TYPE.items()}
PLAY_METRICS = (
    "naked_win_rate", "assisted_win_rate", "mean_duration_seconds",
    "mean_life_cost", "mean_tool_cost", "mean_revive_cost",
)


def _label_id(label):
    if label.startswith("T:"):
        return int(label[2:])
    if label.startswith("S:") and label[2:] in STRUCTURE_TYPES_TO_ID:
        return STRUCTURE_TYPES_TO_ID[label[2:]]
    raise ValueError("玩家仿真需要已完成图案分配的牌面")


@dataclass
class PlayerConsumptionEstimator:
    rollout: Callable
    resolve_fuuu: Callable
    config_directory: Path
    candidate_rollouts: Callable | None = None
    cancel_check: Callable | None = None

    def compare(
        self, source_board, candidate_board, source_labels, original, candidates,
        *, level_index, level_id, duplicate, observed_cost, trials, progress=None,
    ):
        if (level_index is None or level_index < MIN_MATURE_LEVEL
                or observed_cost is None or not isfinite(observed_cost) or observed_cost <= 0):
            return [None] * len(candidates)

        entropy_key = f"{level_id or source_board.template_id}:{level_index}:{duplicate}"
        entropy = int.from_bytes(hashlib.sha256(entropy_key.encode()).digest()[:8], "big")
        entry, _ = self.resolve_fuuu(
            Entry(source_board.template_id, duplicate, None, level_id=level_id, level_index=level_index),
            self.config_directory,
        )

        def simulate(board, labels, parameter, seed_label):
            if self.cancel_check:
                self.cancel_check()
            def checkpoint(done, total):
                if self.cancel_check:
                    self.cancel_check()
                if progress:
                    progress(seed_label, done, total)
            params = Parameters(parameter.a, int(parameter.seed), int(parameter.luck), parameter.b)
            return self.rollout(
                board, entry, params, trials, entropy,
                materialized_labels=tuple(map(_label_id, labels)),
                progress=checkpoint if (progress or self.cancel_check) else None,
            )

        if self.candidate_rollouts is not None and len(candidates) > 1:
            if self.cancel_check:
                self.cancel_check()
            jobs, indices = [], []
            for index, (parameter, labels) in enumerate(candidates):
                try:
                    jobs.append((Parameters(parameter.a, int(parameter.seed), int(parameter.luck), parameter.b),
                                 tuple(map(_label_id, labels))))
                    indices.append(index)
                except ValueError:
                    continue
            outcomes = [None] * len(candidates)
            if jobs:
                source, completed_outcomes = self.candidate_rollouts(
                    candidate_board, entry, jobs, trials, entropy,
                    source_job=(source_board, Parameters(original.a, int(original.seed), int(original.luck), original.b),
                                tuple(map(_label_id, source_labels))),
                    progress=(lambda index, done, total: progress(
                        "原盘已完成" if index < 0 else f"Seed {candidates[indices[index]][0].seed} 已完成（{done}/{total} 个 Seed）", trials, trials,
                    )) if progress else None,
                )
                for index, outcome in zip(indices, completed_outcomes, strict=True):
                    outcomes[index] = outcome
            else:
                source = simulate(source_board, source_labels, original, "原盘")
        else:
            source = simulate(source_board, source_labels, original, "原盘")
            if not isfinite(source["mean_cost"]) or source["mean_cost"] <= 0:
                return [None] * len(candidates)
            outcomes = []
            for parameter, labels in candidates:
                try:
                    outcomes.append(simulate(candidate_board, labels, parameter, f"Seed {parameter.seed}"))
                except ValueError:
                    outcomes.append(None)
        source_cost = source["mean_cost"]
        if not isfinite(source_cost) or source_cost <= 0:
            return [None] * len(candidates)
        results = []
        for outcome in outcomes:
            if outcome is None:
                results.append(None)
                continue
            candidate_cost = outcome["mean_cost"]
            estimate = observed_cost * (candidate_cost / source_cost)
            if not isfinite(estimate) or estimate < 0:
                results.append(None)
                continue
            results.append({
                "value": round(estimate, 4),
                "source": "player_behavior_rollout",
                "estimate_mode": "player_rollout",
                "model_id": outcome.get("production_model"),
                "range": [None, None],
                "interval_kind": "unavailable",
                "claim_limit": "按原盘与候选盘的仿真消耗比例换算原副本线上实测值，需实测复核。",
                "player_rollout": {
                    "trials_per_board": trials,
                    "player_styles": outcome["player_styles"],
                    "original_modeled_cost": round(source_cost, 4),
                    "candidate_modeled_cost": round(candidate_cost, 4),
                    "original_observed_cost": observed_cost,
                    "fuuu": entry.fuuu,
                    "calibration_mode": outcome.get("calibration_mode"),
                    "outcomes": {
                        role: {key: metrics[key] for key in PLAY_METRICS if key in metrics}
                        for role, metrics in (("source", source), ("candidate", outcome))
                    },
                },
            })
        return results


def load_player_consumption_estimator(config_directory: Path, *, parallel: bool = True, cancellation=None) -> PlayerConsumptionEstimator:
    data = (MODELS / "online-player-model.json").read_bytes()
    payload = json.loads(data)
    if not payload.get("production_model"):
        raise ValueError("内置玩家模型版本不可用")
    batch = None
    if parallel:
        from .player_rollout_workers import candidate_rollouts, config_signature
        batch = partial(candidate_rollouts, str(config_directory.resolve()),
                        hashlib.sha256(data).hexdigest(), config_signature(config_directory),
                        cancel_event=cancellation.worker_event() if cancellation is not None else None)
    return PlayerConsumptionEstimator(
        build_engine(payload, config_directory=config_directory), enrich, config_directory,
        batch,
        cancellation.check if cancellation is not None else None,
    )
