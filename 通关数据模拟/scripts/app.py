"""Local HTTP API and background job queue for the player simulation tool."""

from __future__ import annotations

import argparse
import csv
import json
import math
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from collections import Counter
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import replace
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import forecast_run as forecast
from fuuu import enrich
from parameters import int_field, limits, SearchPlan
from scenario_inputs import Entry, PARAMETER, Parameters, clean_id, parse_entries, resolve_level_groups
from config_paths import discover_config, require_config
from sim_core.online_player_simulation import FEATURE_VERSION
from sources import (
    ROOT, MODELS, MODEL_RELEASE, default_repository, model_path, read_template,
    remember_repository, remember_settings, repository_directory, upload_templates,
    verify_model_release,
)

MAX_BYTES = 40 * 1024 * 1024
MAX_SCENARIOS = 1000
VALID_ORIGIN_HOST = "127.0.0.1"
STATIC = ROOT / "frontend"
JOBS = {}
CONTROLS = {}
WAITING = {}
LOCK = threading.Lock()
EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="player-simulation")


@lru_cache(maxsize=8)
def _model(path, mtime):
    with path.open(encoding="utf-8") as file:
        payload = json.load(file)
    return payload


LOADED_RELEASE = (ROOT / MODEL_RELEASE).read_bytes() if (ROOT / MODEL_RELEASE).is_file() else None


def player_model():
    verify_model_release()
    if (ROOT / MODEL_RELEASE).read_bytes() != LOADED_RELEASE:
        raise ValueError("运行中的代码与磁盘上的发布版本不同，请重启本地服务。")
    path = model_path()
    if not path.is_file():
        return {}
    payload = _model(path, path.stat().st_mtime_ns)
    behavior = MODELS / "replay-behavior-model.json"
    cost = MODELS / "online-cost-model.json"
    tower_model = MODELS / "tower-choice-model.json"
    first_attempt = MODELS / "first-attempt-calibration.json"
    first_aid = MODELS / "first-aid-context.json"
    unlimited_space = MODELS / "unlimited-space.json"
    visible_routes = MODELS / "visible-routes.json"
    if behavior.is_file():
        payload = {**payload, "behavior": _model(behavior, behavior.stat().st_mtime_ns)}
    if cost.is_file():
        payload = {**payload, "cost_calibration": _model(cost, cost.stat().st_mtime_ns)}
    if tower_model.is_file():
        payload = {**payload, "tower_choices": _model(tower_model, tower_model.stat().st_mtime_ns)}
    if first_attempt.is_file():
        payload = {**payload, "first_attempt_calibration": _model(first_attempt, first_attempt.stat().st_mtime_ns)}
    if first_aid.is_file():
        payload = {**payload, "first_aid_context": _model(first_aid, first_aid.stat().st_mtime_ns)["training"]}
    if unlimited_space.is_file():
        payload = {**payload, "unlimited_space": _model(unlimited_space, unlimited_space.stat().st_mtime_ns)}
    if visible_routes.is_file():
        payload = {**payload, "visible_routes": _model(visible_routes, visible_routes.stat().st_mtime_ns)}
    return payload


def _calibration_warning(model):
    if model.get('production_model') == 'mature-robust-20261127':
        return '第六轮适用 200–10000 关普通首局。缺关位时旧路径按 300 发牌估算，请在导入预览指定关位。'
    first_attempt = model.get("first_attempt_calibration", {})
    if first_attempt.get("version") == 1:
        return f"时长与消耗参考安卓线上首局校准，覆盖 {first_attempt['groups']} 组历史副本。"
    calibration = model.get("cost_calibration")
    if not calibration:
        return "当前没有适用的线上消耗校准样本。"
    mae = calibration.get("heldout_mae_observed_features")
    cells = calibration.get("joined_cells")
    level_range = calibration.get("level_range")
    if mae is None or not level_range:
        return ""
    return f"消耗校准：历史 {level_range[0]}–{level_range[1]} 关，{cells:,} 个副本样本格；按真实回放特征留出误差约 {mae:.0f}，实跑到线上误差尚需验证。"


def player_settings():
    error = None
    try:
        model = player_model()
    except (ValueError, OSError) as exc:
        model = {}
        error = str(exc)
    return {
        "repository": default_repository(),
        "config_directory": str(discover_config() or ""),
        "model_available": (model.get("feature_version") == FEATURE_VERSION
                            and len(model.get("player_policies", [])) >= 1000),
        "profile_count": len(model.get("player_policies", [])),
        "model_version": model.get("feature_version"),
        "forecast_model": forecast.MODEL_ID if model else None,
        "production_model": model.get("production_model"),
        "model_error": error,
        "verified_replays": model.get("train_replays"),
        "behavior_replays": model.get("behavior", {}).get("audit", {}).get("used_rows"),
        "behavior_level_range": model.get("behavior", {}).get("levels"),
        "cost_holdout_warning": _calibration_warning(model),
    }


