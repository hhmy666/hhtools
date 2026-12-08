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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from cost_model import estimate as estimate_cost
from fuuu import enrich
from parameters import int_field, options
from scenario_inputs import Entry, PARAMETER, Parameters, clean_id, parse_entries, resolve_level_groups
from config_paths import discover_config, require_config
from sim_core.online_player_simulation import FEATURE_VERSION
from sources import (
    ROOT, DATA, MODELS, default_repository, model_path, read_template,
    remember_repository, remember_settings, repository_directory, upload_templates,
    verify_model_release,
)

MAX_BYTES = 40 * 1024 * 1024
MAX_SCENARIOS = 1000
VALID_ORIGIN_HOST = "127.0.0.1"
STATIC = ROOT / "frontend"
JOBS = {}
LOCK = threading.Lock()
EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="player-simulation")


@lru_cache(maxsize=8)
def _model(path, mtime):
    with path.open(encoding="utf-8") as file:
        payload = json.load(file)
    return payload


def player_model():
    verify_model_release()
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
        return '正式模型使用冻结局内策略与稳健融合校准；成熟期验收覆盖 578 组，跨批次与新模板仍存在预测误差。'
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
    return rows, originals


def _load_import(payload):
    upload = payload.get("template_files", [])
    if not isinstance(upload, list):
        raise ValueError("模板文件列表格式有误。")
    uploaded = upload_templates(upload)
    config_directory = require_config()
    rows, originals = _import_entries(payload, config_directory, uploaded)
    return rows, config_directory, uploaded, originals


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
    imported, config_directory, uploaded, _ = _load_import(payload)
    path = _board_directory(payload, [entry for entry, *_ in imported], uploaded)
    errors = {}
    checked = set(uploaded)
    rows = []
    levels = {}
    for entry, source, input_id, group_size in imported:
        template_id = entry.template_id
        if template_id not in checked:
            try:
                read_template(template_id, path)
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
            "duplicate": entry.duplicate, "parameters": str(entry.parameters) if entry.parameters else "",
            "source": source, "status": status, "error": error,
        })
        if template_id not in errors:
            key = _level_key(entry)
            if key not in levels:
                resolved, warning = enrich(entry, config_directory, level_range=level_range)
                levels[key] = {"id": key[0], "position": resolved.level_index, "profile": resolved.fuuu,
                               "status": "matched" if not warning else "default" if resolved.fuuu is not None else "unavailable",
                               "warning": warning}
    return {"rows": rows, "fuuu": list(levels.values()), "config_directory": str(config_directory)}


def prepare(payload):
    level_range = parse_level_range(payload.get("level_range"))
    imported, config_directory, uploaded, originals = _load_import(payload)
    scenarios = [entry for entry, *_ in imported]
    trials = int_field(payload.get("trials"), "模拟局数", 1000, 20000, 1000)
    metric = payload.get("target_metric")
    recommendation = any(entry.parameters is None for entry in scenarios)
    ranges = payload.get("ranges", {})
    if not isinstance(ranges, dict):
        raise ValueError("搜索范围格式有误。")
    target = None
    if recommendation:
        if metric not in ("mean_cost", "naked_win_rate"):
            raise ValueError("缺少副本参数，请选择预期人均消耗或裸胜率作为推荐目标。")
        try:
            target = float(payload.get("target_value"))
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError("请输入有效的推荐目标。") from exc
        if not math.isfinite(target) or target < 0 or (metric == "naked_win_rate" and target > 100):
            raise ValueError("裸胜率须在 0%–100%，预期人均消耗须为非负数。")
        if metric == "naked_win_rate":
            target /= 100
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
    entropy = secrets.randbits(63)
    if recommendation:
        plans = [options(boards[entry.template_id], ranges, entropy + index) if entry.parameters is None else None
                 for index, entry in enumerate(scenarios)]
    else:
        plans = [None] * len(scenarios)
    if path is not None:
        remember_repository(path)
    warnings = ["裸胜率由回放行为模型估算；目前上线校准仍有限，新模板和塔牌的预测误差可能较大。"]
    if trials > profile_count:
        warnings.append(f"每组 {trials:,} 局使用 {profile_count:,} 个独立玩家画像，其余局数会再次抽样。")
    resolved = []
    for entry in scenarios:
        entry, warning = enrich(entry, config_directory, level_range=level_range)
        resolved.append(entry)
        if warning and warning not in warnings:
            warnings.append(warning)
    scenarios = resolved
    for template_id, level in boards.items():
        if template_id != level.template_id:
            warnings.append(f"{template_id} 的文件内部 ID 为 {level.template_id}；本次使用该文件的实际牌面。")
    return scenarios, boards, plans, trials, metric, target, model, entropy, baseline, originals, warnings


def _update(job_id, **fields):
    with LOCK:
        JOBS[job_id].update(fields)


def _level_key(entry):
    return entry.level_id or entry.template_id, entry.level_index


def _estimate(engine, board, entry, params, trials, entropy, baseline, cost_model, progress):
    result = engine(board, entry, params, trials, entropy, baseline, progress=progress)
    if result.get("mean_cost") is None and cost_model:
        value = estimate_cost(result, cost_model)
        if value is not None:
            result["mean_cost"] = value
            result["cost_source"] = "线上资源消耗校准"
    return result


