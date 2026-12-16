"""Reproducible forecast inputs, scoring and audit records. No HTTP dependencies."""
from concurrent.futures import CancelledError
from datetime import datetime, timezone
from functools import lru_cache
import math
import hashlib
import json

from config_paths import REQUIRED
from deal_forecast import MODEL_ID
from sources import ROOT, MODEL_RELEASE


def fingerprint(config):
    files = [config / name for name in REQUIRED] + [ROOT / MODEL_RELEASE]
    return _fingerprint(tuple((p, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
                              for p in files if p.exists() and (st := p.stat())))


@lru_cache(maxsize=4)
def _fingerprint(signature):
    h = hashlib.sha256()
    for path, *_ in signature:
        digest = hashlib.sha256(path.read_bytes())
        if path == ROOT / MODEL_RELEASE:
            return dict(config_sha256=h.hexdigest(), release_sha256=digest.hexdigest())
        h.update(path.name.encode() + digest.digest())
    raise ValueError("缺少模型校验清单。")


class Control:
    def __init__(self):
        from multiprocessing import get_context
        context = get_context('spawn')
        self.ready = context.Event()
        self.stopped = context.Event()
        self.ready.set()

    def cancel(self):
        self.stopped.set()
        self.ready.set()

    def check(self, *_):
        self.ready.wait()
        if self.stopped.is_set():
            raise CancelledError()


def sample_seed(seed, index, search, fixed):
    # Keep the original ranking stream. Explicit seeds refer to the displayed run.
    if fixed:
        return seed
    return ((seed + index * 123019) % 2**63) ^ (0x39D3B if search else 0)


def position_band(position):
    return 0 if position <= 500 else 1 if position <= 2000 else 2


@lru_cache(maxsize=1)
def _references():
    return json.loads((ROOT / "resources/models/forecast-reference.json").read_bytes())


def reference(duplicate, tower, position):
    data = _references()
    if data["model"] != MODEL_ID or not data["min_position"] <= position <= data["max_position"]:
        return None
    key = f"{duplicate}/{int(tower)}/{position_band(position)}"
    n, mae = data["groups"].get(key, [0, None])
    return {"count": n, "mae": mae if n >= 10 else None, "validation_trials": 1000,
            "same_tower": tower, "band": ["200–500", "501–2000", "2001–7738"][position_band(position)]}


def record(result, board, entry, params, count, seed, baseline, snapshot):
    model = result.get("forecast_model") or result.get("entry_cost_model") or result["production_model"]
    reasons = []
    if not entry.level_index:
        reasons.append("缺关位，旧路径按 300 发牌和估算")
    elif not 200 <= entry.level_index <= 10000:
        reasons.append("超出第六轮关段")
    if not 1 <= entry.duplicate <= 10:
        reasons.append("非 D1–D10")
    if entry.strategy_id:
        reasons.append("含策略组，未模拟该组的动态干预")
    if baseline:
        reasons.append("自定义帮助值")
    if entry.fuuu not in (1, 2, 3, 4):
        reasons.append("非标准幸运值档位")
    if params.a_kinds + params.b_kinds == 0:
        reasons.append("固定图案")
    kinds = {}
    for key, placeholder, requested in (("A", -10, params.a_kinds), ("B", -11, params.b_kinds)):
        groups = sum(t.tile_id == placeholder for t in board.tiles) // 3
        kinds[key] = min(groups, max(1, requested))
    return dict(result, **snapshot, effective_kinds=kinds, template_sha256=board.sha256, template_id=entry.template_id,
                internal_template_id=board.template_id, level_id=entry.level_id,
                level_index=entry.level_index, duplicate=entry.duplicate, parameters=str(params),
                fuuu_profile=entry.fuuu, baseline_help=baseline, strategy_id=entry.strategy_id,
                seed_group=entry.seed_group, trials=count, simulation_seed=str(seed),
                predicted_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                prediction_model=model, fallback_reason=None if model == MODEL_ID else
                "、".join(reasons or ["缺少有效模型输入或分母"]),
                error_reference=reference(entry.duplicate, bool(board.towers), entry.level_index)
                if model == MODEL_ID else None)


METRICS = {"mean_cost": 100., "naked_win_rate": .05, "mean_duration_seconds": 15.}


def goals_for(payload):
    metric = payload.get("target_metric") or "mean_cost"
    auxiliary = payload.get("auxiliary_targets", {})
    if not isinstance(metric, str) or not isinstance(auxiliary, dict) or metric in auxiliary:
        raise ValueError("主目标与辅助目标格式有误或重复。")
    targets = {metric: [payload.get("target_value"),payload.get("target_max")], **auxiliary}
    goals = {}
    for key, bounds in targets.items():
        if key not in METRICS or not isinstance(bounds,list) or len(bounds)!=2:
            raise ValueError("目标需为人均消耗、裸胜率或时长的上下限。")
        low, high = bounds
        if high is None:
            high = low
        try:
            if isinstance(low,bool) or isinstance(high,bool):
                raise ValueError
            low,high = float(low),float(high)
        except (ValueError,TypeError,OverflowError) as exc:
            raise ValueError("请填写有效的推荐目标。") from exc
        if not math.isfinite(high) or not 0 <= low <= high:
            raise ValueError("目标应为非负数，下限不能大于上限。")
        if key=="naked_win_rate":
            if high>100:
                raise ValueError("裸胜率范围为 0%–100%。")
            low,high = low/100,high/100
        goals[key] = (low,high)
    return goals


def delta(v, bounds):
    return v - max(bounds[0], min(bounds[1],v))


def score(row, goals):
    primary = next(iter(goals))
    if any(row.get(k) is None or not math.isfinite(row[k]) for k in goals):
        return math.inf
    errors = {k: abs(delta(row[k], bounds))/METRICS[k] for k,bounds in goals.items()}
    secondary = sum(e for k,e in errors.items() if k != primary)
    return errors[primary] + .25 * secondary


def select(records, metric, target, goals=None):
    """Retain the validated scalar rank. Never expose a screening estimate."""
    goals = goals or {metric:(target,target)}
    lo,hi = goals[metric]
    legacy = len(goals)==1 and lo==hi and metric in ("mean_cost","naked_win_rate")
    valid = [(s,r) for s,r in records if s is not None and math.isfinite(score(r,goals))]
    if not valid:
        raise ValueError("没有可复核的有效推荐参数。")
    def key(pair):
        s,r = pair
        if legacy:
            return (abs(s-lo),r["parameters"])
        return (not lo<=r[metric]<=hi, score(r,goals), abs(r[metric]-target),r["parameters"])
    rows = [dict(r, target_delta=delta(r[metric],goals[metric]),
                 meets_targets=all(delta(r[k],v)==0 for k,v in goals.items()))
            for _,r in sorted(valid,key=key)]
    best = min(rows, key=lambda r: (abs(r["target_delta"]),abs(r[metric]-target)))
    values = [row[metric] for row in rows]
    return dict(rows[0], target_metric=metric, target_value=target, targets=goals,
                ranking_method="legacy" if legacy else "joint", alternatives=rows[1:],
                nearest_parameters=best["parameters"], outside_reviewed_range=hi<min(values) or lo>max(values),
                reviewed_cost_range=[min(r["mean_cost"] for r in rows),max(r["mean_cost"] for r in rows)]
                if all(r.get("mean_cost") is not None for r in rows) else None)