def _text(payload, name):
    text = payload.get(name, "")
    if not isinstance(text, str):
        raise ValueError(f"{name} 格式有误。")
    return text.strip()


def _merge_input(paste, config, uploads):
    if not config:
        return [(entry, "输入", entry.level_id or entry.template_id) for entry in parse_entries(paste, uploads)]
    config_rows = parse_entries(config, uploads)
    if not paste:
        return [(entry, "上传配置", entry.level_id or entry.template_id) for entry in config_rows]
    requested = parse_entries(paste)
    # A config_level upload plus a simple paste list selects those rows from
    # the table. For actual mixed paste rows, keep both sets instead.
    if all(row.parameters is None for row in requested):
        keys = {row.template_id for row in requested}
        level_keys = keys & {row.level_id for row in config_rows}
        template_keys = keys - level_keys
        rows = [row for row in config_rows if row.level_id in level_keys or row.template_id in template_keys]
        covered = level_keys | {row.template_id for row in rows}
        missing = sorted(keys - covered)
        if missing:
            raise ValueError("上传的配置表或模板文件没有这些 ID：" + "、".join(missing[:15]))
        return [(entry, "上传配置", entry.level_id if entry.level_id in level_keys else entry.template_id)
                for entry in rows]
    return ([(entry, "上传配置", entry.level_id or entry.template_id) for entry in config_rows]
            + [(entry, "输入", entry.template_id) for entry in requested])


def parse_level_range(raw_range):
    if raw_range is None:
        return None
    if not isinstance(raw_range, dict):
        raise ValueError("关卡区间格式有误。")
    start, end = raw_range.get("start"), raw_range.get("end")
    if start in (None, "") and end in (None, ""):
        return None
    bounds = (int_field(start, "起始关卡", 1, 1000000, 1),
              int_field(end, "结束关卡", 1, 1000000, 1000000))
    if bounds[0] > bounds[1]:
        raise ValueError("起始关卡不能大于结束关卡。")
    return bounds


def _import_entries(payload, config_directory, uploaded):
    sources = _merge_input(_text(payload, "paste"), _text(payload, "file_text"), uploaded)
    config_text = (config_directory / "config_level.csv").read_text(encoding="utf-8-sig")
    groups = resolve_level_groups([entry for entry, _, _ in sources], config_text)
    rows = []
    for (original, source, input_id), group in zip(sources, groups, strict=True):
        if original.parameters and source == "输入":
            source = "粘贴参数"
        elif group[0].parameters and group[0].level_id and not original.parameters:
            source = "config_level"
        for entry in group:
            rows.append((entry, source if entry.parameters else "待配置", input_id, len(group)))
    if len(rows) > MAX_SCENARIOS:
        raise ValueError(f"已识别 {len(rows):,} 个副本。一次最多模拟 {MAX_SCENARIOS:,} 个，请筛选本次需要的关卡。")
    edits = payload.get("row_edits", {})
    if not isinstance(edits, dict) or set(edits) - {str(index) for index in range(len(rows))}:
        raise ValueError("导入预览已变化，请重新解析。")
    corrections = []
    originals = {}
    for key, edit in edits.items():
        if not isinstance(edit, dict):
            raise ValueError("副本修改格式有误。")
        index = int(key)
        original, _, input_id, _ = rows[index]
        identifier = clean_id(_text(edit, "id"))
        parameters = _text(edit, "parameters")
        match = PARAMETER.fullmatch(parameters)
        if parameters and not match:
            raise ValueError(f"{identifier} · 副本 {original.duplicate} 参数应为 A|Seed|幸运值|B。")
        changed = Entry(identifier, original.duplicate, Parameters(*map(int, match.groups())) if match else None)
        if changed.template_id == (original.level_id or original.template_id):
            rows[index] = (replace(original, parameters=changed.parameters), "手动修改", input_id, 1)
            if changed.parameters is None and original.parameters:
                originals[index] = original.parameters
        else:
            corrections.append((index, changed))
    if corrections:
        groups = resolve_level_groups([entry for _, entry in corrections], config_text)
        for (index, changed), group in zip(corrections, groups, strict=True):
            entry = next((entry for entry in group if entry.duplicate == changed.duplicate), None)
            if entry is None:
                raise ValueError(f"{changed.template_id} 没有副本 {changed.duplicate}。")
            rows[index] = (entry, "手动修改", changed.template_id, 1)
    for key, edit in edits.items():
        i = int(key)
        entry, source, value, size = rows[i]
        position = int_field(edit["level_index"], "预计投放关位", 1, 1000000) if edit.get("level_index") not in (None, "") else entry.level_index
        duplicate = int_field(edit.get("duplicate"), "副本号", 1, 10, entry.duplicate)
        if duplicate != entry.duplicate and (entry.level_id or i in originals):
            raise ValueError("已配置关卡请直接选择对应副本。")
        rows[i] = (replace(entry, level_index=position, duplicate=duplicate), source, value, size)
    return rows, originals


