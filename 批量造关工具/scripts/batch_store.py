"""SQLite checkpoints and the local candidate/export registry."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time
import zipfile
import uuid
from collections import Counter, OrderedDict
from itertools import combinations, islice
from pathlib import Path

import board_codec
import crop_cover_repair
import engine
import export_versions
import near_geometry
import pure_crop
import repository_sync
import tile_crop
from repository_paths import SYNC_DIRECTORY_KEYS, discover_directories, repository_directory

ROOT = Path(__file__).resolve().parents[1]
# ProcessPoolExecutor lazily starts workers up to the number of runnable slots.
API_VERSION = 44
MAX_WORKERS = max(1, (getattr(os, 'process_cpu_count', os.cpu_count)() or 1))
if os.name == 'nt':
    MAX_WORKERS = min(MAX_WORKERS, 61)

MANIFEST_DIR = 'manifest'
MAX_INPUT_BYTES = 2 * 1024 * 1024
ATTEMPTS = 12
PREFLIGHT_VERSION = 13

def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def uid(prefix):
    return prefix + uuid.uuid4().hex

def ids_in(body, key, limit=500, *, unique=True):
    values = body.get(key, [])
    if not isinstance(values, list) or len(values) > limit or any(
        not isinstance(value, str) or not value.strip() for value in values
    ):
        raise ValueError(f'{key} 需要最多 {limit} 个非空 ID。')
    cleaned = [value.strip() for value in values]
    return list(dict.fromkeys(cleaned)) if unique else cleaned

def integer(value, label, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{label}需要 {low}–{high} 的整数。')
    return value

def clean_name(value):
    # The internal template ID is used for display. Only this bounded slug enters paths.
    return re.sub(r'[^A-Za-z0-9]+', '', value)[:40] or 'tile'

def valid_rule(value):
    if not isinstance(value,str):
        raise ValueError('命名规则需要填写文本。')
    rule = value.strip()
    if len(rule)>180*len('{原模板ID}') or not re.fullmatch(r'(?:[A-Za-z0-9]|\{(?:原模板ID|模式|序号)\})*',rule):
        raise ValueError('命名规则支持英文字母、数字、{原模板ID}、{模式}、{序号}。')
    return rule

def template_base(rule, mode, source, number, candidate_name):
    source_name = re.sub('[^A-Za-z0-9]','',source or 'new') or 'tile'
    base = (valid_rule(rule).replace('{原模板ID}',source_name).replace('{模式}',mode)
            .replace('{序号}',str(number))) if rule else re.sub('[^A-Za-z0-9]','',candidate_name)
    if not re.fullmatch('[A-Za-z0-9]{1,180}',base):
        raise ValueError('模板 ID 限 1–180 个英文字母、数字，请调整命名规则。')
    return base

def effective_params(row):
    return json.loads(row['overrides']).get(row['source'],{}).get('params',json.loads(row['params']))

def checked_board(board):
    if not isinstance(board, dict) or not isinstance(board.get('tiles'), list) or not isinstance(board.get('towers'), list):
        raise ValueError('模板缺少 tiles 或 towers 列表。')
    if not 1 <= len(board['tiles']) <= 4000 or len(board['towers']) > len(board['tiles']):
        raise ValueError('模板的牌或塔数量超出支持范围。')
    for key, fields in [('tiles', ('x','y','z','tile_id')), ('towers', ('x','y','direction'))]:
        for item in board[key]:
            if not isinstance(item, dict) or any(type(item.get(field)) is not int for field in fields):
                raise ValueError('牌和塔的坐标、层级、类型及朝向需要整数。')
            if max(abs(item['x']), abs(item['y']), abs(item.get('z', 0))) > 1024:
                raise ValueError('坐标或层级超出支持范围。')
    return board

def same_pieces(left, right):
    for key, fields in [('tiles', ('x','y','z','tile_id')), ('towers', ('x','y','direction'))]:
        def pieces(board):
            return sorted(tuple(item[f] for f in fields) for item in board[key])
        if pieces(left) != pieces(right):
            return False
    return True

def fixed_face_warnings(board):
    fixed_faces = Counter(t['tile_id'] for t in board['tiles'] if 1000 <= t['tile_id'] <= 9999)
    return [f'固定图案 {kind} 有 {amount} 张，还差 {-amount % 3} 张成组'
            for kind, amount in sorted(fixed_faces.items()) if amount % 3]

def crop_group_errors(board):
    count = len(board['tiles'])
    if not count or count % 3:
        return [f'总量有 {count} 张，需为非零的 3 的倍数才能成组']
    return []

def pure_blockers(warnings, source):
    # Keep support and coverage in the layout scoring, never in the delivery gate.
    alerts = {w for w in pure_crop.structural_alerts(warnings) if not w.startswith(('全遮盖：','悬空：'))}
    return alerts - pure_crop.issues(source) if alerts else set()

def crop_structure_errors(board, target_columns=None, *, strategy=None):
    errors = []
    heads = {(h['x'], h['y']):h['direction'] for h in board['towers']}
    ranks = Counter()
    for t in sorted(board['tiles'], key=lambda t:t['z']):
        point = t['x'], t['y']
        depth = ranks[point]
        ranks[point] += 1
        letter = engine.STRUCTURES.get(t['tile_id'])
        if letter:
            dx,dy = engine.VECTORS[heads[point]] if point in heads else (0,0)
            x,y = point[0]*5+dx*depth, point[1]*5+dy*depth
            if not (15 <= x <= 65 and 15 <= y <= 75):
                errors.append(f'{letter} 第 {t["z"]+1} 层 {point} 超出虚线框，请移回框内')
    stack_sizes = Counter((t['x'],t['y']) for t in board['tiles'])
    for head in board['towers']:
        anchor = (head['x'],head['y'])
        if stack_sizes[anchor]==1:
            errors.append(f'塔 {anchor} 仅有 {stack_sizes[anchor]} 张，需保留至少 2 张或移除整座塔')
    try:
        errors.extend(tile_crop.fit_errors(board,target_columns))
        if strategy=='pure':
            errors.extend(pure_crop.frame_errors(board,target_columns))
    except ValueError as exc:
        errors.append(str(exc))
    return errors

def crop_errors(board, target_columns=None, *, strategy=None):
    return engine.structure_errors(board) + crop_group_errors(board) + crop_structure_errors(board,target_columns,strategy=strategy)

def centered_crop_board(board, target_columns=None, *, strategy=None):
    errors = crop_structure_errors(board,target_columns,strategy=strategy)
    if errors:
        raise ValueError('请先精修并保存：'+' / '.join(errors))
    centered,offset = tile_crop.center(board)
    if strategy=='pure' and pure_crop.frame_errors(centered,target_columns):
        raise ValueError('整体居中会使纯削结果超出虚线框。')
    return centered,offset

def restore_crop_flags(board, source):
    """Derive editor permissions from the frozen source, including for old revisions."""
    for tile in board['tiles']:
        tile.pop('cropRemovable',None)
        index = tile.get('index')
        if type(index) is int and 0 <= index < len(source['tiles']):
            old = source['tiles'][index]
            tile['protected'] = old['protected']
            if old.get('cropRemovable') and old['tile_id'] == tile['tile_id']:
                tile['cropRemovable'] = True
    for head in board['towers']:
        index = head.get('index')
        if type(index) is int and 0 <= index < len(source['towers']):
            if source['towers'][index].get('protected'):
                head['protected'] = True
            else:
                head.pop('protected',None)
    return board

def review_bytes(mode, board, name, source, source_raw, measured=None, params=None, *, manual=False, optimize_groups=False):
    checked_board(board)
    raw = board_codec.encode(board, name, source_raw, crop=mode=='D')
    reread = board_codec.decode(raw)
    dimensions_match = all(board.get(key,default) == reread[key] for key,default in [('width',17),('height',19)])
    if reread['template_id'] != name or not dimensions_match or not same_pieces(board, reread):
        raise ValueError('编码回读与预览的模板 ID、牌或塔不一致。')
    if mode=='D':
        params = params or {}
        old_heads = {(h['x'],h['y']):h['direction'] for h in source['towers']}
        new_heads = {(h['x'],h['y']):h['direction'] for h in board['towers']}
        for tile in board['tiles']:
            index = tile.get('index')
            if index is None or index == -1:
                continue
            old = source['tiles'][index]
            anchor = old['x'],old['y']
            if old['protected'] and not old.get('cropRemovable') and old_heads.get(anchor) != new_heads.get(anchor):
                raise ValueError('含特殊属性的来源牌需要保留原始塔归属和方向')
        warnings = engine.validate(reread,source,board,check_groups=False,check_tower_depth=False,crop_projection=True)
        errors = crop_errors(reread,params.get('targetColumns'),strategy=params.get('cropStrategy'))
        if params.get('cropStrategy')=='pure':
            errors.extend(sorted(pure_blockers(warnings,source)))
        # Generation still searches for playable groups. Export needs only a complete total.
        grouping = errors if optimize_groups else warnings
        grouping.extend(issue for issue in engine.edit_errors(reread) if issue not in errors)
        grouping.extend(fixed_face_warnings(reread))
        return raw,errors,warnings
    if measured and not {'revealDelta','towerA','towerB'}.issubset(measured):
        measured = None  # Older snapshots predate these measures.
    if manual:
        errors = engine.edit_errors(reread)
        try:
            warnings = engine.validate_candidate(mode,reread,source,measured,params=params,lineage=board,review=True)
        except (ValueError,TypeError,KeyError) as exc:
            # A retired or inconsistent batch setting must not veto an encodable edit.
            warnings = engine.validate(reread,source,board,check_groups=False)
            warnings.append(f'原生成参数无法复验：{exc}')
        return raw,errors,warnings
    if params and 'structureMode' in params:
        actual = Counter(t['tile_id'] for t in reread['tiles'] if t['tile_id'] in engine.STRUCTURES)
        if actual != engine.structure_targets(source,params):
            raise ValueError('结构块数量与配置不符')
        # Recheck the geometry generator's original quantities before the type exchange.
        original = dict(board,tiles=[dict(t,tile_id=t.get('previousType',t['tile_id'])) for t in board['tiles']])
        problems = engine.validate_candidate(mode,original,source,params=params)
        return raw,problems+engine.edit_errors(reread),[]
    return raw,engine.structure_errors(reread)+engine.validate_candidate(mode,reread,source,measured,params=params,lineage=board),[]

def verified_bytes(mode, board, name, source, source_raw, measured=None, params=None, *, manual=False):
    raw,problems,warnings = review_bytes(mode,board,name,source,source_raw,measured,params,manual=manual)
    if problems:
        raise ValueError(' / '.join(problems[:4]))
    return raw,warnings

def pending_manual_review(metrics):
    return metrics.get('crop',{}).get('manualReview',{}).get('pending',False)

def require_review_complete(metrics):
    if pending_manual_review(metrics):
        issues = metrics.get('deliveryErrors') or [metrics['crop']['manualReview']['reason']]
        raise ValueError('待人工处理：'+' / '.join(issues))


def crop_fit_candidate(board, source, source_raw, name, params):
    raw,errors,warnings = review_bytes('D',board,name,source,source_raw,params=params,optimize_groups=True)
    return board_codec.content_digest(raw),errors,warnings


def removal_options(choices):
    """Visit both frontiers within the shared search budget, even for large B lists."""
    if len(choices)==1:
        for option in choices[0]:
            yield (option,)
        return
    left,right = choices
    for diagonal in range(len(left)+len(right)-1):
        for i in range(max(0,diagonal-len(right)+1),min(len(left),diagonal+1)):
            yield left[i],right[diagonal-i]


def complete_crop_groups(board, source, source_raw, name, params, previous, checkpoint):
    """Try the smallest grouping correction on exposed non-tower edges."""
    counts = Counter(t['tile_id'] for t in board['tiles'])
    heads = {(h['x'],h['y']) for h in board['towers']}
    ordinary = [t for t in board['tiles'] if (t['x'],t['y']) not in heads]
    layers = {}
    for t in ordinary:
        layers.setdefault(t['z'],[]).append(t)
    edges = {z:[(min(t[k] for t in layer),max(t[k] for t in layer)) for k in ('x','y')]
             for z,layer in layers.items()}
    issue_points = set()
    engine._editor_structure_warnings(board,crop_projection=True,issue_points=issue_points)
    ordinary.sort(key=lambda t:(t['x'],t['y'],t['z']) not in issue_points)
    choices = []
    for kind in (-10,-11):
        remainder = counts[kind]%3
        if not remainder:
            continue
        fringe = [t['index'] for t in ordinary if t['tile_id']==kind and not t.get('protected')
                  and any(t[k] in bounds for k,bounds in zip(('x','y'),edges[t['z']]))
                  and isinstance(t.get('index'),int)]
        choices.append(tuple(islice(combinations(fringe,remainder),512)))
    if not choices or not all(choices):
        return None
    previous_issues = set(previous)
    best = best_score = None
    limit = 512
    for turn,groups in enumerate(removal_options(choices)):
        if turn>=limit:
            break
        if checkpoint:
            checkpoint()
        removed = {i for group in groups for i in group}
        candidate = dict(board,tiles=[t for t in board['tiles'] if t.get('index') not in removed])
        if not candidate['tiles']:
            continue
        issues = engine._editor_structure_warnings(candidate,crop_projection=True)
        if any(w not in previous_issues for w in issues):
            continue
        normal,_ = engine._parts(candidate)
        axes = engine._axes(normal,[]) if normal else None
        unmatched = min(sum((*engine._mirror(x,y,axes,sym),z) not in normal
                            for x,y,z in normal) for sym in engine.SYMMETRIES)
        score = (sum(w.startswith('全遮盖') for w in issues),len(issues),unmatched)
        if best_score is not None and score>=best_score:
            continue
        _,errors,warnings = crop_fit_candidate(candidate,source,source_raw,name,params)
        if not errors and not any(w not in previous_issues and crop_layout_problem(w) for w in warnings):
            # Bound additional scoring work after the first deliverable result.
            if best is None:
                limit = min(limit,turn+97)
            best,best_score = candidate,score
            if score==(0,0,0):
                break
    return best


def crop_layout_problem(warning):
    # Automatic repairs also avoid introducing isolated tiles on the base layer.
    return pure_crop.structural_issue(warning) or '孤立非塔' in warning


def crop_plans(source, source_raw, name, params, checkpoint):
    target = params.get('targetColumns')
    alternatives = []
    board,report = tile_crop.optimize(source,target,checkpoint=checkpoint,alternatives=alternatives)
    budget = tile_crop.tower_cut_budget(len(source['tiles']))
    styled = report['rotationScope'] in ('towerLine','pairedFlanks')
    available = [(board,report,styled)]+[(other,detail,False) for other,detail in alternatives]
    baseline_count = max(len(option[0]['tiles']) for option in available)
    if report['removed'] or alternatives:
        def acceptable(candidate, detail):
            _,errors,warnings = crop_fit_candidate(candidate,source,source_raw,name,params)
            return not errors and not any(crop_layout_problem(w) for w in warnings)
        # Also show a feasible aligned option just beyond the automatic budget.
        # The second budget bounds the optional search when an original is tight.
        corner = tile_crop.aligned_corner_option(source,target,max(1,baseline_count-2*budget-2),acceptable,checkpoint)
        if corner:
            available.append((*corner,True))
    checked = []
    for candidate,detail,aligned in available:
        key,errors,warnings = crop_fit_candidate(candidate,source,source_raw,name,params)
        if errors:
            completed = complete_crop_groups(candidate,source,source_raw,name,params,warnings,checkpoint)
            if completed:
                candidate = completed
                detail = dict(detail,removed=len(source['tiles'])-len(candidate['tiles']),
                              after=list(tile_crop.projection_dimensions(candidate)))
                if len(available)==1:
                    return (board,report),(candidate,detail),dict(kind='grouping',extra=len(board['tiles'])-len(candidate['tiles']))
                key,errors,warnings = crop_fit_candidate(candidate,source,source_raw,name,params)
        if not errors:
            checked.append((candidate,detail,aligned,key))
    if not checked:
        return (board,report),None,None
    most = max(checked,key=lambda option:(len(option[0]['tiles']),option[2]))
    tidy = max((option for option in checked if option[2]),key=lambda option:len(option[0]['tiles']),default=None)
    if not tidy or most[3]==tidy[3] or len(tidy[0]['tiles'])>=len(most[0]['tiles']):
        return most[:2],None,None
    extra = len(most[0]['tiles'])-len(tidy[0]['tiles'])
    return most[:2],tidy[:2],dict(extra=extra,budget=budget)


def refresh_crop_plans(pair):
    """Compare the two current revisions, including edits made by older clients."""
    first,second = sorted(pair,key=lambda m:m['cropPlan']['number'])
    extra = first['count']-second['count']
    plan = second['cropPlan']
    grouping = plan.get('kind')=='grouping'
    if grouping:
        def needs_grouping(metric):
            return bool(metric['deliveryErrors'] or metric['a']%3 or metric['b']%3)
        comparable = needs_grouping(first) and not needs_grouping(second) and extra>0
    else:
        comparable = (extra>=0 and not first['deliveryErrors'] and not second['deliveryErrors']
                      and second['towerCount']>=2
                      and engine.TOWER_SYMMETRY_WARNING not in second['structureWarnings']
                      and engine.TOWER_SYMMETRY_WARNING in first['structureWarnings'])
    prefer_second = grouping or extra<=plan['budget']
    for metric in (first,second):
        current = metric['cropPlan']
        current.update(extra=extra,recommended=comparable and (metric is second)==prefer_second)
        if comparable:
            current.pop('manual',None)
        else:
            current['manual'] = True


def pure_crop_plan(source, source_raw, name, params, checkpoint):
    target = params.get('targetColumns')
    board,report = pure_crop.clip(source,target,checkpoint)
    board,moves = pure_crop.align(board,target,checkpoint)
    _,errors,warnings = crop_fit_candidate(board,source,source_raw,name,params)
    blockers = pure_blockers(warnings,source)
    if errors and not blockers:
        completed = complete_crop_groups(board,source,source_raw,name,params,warnings,checkpoint)
        if completed:
            report['repairRemoved'] = len(board['tiles'])-len(completed['tiles'])
            board = completed
    if blockers:
        report['manualReview'] = tile_crop.manual_review(board,target,reason='纯削后有需要修补的结构，请检查阵型。')
    report.update(after=list(tile_crop.projection_dimensions(board)),alignmentMoves=moves,
                  removed=len(source['tiles'])-len(board['tiles']))
    return board,report


def produce(mode, source_raw, params, seed, name, checkpoint=None):
    """Pure worker entry. Never writes user files or opens the history DB."""
    source = board_codec.decode(source_raw) if source_raw else None
    if mode=='D':
        target = params.get('targetColumns')
        alternate = comparison = None
        try:
            if params.get('cropStrategy')=='pure':
                board,report = pure_crop_plan(source,source_raw,name,params,checkpoint)
            else:
                (board,report),alternate,comparison = crop_plans(source,source_raw,name,params,checkpoint)
        except tile_crop.ManualCropRequired as exc:
            board = source
            review = tile_crop.manual_review(board,target,reason=str(exc))
            report = dict(before=review['dimensions'],after=review['dimensions'],targetColumns=target,
                          rotation=0,rotationScope='none',normalRotation=0,towerRotation=0,towerDirectionOnly=False,
                          removed=0,removedTowers=0,shortenedTowers=0,trimmedTowerTiles=0,manualReview=review)
            if params.get('cropStrategy')=='pure':
                report['strategy']='pure'
        def result(board, report):
            report.update(centered=False,edited=False,scale=tile_crop.reference_scale(board,target))
            if checkpoint:
                checkpoint()
            _,errors,warnings = review_bytes(mode,board,name,source,source_raw,params=params)
            measured = engine.metrics(board,source)
            measured.update(crop=report,deliveryErrors=errors,structureWarnings=warnings)
            return board,engine.fingerprint(board),measured
        primary = result(board,report)
        if alternate:
            alternate = result(*alternate)
            within_budget = comparison.get('kind')=='grouping' or comparison['extra']<=comparison['budget']
            primary[2]['cropPlan'] = dict(comparison,number=1,recommended=not within_budget)
            alternate[2]['cropPlan'] = dict(comparison,number=2,recommended=within_budget)
            primary[2]['_alternate'] = alternate
        return primary
    board = engine.generate(mode, source, params, seed, checkpoint=checkpoint)
    measured = board.pop('_metrics', None) or engine.metrics(board, source)
    verified_bytes(mode, board, name, source, source_raw, measured, params)
    return board, engine.fingerprint(board), measured

CANDIDATE_SCHEMA = """CREATE TABLE IF NOT EXISTS candidates(
    id TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id), source TEXT, parent TEXT,
    name TEXT UNIQUE NOT NULL, board TEXT NOT NULL, geometry TEXT NOT NULL,
    metrics TEXT NOT NULL, seed TEXT NOT NULL)"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sources(
    id TEXT PRIMARY KEY, name TEXT NOT NULL, raw BLOB NOT NULL,
    metrics TEXT NOT NULL, geometry TEXT NOT NULL, root TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS source_name ON sources(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS source_geometry ON sources(geometry);
CREATE TABLE IF NOT EXISTS presets(
    id TEXT PRIMARY KEY, mode TEXT NOT NULL, name TEXT NOT NULL COLLATE NOCASE,
    config TEXT NOT NULL, UNIQUE(mode,name));
CREATE TABLE IF NOT EXISTS preset_submissions(
    token TEXT PRIMARY KEY, selection TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS job_submissions(
    id TEXT PRIMARY KEY, signature TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(
    id TEXT PRIMARY KEY, mode TEXT NOT NULL, status TEXT NOT NULL, ids TEXT NOT NULL,
    target INTEGER NOT NULL, params TEXT NOT NULL, seed TEXT NOT NULL,
    dispatch INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status,dispatch);
CREATE INDEX IF NOT EXISTS job_dispatch ON jobs(dispatch);
CREATE TABLE IF NOT EXISTS rejections(
    job TEXT NOT NULL, reason TEXT NOT NULL, count INTEGER NOT NULL,
    PRIMARY KEY(job,reason)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS slots(
    id INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id), source TEXT,
    position INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    allowance INTEGER NOT NULL DEFAULT 12, error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS available_slots ON slots(job,status,attempts,id);
""" + CANDIDATE_SCHEMA + """;
CREATE TABLE IF NOT EXISTS exports(
    candidate TEXT NOT NULL, folder TEXT NOT NULL, name TEXT NOT NULL, sha TEXT NOT NULL,
    PRIMARY KEY(candidate,folder), UNIQUE(folder,name));
CREATE INDEX IF NOT EXISTS exported_sha ON exports(sha);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, job TEXT NOT NULL, source TEXT, stamp REAL NOT NULL, message TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_by_job ON events(job,id);
CREATE TABLE IF NOT EXISTS deliveries(
    candidate TEXT NOT NULL, folder TEXT NOT NULL, base TEXT NOT NULL, name TEXT NOT NULL, sha TEXT NOT NULL,
    PRIMARY KEY(candidate,folder,base), UNIQUE(folder,name));
CREATE INDEX IF NOT EXISTS delivery_sha ON deliveries(sha);
CREATE TABLE IF NOT EXISTS downloads(sha TEXT PRIMARY KEY,candidate TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS issued_names(
    name TEXT PRIMARY KEY COLLATE NOCASE, candidate TEXT NOT NULL, base TEXT NOT NULL, sha TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS version_replacements(
    backup TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE, old_sha TEXT NOT NULL,
    candidate TEXT NOT NULL, sha TEXT NOT NULL, retained_sha TEXT);
CREATE INDEX IF NOT EXISTS replaced_sha ON version_replacements(old_sha);
CREATE INDEX IF NOT EXISTS promoted_name ON version_replacements(name,candidate);
CREATE TABLE IF NOT EXISTS legacy_downloads(sha TEXT PRIMARY KEY, candidate TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS issued_candidate ON issued_names(candidate,base);
CREATE INDEX IF NOT EXISTS issued_sha ON issued_names(sha);
CREATE TABLE IF NOT EXISTS issued_crop_metrics(
    name TEXT PRIMARY KEY COLLATE NOCASE, candidate TEXT NOT NULL, metrics TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS delivered_content(
    candidate TEXT NOT NULL, sha TEXT NOT NULL, content BLOB NOT NULL,
    PRIMARY KEY(candidate,sha));
CREATE INDEX IF NOT EXISTS delivered_sha ON delivered_content(sha);
CREATE INDEX IF NOT EXISTS delivered_fingerprint ON delivered_content(content);
CREATE TABLE IF NOT EXISTS history_files(
    path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime INTEGER NOT NULL, ctime INTEGER NOT NULL,
    geometry TEXT NOT NULL, sha TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS history_geometry ON history_files(geometry);
CREATE TABLE IF NOT EXISTS history_names(sha TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS history_name ON history_names(name);
CREATE TABLE IF NOT EXISTS history(
    geometry TEXT PRIMARY KEY, path TEXT NOT NULL, sha TEXT NOT NULL);
"""

class PartialCropExport(ValueError):
    def __init__(self, message, folder, files):
        super().__init__(message)
        self.receipt = dict(output=str(folder), files=files)

class DeliveredContentConflict(ValueError):
    def __init__(self, candidate, delivered):
        self.delivered = delivered
        super().__init__(f"候选 {candidate} 与已有成品 {delivered} 的内容完全相同。请取消勾选或调整牌面后再交付。")


def cache_entry(cache, key, value, limit=16384):
    # Store-owned FIFO caches, accessed while holding the store lock.
    cache[key] = value
    if len(cache)>limit:
        cache.popitem(last=False)


class Store:
    @property
    def revision(self):
        # Scheduling can fail when SQLite itself cannot accept writes.
        return self.db.total_changes + self._health_changes

    @property
    def scheduler_error(self):
        return self._scheduler_error

    @scheduler_error.setter
    def scheduler_error(self, message):
        with self.lock:
            if message == self._scheduler_error:
                return
            self._scheduler_error = message
            self._health_changes += 1
            if message:
                logging.error('任务调度暂停，等待重试 · %s',message)
            else:
                logging.warning('任务调度已恢复')

    def __init__(self, data, default_output=None):
        self.data = Path(data).resolve()
        self.data.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.export_lock = threading.Lock()
        self.history_lock = threading.Lock()
        self.default_output = Path(default_output or self.data / '输出模板').resolve()
        self.instance = uuid.uuid4().hex[:12]
        self.export_key = secrets.token_bytes(32)
        self.changed_jobs = {}
        self.crop_names_revision = 0
        self.crop_center_eligibility = OrderedDict()
        self.crop_name_cache = OrderedDict()
        self.crop_content_keys = OrderedDict()
        self.live_units = {}
        self._pending_download = None
        self._scheduler_error = ''
        self._health_changes = 0
        self.db = sqlite3.connect(self.data / 'batch.sqlite3', timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.executescript(SCHEMA + near_geometry.DDL)
        self.migrate_candidate_geometry()
        if 'sketch' not in {r[1] for r in self.db.execute('PRAGMA table_info(near_shapes)')}:
            self.db.execute("ALTER TABLE near_shapes ADD COLUMN sketch BLOB")
        if 'overrides' not in {r[1] for r in self.db.execute('PRAGMA table_info(jobs)')}:
            self.db.execute("ALTER TABLE jobs ADD COLUMN overrides TEXT NOT NULL DEFAULT '{}'")
        for table, fields in {
            'jobs':{'workers':'INTEGER NOT NULL DEFAULT 0','created':'REAL','started':'REAL','ended':'REAL','active_from':'REAL',
                    'elapsed':'REAL NOT NULL DEFAULT 0','checkpoint':'REAL','preflight_version':'INTEGER NOT NULL DEFAULT 0',
                    'retained_from':'TEXT REFERENCES jobs(id)','preset_id':'TEXT','preset_name':'TEXT'},
            'slots':{'started':'REAL','ended':'REAL'},
            'candidates':{'crop_slot':'INTEGER NOT NULL DEFAULT 0'},
            'sources':{'content':'BLOB'},
            'history_names':{'content':'BLOB','path':'TEXT'}
        }.items():
            columns = {r[1] for r in self.db.execute(f'PRAGMA table_info({table})')}
            for name,kind in fields.items():
                if name not in columns:
                    self.db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {kind}')
        with self.db:
            self.db.execute('CREATE INDEX IF NOT EXISTS source_content ON sources(content)')
            # Existing profiles retain the original bytes, including extension fields.
            while rows := self.db.execute('SELECT id,raw FROM sources WHERE content IS NULL LIMIT 16').fetchall():
                self.db.executemany('UPDATE sources SET content=? WHERE id=?',
                                    ((board_codec.content_digest(raw),sid) for sid,raw in rows))
            self.db.execute('CREATE INDEX IF NOT EXISTS history_content ON history_names(content)')
            self.recover_history_metadata()
            self.db.execute('''INSERT OR IGNORE INTO deliveries(candidate,folder,base,name,sha)
                SELECT e.candidate,e.folder,c.name,e.name,e.sha FROM exports e JOIN candidates c ON e.candidate=c.id''')
            self.db.execute('''INSERT OR IGNORE INTO issued_names(name,candidate,base,sha)
                SELECT name,candidate,base,sha FROM deliveries ORDER BY rowid''')
            self.db.execute('''INSERT OR IGNORE INTO legacy_downloads(sha,candidate)
                SELECT d.sha,d.candidate FROM downloads d WHERE NOT EXISTS
                (SELECT 1 FROM issued_names i WHERE i.sha=d.sha)
                AND NOT EXISTS (SELECT 1 FROM version_replacements r WHERE r.old_sha=d.sha)''')
            self.recover_delivered_content()
            old = self.db.execute("""SELECT geometry,source,board FROM candidates c WHERE c.id NOT GLOB 'd_*' AND NOT EXISTS
                (SELECT 1 FROM near_shapes n WHERE n.geometry=c.geometry)""").fetchall()
            for row in old:
                near_geometry.register(self.db,self.family(row['source']),row['geometry'],
                                       near_geometry.shape(json.loads(row['board'])))
        naming_defaults = {'A':'new{原模板ID}','B':'new{原模板ID}','C':'new'}
        existing_keys = {row[0] for row in self.db.execute('SELECT key FROM settings')}
        discovered = discover_directories(set(SYNC_DIRECTORY_KEYS.values()) - existing_keys,Path.home(),ROOT.parent)
        defaults = {**discovered,'defaultSyncTargets':[],'output':None,'historyPaths':[None],'namingRules':naming_defaults}
        with self.db:
            for key, value in defaults.items():
                self.db.execute('INSERT OR IGNORE INTO settings VALUES(?,?)', (key, dump(value)))
            if self.db.execute('PRAGMA user_version').fetchone()[0] == 0:
                stored_rules = json.loads(self.db.execute("SELECT value FROM settings WHERE key='namingRules'").fetchone()[0])
                rules = {**stored_rules,**{mode:stored_rules.get(mode) or default for mode,default in naming_defaults.items()}}
                self.db.execute("UPDATE settings SET value=? WHERE key='namingRules'",(dump(rules),))
                self.db.execute('PRAGMA user_version=1')
            if self.db.execute('PRAGMA user_version').fetchone()[0] == 1:
                self.recover_crop_center_actions()
                self.db.execute('PRAGMA user_version=2')
            if self.db.execute('PRAGMA user_version').fetchone()[0] in (2,3,4,5,6):
                self.refresh_crop_sizes()
                self.db.execute('PRAGMA user_version=7')
            previous_output = json.loads(self.db.execute("SELECT value FROM settings WHERE key='output'").fetchone()[0])
            if isinstance(previous_output,str):
                # Before portable preferences, both automatic and custom paths were strings.
                # Only the actual default or the original installation's tool/output pair
                # identifies an automatic path. Keep other absolute locations verbatim.
                old = Path(previous_output)
                automatic = old==self.default_output or old.parts[-2:]==('批量造关工具','输出模板')
                stored = None if automatic else {'path':previous_output}
                self.db.execute("UPDATE settings SET value=? WHERE key='output'",(dump(stored),))
            # A reservation charged its attempt before dispatch. No result or
            # rejection was committed for any slot that is still marked working.
            self.db.execute("UPDATE slots SET status='pending',attempts=max(0,attempts-1) WHERE status='working'")
            for j in self.db.execute("SELECT id FROM jobs WHERE status='running'").fetchall():
                self.log(j[0],None,'服务重新启动，已从上次检查点排队续跑。')
            self.db.execute("""UPDATE jobs SET status='queued',elapsed=elapsed+
                max(0,coalesce(checkpoint,active_from)-coalesce(active_from,checkpoint,0)),active_from=NULL
                WHERE status='running' AND active_from IS NOT NULL""")
            self.db.execute("UPDATE jobs SET status='queued' WHERE status='running'")
            pending = self.db.execute("""SELECT * FROM jobs WHERE preflight_version<? AND
                status IN ('queued','paused','partial','failed')""",(PREFLIGHT_VERSION,)).fetchall()
            for row in pending:
                self.check_legacy_job(row)

        # A newly opened page needs this run's jobs, plus any recovered queue.
        self.session_start = self.db.execute('SELECT coalesce(max(rowid),0) FROM jobs').fetchone()[0]
        self.db.execute("""CREATE TEMP TABLE resumed AS SELECT id FROM jobs
                           WHERE status IN ('queued','running','paused')""")

    def migrate_candidate_geometry(self):
        # Older profiles used an unconditional UNIQUE(geometry). Preserve IDs and
        # the rowids used by incremental polling; only generated versions are unique.
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            indexes = self.db.execute('PRAGMA index_list(candidates)').fetchall()
            if any(row['origin']=='u' and [r['name'] for r in self.db.execute(
                    'SELECT name FROM pragma_index_info(?)',(row['name'],))]==['geometry'] for row in indexes):
                self.db.execute('ALTER TABLE candidates RENAME TO candidates_before_manual_versions')
                self.db.execute(CANDIDATE_SCHEMA)
                self.db.execute('INSERT INTO candidates(rowid,id,job,source,parent,name,board,geometry,metrics,seed) '
                                'SELECT rowid,id,job,source,parent,name,board,geometry,metrics,seed FROM candidates_before_manual_versions')
                self.db.execute('DROP TABLE candidates_before_manual_versions')
            self.db.execute('CREATE INDEX IF NOT EXISTS candidates_by_job ON candidates(job)')
            self.db.execute('CREATE INDEX IF NOT EXISTS candidates_by_parent ON candidates(parent)')
            self.db.execute('CREATE INDEX IF NOT EXISTS candidates_by_geometry ON candidates(geometry)')
            # Deterministic crops can share the input geometry and may be run again.
            self.db.execute('DROP INDEX IF EXISTS generated_geometry')
            self.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS generated_geometry_abc ON candidates(geometry)
                WHERE parent IS NULL AND id NOT GLOB 'd_*'""")

    def update_crop_metrics(self, row, metrics):
        # A previous delivery under the same ID must reproduce its original manifest.
        self.db.execute('''INSERT OR IGNORE INTO issued_crop_metrics(name,candidate,metrics)
            SELECT name,candidate,? FROM issued_names WHERE candidate=?''',(row['metrics'],row['id']))
        self.db.execute('UPDATE candidates SET metrics=? WHERE id=?',(dump(metrics),row['id']))

    def recover_crop_center_actions(self):
        # The old flag only described geometry. A no-op named the current revision
        # in the log, while a translation named the parent of the saved revision.
        checked, moved = set(), set()
        for event, in self.db.execute("""SELECT message FROM events
                WHERE message LIKE '% · 已在中心，跳过平移' OR message LIKE '% · 已居中，整体平移 (%'"""):
            name, _, action = event.rpartition(' · ')
            if action == '已在中心，跳过平移':
                checked.add(name)
            elif re.fullmatch(r'已居中，整体平移 \(-?\d+, -?\d+\)',action):
                moved.add(name)
        confirmed = set()
        rows = self.db.execute("""SELECT c.id,c.name,c.parent,c.metrics,p.name AS parent_name
            FROM candidates c LEFT JOIN candidates p ON p.id=c.parent
            WHERE c.id GLOB 'd_*' ORDER BY c.rowid""").fetchall()
        for row in rows:
            metrics = json.loads(row['metrics'])
            crop = metrics['crop']
            centered = (row['name'] in checked or row['parent_name'] in moved or
                        row['parent'] in confirmed and bool(crop.get('centered')))
            if centered:
                confirmed.add(row['id'])
            if crop.get('centered') != centered or 'edited' not in crop:
                crop.update(centered=centered,edited=crop.get('edited',bool(row['parent'])))
                self.update_crop_metrics(row,metrics)

    def refresh_crop_sizes(self):
        rows = self.db.execute("""SELECT c.id,c.name,c.metrics,c.board,s.raw,j.params
            FROM candidates c JOIN jobs j ON c.job=j.id JOIN sources s ON c.source=s.id
            WHERE j.mode='D'""").fetchall()
        for row in rows:
            board = json.loads(row['board'])
            source = board_codec.decode(row['raw'])
            params = json.loads(row['params'])
            metrics = json.loads(row['metrics'])
            metrics['crop'].update(before=list(tile_crop.projection_dimensions(source)),after=list(tile_crop.projection_dimensions(board)),
                                   targetColumns=params.get('targetColumns'),scale=tile_crop.reference_scale(board,params.get('targetColumns')))
            _,errors,warnings = review_bytes('D',board,row['name'],source,row['raw'],params=params)
            crop = metrics['crop']
            if pending_manual_review(metrics):
                if 'clipRemoved' in crop and not crop.get('edited') and not pure_blockers(warnings,source):
                    del crop['manualReview']
                else:
                    crop['manualReview'] = tile_crop.manual_review(board,params.get('targetColumns'),
                        reason=crop['manualReview']['reason'],pending=bool(errors))
            metrics.update(deliveryErrors=errors,structureWarnings=warnings)
            self.update_crop_metrics(row,metrics)

    def check_legacy_job(self, job):
        """Keep accepted results when rechecking outstanding work from previous releases."""
        overrides = json.loads(job['overrides'])
        base = json.loads(job['params'])
        sources = self.db.execute("SELECT DISTINCT source FROM slots WHERE job=? AND status IN ('pending','failed')",
                                  (job['id'],)).fetchall()
        changed = False
        for row in sources:
            sid = row['source']
            try:
                source = self.board(sid) if sid else None
                params = overrides.get(sid,{}).get('params',base)
                if job['mode']=='D':
                    tile_crop.max_width(params.get('targetColumns'))
                    errors = []
                else:
                    errors = engine.preflight(job['mode'],source,params)
            except (ValueError,TypeError,KeyError) as exc:
                errors = [str(exc)]
            if errors:
                changed = True
                message = ' / '.join(errors)
                self.db.execute("""UPDATE slots SET status='invalid',error=?,ended=? WHERE job=?
                    AND source IS ? AND status IN ('pending','failed')""",(message,time.time(),job['id'],sid))
                self.log(job['id'],sid,'旧批次参数重新预检：'+message)
        self.db.execute('UPDATE jobs SET preflight_version=? WHERE id=?',(PREFLIGHT_VERSION,job['id']))
        if changed:
            self.refresh_job(job['id'])


    def get_settings(self):
        with self.lock:
            values = {row['key']:json.loads(row['value']) for row in self.db.execute('SELECT * FROM settings')}
            values.pop('workers', None)
            output = values['output']
            values['output'] = str(self.default_output) if output is None else output['path']
            values['historyPaths'] = [str(self.default_output) if path is None else path
                                      for path in values['historyPaths']]
            csv = Path.home() / 'ulinkconfig/csv'
            values.setdefault('csv', str(csv) if (csv / 'config_client_level_fuuu_dup.csv').is_file() else '')
            root = Path(values['output'])
            values['modeOutputs'] = {mode:str(root / name if output is None else root) for mode,name in
                                     [('A','基于原模板造关'),('B','基于原模板造关'),
                                      ('C','从零构造'),('D','Tile放大模板修改')]}
            return dict(values, maxWorkers=MAX_WORKERS)

    def update_settings(self, body):
        with self.export_lock, self.lock, self.db:
            values = self.get_settings()
            for key in ('repo', 'tileRepo', 'output', 'csv'):
                if key not in body:
                    continue
                value = body[key]
                if (key in SYNC_DIRECTORY_KEYS.values() or key=='csv') and value == '':
                    values[key] = ''
                    continue
                if not isinstance(value, str) or not value.strip():
                    raise ValueError('目录需要填写绝对路径。')
                path = Path(value.strip()).expanduser()
                if not path.is_absolute():
                    raise ValueError('目录需要填写绝对路径。')
                path = path.resolve()
                if key in SYNC_DIRECTORY_KEYS.values():
                    path = repository_directory(key,path)
                if key == 'csv' and not path.is_dir():
                    raise ValueError('CSV 配置目录不存在。')
                if key == 'output' and path.exists() and not path.is_dir():
                    raise ValueError('输出路径需要是目录。')
                values[key] = str(path)
            if 'defaultSyncTargets' in body:
                targets = body['defaultSyncTargets']
                if (not isinstance(targets,list) or any(not isinstance(t,str) or t not in SYNC_DIRECTORY_KEYS for t in targets)
                        or len(set(targets)) != len(targets)):
                    raise ValueError('默认同步目标请选择模板仓、Tile 仓或两者。')
                values['defaultSyncTargets'] = targets
            if 'historyPaths' in body:
                values['historyPaths'] = self.history_paths(body['historyPaths'])
                self.save_history_paths(values['historyPaths'])
            if 'namingRules' in body:
                rules = body['namingRules']
                if not isinstance(rules,dict) or set(rules)-{'A','B','C','D'}:
                    raise ValueError('命名规则需要按 A、B、C、D 模式设置。')
                values['namingRules'] = {**values['namingRules'],**{m:valid_rule(v) for m,v in rules.items()}}
            self.check_output(values)
            if 'csv' in body:
                self.db.execute('INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)', ('csv',dump(values['csv'])))
            for key in ('repo','tileRepo','defaultSyncTargets','namingRules'):
                self.db.execute('UPDATE settings SET value=? WHERE key=?', (dump(values[key]), key))
            if 'output' in body:
                stored = None if Path(values['output'])==self.default_output else {'path':values['output']}
                self.db.execute("UPDATE settings SET value=? WHERE key='output'",(dump(stored),))
            if 'namingRules' in body or 'output' in body:
                self.crop_names_revision = self.revision
            return values

    def check_output(self, settings):
        folder = Path(settings['output']).resolve()
        for key in SYNC_DIRECTORY_KEYS.values():
            if settings.get(key):
                repo = Path(settings[key]).resolve()
                if folder == repo or repo in folder.parents or folder in repo.parents:
                    raise ValueError('输出目录与模板仓库、Tile 仓目录需要独立。')
        return folder

    @staticmethod
    def source_summary(row):
        return {'id':row['id'], 'name':row['name'], 'metrics':json.loads(row['metrics']), 'rootId':row['root']}

    def candidate_summary(self, row, name=None):
        metrics = json.loads(row['metrics'])
        if 'structures' not in metrics and metrics.get('count',0)>metrics.get('a',0)+metrics.get('b',0):
            # Old snapshots stored all non-A/B tiles together.
            board = json.loads(self.candidate_details(row['id'])['board'])
            counts = Counter(t['tile_id'] for t in board['tiles'])
            letters = {letter:counts[k] for k,letter in engine.STRUCTURES.items() if counts[k]}
            if letters:
                metrics['structures'] = letters
                if 'crop' in metrics:
                    crop = metrics['crop']
                    metrics['deliveryErrors'] = crop_errors(board,crop.get('targetColumns'),strategy=crop.get('strategy'))
        summary = {'id':row['id'], 'name':name or row['name'], 'sourceId':row['source'], 'parentId':row['parent'],
                   'metrics':metrics}
        if 'crop' in metrics:
            summary['cropSlot'] = row['crop_slot']
            if pending_manual_review(metrics):
                summary['canCenter'] = False
            else:
                # Geometry and source permissions are immutable for a given revision.
                if row['id'] not in self.crop_center_eligibility:
                    details = self.candidate_details(row['id'])
                    board = restore_crop_flags(json.loads(details['board']),board_codec.decode(details['raw']))
                    try:
                        params = effective_params(details)
                        centered_crop_board(board,params.get('targetColumns'),strategy=params.get('cropStrategy'))
                        allowed = True
                    except ValueError:
                        allowed = False
                    cache_entry(self.crop_center_eligibility,row['id'],allowed)
                summary['canCenter'] = self.crop_center_eligibility[row['id']]
        return summary

    def import_one(self, raw, content=None):
        if not 0 < len(raw) <= MAX_INPUT_BYTES:
            raise ValueError('模板为空或超过 2 MiB。')
        sha = digest(raw)
        sid = 's_' + sha
        with self.lock:
            row = self.db.execute('SELECT * FROM sources WHERE id=?', (sid,)).fetchone()
            if row:
                return self.source_summary(row)
        board = checked_board(board_codec.decode(raw))
        metric = engine.metrics(board, None)
        geometry = engine.fingerprint(board)
        if content is None:
            content = board_codec.content_digest(raw)
        with self.export_lock, self.lock, self.db:
            self.flush_download_receipt()
            # Reimported exports retain the root even when the file has been renamed.
            lineage = self.db.execute('''SELECT c.source,c.id,s.root FROM
                delivered_content e JOIN candidates c ON e.candidate=c.id
                LEFT JOIN sources s ON s.id=c.source WHERE e.sha=?
                ORDER BY e.rowid LIMIT 1''', (sha,)).fetchone()
            root = (lineage['root'] or lineage['id']) if lineage else sid
            self.db.execute('INSERT OR IGNORE INTO sources(id,name,raw,metrics,geometry,root,content) VALUES(?,?,?,?,?,?,?)',
                            (sid, board['template_id'], raw, dump(metric), geometry, root, content))
            self.crop_names_revision = self.revision
            row = self.db.execute('SELECT * FROM sources WHERE id=?', (sid,)).fetchone()
            return self.source_summary(row)

    def import_sources(self, body):
        repo_ids = ids_in(body, 'ids', unique=False)
        files = body.get('files', [])
        if not isinstance(files, list) or len(files) + len(repo_ids) > 500 or not (files or repo_ids):
            raise ValueError('请选择或输入 1–500 个模板。')
        repo = self.get_settings()['repo']
        sources, errors, duplicates = {}, [], []
        imported_files, first_inputs = {}, {}

        def record_merge(label, template_id, content):
            kept = sources[content]
            duplicates.append({'name':label,'templateId':template_id,'kept':kept['name'],
                               'keptId':kept['id'],'keptInput':first_inputs[content],
                               'reason':'sameIdAndContent' if template_id == kept['name'] else 'sameContent'})

        for is_file, item in [(True, f) for f in files] + [(False, s) for s in repo_ids]:
            label = str(item.get('name', '上传文件')) if is_file and isinstance(item, dict) else item[:188] if not is_file else '上传文件'
            try:
                if is_file:
                    if not isinstance(item, dict) or not isinstance(item.get('data'), str):
                        raise ValueError('上传的模板缺少内容。')
                    if len(item['data']) > 4 * (MAX_INPUT_BYTES // 3 + 1):
                        raise ValueError('文件超过 2 MiB。')
                    raw = base64.b64decode(item['data'], validate=True)
                else:
                    if not repo:
                        raise ValueError('请先配置模板仓库路径。')
                    lookup = item.removesuffix('_m.bytes') if item.endswith('_m.bytes') else item.removesuffix('.bytes')
                    if not re.fullmatch(r'[\w-][\w.-]{0,179}', lookup):
                        raise ValueError('模板 ID 含无效字符。')
                    filename = item if item.endswith('.bytes') else item + '_m.bytes'
                    if filename in imported_files:
                        record_merge(label,*imported_files[filename])
                        continue
                    path = (Path(repo) / filename).resolve()
                    if path.parent != Path(repo).resolve() or not path.is_file():
                        raise ValueError('仓库未找到该模板。')
                    with path.open('rb') as stream:
                        raw = stream.read(MAX_INPUT_BYTES + 1)
                if not 0 < len(raw) <= MAX_INPUT_BYTES:
                    raise ValueError('模板为空或超过 2 MiB。')
                content = board_codec.content_digest(raw)
                if content in sources:
                    template_id = board_codec.decode_id(raw)
                    record_merge(label,template_id,content)
                else:
                    sources[content] = self.import_one(raw,content)
                    first_inputs[content] = label
                    template_id = sources[content]['name']
                if not is_file:
                    imported_files[filename] = (template_id,content)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                errors.append({'name':label, 'error':str(exc)})
        if not sources:
            raise ValueError('；'.join(f"{e['name']}：{e['error']}" for e in errors))
        return {'sources':list(sources.values()), 'errors':errors, 'duplicates':duplicates}

    def plan_job(self, body):
        mode = body.get('mode')
        if mode not in ('A','B','C','D'):
            raise ValueError('请选择生成模式 A、B、C 或 D。')
        sources = ids_in(body,'sourceIds') if mode != 'C' else []
        if mode != 'C' and not sources:
            raise ValueError('该模式需要至少一个来源模板。')
        workers = body.get('workers','auto')
        if workers != 'auto':
            integer(workers,'并行工作进程',1,MAX_WORKERS)
        count = integer(body.get('count',1 if mode=='D' else 12), '每模板候选数', 1, 500)
        params = body.get('params', {})
        if not isinstance(params, dict) or len(dump(params)) > 24000:
            raise ValueError('生成参数无效。')
        overrides = body.get('overrides',{})
        if not isinstance(overrides,dict) or set(overrides) - set(sources):
            raise ValueError('仅可对本批选中的来源设置覆盖参数。')
        if mode=='D':
            if count!=1 or set(params)-{'targetColumns','cropStrategy'} or overrides:
                raise ValueError('Tile 放大按模板设置处理任务，仅支持设置裁剪方式和关卡目标列数。')
            if params.get('cropStrategy','balanced') not in ('balanced','pure'):
                raise ValueError('未知的 Tile 放大裁剪方式。')
            tile_crop.max_width(params.get('targetColumns'))
        counts = {sid:count for sid in (sources or [None])}
        for sid,custom in overrides.items():
            if not isinstance(custom,dict) or set(custom)-{'params','count'}:
                raise ValueError('单源覆盖仅支持 params 和 count。')
            counts[sid] = integer(custom.get('count',count),'每模板候选数',1,500)
            if 'params' in custom and (not isinstance(custom['params'],dict) or len(dump(custom['params']))>24000):
                raise ValueError('单源参数无效。')
        target = sum(counts.values())
        if target > 5000:
            raise ValueError('每批最多可请求 5000 个候选。')
        seed = body.get('seed')
        if seed is None or seed == '':
            seed = secrets.randbits(64)
        if type(seed) not in (str,int) or len(str(seed)) > 120:
            raise ValueError('批次种子需要整数或短文本。')
        rows = []
        for sid in counts:
            source = self.board(sid) if sid else None
            if sid and not sid.startswith('s_'):
                raise ValueError('请选择已导入的来源快照。')
            effective = overrides.get(sid,{}).get('params',params)
            estimate = {}
            problems = [] if mode=='D' else engine.preflight(mode,source,effective,estimate)
            rows.append({'sourceId':sid,'name':source['template_id'] if source else '从零生成',
                         'count':counts[sid],'errors':problems})
            if estimate.get('skip'):
                rows[-1]['skip'] = estimate['skip']
                target -= counts[sid]
            elif estimate and 'remodel' in effective:
                rows[-1]['estimate'] = estimate
        return {'mode':mode,'sources':sources,'target':target,'workers':workers,'params':params,'overrides':overrides,
                'seed':str(seed),'rows':rows}

    @staticmethod
    def plan_summary(plan):
        rows = plan['rows']
        can_start = any(not r['errors'] and not r.get('skip') for r in rows)
        return {'rows':rows,'valid':can_start and all(not r['errors'] for r in rows),
                'canStart':can_start,'target':plan['target']}

    def preflight(self, body):
        return self.plan_summary(self.plan_job(body))

    def log(self, job, source, message, stamp=None):
        self.db.execute('INSERT INTO events(job,source,stamp,message) VALUES(?,?,?,?)',
                        (job,source,time.time() if stamp is None else stamp,message))

    def job_receipt(self, ident, signature=None):
        row = self.db.execute('SELECT signature,result FROM job_submissions WHERE id=?',(ident,)).fetchone()
        if row is None:
            return None
        if signature is not None and row['signature'] != signature:
            raise ValueError('同一提交标识对应的生成参数已变化，请重新配置后提交。')
        return json.loads(row['result'])

    def lookup_job_receipt(self, ident):
        if not isinstance(ident,str) or not re.fullmatch('[0-9a-f]{32}',ident):
            raise ValueError('批次提交标识无效。')
        with self.lock:
            return {'receipt':self.job_receipt(ident)}

    def create_job(self, body, *, recreate=False):
        ident = body.get('submissionId')
        if 'submissionId' in body:
            if not isinstance(ident,str) or not re.fullmatch('[0-9a-f]{32}',ident):
                raise ValueError('批次提交标识无效。')
            # Hash the original request, before plan_job chooses a random seed.
            request = {k:v for k,v in body.items() if k != 'submissionId'}
            if recreate:
                request = ['recreate',request]
            signature = digest(json.dumps(request,sort_keys=True,separators=(',',':'),allow_nan=False).encode())
            with self.lock:
                if receipt := self.job_receipt(ident,signature):
                    return receipt
        original = body.get('id') if recreate else None
        if recreate:
            plan,preset_id,preset_name = self.recreate_plan(original)
        else:
            plan,preset_id,preset_name = self.plan_job(body),None,None
        with self.lock,self.db:
            if ident is not None:
                # Another connection may have committed while this plan was being checked.
                self.db.execute('BEGIN IMMEDIATE')
                if receipt := self.job_receipt(ident,signature):
                    return receipt
            result = self.insert_job(plan,body.get('retainedFrom'),preset_id,preset_name)
            try:
                if recreate:
                    self.log(result['id'],None,'沿用批次 '+original+' 的配置重新创建。')
                    self.changed_jobs[result['id']] = self.revision
                if ident is not None:
                    self.db.execute('INSERT INTO job_submissions VALUES(?,?,?)',(ident,signature,dump(result)))
            except sqlite3.Error:
                self.changed_jobs.pop(result['id'],None)
                raise
            return result

    def insert_job(self, plan, retained=None, preset_id=None, preset_name=None):
        """Insert a frozen plan inside the caller's transaction."""
        summary = self.plan_summary(plan)
        if not summary['canStart']:
            raise ValueError('；'.join(f"{r['name']}：{r.get('skip') or ' / '.join(r['errors'])}" for r in plan['rows'][:6]))
        skipped = {r['sourceId'] for r in plan['rows'] if r.get('skip')}
        if skipped:
            plan = dict(plan, sources=[s for s in plan['sources'] if s not in skipped],
                        overrides={k:v for k,v in plan['overrides'].items() if k not in skipped})
        job,now = uid('j_'),time.time()
        if retained is not None and (not isinstance(retained,str) or not self.db.execute(
                'SELECT 1 FROM jobs WHERE id=? AND mode=?',(retained,plan['mode'])).fetchone()):
            raise ValueError('要保留的批次不存在或生成方式不同，请重新选择。')
        self.db.execute("""INSERT INTO jobs(id,mode,status,ids,target,params,seed,overrides,created,workers,
            preflight_version,retained_from,preset_id,preset_name) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (job,plan['mode'],'queued',dump(plan['sources']),plan['target'],dump(plan['params']),
             plan['seed'],dump(plan['overrides']),now,0 if plan['workers']=='auto' else plan['workers'],
             PREFLIGHT_VERSION,retained,preset_id,preset_name))
        self.log(job,None,f"批次已创建，{len(plan['rows'])} 个来源，共请求 {plan['target']} 个候选。",now)
        slots = []
        for row in plan['rows']:
            if row.get('skip'):
                self.log(job,row['sourceId'],row['skip'],now)
                continue
            error = ' / '.join(row['errors'])
            if error:
                self.log(job,row['sourceId'],'参数预检未通过：'+error,now)
            for pos in range(row['count']):
                slots.append((job,row['sourceId'],pos,'invalid' if error else 'pending',error,now if error else None,
                              1 if plan['mode']=='D' else ATTEMPTS))
        self.db.executemany('INSERT INTO slots(job,source,position,status,error,ended,allowance) VALUES(?,?,?,?,?,?,?)',
                            sorted(slots,key=lambda item:item[2]))
        self.changed_jobs[job] = self.revision
        return {'id':job,'status':'queued',**summary}

    @staticmethod
    def preset_name(body):
        name = body.get('name')
        if not isinstance(name,str) or not 1 <= len(name.strip()) <= 80 or not name.strip().isprintable():
            raise ValueError('配置名称需填写 1–80 个可显示字符。')
        return name.strip()

    def save_preset(self, body):
        name,config = self.preset_name(body),body.get('config')
        if not isinstance(config,dict):
            raise ValueError('请选择要保存的生成配置。')
        with self.lock,self.db:
            plan = self.plan_job(config)
            # Only exact source snapshots can reuse their overrides and locked indices.
            params = dict(plan['params'])
            overrides = {sid:dict(override) for sid,override in plan['overrides'].items()}
            if params.pop('lockedIndices',None):
                if len(plan['sources'])!=1:
                    raise ValueError('请在对应的单个模板中保存锁定牌位。')
                overrides.setdefault(plan['sources'][0],{}).setdefault('params',plan['params'])
            saved = dict(count=config.get('count',12),params=params,overrides=overrides,workers=plan['workers'])
            if config.get('seed') not in ('',None):
                saved['seed'] = str(config['seed'])
            ident = uid('p_')
            try:
                self.db.execute('INSERT INTO presets(id,mode,name,config) VALUES(?,?,?,?)',
                                (ident,plan['mode'],name,dump(saved)))
            except sqlite3.IntegrityError as exc:
                raise ValueError('此模式下已有同名配置，请换一个名称。') from exc
        return {'id':ident,'name':name,'mode':plan['mode']}

    def rename_preset(self, body):
        name = self.preset_name(body)
        with self.lock,self.db:
            row = self.preset(body.get('id'))
            try:
                self.db.execute('UPDATE presets SET name=? WHERE id=?',(name,row['id']))
            except sqlite3.IntegrityError as exc:
                raise ValueError('此模式下已有同名配置，请换一个名称。') from exc
            return {'id':row['id'],'name':name,'mode':row['mode']}

    def delete_preset(self, body):
        with self.lock,self.db:
            row = self.preset(body.get('id'))
            self.db.execute('DELETE FROM presets WHERE id=?',(row['id'],))
            return {'id':row['id']}

    def preset(self, ident):
        row = self.db.execute('SELECT * FROM presets WHERE id=?',(ident,)).fetchone() if isinstance(ident,str) else None
        if not row:
            raise ValueError('找不到所选配置，请刷新列表。')
        return row

    @staticmethod
    def preset_config(row, mode, sources):
        if row['mode'] != mode:
            raise ValueError(f"配置「{row['name']}」适用于模式 {row['mode']}。")
        if mode=='C' and sources:
            raise ValueError('从零生成的配置不使用来源模板。')
        config = json.loads(row['config'])
        config['overrides'] = {sid:config['overrides'][sid] for sid in sources if sid in config['overrides']}
        return dict(config,mode=mode,sourceIds=sources)

    def load_preset(self, body):
        with self.lock:
            return self.preset_config(self.preset(body.get('id')),body.get('mode'),ids_in(body,'sourceIds'))

    @staticmethod
    def preset_selection(body):
        ids = ids_in(body,'presetIds')
        if not ids:
            raise ValueError('请勾选至少一份配置。')
        return {'mode':body.get('mode'),'sourceIds':ids_in(body,'sourceIds'),'presetIds':ids}

    def preset_plans(self, selection):
        plans,reports,snapshots = [],[],[]
        for ident in selection['presetIds']:
            row = self.preset(ident)
            config = self.preset_config(row,selection['mode'],selection['sourceIds'])
            snapshots.append([ident,row['name'],config])
            try:
                plan = self.plan_job(config)
            except ValueError as exc:
                summary = {'valid':False,'target':0,'rows':[],'error':str(exc)}
            else:
                summary = self.plan_summary(plan)
                plans.append((plan,ident,row['name']))
            reports.append(dict(summary,presetId=ident,presetName=row['name']))
        signature = dump(snapshots)
        return plans,{'jobs':reports,'valid':all(r['valid'] for r in reports),'target':sum(r['target'] for r in reports)},signature

    def preset_token(self, nonce, signature):
        message = (nonce+signature).encode()
        return nonce+'.'+hmac.new(self.export_key,message,hashlib.sha256).hexdigest()

    def preflight_presets(self, body):
        with self.lock:
            _,summary,signature = self.preset_plans(self.preset_selection(body))
            if summary['valid']:
                summary['token'] = self.preset_token(uuid.uuid4().hex,signature)
            return summary

    def create_preset_jobs(self, body):
        token = body.get('token')
        if not isinstance(token,str) or not re.fullmatch(r'[0-9a-f]{32}\.[0-9a-f]{64}',token):
            raise ValueError('请先检查所选配置。')
        selection = self.preset_selection(body)
        with self.lock,self.db:
            self.db.execute('BEGIN IMMEDIATE')
            receipt = self.db.execute('SELECT * FROM preset_submissions WHERE token=?',(token,)).fetchone()
            if receipt:
                if receipt['selection'] != dump(selection):
                    raise ValueError('所选配置或模板已变化，请重新检查。')
                return json.loads(receipt['result'])
            plans,summary,signature = self.preset_plans(selection)
            if not summary['valid'] or not hmac.compare_digest(token,self.preset_token(token.split('.')[0],signature)):
                raise ValueError('配置或来源已变化，请重新检查后生成。')
            jobs = []
            for plan,ident,name in plans:
                job = self.insert_job(plan,preset_id=ident,preset_name=name)
                jobs.append({'id':job['id'],'presetId':ident,'presetName':name,'target':plan['target']})
            result = {'jobs':jobs}
            self.db.execute('INSERT INTO preset_submissions VALUES(?,?,?)',(token,dump(selection),dump(result)))
            return result

    def reserve(self):
        with self.lock, self.db:
            job = self.db.execute("""SELECT j.* FROM jobs j WHERE j.status IN ('queued','running')
                AND EXISTS (SELECT 1 FROM slots s WHERE s.job=j.id AND s.status='pending')
                AND (j.workers=0 OR j.workers>(SELECT count(*) FROM slots s WHERE s.job=j.id AND s.status='working'))
                ORDER BY j.dispatch,j.rowid LIMIT 1""").fetchone()
            if job is None:
                return None
            slot = self.db.execute("""SELECT t.*,s.raw,s.name FROM slots t LEFT JOIN sources s ON t.source=s.id
                WHERE t.job=? AND t.status='pending' ORDER BY t.attempts,t.id LIMIT 1""", (job['id'],)).fetchone()
            attempt = slot['attempts'] + 1
            _seed = [job['seed'],slot['source'],slot['position'],attempt]
            seed = int.from_bytes(hashlib.sha256(dump(_seed).encode()).digest()[:8], 'big')
            prefix = clean_name(slot['name'] or 'new')
            name = f"{prefix}{job['mode']}{job['id'][2:12]}N{slot['id']:04d}"
            now = time.time()
            if job['status'] != 'running':
                self.log(job['id'],None,'开始分配工作进程。',now)
            self.db.execute("UPDATE slots SET status='working',attempts=?,started=coalesce(started,?),ended=NULL WHERE id=?",
                            (attempt,now,slot['id']))
            self.db.execute("""UPDATE jobs SET status='running',dispatch=(SELECT max(dispatch)+1 FROM jobs),
                started=coalesce(started,?),active_from=coalesce(active_from,?),checkpoint=?,ended=NULL
                WHERE id=?""", (now,now,now,job['id']))
            custom = json.loads(job['overrides']).get(slot['source'],{})
            params = custom.get('params',json.loads(job['params']))
            if job['mode']=='A' and 'remodel' in params:
                params['_variant'] = slot['position']+attempt-1
            args = (job['mode'],slot['raw'],params,seed,name)
            self.changed_jobs[job['id']] = self.revision
            return (slot['id'], args)

    def attach_unit(self, slot, flags, index):
        with self.lock:
            row = self.db.execute('SELECT j.id,j.status FROM slots s JOIN jobs j ON s.job=j.id WHERE s.id=?',
                                  (slot,)).fetchone()
            self.live_units[slot] = (row['id'],flags,index)
            flags[index] = int(row['status'] in ('paused','stopped'))

    def detach_unit(self, slot):
        with self.lock:
            self.live_units.pop(slot,None)

    def interrupted(self, slot):
        with self.lock,self.db:
            row = self.db.execute('SELECT job,source,status FROM slots WHERE id=?',(slot,)).fetchone()
            if row['status']=='working':
                # Replay the interrupted seed without charging an unfinished attempt.
                self.db.execute("UPDATE slots SET status='pending',attempts=max(0,attempts-1) WHERE id=?",(slot,))
            self.log(row['job'],row['source'],'搜索已在检查点中断，工作槽已释放。')
            self.changed_jobs[row['job']] = self.revision

    def finish(self, slot_id, args, result, error):
        with self.lock, self.db:
            slot = self.db.execute('''SELECT s.*,j.status AS jobstatus FROM slots s JOIN jobs j ON s.job=j.id
                                      WHERE s.id=?''', (slot_id,)).fetchone()
            if slot['jobstatus'] == 'stopped' or slot['status'] != 'working':
                return
            seed,name = args[-2:]
            if not error:
                board,geometry,metric = result
                alternate = metric.get('_alternate')
                if alternate:
                    metric = {key:value for key,value in metric.items() if key!='_alternate'}
                    self.db.execute('BEGIN IMMEDIATE')
                    self.db.execute('SAVEPOINT crop_plans')
                try:
                    self.insert_candidate(slot['job'],slot['source'],None,name,board,geometry,metric,seed,crop=args[0]=='D')
                    if alternate:
                        position = self.db.execute('SELECT max(crop_slot)+1 FROM candidates WHERE job=?',(slot['job'],)).fetchone()[0]
                        self.insert_candidate(slot['job'],slot['source'],None,name+'Plan2',*alternate,seed,crop=True,crop_slot=position)
                except ValueError as exc:
                    if alternate:
                        self.db.execute('ROLLBACK TO crop_plans')
                    error = str(exc)
                finally:
                    if alternate:
                        self.db.execute('RELEASE crop_plans')
            if error:
                self.db.execute('''INSERT INTO rejections VALUES(?,?,1)
                    ON CONFLICT(job,reason) DO UPDATE SET count=count+1''',(slot['job'],error))
                status = 'pending' if slot['attempts'] < slot['allowance'] else 'failed'
            else:
                status = 'done'
            now = time.time()
            if args[0]=='D':
                message = error or '已完成尺寸与数量校验'
                if not error and pending_manual_review(metric):
                    message = '待人工处理，已保留原模板：'+metric['crop']['manualReview']['reason']
                elif not error and metric.get('cropPlan',{}).get('kind')=='grouping':
                    message = '已保留草稿并生成成组修补方案'
                elif not error and metric['deliveryErrors']:
                    message = '已裁减，待精修：'+' / '.join(metric['deliveryErrors'])
                process = '纯削' if args[2].get('cropStrategy')=='pure' else 'Tile 放大'
                self.log(slot['job'],slot['source'],process+' · '+message,now)
            else:
                self.log(slot['job'],slot['source'],
                         f"候选 {slot['position']+1} · 第 {slot['attempts']} 次搜索 · "+(error or '验收通过'),now)
            self.db.execute('UPDATE slots SET status=?,error=?,ended=? WHERE id=?',
                            (status,error or '',None if status=='pending' else now,slot_id))
            self.db.execute('UPDATE jobs SET checkpoint=? WHERE id=?',(now,slot['job']))
            self.refresh_job(slot['job'])
            self.changed_jobs[slot['job']] = self.revision

    def family(self, source):
        if not source:
            return 'fromZero'
        return self.db.execute('SELECT root FROM sources WHERE id=?',(source,)).fetchone()[0]

    def insert_candidate(self, job, source, parent, name, board, geometry, metric, seed, *, crop=False, crop_slot=0):
        family = self.family(source)
        points = None if crop else near_geometry.shape(board)
        if not parent and not crop:
            duplicate = self.db.execute('SELECT path FROM history WHERE geometry=? UNION ALL SELECT name FROM sources WHERE geometry=? '
                                        'LIMIT 1',(geometry,geometry)).fetchone()
            if duplicate:
                raise ValueError('几何结构与已登记模板重复：'+duplicate[0])
            if self.db.execute("SELECT 1 FROM candidates WHERE geometry=? AND id NOT GLOB 'd_*'",(geometry,)).fetchone():
                raise ValueError('该几何结构已在历史候选中登记。')
            if near_geometry.duplicate(self.db,family,points):
                raise ValueError('与同源已登记候选的分层占位相似度达到 95%。')
        cid = uid('d_' if crop else 'c_')
        try:
            self.db.execute('''INSERT INTO candidates(id,job,source,parent,name,board,geometry,metrics,seed,crop_slot)
                VALUES(?,?,?,?,?,?,?,?,?,?)''',(cid,job,source,parent,name,dump(board),geometry,dump(metric),str(seed),crop_slot))
        except sqlite3.IntegrityError as exc:
            raise ValueError('该几何结构已在历史候选中登记。') from exc
        if crop:
            self.crop_name_cache.pop(job,None)
        else:
            near_geometry.register(self.db,family,geometry,points)
        self.changed_jobs[job] = self.revision
        return cid

    def refresh_job(self, job):
        if self.db.execute("SELECT 1 FROM slots WHERE job=? AND status IN ('pending','working') LIMIT 1",
                           (job,)).fetchone():
            return
        counts = dict(self.db.execute('SELECT status,count(*) FROM slots WHERE job=? GROUP BY status',(job,)))
        status = ('partial' if counts.get('done') else 'failed') if counts.get('failed') or counts.get('invalid') else 'completed'
        errors = self.db.execute("""SELECT error,count(*) AS n FROM slots WHERE job=? AND status IN ('failed','invalid')
                                    GROUP BY error ORDER BY n DESC LIMIT 3""",(job,))
        message = '；'.join(f"{row['error']}（{row['n']} 项）" for row in errors)
        self.freeze_clock(job,time.time())
        self.db.execute('UPDATE jobs SET status=?,error=?,ended=? WHERE id=?',(status,message,time.time(),job))
        mode = self.db.execute('SELECT mode FROM jobs WHERE id=?',(job,)).fetchone()[0]
        label = '完成' if mode=='D' else '合格'
        self.log(job,None,f"批次结束，{label} {counts.get('done',0)} 项。"+message)

    def freeze_clock(self, job, now):
        self.db.execute("""UPDATE jobs SET elapsed=elapsed+max(0,?-coalesce(active_from,?)),active_from=NULL,
                           checkpoint=? WHERE id=?""",(now,now,now,job))

    def recreate_plan(self, job):
        with self.lock:
            row = self.db.execute('SELECT * FROM jobs WHERE id=?',(job,)).fetchone()
            if not row:
                raise ValueError('找不到批次。')
            counts = dict(self.db.execute('SELECT source,count(*) FROM slots WHERE job=? GROUP BY source',(job,)))
            overrides = json.loads(row['overrides'])
            default = next(iter(counts.values()))
            for source,count in counts.items():
                if source and count != default:
                    overrides.setdefault(source,{})['count'] = count
            body = {'sourceIds':json.loads(row['ids']),'mode':row['mode'],'count':default,'workers':row['workers'] or 'auto',
                    'params':json.loads(row['params']),'overrides':overrides}
        return self.plan_job(body),row['preset_id'],row['preset_name']

    def recreate(self, job, retained=None):
        return self.control({'id':job,'action':'recreate','retainedFrom':retained})

    def control(self, body):
        job, action = body.get('id'), body.get('action')
        if action=='recreate':
            return self.create_job(body,recreate=True)
        with self.lock,self.db:
            row = self.db.execute('SELECT status,mode FROM jobs WHERE id=?',(job,)).fetchone()
            if not row:
                raise ValueError('找不到批次。')
            status = row[0]
            if action == 'pause' and status in ('queued','running','paused'):
                status = 'paused'
            elif action == 'resume' and status in ('paused','partial','failed','queued','running'):
                if status in ('partial','failed'):
                    if not self.db.execute("SELECT 1 FROM slots WHERE job=? AND status='failed' LIMIT 1",(job,)).fetchone():
                        raise ValueError('剩余模板存在确定性参数冲突，请调整参数并重新创建。')
                    self.db.execute("""UPDATE slots SET status='pending',ended=NULL,allowance=attempts+?
                                       WHERE job=? AND status='failed'""",(1 if row['mode']=='D' else ATTEMPTS,job))
                status = 'queued' if status != 'running' else status
            elif action == 'stop' and status in ('queued','running','paused','stopped'):
                self.db.execute("""UPDATE slots SET status='stopped',ended=?,
                    attempts=max(0,attempts-(status='working')) WHERE job=? AND status IN ('pending','working')""",
                    (time.time(),job))
                status = 'stopped'
            else:
                raise ValueError('当前批次状态不支持该操作。')
            now = time.time()
            if status in ('paused','stopped'):
                for jid,flags,index in self.live_units.values():
                    if jid==job:
                        flags[index]=1
                self.freeze_clock(job,now)
            if status != row[0]:
                self.log(job,None,{'pause':'已暂停分配新工作，等待当前搜索返回。','stop':'已终止批次，保留已经验收的候选。',
                                   'resume':'批次恢复排队。'}[action],now)
            self.db.execute("UPDATE jobs SET status=?,ended=?,error='' WHERE id=?",
                            (status,now if status=='stopped' else None,job))
            self.changed_jobs[job] = self.revision
            return {'id':job,'status':status}

    def logs(self, job, before=None, limit=50):
        with self.lock:
            rows = self.db.execute("""SELECT id,source AS sourceId,stamp AS time,message FROM events
                WHERE job=? AND id<? ORDER BY id DESC LIMIT ?""",(job,before or 2**63-1,min(250,max(1,limit))))
            return [dict(row) for row in rows]

    def pending_outputs(self):
        # A batch creates alternatives. Delivering any selected version resolves it.
        return bool(self.db.execute("""SELECT 1 FROM jobs j WHERE j.rowid>?
            AND EXISTS (SELECT 1 FROM candidates c WHERE c.job=j.id)
            AND NOT EXISTS (SELECT 1 FROM candidates c JOIN delivered_content d
                            ON d.candidate=c.id WHERE c.job=j.id) LIMIT 1""",(self.session_start,)).fetchone())

    def state(self, since=None, *, session=False):
        with self.lock:
            revision = self.revision
            prefix = 'session-' if session else ''
            if session:
                since = since[len(prefix):] if since and since.startswith(prefix) else None
            match = re.fullmatch(r'([a-f0-9]{12}):(\d{1,18}):(\d{1,18}):(\d{1,18})',since or '')
            delta = match is not None and match[1] == self.instance and int(match[2]) <= revision
            if delta and int(match[2]) == revision:
                return {'cursor':prefix+since,'unchanged':True}
            changed = [job for job,v in self.changed_jobs.items() if v > int(match[2])] if delta else []
            if delta and int(match[2]) < self.crop_names_revision:
                crop_jobs = [row[0] for row in self.db.execute("SELECT id FROM jobs WHERE mode='D'")]
                changed = list(dict.fromkeys(changed + crop_jobs))
            # Very old polling cursors can simply request a fresh snapshot.
            delta = delta and len(changed) <= 900
            source_after = int(match[3]) if delta else 0
            candidate_after = int(match[4]) if delta else 0
            filter_args = tuple(changed) if delta else ()
            placeholders = ','.join('?'*len(filter_args)) or 'NULL'
            job_filter = f'WHERE id IN ({placeholders})' if delta else ''
            slot_filter = f'WHERE job IN ({placeholders})' if delta else ''
            candidate_filter = ''
            if session:
                scope = f'SELECT id FROM jobs WHERE rowid>{self.session_start} UNION SELECT id FROM resumed'
                conjunction = ' AND ' if delta else ' WHERE '
                job_filter += conjunction + f'id IN ({scope})'
                slot_filter += conjunction + f'job IN ({scope})'
                candidate_filter = f' AND job IN ({scope})'
            sources = [self.source_summary(row) for row in self.db.execute(
                'SELECT id,name,metrics,root FROM sources WHERE rowid>? ORDER BY rowid DESC',(source_after,))]
            jobs = {}
            for row in self.db.execute(f'SELECT rowid AS seq,* FROM jobs {job_filter} ORDER BY rowid DESC',filter_args):
                elapsed = row['elapsed'] + (max(0,time.time()-row['active_from']) if row['active_from'] else 0)
                jobs[row['id']] = {'createdAt':row['created'],'startedAt':row['started'],'endedAt':row['ended'],
                                    'elapsedSeconds':elapsed if row['created'] else None,'activeSince':row['active_from'],
                                    'logs':self.logs(row['id'],limit=12),'id':row['id'],'mode':row['mode'],'status':row['status'],'target':row['target'],
                                    'error':row['error'],'sources':json.loads(row['ids']),'params':json.loads(row['params']),
                                    'retainedFrom':row['retained_from'],'presetId':row['preset_id'],'presetName':row['preset_name'],
                                    'workers':row['workers'] or 'auto','order':row['seq'],'seed':row['seed'],'seedText':row['seed'],'overrides':json.loads(row['overrides']),'candidates':[],'progress':[],'rejections':[],'done':0}
            for row in self.db.execute(f"""SELECT job,id,name,metrics,source,parent FROM candidates
                    WHERE rowid>? {candidate_filter} AND id NOT GLOB 'd_*' ORDER BY rowid""",(candidate_after,)):
                if jobs[row['job']]['mode'] != 'D':
                    jobs[row['job']]['candidates'].append(self.candidate_summary(row))
            settings = self.get_settings()
            for job in jobs.values():
                if job['mode']=='D':
                    current = self.current_crop_rows(job['id'],job['sources'])
                    plans,names = self.default_crop_delivery(job['id'],settings,current)
                    for _,row in current:
                        candidate = self.candidate_summary(row,names[row['id']])
                        self.mark_crop_delivery_status(candidate,plans.get(row['id']))
                        job['candidates'].append(candidate)
                    pairs = {}
                    for candidate in job['candidates']:
                        if 'cropPlan' in candidate['metrics']:
                            pairs.setdefault(candidate['sourceId'],[]).append(candidate['metrics'])
                    for pair in pairs.values():
                        if len(pair)==2 and any(m['crop'].get('edited') for m in pair):
                            refresh_crop_plans(pair)
                    groups = {}
                    for candidate in job['candidates']:
                        metrics = candidate['metrics']
                        if not metrics.get('deliveryErrors') and not pending_manual_review(metrics):
                            key = self.crop_content_key(candidate['id'])
                            groups.setdefault(key, []).append(candidate)
                    for group in groups.values():
                        if len(group) > 1:
                            representative = next((candidate for candidate in group if
                                not candidate['metrics'].get('deliveryEligibilityError')
                                and not candidate['metrics'].get('deliveredDuplicate')), group[0])
                            for candidate in group:
                                candidate['batchDeliveryGroup'] = representative['id']
            for row in self.db.execute(f"""SELECT job,source,count(*) target,sum(status='done') done,
                    sum(status IN ('failed','invalid')) failed,sum(status='invalid') invalid,
                    sum(status='working') working,sum(status='stopped') stopped,sum(attempts) attempts,
                    min(started) startedAt,CASE WHEN sum(status IN ('pending','working'))=0 THEN max(ended) END endedAt,
                    max(CASE WHEN error!='' THEN error ELSE '' END) error FROM slots {slot_filter} GROUP BY job,source""", filter_args):
                job = jobs[row['job']]
                job['done'] += row['done']
                job['progress'].append(dict(row))
            for row in self.db.execute(f'SELECT job,reason,count FROM rejections {slot_filter} ORDER BY count DESC',
                                       filter_args):
                rejected = jobs[row['job']]['rejections']
                if len(rejected) < 8:
                    rejected.append({'reason':row['reason'],'count':row['count']})
            history_count = self.db.execute('SELECT count(*) FROM history').fetchone()[0]
            max_source,max_candidate = self.db.execute('SELECT (SELECT coalesce(max(rowid),0) FROM sources),'
                '(SELECT coalesce(max(rowid),0) FROM candidates)').fetchone()
            presets = [dict(row) for row in self.db.execute('SELECT id,name,mode FROM presets ORDER BY rowid DESC')]
            return {'apiVersion':API_VERSION,'presets':presets,'cursor':f'{prefix}{self.instance}:{revision}:{max_source}:{max_candidate}','delta':delta,
                    'jobs':list(jobs.values()), 'sources':sources, 'settings':settings,
                    'historyCount':history_count, 'schedulerError':self.scheduler_error}

    def board(self, ident):
        with self.lock:
            row = self.db.execute('SELECT board,job,name,source FROM candidates WHERE id=?',(ident,)).fetchone()
            if row:
                board = json.loads(row['board'])
                if row['source'] and (ident.startswith('d_') or any(t['tile_id'] in engine.STRUCTURES for t in board['tiles'])):
                    raw = self.db.execute('SELECT raw FROM sources WHERE id=?',(row['source'],)).fetchone()[0]
                    restore_crop_flags(board,board_codec.decode(raw))
                if ident.startswith('d_'):
                    board['template_id'] = self.default_crop_names(row['job']).get(ident,row['name'])
                return board
            row = self.db.execute('SELECT raw FROM sources WHERE id=?',(ident,)).fetchone()
            if row:
                return board_codec.decode(row[0])
        raise ValueError('找不到该模板或候选。')

    def candidate_details(self, ident, issued_name=None):
        with self.lock:
            row = self.db.execute("""SELECT c.*,s.raw,s.name AS source_name,s.root,j.mode,j.params,j.overrides,j.seed AS batch_seed
                FROM candidates c JOIN jobs j ON c.job=j.id LEFT JOIN sources s ON c.source=s.id WHERE c.id=?""",
                (ident,)).fetchone()
            if not row:
                raise ValueError('找不到该候选。')
            if issued_name and row['mode']=='D':
                snapshot = self.db.execute('SELECT metrics FROM issued_crop_metrics WHERE candidate=? AND name=?',
                                           (ident,issued_name)).fetchone()
                if snapshot:
                    return dict(row,metrics=snapshot[0],issued_crop_snapshot=True)
            return row

    def validate_draft(self, body):
        board = checked_board(body.get('board'))
        cid = body.get('id')
        if not cid:
            return {'errors':engine.validate(board),'warnings':[]}
        if str(cid).startswith('s_'):
            return {'errors':engine.validate(board,self.board(cid),board),'warnings':[]}
        row = self.candidate_details(cid)
        source = board_codec.decode(row['raw']) if row['raw'] else None
        _,errors,warnings = review_bytes(row['mode'],board,row['name'],source,row['raw'],params=effective_params(row),manual=True)
        if row['mode']=='D' and (body.get('fromSource') is True or pending_manual_review(json.loads(row['metrics']))):
            # A partial edit must still be a representable board with valid source records.
            tile_crop.projection_dimensions(board)
            return {'errors':errors,'warnings':warnings,'canSaveDraft':True}
        return {'errors':errors,'warnings':warnings}

    def edit(self, body):
        row = self.candidate_details(body.get('id'))
        source_save = body.get('sourceSave')
        if source_save is not None and (source_save not in ('copy','replace') or row['mode']!='D'):
            raise ValueError('请选择另存或替换当前 Tile 放大候选。')
        try:
            result = self.save_edited_board(row,body,source_save=source_save)
        except (ValueError,KeyError,TypeError) as exc:
            with self.lock,self.db:
                self.log(row['job'],row['source'],f"{row['name']} · 编辑未保存 · {exc}")
                self.changed_jobs[row['job']] = self.revision
            raise
        with self.lock,self.db:
            if row['mode']=='D':
                self.apply_crop_delivery_status(result,row['job'])
                result['board']['template_id'] = result['name']
            action = '已复用已有版本' if result['reused'] else '编辑已保存'
            self.log(row['job'],row['source'],f"{row['name']} · {action} · {result['name']}")
            self.changed_jobs[row['job']] = self.revision
        return result

    def center_crop(self, body):
        cid,job = body.get('id'),body.get('jobId')
        if not isinstance(cid,str) or not isinstance(job,str) or not cid or not job:
            raise ValueError('请选择本批次的裁减结果。')
        row = self.candidate_details(cid)
        if row['job']!=job or row['mode']!='D':
            raise ValueError('只能居中当前 Tile 放大批次的裁减结果。')
        if pending_manual_review(json.loads(row['metrics'])):
            raise ValueError('此模板待人工处理，请先完成精修。')
        board = restore_crop_flags(json.loads(row['board']),board_codec.decode(row['raw']))
        params = effective_params(row)
        centered,(dx,dy) = centered_crop_board(board,params.get('targetColumns'),strategy=params.get('cropStrategy'))
        saved = self.save_edited_board(row,{'board':centered},centering=True)
        with self.lock,self.db:
            self.apply_crop_delivery_status(saved,job)
            action = f'已居中，整体平移 ({dx}, {dy})' if dx or dy else '已在中心，跳过平移'
            self.log(job,row['source'],f"{row['name']} · {action}")
            self.changed_jobs[job] = self.revision
        saved.pop('board',None)
        return dict(saved,canCenter=True,centered=True,skipped=not (dx or dy),dx=dx,dy=dy)

    def repair_crop(self, body):
        row = self.candidate_details(body.get('id'))
        if row['job']!=body.get('jobId') or row['mode']!='D':
            raise ValueError('只能修复当前 Tile 放大批次的裁减结果。')
        with self.lock:
            self.require_current_crop(row['id'])
        board = json.loads(row['board'])
        result = crop_cover_repair.repair(board,row['name'],row['raw'])
        if result['status']=='unchanged' and any(issue.startswith('全遮盖：') for issue in
                json.loads(row['metrics']).get('structureWarnings',[])):
            return dict(id=row['id'],status='unrepairable',reason='该处全遮盖需要按放大模板的塔展开位置手工处理。')
        if result['status']!='repaired':
            return dict(id=row['id'],status=result['status'],reason=result['reason'])
        try:
            saved = self.save_edited_board(row,{'board':result['board']},repair_digest=result['content'])
        except ValueError as exc:
            return dict(id=row['id'],status='unrepairable',reason=str(exc))
        with self.lock,self.db:
            self.apply_crop_delivery_status(saved,row['job'])
            self.log(row['job'],row['source'],f"{row['name']} · 全遮盖修复已保存 · {saved['name']}")
            self.changed_jobs[row['job']] = self.revision
        saved.pop('board',None)
        return dict(saved,status='repaired',reason=result['reason'])

    def save_edited_board(self, row, body, *, centering=False, source_save=None, repair_digest=None):
        source = board_codec.decode(row['raw']) if row['raw'] else None
        board = checked_board(body.get('board'))
        if row['mode']=='D':
            restore_crop_flags(board,source)
        name = f"{clean_name(row['name'])}E{uuid.uuid4().hex[:8]}"
        params = effective_params(row)
        raw,errors,warnings = review_bytes(row['mode'],board,name,source,row['raw'],params=params,manual=True)
        save_partial = row['mode']=='D' and not centering and repair_digest is None and (
            source_save or pending_manual_review(json.loads(row['metrics'])) or any(t['tile_id'] in engine.STRUCTURES for t in board['tiles']))
        blocking = errors
        if centering:
            blocking = crop_structure_errors(board,params.get('targetColumns'),strategy=params.get('cropStrategy'))
            if params.get('cropStrategy')=='pure':
                blocking = [issue for issue in errors if issue not in crop_group_errors(board)]
        if blocking and not save_partial:
            raise ValueError(' / '.join(blocking[:4]))
        key = board_codec.content_digest(raw)
        if repair_digest is not None and (key!=repair_digest or any('全遮盖' in warning for warning in warnings)):
            raise ValueError('修复结果未通过放大模板的全遮盖回读校验。')
        geometry = engine.fingerprint(board)
        if row['mode']=='D':
                # An independent copy shares source lineage but has its own revision chain.
            with self.export_lock,self.lock,self.db:
                self.db.execute('BEGIN IMMEDIATE')
                row = self.candidate_details(row['id'])
                slot = row['crop_slot']
                if source_save=='copy':
                    for fork in self.db.execute('SELECT * FROM candidates WHERE parent=? AND crop_slot<>?',(row['id'],slot)):
                        if self.crop_content_key(fork['id'])==key:
                            self.require_current_crop(fork['id'])
                            saved = json.loads(fork['board'])
                            return dict(self.candidate_summary(fork),reused=True,jobId=row['job'],board=restore_crop_flags(saved,source))
                    self.require_current_crop(row['id'])
                    slot = self.db.execute('SELECT max(crop_slot)+1 FROM candidates WHERE job=?',(row['job'],)).fetchone()[0]
                child = self.db.execute('SELECT * FROM candidates WHERE parent=? AND crop_slot=?',(row['id'],slot)).fetchone()
                if child:
                    if centering:
                        raise ValueError('此裁减结果已有更新版本，请刷新后选择当前结果。')
                    self.require_current_crop(child['id'])
                    saved = json.loads(child['board'])
                    if board_codec.content_digest(board_codec.encode(saved,name,row['raw'],crop=True))==key:
                        return dict(self.candidate_summary(child),reused=True,jobId=row['job'],board=restore_crop_flags(saved,source))
                    raise ValueError('此裁减结果已有更新版本，请刷新后选择当前结果。')
                current = json.loads(row['board'])
                metrics = json.loads(row['metrics'])
                report = metrics['crop']
                if source_save!='copy' and board_codec.content_digest(board_codec.encode(current,name,row['raw'],crop=True))==key:
                    if centering and not report['centered']:
                        report['centered'] = True
                        self.update_crop_metrics(row,metrics)
                        row = self.candidate_details(row['id'])
                    return dict(self.candidate_summary(row),reused=True,jobId=row['job'],board=restore_crop_flags(current,source))
                if source_save:
                    report = dict(before=list(tile_crop.projection_dimensions(source)),targetColumns=params.get('targetColumns'),
                                  rotation=0,removed=0,centered=False,fromSource=True)
                    if params.get('cropStrategy')=='pure':
                        report['strategy']='pure'
                    if errors:
                        report['manualReview'] = {'reason':'基于原模板的草稿需要精修。'}
                report['after'] = list(tile_crop.projection_dimensions(board))
                report['scale'] = tile_crop.reference_scale(board,effective_params(row).get('targetColumns'))
                report['centered'] = centering or (report['centered'] and tile_crop.is_centered(board))
                report['edited'] = report.get('edited',bool(row['parent'])) if centering else True
                if repair_digest is not None:
                    report['coverRepaired'] = True
                elif not centering:
                    report.pop('coverRepaired',None)
                if 'manualReview' in report:
                    report['manualReview'] = tile_crop.manual_review(board,params.get('targetColumns'),
                        reason=report['manualReview']['reason'],pending=bool(errors))
                metric = engine.metrics(board,source)
                metric.update(crop=report,deliveryErrors=errors,structureWarnings=warnings)
                if source_save!='copy' and 'cropPlan' in metrics:
                    metric['cropPlan'] = metrics['cropPlan']
                    siblings = self.db.execute('''SELECT c.id,c.metrics FROM candidates c
                        WHERE c.job=? AND c.source=? AND c.crop_slot<>? AND NOT EXISTS (
                            SELECT 1 FROM candidates newer WHERE newer.parent=c.id AND newer.crop_slot=c.crop_slot)
                        ''',(row['job'],row['source'],slot))
                    for other in siblings:
                        sibling = json.loads(other['metrics'])
                        if 'cropPlan' in sibling:
                            previous = sibling['cropPlan'].copy()
                            if report['edited'] or sibling['crop'].get('edited'):
                                refresh_crop_plans([metric,sibling])
                            if sibling['cropPlan']!=previous:
                                self.update_crop_metrics(other,sibling)
                            break
                cid = self.insert_candidate(row['job'],row['source'],row['id'],name,board,geometry,metric,row['seed'],crop=True,crop_slot=slot)
                return {'id':cid,'name':name,'sourceId':row['source'],'parentId':row['id'],'metrics':metric,
                        'jobId':row['job'],'cropSlot':slot,'reused':False,'board':board}
        with self.lock,self.db:
            self.db.execute('BEGIN IMMEDIATE')
            scope = self.delivery_scope(body)
            if not self.in_scope(row,scope):
                raise ValueError('候选不属于本次导出的模式或批次。')
            versions = self.db.execute('''WITH RECURSIVE ancestry(id,parent) AS (
                    SELECT id,parent FROM candidates WHERE id=?
                    UNION SELECT c.id,c.parent FROM candidates c JOIN ancestry a ON c.id=a.parent
                ), family(id) AS (
                    SELECT id FROM ancestry WHERE parent IS NULL
                    UNION SELECT c.id FROM candidates c JOIN family f ON c.parent=f.id
                )
                SELECT c.*,j.mode FROM candidates c JOIN jobs j ON j.id=c.job
                WHERE c.source IS ? AND c.geometry=? AND c.id NOT GLOB 'd_*'
                ORDER BY c.id=? DESC, c.id IN (SELECT id FROM ancestry) DESC,
                         c.id IN (SELECT id FROM family) DESC, c.job=? DESC, c.rowid''',
                (row['id'],row['source'],geometry,row['id'],row['job']))
            for previous in versions:
                if not self.in_scope(previous,scope):
                    continue
                previous_board = json.loads(previous['board'])
                if board_codec.content_digest(board_codec.encode(previous_board,name,row['raw']))==key:
                    return dict(self.candidate_summary(previous),reused=True,jobId=previous['job'],board=previous_board)
            metric = engine.metrics(board,source)
            metric['structureWarnings'] = warnings
            cid = self.insert_candidate(row['job'],row['source'],row['id'],name,board,geometry,metric,row['seed'])
            return {'id':cid,'name':name,'sourceId':row['source'],'parentId':row['id'],'metrics':metric,
                    'jobId':row['job'],'reused':False}

    def require_current_crop(self, cid):
        if self.db.execute('''SELECT 1 FROM candidates c JOIN candidates newer ON newer.parent=c.id
            AND newer.crop_slot=c.crop_slot WHERE c.id=? LIMIT 1''',(cid,)).fetchone():
            raise ValueError('此裁减结果已有更新版本，请刷新后选择当前结果。')

    def history_paths(self, paths):
        if not isinstance(paths,list) or not paths:
            raise ValueError('请至少选择一个历史模板目录。')
        folders = []
        for value in paths:
            if not isinstance(value,str) or not value.strip() or not Path(value.strip()).expanduser().is_absolute():
                raise ValueError('历史模板目录需要填写绝对路径。')
            folder = Path(value.strip()).expanduser().resolve()
            if not folder.is_dir() and not (folder==self.default_output and not folder.exists()):
                raise ValueError(f'找不到历史模板目录：{folder}')
            if str(folder) not in folders:
                folders.append(str(folder))
        return folders

    def save_history_paths(self, folders):
        # Resolve the built-in output directory on the computer running this copy.
        stored = [None if Path(path)==self.default_output else path for path in folders]
        self.db.execute("UPDATE settings SET value=? WHERE key='historyPaths'",(dump(stored),))

    def register_history_metadata(self, path, sha, name, content):
        self.db.execute('''INSERT INTO history_names(sha,name,content,path) VALUES(?,?,?,?)
            ON CONFLICT(sha) DO UPDATE SET content=excluded.content,path=excluded.path''',
            (sha,name,content,str(path)))
        self.crop_names_revision = self.revision

    def recover_history_metadata(self):
        # Older scans stored geometry and SHA only. Aliases and replaced files rule
        # out deriving the internal ID from the filename or trusting the path alone.
        missing = self.db.execute('''SELECT path,sha FROM history_files f WHERE NOT EXISTS
            (SELECT 1 FROM history_names n WHERE n.sha=f.sha AND n.content IS NOT NULL)
            UNION SELECT path,sha FROM history h WHERE NOT EXISTS
            (SELECT 1 FROM history_names n WHERE n.sha=h.sha AND n.content IS NOT NULL)''').fetchall()
        recovered = set()
        for path,sha in missing:
            path = Path(path)
            try:
                if sha in recovered or path.is_symlink() or not path.is_file():
                    continue
                with path.open('rb') as stream:
                    raw = stream.read(MAX_INPUT_BYTES+1)
                if len(raw)>MAX_INPUT_BYTES or digest(raw)!=sha:
                    continue
                name = board_codec.decode_id(raw)
                content = board_codec.content_digest(raw)
            except (OSError,ValueError):
                logging.exception('无法补录历史模板元数据 · %s',path)
                continue
            self.register_history_metadata(path,sha,name,content)
            recovered.add(sha)

    def import_history(self, body):
        with self.history_lock:
            return self.scan_history(body)

    def scan_history(self, body):
        settings = self.get_settings()
        values = body.get('paths', [body['path']] if body.get('path') else settings['historyPaths'])
        folders = self.history_paths(values)
        with self.lock,self.db:
            self.save_history_paths(folders)
        scanned = registered = added = error_count = match_count = 0
        errors, matches, pending = [], [], []
        pairs = set()

        def report_error(path, message):
            nonlocal error_count
            error_count += 1
            errors.append({'name':str(path),'error':str(message)})

        def register():
            nonlocal registered, added, match_count
            registered += len(pending)
            # Keep transactions short so generation can register its own candidates.
            with self.lock,self.db:
                for path,size,mtime,ctime,geometry,sha,name,content,changed in pending:
                    prior = self.db.execute('SELECT path FROM history_files WHERE geometry=? AND path!=? LIMIT 1',
                                            (geometry,path)).fetchone()
                    if not prior:
                        prior = self.db.execute('SELECT path FROM history WHERE geometry=? AND path!=?',
                                                (geometry,path)).fetchone()
                    if not prior:
                        prior = self.db.execute('SELECT name FROM candidates WHERE geometry=? UNION ALL '
                                                'SELECT name FROM sources WHERE geometry=? LIMIT 1',(geometry,geometry)).fetchone()
                    if prior:
                        pair = tuple(sorted((path,prior[0])))
                        if pair not in pairs:
                            pairs.add(pair)
                            match_count += 1
                            matches.append({'path':path,'matchedPath':prior[0]})
                    added += self.db.execute('INSERT OR IGNORE INTO history VALUES(?,?,?)',(geometry,path,sha)).rowcount
                    if changed:
                        self.register_history_metadata(path,sha,name,content)
                        self.db.execute('INSERT OR REPLACE INTO history_files VALUES(?,?,?,?,?,?)',
                                        (path,size,mtime,ctime,geometry,sha))
            pending.clear()

        roots = [Path(folder) for folder in folders]
        for root in roots:
            if not root.exists() or any(parent in roots for parent in root.parents):
                continue
            for directory, _, filenames in os.walk(root,followlinks=False,onerror=lambda e:report_error(e.filename,e)):
                for filename in filenames:
                    if not filename.lower().endswith('.bytes'):
                        continue
                    path = Path(directory)/filename
                    if path.is_symlink() or not path.is_file():
                        continue
                    scanned += 1
                    try:
                        stat = path.stat()
                        marker = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                        with self.lock:
                            cached = self.db.execute('SELECT f.geometry,f.sha,n.name,n.content FROM history_files f '
                                'JOIN history_names n ON f.sha=n.sha AND n.content IS NOT NULL '
                                'WHERE f.path=? AND size=? AND mtime=? AND ctime=?',(str(path),*marker)).fetchone()
                        if cached:
                            geometry,sha,name,content = cached
                        else:
                            with path.open('rb') as stream:
                                raw = stream.read(MAX_INPUT_BYTES+1)
                            if len(raw)>MAX_INPUT_BYTES:
                                raise ValueError('文件超过 2 MiB。')
                            board = checked_board(board_codec.decode(raw))
                            geometry = engine.fingerprint(board)
                            name = board['template_id']
                            sha = digest(raw)
                            content = board_codec.content_digest(raw)
                        pending.append((str(path),*marker,geometry,sha,name,content,cached is None))
                        if len(pending)>=64:
                            register()
                    except (ValueError,TypeError,KeyError,OSError) as exc:
                        report_error(path,exc)
        register()
        return {'paths':folders,'scanned':scanned,'added':added,'duplicate':registered-added,
                'errors':errors,'errorCount':error_count,'matches':matches,'matchCount':match_count}

    def record_delivery_content(self, cid, sha, key):
        inserted = self.db.execute('INSERT OR IGNORE INTO delivered_content(candidate,sha,content) VALUES(?,?,?)',
                                   (cid,sha,key))
        if inserted.rowcount:
            self.crop_names_revision = self.revision

    def recover_delivered_content(self):
        # Downloads acknowledge issuance. Old disk rows reserved names before either
        # file was written, so recover disk-only receipts from the published pair.
        downloads = self.db.execute("""SELECT d.candidate,d.sha,c.board,c.name,s.raw,j.mode FROM downloads d
            JOIN candidates c ON c.id=d.candidate LEFT JOIN sources s ON s.id=c.source
            JOIN jobs j ON j.id=c.job
            WHERE NOT EXISTS (SELECT 1 FROM delivered_content k WHERE k.candidate=d.candidate AND k.sha=d.sha)""")
        for cid,sha,board,name,source,mode in downloads:
            raw = board_codec.encode(json.loads(board),name,source,crop=mode=='D')
            self.record_delivery_content(cid,sha,board_codec.content_digest(raw))
        disks = self.db.execute("""SELECT candidate,folder,name,sha FROM deliveries d WHERE NOT EXISTS
            (SELECT 1 FROM delivered_content k WHERE k.candidate=d.candidate AND k.sha=d.sha)""")
        for cid,folder,name,sha in disks:
            folder = Path(folder)
            model = folder/(name+'_m.bytes')
            for path in (folder/MANIFEST_DIR/(name+'.manifest.json'),folder/(name+'.manifest.json')):
                try:
                    if not path.is_file() or path.is_symlink() or model.is_symlink():
                        continue
                    receipt = json.loads(path.read_bytes())
                    if not isinstance(receipt,dict) or (receipt.get('candidateId'),receipt.get('sha256'))!=(cid,sha):
                        continue
                    # A published manifest also proves success if the template was later moved.
                    if model.exists():
                        with model.open('rb') as stream:
                            raw = stream.read(MAX_INPUT_BYTES+1)
                    else:
                        row = self.candidate_details(cid)
                        raw = board_codec.encode(json.loads(row['board']),name,row['raw'],crop=row['mode']=='D')
                    if digest(raw)==sha:
                        self.record_delivery_content(cid,sha,board_codec.content_digest(raw))
                        break
                except (ValueError,OSError):
                    logging.exception('无法恢复交付记录 · %s · %s',cid,path)
                    continue

    def other_delivered_template(self, cid, key):
        return self.db.execute("""SELECT coalesce(i.name,c.name,k.candidate) FROM delivered_content k
            LEFT JOIN candidates c ON c.id=k.candidate
            LEFT JOIN issued_names i ON i.candidate=k.candidate AND i.sha=k.sha
            WHERE k.content=? AND k.candidate<>? ORDER BY k.rowid LIMIT 1""",(key,cid)).fetchone()

    def crop_content_key(self, cid):
        with self.lock:
            if cid not in self.crop_content_keys:
                row = self.candidate_details(cid)
                raw = board_codec.encode(json.loads(row['board']),row['name'],row['raw'],crop=True)
                cache_entry(self.crop_content_keys,cid,board_codec.content_digest(raw))
            return self.crop_content_keys[cid]

    def apply_crop_delivery_status(self, candidate, job):
        plans,names = self.default_crop_delivery(job)
        candidate['name'] = names.get(candidate['id'],candidate['name'])
        self.mark_crop_delivery_status(candidate,plans.get(candidate['id']))

    def mark_crop_delivery_status(self, candidate, plan):
        metrics = candidate['metrics']
        if not plan or metrics.get('deliveryErrors') or pending_manual_review(metrics):
            return
        base,name,_ = plan
        row = dict(id=candidate['id'],name=name,mode='D',source_id=candidate['sourceId'])
        try:
            self.check_candidate_delivery(row,name,base,self.crop_content_key(row['id']))
        except DeliveredContentConflict as exc:
            metrics['deliveredDuplicate'] = exc.delivered
        except ValueError as exc:
            metrics['deliveryEligibilityError'] = str(exc)

    def check_candidate_delivery(self, row, name, base, key):
        if row.get('parent') or row['mode']=='D':
            self.check_manual_history(row,name,key)
        else:
            self.check_generated_history(row)
        self.check_delivery_content(row,name,base,key)

    def check_delivery_content(self, row, name, base, key):
        cid = row['id']
        with self.lock:
            # Only a completed delivery earns a retry at its original internal ID.
            retry = self.db.execute("""SELECT 1 FROM delivered_content k JOIN issued_names i
                ON i.candidate=k.candidate AND i.sha=k.sha WHERE k.candidate=? AND k.content=? AND i.name=?""",
                (cid,key,name)).fetchone()
            if retry:
                return
            sources = self.db.execute("""SELECT s.name, i.base FROM sources s
                LEFT JOIN delivered_content k ON k.candidate=? AND k.sha=substr(s.id,3)
                LEFT JOIN issued_names i ON i.candidate=k.candidate AND i.sha=k.sha
                WHERE s.content=? AND (?<>'D' OR s.id<>?)""",(cid,key,row['mode'],row['source_id']))
            for source,issued_base in sources:
                # The same request may need a new suffix if an unrelated source
                # subsequently took the previously issued name.
                if issued_base and issued_base.lower()==base.lower() and self.registered_name_conflicts(cid,source):
                    continue
                raise ValueError(f"候选 {row['name']} 与已导入来源模板 {source} 的成品内容完全相同。请取消勾选或调整牌面后再交付。")
            match = self.other_delivered_template(cid,key)
        if match:
            raise DeliveredContentConflict(row['name'],match[0])

    def current_crop_rows(self, job, sources):
        rows = self.db.execute('''SELECT c.id,c.name,c.source,c.parent,c.metrics,c.crop_slot,s.name AS original
            FROM candidates c JOIN sources s ON s.id=c.source WHERE c.job=? AND NOT EXISTS (
                SELECT 1 FROM candidates newer WHERE newer.parent=c.id AND newer.crop_slot=c.crop_slot)
            ORDER BY c.crop_slot''',(job,))
        primary,alternates,plans = {},[],{}
        for row in rows:
            if row['crop_slot']:
                number = len(sources)+len(alternates)+len(plans)+1
                if 'cropPlan' in json.loads(row['metrics']):
                    plans[row['source']] = (number,row)
                else:
                    alternates.append((number,row))
            else:
                primary[row['source']] = row
        ordered = []
        for n,source in enumerate(sources,1):
            if source in primary:
                ordered.append((n,primary[source]))
            if source in plans:
                ordered.append(plans[source])
        return ordered+alternates

    def crop_result_names(self, job, rule, folder, occupied=None, versions=None, *, current=None):
        """Allocate names for every current crop, including drafts, in the batch's input order."""
        occupied = set() if occupied is None else occupied
        versions = {} if versions is None else versions
        names,errors = {},{}
        with self.lock:
            if current is None:
                sources = json.loads(self.db.execute('SELECT ids FROM jobs WHERE id=?',(job,)).fetchone()[0])
                current = self.current_crop_rows(job,sources)
            for number,row in sorted(current,key=lambda entry:entry[0]):
                cid = row['id']
                try:
                    base = template_base(rule,'D',row['original'],number,row['name'])
                    name,prior = self.export_name(cid,base,folder,occupied,versions)
                except (ValueError,OSError) as exc:
                    errors[cid] = str(exc)
                    continue
                names[cid] = base,name,prior
                occupied.add(name.lower())
        return names,errors

    def default_crop_names(self, job):
        return self.default_crop_delivery(job)[1]

    def default_crop_delivery(self, job, settings=None, current=None):
        # A results page loads many individual boards. Share the allocation across
        # those requests, but always allocate afresh for a confirmed delivery.
        with self.lock:
            settings = settings or self.get_settings()
            folder = Path(settings['modeOutputs']['D'])
            markers = []
            for path in (folder,folder/MANIFEST_DIR):
                try:
                    markers.append(path.stat().st_mtime_ns)
                except FileNotFoundError:
                    markers.append(None)
                except OSError as exc:
                    logging.warning('无法检查输出目录 %s · %s',path,exc)
                    markers.append(None)
            rule = settings['namingRules'].get('D','')
            key = (self.crop_names_revision,folder,rule,*markers)
            cached = self.crop_name_cache.get(job)
            if cached and cached[0]==key:
                return cached[1:]
            plans,errors = self.crop_result_names(job,rule,folder,current=current)
            names = {cid:plan[1] for cid,plan in plans.items()}
            names.update(dict.fromkeys(errors,'待调整命名规则'))
            cache_entry(self.crop_name_cache,job,(key,plans,names),limit=256)
            return plans,names

    @staticmethod
    def in_scope(row, scope):
        mode,jobs = scope
        return mode is None or (row['mode']==mode and (jobs is None or row['job'] in jobs))

    def delivery_scope(self, body):
        scope = body.get('scope')
        if scope is None:
            return None, None
        if not isinstance(scope,dict) or set(scope)-{'mode','jobId'} or scope.get('mode') not in ('A','B','C','D'):
            raise ValueError('请选择本次导出的模式和批次。')
        mode,head = scope['mode'],scope.get('jobId')
        if 'jobId' not in scope and mode != 'D':
            return mode,None
        if not isinstance(head,str) or not head:
            raise ValueError('请选择本次导出的批次。')
        batches = set()
        while head and head not in batches:
            row = self.db.execute('SELECT mode,retained_from FROM jobs WHERE id=?',(head,)).fetchone()
            if not row or row['mode'] != mode:
                raise ValueError('找不到本次导出的批次。')
            batches.add(head)
            head = row['retained_from'] if mode != 'D' else None
        return mode,batches

    def planned_exports(self, body, *, preview_names=None):
        settings = self.get_settings()
        output = body.get('output')
        if output is not None and output!='':
            if not isinstance(output,str) or not Path(output.strip()).expanduser().is_absolute():
                raise ValueError('本次导出目录需要填写绝对路径。')
            settings['output'] = str(Path(output.strip()).expanduser().resolve())
        elif body.get('scope'):
            mode,_ = self.delivery_scope(body)
            settings['output'] = settings['modeOutputs'].get(mode,settings['output'])
        folder = self.check_output(settings)
        if folder.exists() and not folder.is_dir():
            raise ValueError('本次输出路径需要是目录。')
        plans = self.plan_delivery(body,settings['namingRules'],folder,preview_names=preview_names)
        snapshot = dump([str(folder),body.get('scope'),[(cid,base,name) for cid,base,name,_ in plans]]).encode()
        token = hmac.new(self.export_key,snapshot,hashlib.sha256).hexdigest()
        return folder,plans,token

    def plan_delivery(self, body, rules, folder=None, *, preview_names=None):
        self.flush_download_receipt()
        ids = ids_in(body,'ids',5000)
        override = valid_rule(body['namingRule']) if 'namingRule' in body else None
        plans,occupied = [],set()
        next_versions = {}
        selected,by_geometry = [],{}
        with self.lock:
            scope = self.delivery_scope(body)
            if not ids and (preview_names is None or scope[0]!='D'):
                raise ValueError('请先勾选候选。')
            for cid in ids:
                row = self.db.execute("""SELECT c.id,c.job,c.name,c.parent,c.geometry,c.source AS source_id,s.name AS source,j.mode FROM candidates c JOIN jobs j
                    ON c.job=j.id LEFT JOIN sources s ON c.source=s.id WHERE c.id=?""",(cid,)).fetchone()
                if not row:
                    raise ValueError('找不到所选的候选。')
                if not self.in_scope(row,scope):
                    raise ValueError('候选不属于本次导出的模式或批次。')
                row = dict(row)
                if row['mode']=='D':
                    self.require_current_crop(cid)
                    details = self.candidate_details(cid)
                    require_review_complete(json.loads(details['metrics']))
                    params = effective_params(details)
                    problems = crop_errors(json.loads(details['board']),params.get('targetColumns'),strategy=params.get('cropStrategy'))
                    if problems:
                        raise ValueError(' / '.join(problems))
                selected.append(row)
                by_geometry.setdefault(row['geometry'],[]).append(row)
        crop_names,crop_name_errors = {},{}
        crop_jobs = dict.fromkeys(row['job'] for row in selected if row['mode']=='D')
        if not ids:
            # A scoped D preview can name the table without authorizing any delivery.
            crop_jobs = dict.fromkeys(scope[1])
        for job in crop_jobs:
            names,errors = self.crop_result_names(job,rules.get('D','') if override is None else override,
                                                 folder,occupied,next_versions)
            crop_names.update(names)
            crop_name_errors.update(errors)
        if preview_names is not None:
            if not ids and crop_name_errors:
                raise ValueError(next(iter(crop_name_errors.values())))
            preview_names.update({cid:plan[1] for cid,plan in crop_names.items()})
            preview_names.update(dict.fromkeys(crop_name_errors,'待调整命名规则'))
        for row in selected:
            if row['mode']=='D':
                cid = row['id']
                if cid in crop_name_errors:
                    raise ValueError(crop_name_errors[cid])
                row['name'] = crop_names[cid][1]
        content_keys = {}
        def candidate_content(cid):
            if cid not in content_keys:
                detail = self.candidate_details(cid)
                if detail['mode']=='D':
                    content_keys[cid] = self.crop_content_key(cid)
                else:
                    raw = board_codec.encode(json.loads(detail['board']),detail['name'],detail['raw'])
                    content_keys[cid] = board_codec.content_digest(raw)
            return content_keys[cid]

        # A geometry match includes rotated boards and A/B variations. Only compare
        # encoded content for matching groups before issuing files.
        for group in by_geometry.values():
            if len(group)<2:
                continue
            seen = {}
            for item in group:
                key = candidate_content(item['id'])
                if key in seen:
                    raise ValueError(f"候选 {seen[key]} 与 {item['name']} 的成品内容完全相同，请只勾选其中一个。")
                seen[key] = item['name']
        for n,row in enumerate(selected,1):
            cid = row['id']
            if row['mode']=='D':
                base,name,prior = crop_names[cid]
            else:
                rule = rules.get(row['mode'],'') if override is None else override
                base = template_base(rule,row['mode'],row['source'],n,row['name'])
                name,prior = self.export_name(cid,base,folder,occupied,next_versions)
            self.check_candidate_delivery(row,name,base,candidate_content(cid))
            plans.append((cid,base,name,prior))
            occupied.add(name.lower())
        return plans

    def confirmed_exports(self, body):
        folder,plans,token = self.planned_exports(body)
        if 'previewToken' in body:
            expected = body['previewToken']
            if not isinstance(expected,str) or not re.fullmatch('[a-f0-9]{64}',expected) or not hmac.compare_digest(expected,token):
                raise ValueError('导出目录或拟用文件名已变化，请重新预览后确认。')
        return folder,plans

    def export(self, body):
        with self.history_lock,self.export_lock:
            folder,plans = self.confirmed_exports(body)
            folder.mkdir(parents=True,exist_ok=True)
            index = folder / MANIFEST_DIR
            if index.is_symlink() or index.exists() and not index.is_dir():
                raise ValueError('输出目录中的 manifest 需要是独立文件夹。')
            index.mkdir(exist_ok=True)
            files = []
            for cid,base,name,prior in plans:
                try:
                    files.append(self.export_one(self.candidate_details(cid,name),folder,base,name,prior))
                except (ValueError,OSError,sqlite3.Error) as exc:
                    logging.exception('导出中断 · %s · %s · 已完成 %d/%d',folder,cid,len(files),len(plans))
                    if not files:
                        raise
                    message = f'已完成 {len(files)}/{len(plans)} 份，{name} 导出中断，已完成的文件保留，可重试。{exc}'
                    if (body.get('scope') or {}).get('mode')=='D':
                        raise PartialCropExport(message,folder,files) from exc
                    raise (OSError if isinstance(exc,OSError) else ValueError)(message) from exc
            return {'files':files,'output':str(folder)}

    def download(self, body, as_zip=False, send=None):
        with self.history_lock,self.export_lock:
            _,plans = self.confirmed_exports(body)
            if not as_zip:
                item = body.get('itemId')
                if item is not None:
                    plans = [plan for plan in plans if plan[0] == item]
                if len(plans)!=1:
                    raise ValueError('单文件下载需要选中本次预览中的一项。')
            stream = tempfile.SpooledTemporaryFile(max_size=4*1024*1024)
            try:
                issued = []
                archive = zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) if as_zip else None
                try:
                    for cid,base,name,prior in plans:
                        row = self.candidate_details(cid,name)
                        raw,manifest,sha = self.payload(row,name,prior)
                        if archive:
                            archive.writestr(name+'_m.bytes',raw)
                            archive.writestr(f'{MANIFEST_DIR}/{name}.manifest.json',manifest)
                        else:
                            stream.write(raw)
                        issued.append((cid,base,name,sha,board_codec.content_digest(raw)))
                finally:
                    if archive:
                        archive.close()
                size = stream.tell()
                stream.seek(0)
                filename = 'TileFamilyBatch.zip' if as_zip else name+'_m.bytes'
                if send is None:
                    self.record_downloads(issued)
                    return stream,filename,size
                send(stream,filename,size)
                # Publish only after a successful transfer. All delivery channels
                # share export_lock and drain any outstanding receipt before planning.
                with self.lock:
                    self._pending_download = issued
                try:
                    self.flush_download_receipt()
                except sqlite3.OperationalError:
                    logging.exception('下载回执写入失败，重试登记 · %s',filename)
                    self.flush_download_receipt()
                stream.close()
            except BaseException:
                stream.close()
                raise

    def flush_download_receipt(self):
        with self.lock:
            if self._pending_download is not None:
                self.record_downloads(self._pending_download)
                self._pending_download = None

    def record_downloads(self, issued):
        with self.lock,self.db:
            for cid,base,name,sha,key in issued:
                self.claim_name(cid,base,name,sha)
                self.db.execute('INSERT OR IGNORE INTO downloads VALUES(?,?)',(sha,cid))
                self.record_delivery_content(cid,sha,key)

    def preview_sync(self, body):
        return repository_sync.synchronize(self, body, False, board_codec.content_digest)

    def confirm_sync(self, body):
        return repository_sync.synchronize(self, body, True, board_codec.content_digest)

    def preview_version(self, body):
        return export_versions.version(self,body,False,MANIFEST_DIR,MAX_INPUT_BYTES,checked_board)

    def export_version(self, body):
        return export_versions.version(self,body,True,MANIFEST_DIR,MAX_INPUT_BYTES,checked_board)

    def preview_export(self, body):
        with self.history_lock,self.export_lock:
            names = {}
            folder,plans,token = self.planned_exports(body,preview_names=names)
            result = {'files':[str(folder/(name+'_m.bytes')) for _,_,name,_ in plans],'output':str(folder)}
            if names:
                result['cropNames'] = names
            if plans:
                result['previewToken'] = token
                result['exported'] = all(
                    prior and not path.is_symlink() and path.is_file() and digest(path.read_bytes())==prior['sha']
                    for _,_,name,prior in plans for path in (folder/(name+'_m.bytes'),))
            return result

    def claim_name(self, candidate, base, name, sha):
        self.db.execute('INSERT OR IGNORE INTO issued_names VALUES(?,?,?,?)',(name,candidate,base,sha))
        claim = self.db.execute('SELECT candidate,sha FROM issued_names WHERE name=?',(name,)).fetchone()
        if tuple(claim)!=(candidate,sha):
            raise ValueError(f'模板 ID {name} 已登记给另一份文件，请重新预览。')
        self.crop_names_revision = self.revision

    def name_owner(self, name):
        claim = self.db.execute('SELECT candidate,name,sha FROM issued_names WHERE name=?',(name,)).fetchone()
        if claim:
            return tuple(claim)
        # Prior releases kept only the downloaded SHA. Re-encode unresolved candidates
        # under the proposed name to recognize an old download without guessing its ID.
        recovered = self.db.execute('''SELECT d.candidate,n.name,d.sha FROM legacy_downloads d JOIN (
            SELECT sha,name FROM history_names WHERE name=?
            UNION ALL SELECT substr(id,3),name FROM sources WHERE name=? COLLATE NOCASE
        ) n ON n.sha=d.sha LIMIT 1''',(name,name)).fetchone()
        if recovered:
            with self.db:
                self.claim_name(recovered['candidate'],recovered['name'],recovered['name'],recovered['sha'])
                self.db.execute('DELETE FROM legacy_downloads WHERE sha=?',(recovered['sha'],))
            return tuple(recovered)
        unresolved = self.db.execute('''SELECT d.sha,d.candidate,c.board,s.raw,j.mode FROM legacy_downloads d
            JOIN candidates c ON c.id=d.candidate LEFT JOIN sources s ON s.id=c.source
            JOIN jobs j ON j.id=c.job ORDER BY d.rowid''')
        for row in unresolved:
            if digest(board_codec.encode(json.loads(row['board']),name,row['raw'],crop=row['mode']=='D'))==row['sha']:
                with self.db:
                    self.claim_name(row['candidate'],name,name,row['sha'])
                    self.db.execute('DELETE FROM legacy_downloads WHERE sha=?',(row['sha'],))
                return row['candidate'],name,row['sha']
        return None

    def registered_name_conflicts(self, candidate, name):
        # A reimport or history scan of this candidate's issued bytes permits a
        # retry. Any other contents registered with that ID still reserve the name.
        with self.lock:
            return self.db.execute("""SELECT 1 FROM (
                SELECT substr(id,3) AS sha FROM sources WHERE name=? COLLATE NOCASE
                UNION ALL SELECT sha FROM history_names WHERE name=?
            ) r WHERE NOT EXISTS (SELECT 1 FROM issued_names i WHERE i.sha=r.sha AND i.candidate=?)
                AND NOT EXISTS (SELECT 1 FROM downloads d WHERE d.sha=r.sha AND d.candidate=?)
                LIMIT 1""",(name,name,candidate,candidate)).fetchone() is not None

    def export_name(self, candidate, base, folder, occupied, next_versions):
        with self.lock:
            plan = self.db.execute('SELECT name,sha FROM deliveries WHERE candidate=? AND folder=? AND base=? COLLATE NOCASE',
                                   (candidate,str(folder),base)).fetchone() if folder is not None else None
            if plan and plan['name'].lower() not in occupied and not self.registered_name_conflicts(candidate,plan['name']):
                if self.name_owner(plan['name'])!=(candidate,plan['name'],plan['sha']):
                    raise ValueError('旧版记录中多个候选使用了同一 ID，请为本次导出调整命名规则。')
                return plan['name'],plan
            known = self.db.execute('SELECT name FROM issued_names WHERE candidate=? AND base=? COLLATE NOCASE '
                                    'ORDER BY name=base COLLATE NOCASE DESC,rowid',(candidate,base)).fetchall()

        def available(name):
            if name.lower() in occupied or self.registered_name_conflicts(candidate,name):
                return None
            with self.lock:
                owner = self.name_owner(name)
                if owner:
                    if owner[0]!=candidate:
                        return None
                    name = owner[1]
                    if folder is not None:
                        saved = self.db.execute('SELECT name,sha FROM deliveries WHERE candidate=? AND folder=? AND name=?',
                                                (candidate,str(folder),name)).fetchone()
                        if saved:
                            return name,saved
            if folder is None:
                # The sync preview classifies existing files in each target independently.
                return name,None
            dest = folder/(name+'_m.bytes')
            manifests = [folder/MANIFEST_DIR/(name+'.manifest.json'),folder/(name+'.manifest.json')]
            existing = [path for path in manifests if os.path.lexists(path)]
            if not os.path.lexists(dest) and not existing:
                return name,None
            # A browser download or an extracted ZIP may already be in this
            # folder, without a disk delivery record. Reuse only our exact bytes.
            if owner and dest.is_file() and not dest.is_symlink() and dest.stat().st_size<=MAX_INPUT_BYTES:
                if digest(dest.read_bytes())==owner[2]:
                    if not existing:
                        return name,None
                    row = self.candidate_details(candidate,name)
                    _,current,_ = self.payload(row,name,None)
                    allowed = [m for m in (current,earlier_manifest(row,current)) if m is not None]
                    if all(not path.is_symlink() and path.is_file() and path.stat().st_size in {len(m) for m in allowed}
                           and path.read_bytes() in allowed for path in existing):
                        return name,None
            return None

        for row in known:
            selection = available(row['name'])
            if selection:
                return selection
        key = base.lower()
        version = next_versions.get(key,1)
        while True:
            suffix = '' if version==1 else f'v{version}'
            name = base[:180-len(suffix)] + suffix
            selection = available(name)
            if selection:
                next_versions[key] = version+1
                return selection
            version += 1

    def check_manual_history(self, row, name, content):
        # Retrying the same issued file is idempotent. A new ID for those same
        # contents, or an equivalent external file, is a separate delivery.
        with self.lock:
            match = self.db.execute('''SELECT h.path FROM history_names h WHERE h.content=?
                AND (?<>'D' OR h.sha<>substr(?,3))
                AND NOT EXISTS (SELECT 1 FROM issued_names i WHERE i.name=? AND i.candidate=? AND i.sha=h.sha)
                AND NOT EXISTS (SELECT 1 FROM version_replacements r JOIN issued_names i
                    ON i.name=r.name AND i.candidate=r.candidate AND i.sha=r.sha
                    WHERE r.name=? AND r.candidate=? AND r.retained_sha=h.sha)
                LIMIT 1''',(content,row['mode'],row['source_id'],name,row['id'],name,row['id'])).fetchone()
        if match:
            raise ValueError(f"候选 {row['name']} 与已登记历史模板的成品内容完全相同：{match['path']}。请取消勾选或调整牌面后再导出。")

    def check_generated_history(self, row):
        # A previously delivered copy of this candidate may be in the history folders.
        # Another registered template with its geometry still blocks delivery.
        with self.lock:
            duplicate = self.db.execute('''SELECT h.path FROM (
                SELECT path,sha FROM history WHERE geometry=? UNION ALL
                SELECT path,sha FROM history_files WHERE geometry=?) h
                WHERE NOT EXISTS (SELECT 1 FROM issued_names i WHERE i.candidate=? AND i.sha=h.sha)
                AND NOT EXISTS (SELECT 1 FROM downloads d WHERE d.candidate=? AND d.sha=h.sha)
                LIMIT 1''',(row['geometry'],row['geometry'],row['id'],row['id'])).fetchone()
        if duplicate:
            raise ValueError('该候选与已登记历史模板的阵型重复，请重新生成或精修：'+duplicate[0])

    def payload(self, row, name, plan):
        board = json.loads(row['board'])
        source = board_codec.decode(row['raw']) if row['raw'] else None
        metric = json.loads(row['metrics'])
        if row['mode']=='D':
            require_review_complete(metric)
        if metric.get('metricVersion')!=engine.METRIC_VERSION or not {'revealDelta','towerA','towerB'}.issubset(metric):
            refreshed = engine.metrics(board,source)
            if row['mode']=='D':
                params = effective_params(row)
                refreshed.update(crop=metric['crop'],deliveryErrors=crop_errors(board,params.get('targetColumns'),strategy=params.get('cropStrategy')))
            metric = refreshed
        manual = bool(row['parent'])
        raw,warnings = verified_bytes(row['mode'],board,name,source,row['raw'],metric,effective_params(row),manual=manual)
        if 'issued_crop_snapshot' in row.keys():
            warnings = metric.get('structureWarnings',warnings)
        if manual or row['mode']=='D':
            metric['structureWarnings'] = warnings
        sha = digest(raw)
        manifest = {
            'formatVersion':1,'templateId':name,'file':name+'_m.bytes','sha256':sha,
            'candidateId':row['id'],'parentCandidateId':row['parent'],'batchId':row['job'],
            'sourceId':row['source_name'],'sourceSnapshotId':row['source'],'rootId':row['root'],
            'sourceSha256':digest(row['raw']) if row['raw'] else None,
            'mode':row['mode'],'params':json.loads(row['overrides']).get(row['source'],{}).get('params',json.loads(row['params'])),
            'batchSeed':row['batch_seed'],
            'candidateSeed':row['seed'],'geometryFingerprint':row['geometry'],
            'metrics':metric,'structure':'通过','experience':'体验待验证'}
        if manual:
            manifest.update(structure='手工精修 · 有结构提示' if warnings else '手工精修',structureWarnings=warnings)
        elif row['mode']=='D':
            manifest.update(structure='自动裁减 · 有结构提示' if warnings else '自动裁减',structureWarnings=warnings)
        if row['mode']=='D' and 'edited' in metric['crop']:
            labels = ['手工精修' if metric['crop']['edited'] else '自动裁减']
            if metric['crop']['centered']:
                labels.append('已居中')
            if warnings:
                labels.append('有结构提示')
            manifest.update(structure=' · '.join(labels))
        if plan and plan['sha'] != sha:
            raise ValueError('已登记的导出摘要与本次编码不一致，已保留原文件。')
        manifest_bytes = (json.dumps(manifest,ensure_ascii=False,indent=2)+'\n').encode()
        return raw,manifest_bytes,sha

    def export_one(self, row, folder, base, name, plan):
        raw,manifest,sha = self.payload(row,name,plan)
        if not plan:
            # Commit the destination first. Restart/retry can finish a missing side of the pair.
            with self.lock,self.db:
                self.claim_name(row['id'],base,name,sha)
                self.db.execute('''INSERT INTO deliveries VALUES(?,?,?,?,?) ON CONFLICT(candidate,folder,base)
                    DO UPDATE SET name=excluded.name,sha=excluded.sha''',(row['id'],str(folder),base,name,sha))
        dest = folder / (name+'_m.bytes')
        publish(dest,raw)
        legacy_path = folder / (name+'.manifest.json')
        manifest_path = folder / MANIFEST_DIR / legacy_path.name
        previous_bytes = earlier_manifest(row,manifest)
        if os.path.lexists(legacy_path):
            # Preserve the original evidence byte-for-byte when relocating a known sidecar.
            publish(legacy_path,manifest,previous_bytes)
            publish(manifest_path,legacy_path.read_bytes())
            legacy_path.unlink()
        else:
            publish(manifest_path,manifest,previous_bytes)
        with self.lock,self.db:
            self.record_delivery_content(row['id'],sha,board_codec.content_digest(raw))
        return str(dest)

def earlier_manifest(row, manifest):
    """Reconstruct evidence emitted before the metrics and manual-warning upgrades."""
    old_metric = json.loads(row['metrics'])
    legacy_manual = row['parent'] and 'structureWarnings' not in old_metric
    if old_metric.get('metricVersion')==engine.METRIC_VERSION and not legacy_manual:
        return None
    previous = json.loads(manifest)
    previous['metrics'] = old_metric
    if legacy_manual:
        previous.pop('structureWarnings')
        previous['structure'] = '通过'
    return (json.dumps(previous,ensure_ascii=False,indent=2)+'\n').encode()


def publish(path, payload, previous_payload=None):
    """Atomic no-replace delivery. An identical prior delivery is a successful retry."""
    if not os.path.lexists(path):
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.batch-', delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
                if temporary.read_bytes() != payload:
                    raise ValueError('输出临时文件回读不一致。')
                try:
                    os.link(temporary,path)
                except FileExistsError:
                    pass
            finally:
                temporary.unlink(missing_ok=True)
    allowed = (payload,) if previous_payload is None else (payload,previous_payload)
    if (path.is_symlink() or not path.is_file() or path.stat().st_size not in {len(item) for item in allowed}
            or path.read_bytes() not in allowed):
        raise ValueError(f'输出文件已存在且内容不同，请检查或更换输出目录：{path.name}')
