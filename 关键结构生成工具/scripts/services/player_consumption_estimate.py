"""Compare a source board and several Seed candidates with paired player samples."""

import hashlib
import json
from dataclasses import dataclass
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
            params = Parameters(parameter.a, int(parameter.seed), int(parameter.luck), parameter.b)
            return self.rollout(
                board, entry, params, trials, entropy,
                materialized_labels=tuple(map(_label_id, labels)),
                progress=(lambda done, total: progress(seed_label, done, total)) if progress else None,
            )

        source = simulate(source_board, source_labels, original, "原盘")
        source_cost = source["mean_cost"]
        if not isfinite(source_cost) or source_cost <= 0:
            return [None] * len(candidates)

        results = []
        for parameter, labels in candidates:
            try:
                outcome = simulate(candidate_board, labels, parameter, f"Seed {parameter.seed}")
            except ValueError:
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


def load_player_consumption_estimator(config_directory: Path) -> PlayerConsumptionEstimator:
    payload = json.loads((MODELS / "online-player-model.json").read_text(encoding="utf-8"))
    if not payload.get("production_model"):
        raise ValueError("内置玩家模型版本不可用")
    return PlayerConsumptionEstimator(
        build_engine(payload, config_directory=config_directory), enrich, config_directory,
    )