def _load_import(payload):
    upload = payload.get("template_files", [])
    if not isinstance(upload, list):
        raise ValueError("模板文件列表格式有误。")
    uploaded = upload_templates(upload)
    config_directory = require_config()
    snapshot = forecast.fingerprint(config_directory)
    if "scenarios" in payload:
        raw = payload["scenarios"]
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_SCENARIOS:
            raise ValueError("scenarios 需要 1–1000 行。")
        if any(payload.get(k) for k in ("paste", "file_text", "row_edits")):
            raise ValueError("结构化输入不能混用粘贴或编辑行。")
        rows = []
        originals = {}
        for r in raw:
            if not isinstance(r, dict):
                raise ValueError("副本输入应为对象。")
            name = clean_id(_text(r, "template_id"))
            if r.get("level_id") is not None and not isinstance(r["level_id"], str):
                raise ValueError("level_id 必须是字符串。")
            params = _text(r, "parameters")
            match = PARAMETER.fullmatch(params)
            if params and not match:
                raise ValueError("参数应为 A|Seed|幸运值|B。")

            def optional(key, lo, hi):
                return None if r.get(key) in (None, "") else int_field(r[key], key, lo, hi)
            entry = Entry(name, int_field(r.get("duplicate"), "副本号", 1, 10, 1),
                          Parameters(*map(int, match.groups())) if match else None,
                          clean_id(r["level_id"]) if r.get("level_id") else None,
                          optional("strategy_id", 0, 2147483647), optional("seed_group", 0, 2147483647),
                          optional("level_index", 1, 1000000), optional("fuuu_profile", 0, 4))
            if r.get("original_parameters") is not None:
                saved = PARAMETER.fullmatch(_text(r, "original_parameters"))
                if not saved or match:
                    raise ValueError("原参数仅用于推荐，格式为 A|Seed|幸运值|B。")
                originals[len(rows)] = Parameters(*map(int,saved.groups()))
            rows.append((entry, "显式参数", name, 1))
    else:
        rows, originals = _import_entries(payload, config_directory, uploaded)
    if payload.get("expected_snapshot", snapshot) != snapshot:
        raise ValueError("配置或模型版本已经变化，请重新解析。")
    return rows, config_directory, uploaded, originals, snapshot


def _board_directory(payload, scenarios, uploaded):
    raw_repository = _text(payload, "repository") or default_repository()
    needs_repository = any(entry.template_id not in uploaded for entry in scenarios)
    return repository_directory(raw_repository) if raw_repository and needs_repository else None


def _board_error(entry, config_directory, detail):
    if entry.level_id is None:
        return f"未在 {config_directory / 'config_level.csv'} 找到关卡 ID {entry.template_id}。{detail}"
    return detail


def preview(payload):
    level_range = parse_level_range(payload.get("level_range"))
    imported, config_directory, uploaded, originals, snapshot = _load_import(payload)
    path = _board_directory(payload, [entry for entry, *_ in imported], uploaded)
    errors = {}
    checked = set(uploaded)
    support = {k: limits(b) for k,b in uploaded.items()}
    fingerprints = {key: board.sha256 for key, board in uploaded.items()}
    rows = []
    levels = {}
    for entry, source, input_id, group_size in imported:
        template_id = entry.template_id
        if template_id not in checked:
            try:
                board = read_template(template_id, path)
                if hasattr(board, "sha256"):
                    fingerprints[template_id] = board.sha256
                    support[template_id] = limits(board)
            except (ValueError, OSError) as exc:
                errors[template_id] = str(exc)
            checked.add(template_id)
        if not entry.parameters:
            status = "只找到模板，需填写参数或选择推荐目标"
        elif source == "config_level":
            status = f"已从 config_level 读到 {group_size} 个副本"
        elif source == "粘贴参数":
            status = "已采用粘贴参数"
        else:
            status = "已采用" + source
        error = _board_error(entry, config_directory, errors[template_id]) if template_id in errors else None
        rows.append({
            "input_id": input_id, "level_id": entry.level_id, "template_id": template_id,
            "limits": support.get(template_id), "original_parameters": str(originals.get(len(rows)) or ""),
            "duplicate": entry.duplicate, "parameters": str(entry.parameters) if entry.parameters else "",
            "level_index": entry.level_index, "source": source, "status": status, "error": error,
        })
        if template_id not in errors:
            key = _level_key(entry)
            if key not in levels:
                resolved, warning = enrich(entry, config_directory, level_range=level_range)
                levels[key] = {"id": key[0], "position": resolved.level_index, "profile": resolved.fuuu,
                               "status": "matched" if not warning else "default" if resolved.fuuu is not None else "unavailable",
                               "warning": warning}
    return {"rows": rows, "templates": fingerprints, "snapshot": snapshot, "fuuu": list(levels.values()), "config_directory": str(config_directory)}