def execute(job_id, prepared):
    try:
        from simulation import build_engine

        scenarios, boards, plans, trials, metric, target, model, entropy, baseline, originals, warnings = prepared
        engine = build_engine(model, config_directory=Path(model["_config_directory"]))
        total_units = sum(1 if plan is None else len(plan) + min(5, len(plan)) for plan in plans) + len(originals)
        completed = 0
        rows = []
        remaining_by_level = Counter(map(_level_key, scenarios))
        failed_levels = set()
        finished_levels = 0

        def run(board, entry, params, count, random_seed):
            nonlocal completed
            _update(job_id, message=f"{entry.template_id} · 副本 {entry.duplicate} · {params} · {count:,} 局")
            def running(n, total):
                if total:
                    _update(job_id, progress=(completed + min(n / total, 1)) / total_units * 100)
            try:
                return _estimate(engine, board, entry, params, count, random_seed, baseline,
                                 model.get("cost_calibration"), running)
            finally:
                completed += 1
                _update(job_id, progress=completed / total_units * 100)

        def simulate_scenario(index, entry, plan):
            board = boards[entry.template_id]
            trial_seed = (entropy + index * 123019) % (2**63)
            extra = {}
            if plan is None:
                params = entry.parameters
                result = run(board, entry, params, trials, trial_seed)
            else:
                def rank(item):
                    params, values = item
                    estimate = values.get(metric)
                    return (abs(estimate - target) if estimate is not None else math.inf, str(params))
                nonlocal completed
                screen = []
                rejected = []
                for params in plan:
                    try:
                        result = run(board, entry, params, min(160, trials), trial_seed)
                        if result.get(metric) is not None:
                            screen.append((params, result))
                    except ValueError as exc:
                        # A single infeasible A/B/Seed combination does not stop
                        # other combinations for this template.
                        rejected.append(str(exc))
                if not screen:
                    raise ValueError(rejected[0] if rejected else "没有可估算目标的参数组合。")
                leaders = sorted(screen, key=rank)[:5]
                full = [(params, run(board, entry, params, trials, trial_seed ^ 0x39D3B)) for params, _ in leaders]
                completed += min(5, len(plan)) - len(full)
                params, result = min(full, key=rank)
                if result.get(metric) is None:
                    raise ValueError(f"{entry.template_id} 缺少估算该目标所需的模型数据，无法推荐参数。")
                extra = {
                    "target_metric": metric, "target_value": target,
                    "target_delta": result[metric] - target,
                    "screened_parameters": len(plan),
                    "skipped_parameters": len(rejected),
                    "verified_parameters": len(full),
                    "alternatives": [
                        {**v, "parameters": str(p), "target_delta": v[metric] - target}
                        for p, v in sorted(full, key=rank)[1:]
                    ],
                }
                original = originals.get(index)
                if original:
                    prior = next((values for candidate, values in full if candidate == original), None)
                    if prior is not None:
                        completed += 1
                    else:
                        try:
                            prior = run(board, entry, original, trials, trial_seed ^ 0x39D3B)
                        except (ValueError, OSError) as exc:
                            extra["original_error"] = f"原参数 {original} 无法复算：{exc}"
                    if prior is not None:
                        extra["original_result"] = {
                            "parameters": str(original), metric: prior[metric],
                        }
            return {**result, **extra, "template_id": entry.template_id, "duplicate": entry.duplicate,
                    "fuuu_profile": entry.fuuu, "level_id": entry.level_id, "level_index": entry.level_index, "parameters": str(params),
                    "trials": trials, "recommended": plan is not None}

        errors = 0
        for index, (entry, plan) in enumerate(zip(scenarios, plans)):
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
                completed = start + (1 if plan is None else len(plan) + min(5, len(plan))) + (index in originals)
            rows.append(row)
            level = _level_key(entry)
            if row.get("error"):
                failed_levels.add(level)
            remaining_by_level[level] -= 1
            finished_levels += remaining_by_level[level] == 0 and level not in failed_levels
            _update(job_id, rows=rows.copy(), warnings=warnings.copy(), levels_done=finished_levels, levels_failed=len(failed_levels),
                    progress=completed / total_units * 100)
        success = len(rows) - errors
        summary = f"已完成 {success} 个副本"
        if errors:
            summary += f"，{errors} 个未能模拟"
        _update(job_id, status="done" if success else "error", progress=100, message=summary, warnings=warnings)
    except (ValueError, OSError) as exc:
        _update(job_id, status="error", message=str(exc))
    except Exception:
        traceback.print_exc()
        _update(job_id, status="error", message="模拟中断。终端已记录错误；本任务已完成的副本仍可查看。")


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
            if route != "/api/simulate":
                return self._json(404, {"error": "找不到操作。"})
            with LOCK:
                full = sum(row["status"] == "running" for row in JOBS.values()) >= 3
            if full:
                return self._json(409, {"error": "当前工作队列已满，请稍后重试。"})
            prepared = prepare(payload)
            job_id = uuid.uuid4().hex
            created = time.time()
            with LOCK:
                JOBS[job_id] = {
                    "status": "running", "message": "等待模拟", "progress": 0,
                    "rows": [], "warnings": prepared[-1], "created_at": created,
                    "cost_holdout_warning": _calibration_warning(prepared[6]),
                    "levels_done": 0, "levels_failed": 0, "levels_total": len(set(map(_level_key, prepared[0]))),
                }
                while len(JOBS) > 24:
                    finished = next((key for key, job in JOBS.items() if job["status"] != "running"), None)
                    if not finished:
                        break
                    del JOBS[finished]
            EXECUTOR.submit(execute, job_id, prepared)
            return self._json(202, {"job_id": job_id})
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


if __name__ == "__main__":
    main()