def prepare(payload):
    level_range = parse_level_range(payload.get("level_range"))
    imported, config_directory, uploaded, originals, snapshot = _load_import(payload)
    scenarios = [entry for entry, *_ in imported]
    trials = int_field(payload.get("trials"), "模拟局数", 1000, 20000, 1000)
    recommendation = any(entry.parameters is None for entry in scenarios)
    ranges = payload.get("ranges", {})
    if not isinstance(ranges, dict):
        raise ValueError("搜索范围格式有误。")
    goals = forecast.goals_for(payload) if recommendation else {}
    metric = next(iter(goals), None)
    target = sum(v / 2 for v in goals[metric]) if goals else None
    baseline = payload.get("baseline_help")
    if baseline is not None and baseline != "":
        baseline = int_field(baseline, "DDA 帮助值", -500, 500)
    else:
        baseline = None
    model = {**player_model(), "_config_directory": str(config_directory)}
    profile_count = len(model.get("player_policies", []))
    if profile_count < 1000:
        raise ValueError("当前真实点击模型不足 1,000 种玩家风格，无法开始模拟。")
    if model.get("feature_version") != FEATURE_VERSION:
        raise ValueError("玩家点击模型与当前模拟特征版本不一致，请使用与工具同一发布包中的模型。")
    path = _board_directory(payload, scenarios, uploaded)
    boards = dict(uploaded)
    for entry in scenarios:
        if entry.template_id not in boards:
            try:
                boards[entry.template_id] = read_template(entry.template_id, path)
            except (ValueError, OSError) as exc:
                raise ValueError(_board_error(entry, config_directory, str(exc))) from exc
    fixed = payload.get("simulation_seed") not in (None, "")
    entropy = int_field(payload["simulation_seed"], "模拟随机种子", 0, 2**63 - 1) if fixed else secrets.randbits(63)
    expected = payload.get("expected_templates", {})
    if not isinstance(expected, dict) or any(t not in boards or boards[t].sha256 != digest for t, digest in expected.items()):
        raise ValueError("复算的模板内容发生变化，请重新导入。")
    model.update(_snapshot=snapshot, _fixed_seed=fixed, _goals=goals)
    if recommendation:
        plans = [SearchPlan(boards[entry.template_id], ranges, entropy if fixed else (entropy + index) % 2**63, originals.get(index),
                            payload.get("search_mode","quick"), payload.get("candidate_budget"),
                            payload.get("review_count")) if entry.parameters is None else None
                 for index, entry in enumerate(scenarios)]
    else:
        plans = [None] * len(scenarios)
    warnings = ["裸胜率由回放行为模型估算；目前上线校准仍有限，新模板和塔牌的预测误差可能较大。"]
    if trials > profile_count:
        warnings.append(f"每组 {trials:,} 局使用 {profile_count:,} 个独立玩家画像，其余局数会再次抽样。")
    resolved = []
    for entry in scenarios:
        entry, warning = enrich(entry, config_directory, level_range=level_range)
        if entry.level_index is None:
            warnings.append(f"{entry.template_id} 缺少唯一关位，旧路径按第 300 关发牌和估算。")
        resolved.append(entry)
        if warning and warning not in warnings:
            warnings.append(warning)
    scenarios = resolved
    for template_id, level in boards.items():
        if template_id != level.template_id:
            warnings.append(f"{template_id} 的文件内部 ID 为 {level.template_id}；本次使用该文件的实际牌面。")
    if path is not None and payload.get("repository") and "scenarios" not in payload:
        remember_repository(path)
    return scenarios, boards, plans, trials, metric, target, model, entropy, baseline, originals, list(dict.fromkeys(warnings))


def _update(job_id, **fields):
    with LOCK:
        JOBS[job_id].update(fields)


def _level_key(entry):
    return entry.level_id or entry.template_id, entry.level_index


def _dequeue(job_id):
    # A cancelled queued job must release uploaded boards even when the head is paused.
    with LOCK:
        prepared = WAITING.pop(job_id, None)
    if prepared is not None:
        _serve_job(job_id, prepared)


def _cancel_locked(job_id):
    CONTROLS[job_id].cancel()
    if job_id in WAITING:
        del WAITING[job_id], CONTROLS[job_id]
        JOBS[job_id].update(status="cancelled", message="排队任务已取消。")
    else:
        JOBS[job_id].update(status="cancelling", message="正在停止模拟")


def _serve_job(job_id, prepared):
    from production_model import job_pool
    with LOCK:
        control = CONTROLS.get(job_id) or forecast.Control()
        CONTROLS[job_id] = control
    try:
        control.check()
        model = prepared[6]
        config = Path(model["_config_directory"])
        if model["_snapshot"] != forecast.fingerprint(config):
            raise ValueError("任务排队期间配置或模型已变化，请重新解析。")
        bulk = len(prepared[0]) >= 5 or any(plan and plan.count >= 4 for plan in prepared[2])
        workers = min(8, os.cpu_count() or 1) if bulk else 3
        # Only preload small search batches. Large one-off imports should not
        # duplicate the entire template repository in every worker.
        hot = {}
        if bulk:
            for entry, plan in zip(prepared[0], prepared[2]):
                if plan and plan.count >= workers and len(hot) < 4:
                    hot[entry.template_id] = prepared[1][entry.template_id]
        with job_pool(config, control, workers, hot) as pool:
            try:
                execute(job_id, prepared, pool, control, workers if bulk else 0, hot)
            finally:
                control.cancel()
    except CancelledError:
        _update(job_id, status="cancelled", message="已停止，已完成的结果保留。")
    except (ValueError, OSError) as exc:
        _update(job_id, status="error", message=str(exc))
    except Exception:
        traceback.print_exc()
        _update(job_id, status="error", message="模拟中断，请检查终端运行记录。")
    finally:
        with LOCK:
            CONTROLS.pop(job_id, None)


def simulate(payload):
    """Blocking Python API, returning the same job schema as HTTP without a server."""
    prepared = prepare(payload)
    key = uuid.uuid4().hex
    with LOCK:
        JOBS[key] = dict(status="running", rows=[], warnings=[], levels_total=len(set(map(_level_key, prepared[0]))))
    try:
        _serve_job(key, prepared)
        return JOBS[key]
    finally:
        with LOCK:
            JOBS.pop(key, None)


def execute(job_id, prepared, pool, control, width, hot=()):
    pending = {}
    try:
        from production_model import evaluate_candidate
        from simulation import _read_config, build_engine
        # A replaced CSV can retain its original mtime. Reuse only within this job.
        _read_config.cache_clear()
        scenarios, boards, plans, trials, metric, target, model, entropy, baseline, originals, warnings = prepared
        config = Path(model["_config_directory"])
        snapshot = model["_snapshot"]
        engine = None if width else build_engine(model, config_directory=config)
        # Exact within-job reuse only. The sample seed and all interventions are part of the key.
        scheduled = {}
        def task_key(i, p, screen):
            entry = replace(scenarios[i], parameters=p)
            return entry, seed_for(i), screen
        total_units = sum(1 if plan is None else plan.units for plan in plans) + len(originals)
        goals = model["_goals"]
        completed = 0
        rows = []
        remaining_by_level = Counter(map(_level_key, scenarios))
        failed_levels = set()
        finished_levels = 0

        def seed_for(i):
            return forecast.sample_seed(entropy, i, plans[i] is not None, model["_fixed_seed"])

        def args(i, p, screen=False):
            entry = replace(scenarios[i], parameters=p)
            seed = seed_for(i)
            return (boards[entry.template_id], entry, p, (trials, plans[i].screen_trials if screen else 0, 240)[screen],
                    seed ^ (0,0x39D3B,0x57ACD)[screen], baseline)

        def submit(i, p, screen=False):
            control.check()
            if width:
                key = task_key(i, p, screen)
                if key not in scheduled:
                    task = args(i, p, screen)
                    if scenarios[i].template_id in hot:
                        task = (None, *task[1:])
                    scheduled[key] = pool.submit(evaluate_candidate, task, screen)
                pending[i, p, screen] = scheduled[key]

        def run(i, p, screen=False):
            nonlocal completed, scheduled
            inputs = args(i, p, screen)
            board, entry, _, count, seed, _ = inputs
            control.check()
            _update(job_id, message=f"{entry.template_id} · 副本 {entry.duplicate} · {p} · {count:,} 局")
            def running(n, total):
                control.check()
                if total:
                    _update(job_id, progress=(completed + min(n / total, 1)) / total_units * 100)
            try:
                if width:
                    future = pending.pop((i, p, screen))
                    if len(scheduled) > 48:
                        scheduled = {k: v for k, v in scheduled.items() if not v.done()}
                    result, rank = future.result()
                elif screen:
                    result = engine.search_engine(*inputs, pool=pool, progress=running)
                else:
                    rank = {}
                    result = engine(*inputs, pool=pool, progress=running, ranking=rank)
                control.check()
                if screen:
                    return result
                row = forecast.record(result, board, entry, p, count, seed, baseline, snapshot)
                return rank.get(metric, result.get(metric)), row
            finally:
                completed += 1
                _update(job_id, progress=completed / total_units * 100)

        def simulate_scenario(index, entry, plan):
            nonlocal completed
            if plan is None:
                return dict(run(index, entry.parameters)[1], recommended=False)
            rejected, scores, full = [], {}, []
            refined, screened = 0, 0
            meta = dict(mode=plan.mode, legal=plan.total, distinct=plan.unique,
                        screening_budget=plan.count, review_budget=plan.reviews, metric=metric,
                        target=goals[metric], template=entry.template_id, duplicate=entry.duplicate)

            def progress(phase):
                nearest = min((r[metric] for _,r in full),key=lambda v:abs(v-target),default=None)
                _update(job_id, search=dict(meta, stage=phase, screened=screened, refined=refined,
                                            reviewed=len(full), closest=nearest))

            def screen_batch(candidates, stage, phase):
                nonlocal screened, refined
                progress(phase)
                # Bound pending work even when a deep search is cancelled.
                for item in candidates[:window]:
                    submit(index,item,stage)
                for j,p in enumerate(candidates):
                    try:
                        result = run(index,p,stage)
                        value = forecast.score(result,goals)
                        if math.isfinite(value):
                            if stage==2:
                                # Independent repeat. Prefer a small gap in both draws.
                                value = .2*scores[p] + .8*value + .1*abs(value-scores[p])
                            scores[p] = value
                        else:
                            scores.pop(p,None)
                            rejected.append(f"{p} 缺少有效目标指标。")
                    except ValueError as exc:
                        scores.pop(p,None)
                        rejected.append(str(exc))
                    if j+window < len(candidates):
                        submit(index,candidates[j+window],stage)
                    screened += stage==1
                    refined += stage==2
                    progress(phase)

            def ordered():
                return sorted(scores,key=lambda p:(scores[p],str(p)))

            window = max(1,width*2)
            initial = plan.explore()
            screen_batch(initial,1,"空间探索")
            if len(initial)<plan.count:
                screen_batch(plan.follow(initial,ordered()),1,"邻域搜索")
            if plan.refine:
                shortlist = ordered()[:plan.refine]
                completed += plan.refine-len(shortlist)
                scores = {p:scores[p] for p in shortlist}
                screen_batch(shortlist,2,"候选精筛")
            if not scores:
                raise ValueError(rejected[0] if rejected else "没有可估算目标的参数组合。")
            leaders = ordered()[:plan.reviews]
            completed += plan.reviews - len(leaders)
            original = originals.get(index)
            progress("正式复核")
            for p in leaders:
                submit(index,p)
            row = None
            try:
                for p in leaders:
                    try:
                        rank, record = run(index,p)
                    except ValueError as exc:
                        rejected.append(str(exc))
                        continue
                    if rank is None or not math.isfinite(forecast.score(record,goals)):
                        rejected.append(f"{p} 缺少正式复核指标。")
                        continue
                    full.append((rank,record))
                    row = forecast.select(full,metric,target,goals)
                    row.update(recommended=True, screened_parameters=screened, skipped_parameters=len(rejected),
                               verified_parameters=len(full), rejected_reasons=list(dict.fromkeys(rejected)),
                               screening_seed=str(seed_for(index) ^ 0x39D3B), search_seed=str(plan.seed),
                               refinement_seed=str(seed_for(index)^0x57ACD) if refined else None,
                               search_mode=plan.mode, search_bounds=plan.bounds, requested_bounds=plan.requested,
                               legal_parameters=plan.total,
                               distinct_parameters=plan.unique, refined_parameters=refined,
                               luck_collapsed=plan.luck_collapsed, screening_trials=plan.screen_trials,
                               refinement_trials=240 if refined else 0, review_budget=plan.reviews)
                    progress("正式复核")
                if not row:
                    raise ValueError(rejected[-1] if rejected else "没有可复核的有效推荐参数。")
                if original:
                    prior = next((r for _,r in full if r["parameters"]==str(original)),None)
                    if prior:
                        completed += 1
                        row["original_result"] = prior
                    else:
                        try:
                            submit(index, original)
                            row["original_result"] = run(index, original)[1]
                        except (ValueError, OSError) as exc:
                            row["original_error"] = f"原参数 {original} 无法复算：{exc}"
                return row
            except CancelledError:
                if row and snapshot == forecast.fingerprint(config):
                    _update(job_id, rows=rows+[dict(row,partial_search=True)])
                raise

        errors = next_index = 0
        for index, (entry, plan) in enumerate(zip(scenarios, plans)):
            control.check()
            while next_index < min(index + width, len(scenarios)):
                if plans[next_index] is not None:
                    if next_index == index:
                        next_index += 1
                    break
                submit(next_index, scenarios[next_index].parameters)
                next_index += 1
            _update(job_id, search=None)
            start = completed
            try:
                row = simulate_scenario(index, entry, plan)
            except (ValueError, OSError) as exc:
                errors += 1
                detail = f"{entry.template_id} · 副本 {entry.duplicate}：{exc}"
                warnings.append(detail)
                row = {"template_id": entry.template_id, "duplicate": entry.duplicate, "level_id": entry.level_id,
                       "level_index": entry.level_index,
                       "fuuu_profile": entry.fuuu, "parameters": str(entry.parameters) if entry.parameters else "—",
                       "error": str(exc)}
                completed = start + (1 if plan is None else plan.units) + (index in originals)
            if snapshot != forecast.fingerprint(config):
                raise ValueError("配置或模型在模拟过程中发生变化，已停止以避免混用。")
            rows.append(row)
            level = _level_key(entry)
            if row.get("error"):
                failed_levels.add(level)
            remaining_by_level[level] -= 1
            finished_levels += remaining_by_level[level] == 0 and level not in failed_levels
            _update(job_id, rows=rows.copy(), warnings=warnings.copy(), levels_done=finished_levels, levels_failed=len(failed_levels),
                    progress=completed / total_units * 100)
        _update(job_id, search=None)
        success = len(rows) - errors
        summary = f"已完成 {success} 个副本"
        if errors:
            summary += f"，{errors} 个未能模拟"
        control.check()
        _update(job_id, status="done" if success else "error", progress=100, message=summary, warnings=warnings)
    finally:
        for future in pending.values():
            future.cancel()


def choose_directory(kind="repository"):
    if sys.platform != "darwin":
        raise ValueError("当前系统不支持目录选择窗口，请手动输入路径。")
    prompt = "请选择 ulinkconfig 配置目录" if kind == "config" else "请选择模板目录"
    script = f'POSIX path of (choose folder with prompt "{prompt}")'
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", script],
            capture_output=True, text=True, timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("没能打开目录选择窗口，请手动输入路径。") from exc
    if result.returncode:
        if "-128" in result.stderr:
            return {"cancelled": True}
        raise ValueError("系统没有打开目录选择窗口，请手动输入路径。")
    path = require_config(result.stdout.strip()) if kind == "config" else repository_directory(result.stdout.strip())
    return {"repository": str(path)}


class QueueFull(Exception):
    pass


class Handler(BaseHTTPRequestHandler):
    server_version = "TileSimulation/1"

    def _allowed(self):
        host = f"{VALID_ORIGIN_HOST}:{self.server.server_port}"
        if self.headers.get("Host") != host or self.headers.get("Sec-Fetch-Site") == "cross-site":
            return False
        origin = self.headers.get("Origin")
        return not origin or origin == f"http://{host}"

    def _respond(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status, payload):
        self._respond(status, json.dumps(payload, ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8")

    def log_message(self, fmt, *args):
        if not self.path.startswith("/api/jobs/"):
            super().log_message(fmt, *args)

    def do_GET(self):
        if not self._allowed():
            return self._json(403, {"error": "请从本地工具地址访问。"})
        route = urlsplit(self.path).path
        if route == "/api/settings":
            return self._json(200, player_settings())
        match = re.fullmatch(r"/api/jobs/([a-f0-9]{32})", route)
        if match:
            with LOCK:
                row = JOBS.get(match[1])
                snapshot = row.copy() if row else None
            if snapshot:
                offset = parse_qs(urlsplit(self.path).query).get("offset", ["0"])[0]
                if not re.fullmatch("[0-9]{1,5}", offset):
                    return self._json(400, {"error":"结果偏移量无效。"})
                snapshot["rows"] = snapshot["rows"][int(offset):]
            return self._json(200, snapshot) if snapshot else self._json(404, {"error": "找不到模拟任务。"})
        path = STATIC / "index.html" if route == "/" else STATIC / route.lstrip("/")
        # Resolve only ordinary assets under the static tree (no directory listings).
        path = path.resolve()
        if path.is_relative_to(STATIC) and path.is_file() and path.suffix.lower() in {
            ".html", ".js", ".css", ".woff2", ".woff", ".svg", ".ico", ".png",
        }:
            if path.suffix == ".js":
                kind = "application/javascript; charset=utf-8"
            else:
                kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            return self._respond(200, path.read_bytes(), kind)
        return self._json(404, {"error": "找不到页面。"})

    def do_POST(self):
        if not self._allowed():
            return self._json(403, {"error": "请从本地工具地址访问。"})
        if self.headers.get_content_type() != "application/json":
            return self._json(415, {"error": "请提交 JSON。"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= MAX_BYTES:
                return self._json(413, {"error": "内容为空或大于 40 MB。"})
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("请求格式有误。")
            route = urlsplit(self.path).path
            if route == "/api/choose-directory":
                return self._json(200, choose_directory(payload.get("kind")))
            if route == "/api/preview":
                return self._json(200, preview(payload))
            if route == "/api/settings":
                values = {}
                repository = _text(payload, "repository")
                config = _text(payload, "config_directory")
                if repository:
                    values["repository"] = str(repository_directory(repository))
                if config:
                    values["config_directory"] = str(require_config(config))
                if not values:
                    raise ValueError("请填写模板目录或配置目录。")
                remember_settings(values)
                return self._json(200, player_settings())
            action = re.fullmatch(r"/api/jobs/([a-f0-9]{32})/(pause|resume|cancel)", route)
            if action:
                job_id, command = action.groups()
                with LOCK:
                    job, ctrl = JOBS.get(job_id), CONTROLS.get(job_id)
                    if ctrl and job["status"] in ("running", "paused"):
                        if command == "cancel":
                            _cancel_locked(job_id)
                        elif command == "pause":
                            ctrl.ready.clear()
                            job.update(status="paused")
                        else:
                            ctrl.ready.set()
                            job.update(status="running")
                    response = dict(status=job["status"]) if job else None
                return self._json(200, response) if response else self._json(404, {"error":"找不到模拟任务。"})
            if route != "/api/simulate":
                return self._json(404, {"error": "找不到操作。"})
            prepared = prepare(payload)
            job_id = uuid.uuid4().hex
            created = time.time()
            with LOCK:
                if len(CONTROLS) >= 3:
                    raise QueueFull("当前工作队列已满，请稍后重试。")
                CONTROLS[job_id] = forecast.Control()
                JOBS[job_id] = {
                    "status": "running", "message": "等待模拟", "progress": 0,
                    "rows": [], "warnings": prepared[-1], "created_at": created,
                    "cost_holdout_warning": _calibration_warning(prepared[6]),
                    "levels_done": 0, "levels_failed": 0, "levels_total": len(set(map(_level_key, prepared[0]))),
                }
                while len(JOBS) > 24:
                    finished = next((key for key, job in JOBS.items() if job["status"] in ("error", "done", "cancelled") and key not in CONTROLS), None)
                    if not finished:
                        break
                    del JOBS[finished]
                WAITING[job_id] = prepared
                EXECUTOR.submit(_dequeue, job_id)
            return self._json(202, {"job_id": job_id})
        except QueueFull as exc:
            return self._json(409, {"error": str(exc)})
        except (ValueError, OSError, csv.Error) as exc:
            return self._json(400, {"error": str(exc)})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--config-dir", help="ulinkconfig 仓库根目录或 csv 目录；默认自动发现")
    args = parser.parse_args()
    if args.config_dir:
        os.environ["TILE_SIM_CONFIG"] = args.config_dir
    with ThreadingHTTPServer((VALID_ORIGIN_HOST, args.port), Handler) as server:
        address = f"http://{VALID_ORIGIN_HOST}:{server.server_port}/"
        print(f"通关数据模拟 · {address}\n请保持此终端打开。", flush=True)
        if args.open:
            threading.Timer(0.2, webbrowser.open, args=(address,)).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n正在关闭；当前模拟将结束。", flush=True)
        finally:
            with LOCK:
                for job_id in tuple(CONTROLS):
                    _cancel_locked(job_id)
            EXECUTOR.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    main()
