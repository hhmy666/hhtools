"""Persisted parent workspaces with independent child jobs and verified delivery.

A workspace references immutable import snapshots; it never becomes a second
artifact repository. The export facade only namespaces capabilities and routes
every read, rename, backup and audit to the original child job.
"""
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import secrets
import threading
import time
import zipfile

from .export_service import (TargetChanged, delivery_names, export_outputs,
                             plan_exports)
from .inspection import inspect_template
from .naming import allocate_template_id, validate_batch_names
from .settings import load_settings
from .storage import (ACTIVE_STATES, JOB_PATTERN, VERIFIED_STATES, atomic_write_bytes,
                      atomic_write_json, digest, read_regular, safe_directory)
from .template_reader import decode_template

_WORKSPACE_RE = re.compile(r'workspace-[0-9a-f]{32}\Z')
_REQUEST_RE = re.compile(r'[A-Za-z0-9_-]{8,128}\Z')
_TERMINAL_JOBS = {'succeeded', 'partial_failed', 'failed', 'interrupted', 'no_op'}
_TERMINAL_TEMPLATES = VERIFIED_STATES | {'failed', 'interrupted', 'no_op'}
_LOCK = threading.RLock()
_PREPARING = {}
_MEMBERSHIP_LOCKS = {}


def _api_error(status, code, message):
    from .api import ApiError
    return ApiError(status, code, message)


def _public_error(exc, default_code='workspace_preparation_failed'):
    from .api import ApiError
    if isinstance(exc, ApiError):
        return {'code': exc.code, 'message': exc.message, 'status': exc.status}
    return {'code': default_code, 'message': '批次准备未完成，请检查导入后重试', 'status': 409}


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def _progress(completed, total, terminal):
    percent = int(100 * completed / total) if total else 0
    return {'completed': completed, 'total': total,
            'percent': min(100 if terminal and completed == total else 99, percent)}


class _JobLocks:
    """One stable lock order for the full cross-child preflight and commit."""
    def __init__(self, jobs):
        self.jobs = sorted(jobs, key=lambda job: job.job_id)
        self._local = threading.local()

    def __enter__(self):
        stack = ExitStack()
        try:
            for job in self.jobs:
                stack.enter_context(job.lock)
        except BaseException:
            stack.close()
            raise
        stacks = getattr(self._local, 'stacks', [])
        stacks.append(stack)
        self._local.stacks = stacks
        return self

    def __exit__(self, *exc):
        return self._local.stacks.pop().__exit__(*exc)


class _WorkspaceJob:
    """ExportService-shaped view, with capability ownership kept explicit."""
    def __init__(self, workspace_id, jobs, repository):
        self.job_id = workspace_id
        self.jobs = tuple(jobs)
        self.repository = repository
        self.lock = _JobLocks(jobs)
        self._template_owners = {}
        self._artifact_owners = {}

    def snapshot(self):
        state = {'templates': {}, 'artifacts': {}, 'revision': []}
        for job in self.jobs:
            child = job.snapshot()
            state['revision'].append([job.job_id, child['revision']])
            for key, row in child['templates'].items():
                combined_key = job.job_id + ':' + key
                self._template_owners[combined_key] = (job, key)
                copied = deepcopy(row)
                copied['key'] = combined_key
                copied['output_artifacts'] = [job.job_id + ':' + item for item in row['output_artifacts']]
                state['templates'][combined_key] = copied
                for artifact_id in row['output_artifacts']:
                    if artifact_id not in child['artifacts']:
                        continue
                    combined_id = job.job_id + ':' + artifact_id
                    self._artifact_owners[combined_id] = (job, artifact_id)
                    record = deepcopy(child['artifacts'][artifact_id])
                    record.update(id=combined_id, template_key=combined_key)
                    state['artifacts'][combined_id] = record
        return state

    def artifact_records(self, *, snapshot=None):
        state = self.snapshot() if snapshot is None else snapshot
        return tuple(deepcopy(state['artifacts'][artifact_id])
                     for row in state['templates'].values() if row['status'] in VERIFIED_STATES
                     for artifact_id in row['output_artifacts'] if artifact_id in state['artifacts'])

    def _owner(self, artifact_id):
        if artifact_id not in self._artifact_owners:
            self.snapshot()
        try:
            return self._artifact_owners[artifact_id]
        except KeyError:
            raise ValueError('artifact capability does not belong to this workspace')

    def read_artifact(self, artifact_id):
        owner, actual_id = self._owner(artifact_id)
        return owner.read_artifact(actual_id)

    def renamed_output_bytes(self, artifact_id, new_id):
        owner, actual_id = self._owner(artifact_id)
        return owner.renamed_output_bytes(actual_id, new_id)

    def activate_renamed_output(self, artifact_id, new_id, base_id):
        owner, actual_id = self._owner(artifact_id)
        actual = owner.activate_renamed_output(actual_id, new_id, base_id)
        combined_id = owner.job_id + ':' + actual['id']
        self._artifact_owners[combined_id] = (owner, actual['id'])
        return dict(actual, id=combined_id, template_key=owner.job_id + ':' + actual['template_key'])

    def save_backup(self, raw, metadata):
        owner, key = self._template_owners[metadata['template_key']]
        return owner.save_backup(raw, dict(metadata, template_key=key, job_id=owner.job_id,
                                          workspace_id=self.job_id))

    def record_export(self, rows):
        grouped = {}
        for row in rows:
            owner, key = self._template_owners[row['template_key']]
            copied = dict(row, template_key=key, workspace_id=self.job_id)
            if copied.get('artifact_id'):
                artifact_owner, actual_id = self._owner(copied['artifact_id'])
                if artifact_owner is not owner:
                    raise ValueError('artifact owner mismatch')
                copied['artifact_id'] = actual_id
            grouped.setdefault(owner, []).append(copied)
        for owner, child_rows in grouped.items():
            owner.record_export(child_rows)


class BatchWorkspaces:
    def __init__(self, application):
        self.application = application
        self.root = safe_directory(application.repository.root.parent / '批次工作区', create=True)
        self._tasks = {}
        self._task_signatures = {}
        self._task_lock = threading.RLock()
        self._stop = threading.Event()
        self._preparation_threads = set()

    def _ensure_open(self):
        if self._stop.is_set():
            raise _api_error(503, 'workspace_closed', '工具正在关闭，子批次准备已停止')

    def close(self, timeout=1.0):
        """Cancel preparation cooperatively and bound the total shutdown wait.

        A repository operation already entered can finish atomically; the
        cancellation checks prevent any subsequent child from being started.
        """
        self._stop.set()
        deadline = time.monotonic() + max(0.0, float(timeout))
        workers = ()
        if _LOCK.acquire(timeout=max(0.0, deadline - time.monotonic())):
            try:
                workers = tuple(self._preparation_threads)
            finally:
                _LOCK.release()
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(max(0.0, deadline - time.monotonic()))

    def _path(self, workspace_id):
        if type(workspace_id) is not str or not _WORKSPACE_RE.fullmatch(workspace_id):
            raise _api_error(400, 'invalid_request', '批次工作区编号不合法')
        return self.root / (workspace_id + '.json')

    def _membership_lock(self, workspace_id):
        self._path(workspace_id)
        with _LOCK:
            return _MEMBERSHIP_LOCKS.setdefault((str(self.root), workspace_id), threading.RLock())

    def _load(self, workspace_id):
        path = self._path(workspace_id)
        try:
            state = json.loads(read_regular(path))
            if (type(state) is not dict or state.get('version') != 1
                    or state.get('workspace_id') != workspace_id
                    or type(state.get('jobs')) is not list
                    or not state['jobs'] or type(state.get('label')) is not str
                    or state.get('preparation_status') not in ('preparing', 'ready', 'failed')
                    or type(state.get('batch_count')) is not int or state['batch_count'] != len(state['jobs'])
                    or type(state.get('input_count')) is not int or state['input_count'] < 1):
                raise ValueError('invalid workspace')
            seen = set()
            for index, child in enumerate(state['jobs']):
                if (type(child) is not dict or type(child.get('files')) is not list
                        or type(child.get('label')) is not str or child.get('index') != index + 1
                        or type(child.get('input_count')) is not int or child['input_count'] < 1
                        or child['input_count'] != len(child['files'])
                        or any(type(row) is not dict or type(row.get('sha256')) is not str
                               or not re.fullmatch('[0-9a-f]{64}', row['sha256']) for row in child['files'])
                        or (child.get('job_id') is not None and (type(child['job_id']) is not str
                            or not JOB_PATTERN.fullmatch(child['job_id']) or child['job_id'] in seen))):
                    raise ValueError('invalid child workspace')
                if child.get('job_id'):
                    seen.add(child['job_id'])
            if sum(child['input_count'] for child in state['jobs']) != state['input_count']:
                raise ValueError('invalid workspace input count')
            return state
        except FileNotFoundError:
            raise _api_error(404, 'workspace_not_found', '未找到该批次工作区')
        except Exception as exc:
            from .api import ApiError
            if isinstance(exc, ApiError):
                raise
            raise _api_error(409, 'workspace_state_invalid', '批次工作区记录损坏，原子任务仍可从历史任务打开')

    def _save(self, state):
        state['updated_at_ns'] = time.time_ns()
        atomic_write_json(self._path(state['workspace_id']), state)

    def _validate_creation(self, payload):
        from .api import _strict_object, _validate_options
        _strict_object(payload, ('import_id', 'defaults', 'overrides', 'batch_count', 'request_id'),
                       ('import_id', 'defaults', 'overrides'))
        if type(payload['defaults']) is not dict or type(payload['overrides']) is not dict:
            raise _api_error(400, 'invalid_request', '分析参数结构不合法')
        _validate_options(payload['defaults'], partial=False)
        folder, manifest = self.application._load_import(payload['import_id'])
        files = manifest['files']
        if not files or any(type(row) is not dict for row in files):
            raise _api_error(409, 'import_state_invalid', '导入数据已损坏，请重新导入')
        file_ids = [row.get('file_id') for row in files]
        from .api import FILE_RE
        if (any(type(value) is not str or not FILE_RE.fullmatch(value) for value in file_ids) or len(set(file_ids)) != len(file_ids)
                or any(type(row.get('sha256')) is not str or not re.fullmatch('[0-9a-f]{64}', row['sha256']) for row in files)):
            raise _api_error(409, 'import_state_invalid', '导入数据已损坏，请重新导入')
        overrides = payload['overrides']
        if any(key not in file_ids or type(value) is not dict for key, value in overrides.items()):
            raise _api_error(400, 'invalid_request', '逐文件参数指向了未知文件')
        for options in overrides.values():
            _validate_options(options)
        count = payload.get('batch_count', 'auto')
        if count == 'auto':
            count = min(len(files), self.application.execution_settings()['effective_concurrency'])
        if type(count) is not int or count < 1 or count > len(files):
            raise _api_error(400, 'invalid_request', '批次数量应为1到导入文件数之间的整数')
        request_id = payload.get('request_id')
        if request_id is not None and (type(request_id) is not str or not _REQUEST_RE.fullmatch(request_id)):
            raise _api_error(400, 'invalid_request', '本次生成请求编号无效，请重新提交')
        return folder, manifest, count

    def create(self, payload):
        self._ensure_open()
        folder, manifest, count = self._validate_creation(payload)
        request_id = payload.get('request_id') or secrets.token_hex(16)
        workspace_id = 'workspace-' + sha256(request_id.encode()).hexdigest()[:32]
        signature = digest(_canonical(payload))
        key = (str(self.root), workspace_id)
        with _LOCK:
            self._ensure_open()
            if self._path(workspace_id).exists():
                state = self._load(workspace_id)
                if state['request_signature'] != signature:
                    raise _api_error(409, 'request_changed', '此请求已用于其他生成参数，请重新提交')
                return self.get(workspace_id)
            size, extra = divmod(len(manifest['files']), count)
            children, start = [], 0
            for index in range(count):
                end = start + size + (index < extra)
                files = deepcopy(manifest['files'][start:end])
                child_import = 'import-' + sha256((workspace_id + ':' + str(index)).encode()).hexdigest()[:32]
                children.append({'label': '批次 ' + str(index + 1), 'index': index + 1,
                    'input_count': len(files), 'files': files, 'import_id': child_import,
                    'job_id': None, 'error': None})
                start = end
            for child in children:
                request = self._child_payload(workspace_id, child, payload)
                child['planned_job_id'] = 'job-' + sha256(request['request_id'].encode()).hexdigest()[:32]
                child['request_signature'] = digest(json.dumps(request, sort_keys=True, separators=(',', ':')).encode())
            state = {'version': 1, 'workspace_id': workspace_id, 'label': '批次工作区 · ' + str(count) + ' 批',
                'request_signature': signature, 'created_at': float(self.application.clock()),
                'source_import_id': payload['import_id'], 'input_count': len(manifest['files']),
                'batch_count': count, 'preparation_status': 'preparing', 'preparation_error': None,
                'stop_requested': False, 'jobs': children}
            self._save(state)
            cancelled = threading.Event()
            worker = threading.Thread(target=self._prepare, args=(workspace_id, folder, deepcopy(manifest), deepcopy(payload), cancelled.is_set),
                                      name='prepare-' + workspace_id, daemon=True)
            _PREPARING[key] = {'thread': worker, 'stop': cancelled}
            self._preparation_threads.add(worker)
            try:
                worker.start()
            except Exception as exc:
                _PREPARING.pop(key, None)
                self._preparation_threads.discard(worker)
                state.update(preparation_status='failed', preparation_error=_public_error(exc))
                for child in state['jobs']:
                    child['error'] = state['preparation_error']
                self._save(state)
        return self.get(workspace_id)

    @staticmethod
    def _child_payload(workspace_id, child, payload):
        file_ids = {row['file_id'] for row in child['files']}
        return {'import_id': child['import_id'], 'defaults': deepcopy(payload['defaults']),
                'overrides': {file_id: deepcopy(options) for file_id, options in payload['overrides'].items() if file_id in file_ids},
                'request_id': workspace_id + '-' + str(child['index'])}

    def _recover_submitted(self, state):
        """Recover a proven job if the process died between create and group save."""
        changed = False
        for child in state['jobs']:
            if child['job_id'] or not child.get('planned_job_id'):
                continue
            try:
                job = self.application.repository.get(child['planned_job_id'])
                if job.snapshot().get('request_signature') != child.get('request_signature'):
                    continue
                child.update(job_id=job.job_id, error=None)
                changed = True
            except Exception:
                continue
        return changed

    def _preflight(self, folder, manifest, payload, children, cancelled):
        from .api import (_effective_options, _validate_options, _validate_reduce_source_ratio,
                          _validate_naming_rule, _validated_template_name)
        defaults = _validate_options(payload['defaults'], partial=False)
        if defaults['mode'] == 'increase' and 'naming_rule' not in payload['defaults']:
            defaults['naming_rule'] = load_settings(self.application.settings_path).increase_naming_rule
        overrides = {key: _validate_options(value) for key, value in payload['overrides'].items()}
        part_for_file = {row['file_id']: index for index, child in enumerate(children) for row in child['files']}
        requested_names = [{} for _ in children]
        for row in manifest['files']:
            self._ensure_open()
            if cancelled():
                raise _api_error(409, 'generation_stopped', '已终止全部批次')
            raw = self.application._import_snapshot(folder, row)
            effective = _effective_options(defaults, overrides.get(row['file_id'], {}))
            if row.get('status') == 'failed':
                continue
            source = decode_template(raw)
            _validate_reduce_source_ratio(effective, source, inspect_template(source))
            if effective['mode'] in ('increase', 'ordinary_add') or row.get('status') != 'no_tower':
                _validate_naming_rule(effective['naming_rule'])
                name = _validated_template_name(effective, source.template_id)
                requested_names[part_for_file[row['file_id']]].setdefault(row['sha256'],
                    {'key': row['sha256'], 'original_id': source.template_id, 'override': name})
        for names in requested_names:
            report = validate_batch_names(names.values())
            if not report.ok:
                raise _api_error(400, 'invalid_naming_rule', '模板命名未通过校验，请检查参数')

    def _prepare(self, workspace_id, folder, manifest, payload, cancelled):
        key = (str(self.root), workspace_id)
        try:
            self._ensure_open()
            with _LOCK:
                state = self._load(workspace_id)
            # Validate the entire input before any child can be queued.
            self._preflight(folder, manifest, payload, state['jobs'], cancelled)
            for child in state['jobs']:
                with _LOCK:
                    if self._load(workspace_id).get('stop_requested'):
                        break
                self._ensure_open()
                child_folder = self.application.import_root / child['import_id']
                safe_directory(child_folder / 'files', create=True)
                for row in child['files']:
                    self._ensure_open()
                    if cancelled():
                        raise _api_error(409, 'generation_stopped', '已终止全部批次')
                    raw = self.application._import_snapshot(folder, row)
                    atomic_write_bytes(child_folder / 'files' / (row['file_id'] + '.bytes'), raw, readonly=True)
                atomic_write_json(child_folder / 'manifest.json', {
                    'version': 1, 'import_id': child['import_id'], 'files': child['files'],
                    'context': manifest.get('context', {'mode': 'files'}),
                    'source_import_ids': [manifest['import_id']], 'workspace_id': workspace_id})
                self._ensure_open()
                result = self.application.create_job(self._child_payload(workspace_id, child, payload))
                with _LOCK:
                    current = self._load(workspace_id)
                    current['jobs'][child['index'] - 1]['job_id'] = result['job_id']
                    self._save(current)
                # A stop may arrive while create_job is registering this child.
                # Persist the new identity first, then honor the saved stop intent.
                if current.get('stop_requested'):
                    self.application.stop_job(result['job_id'], {})
                    break
            with _LOCK:
                state = self._load(workspace_id)
                state['preparation_status'] = 'ready'
                self._save(state)
        except Exception as exc:
            with _LOCK:
                state = self._load(workspace_id)
                state.update(preparation_status='ready' if state.get('stop_requested') else 'failed',
                             preparation_error=None if state.get('stop_requested') else _public_error(exc))
                self._recover_submitted(state)
                for child in state['jobs']:
                    if not child['job_id']:
                        child['error'] = state['preparation_error']
                self._save(state)
        finally:
            with _LOCK:
                _PREPARING.pop(key, None)
                self._preparation_threads.discard(threading.current_thread())

    def _state(self, workspace_id):
        with _LOCK:
            state = self._load(workspace_id)
            entry = _PREPARING.get((str(self.root), workspace_id))
            worker = entry['thread'] if entry else None
            if state['preparation_status'] == 'preparing' and (worker is None or not worker.is_alive()):
                state.update(preparation_status='failed', preparation_error={
                    'code': 'preparation_interrupted', 'message': '准备过程被中断，已创建的子任务仍可继续查看', 'status': 409})
                for child in state['jobs']:
                    if not child['job_id']:
                        child['error'] = state['preparation_error']
                self._recover_submitted(state)
                self._save(state)
            elif state['preparation_status'] == 'failed' and self._recover_submitted(state):
                self._save(state)
            return state

    def get(self, workspace_id):
        state = self._state(workspace_id)
        jobs, completed, running, queued = [], 0, 0, 0
        for child in state['jobs']:
            total, done, status, error, template_count = child['input_count'], 0, 'preparing', child.get('error'), 0
            revision = None
            unexported = False
            if child['job_id']:
                try:
                    snapshot = self.application.repository.get(child['job_id']).snapshot()
                    unexported = self.application.has_unexported(snapshot)
                    status, revision = snapshot['status'], snapshot['revision']
                    by_sha = {row['source_sha256']: row for row in snapshot['templates'].values()}
                    template_count = len(by_sha)
                    done = sum(by_sha.get(row['sha256'], {}).get('status') in _TERMINAL_TEMPLATES for row in child['files'])
                except Exception:
                    status = 'unavailable'
                    error = {'code': 'job_unavailable', 'message': '子任务记录无法读取，请从历史任务检查', 'status': 409}
            elif state.get('stop_requested'):
                status, done = 'interrupted', total
            elif state['preparation_status'] == 'failed':
                status = 'preparation_failed'
            terminal = status in _TERMINAL_JOBS
            jobs.append({'job_id': child['job_id'], 'label': child['label'], 'index': child['index'],
                         'status': status, 'revision': revision, 'input_count': total, 'has_unexported': unexported,
                         'template_count': template_count, 'progress': _progress(done, total, terminal), 'error': error})
            completed += done
            running += status in ACTIVE_STATES - {'created', 'queued'}
            queued += status in {'created', 'queued'}
        terminal = state['preparation_status'] != 'preparing' and all(row['status'] in _TERMINAL_JOBS for row in jobs)
        statuses = {row['status'] for row in jobs}
        if state['preparation_status'] == 'failed':
            status = 'preparation_failed'
        elif state['preparation_status'] == 'preparing':
            status = 'preparing'
        elif terminal:
            status = ('interrupted' if statuses == {'interrupted'} else
                      'partial_failed' if 'partial_failed' in statuses or (statuses & {'failed', 'interrupted'} and statuses & {'succeeded', 'no_op'})
                      else 'failed' if statuses & {'failed', 'partial_failed', 'interrupted'} else 'succeeded')
        else:
            status = 'running' if running else 'queued' if queued else 'unavailable'
        return {'workspace_id': workspace_id, 'label': state['label'], 'status': status,
                'preparation_status': state['preparation_status'], 'preparation_error': state.get('preparation_error'),
                'stop_requested': bool(state.get('stop_requested')),
                'batch_count': state['batch_count'], 'input_count': state['input_count'], 'jobs': jobs,
                'progress': _progress(completed, state['input_count'], terminal),
                'running_count': running, 'queued_count': queued,
                'created_at': state['created_at'], 'updated_at_ns': state['updated_at_ns']}

    def stop(self, workspace_id, payload):
        from .api import _strict_object
        _strict_object(payload, (), ())
        with _LOCK:
            state = self._load(workspace_id)
            state['stop_requested'] = True
            entry = _PREPARING.get((str(self.root), workspace_id))
            if entry:
                entry['stop'].set()
            self._recover_submitted(state)
            self._save(state)
            jobs = [row['job_id'] for row in state['jobs'] if row['job_id']]
        errors = []
        for job_id in jobs:
            try:
                if self.application.repository.get(job_id).snapshot()['status'] not in _TERMINAL_JOBS:
                    self.application.stop_job(job_id, {})
            except Exception as exc:
                errors.append(dict(_public_error(exc, 'stop_failed'), job_id=job_id))
        return dict(self.get(workspace_id), stop_errors=errors)

    def list_recent(self, limit=20):
        if type(limit) is not int or limit < 1:
            raise _api_error(400, 'invalid_request', '工作区列表数量不合法')
        candidates = []
        for path in self.root.iterdir():
            if _WORKSPACE_RE.fullmatch(path.stem) and path.suffix == '.json':
                try:
                    state = self._load(path.stem)
                    candidates.append({key: state[key] for key in ('updated_at_ns', 'workspace_id', 'label', 'batch_count', 'input_count')})
                except Exception:
                    continue
        return sorted(candidates, key=lambda row: row['updated_at_ns'], reverse=True)[:min(limit, 200)]

    def attach(self, workspace_id, payload):
        """Retain an existing child when another independently configured job joins."""
        with self._membership_lock(workspace_id):
            self._ensure_open()
            return self._attach_locked(workspace_id, payload)

    def _attach_locked(self, workspace_id, payload):
        from .api import _strict_object
        _strict_object(payload, ('job_id', 'request_id'), ('job_id',))
        request_id = payload.get('request_id')
        if request_id is not None and (type(request_id) is not str or not _REQUEST_RE.fullmatch(request_id)):
            raise _api_error(400, 'invalid_request', '追加批次请求编号不合法')
        job = self.application._job(payload['job_id'])
        snapshot = job.snapshot()
        files = [{'sha256': row['source_sha256'], 'original_name': name}
                 for row in snapshot['templates'].values() for name in row['original_names']]
        if not files:
            raise _api_error(409, 'job_state_invalid', '子任务没有可追踪的输入模板')
        with _LOCK:
            state = self._state(workspace_id)
            if state['preparation_status'] == 'preparing':
                raise _api_error(409, 'workspace_preparing', '正在准备子批次，请完成后追加')
            attachments = state.setdefault('attachments', {})
            if request_id in attachments and attachments[request_id] != job.job_id:
                raise _api_error(409, 'request_changed', '此请求已用于其他子批次')
            if any(child['job_id'] == job.job_id for child in state['jobs']):
                if request_id is not None and request_id not in attachments:
                    attachments[request_id] = job.job_id
                    self._save(state)
                return self.get(workspace_id)
            index = len(state['jobs']) + 1
            state['jobs'].append({'job_id': job.job_id, 'label': '批次 ' + str(index), 'index': index,
                'input_count': len(files), 'files': files, 'import_id': None, 'error': None})
            state['batch_count'] = len(state['jobs'])
            state['input_count'] += len(files)
            if request_id is not None:
                attachments[request_id] = job.job_id
            self._save(state)
        return self.get(workspace_id)

    def _facade(self, workspace_id):
        state = self._state(workspace_id)
        if state['preparation_status'] == 'preparing':
            raise _api_error(409, 'workspace_preparing', '正在准备子批次，请稍后导出')
        jobs = []
        for child in state['jobs']:
            if child['job_id']:
                try:
                    job = self.application._job(child['job_id'])
                    job.snapshot()
                    jobs.append(job)
                except Exception:
                    # Preserve every unavailable row; one broken child must
                    # not hide independently verified siblings.
                    child['delivery_unavailable'] = True
        return _WorkspaceJob(workspace_id, jobs, self.application.repository), state

    @staticmethod
    def _public_item(row, labels=None):
        combined = row.get('template_key') or ''
        owner, _, key = combined.partition(':')
        classification = row.get('classification')
        error = row.get('error') or {}
        reason = ('未修改的无塔模板没有生成产物' if classification == 'no_op' else
                  '尚无已验收产物，或产物未通过读取校验' if classification == 'blocked' else None)
        public_error = ({'code': error.get('code', 'export_failed'), 'message':
            '目标或产物发生变化，请重新预览' if error.get('code') == 'target_changed' else
            '文件无法导出，请检查目标目录或产物后重试'} if error else None)
        return {'job_id': owner, 'job_label': (labels or {}).get(owner),
                'template_key': key, 'workspace_template_key': combined,
                'filename': row.get('relative_name'), 'original_filename': row.get('original_name'),
                'renamed': bool(row.get('renamed')), 'classification': classification,
                'status': row.get('status'), 'reason': reason, 'error': public_error,
                'backup': row.get('backup'), 'applied': row.get('applied', False)}

    def _public_items(self, rows, state):
        labels = {child['job_id']: child['label'] for child in state['jobs']}
        by_job = {}
        for row in rows:
            item = self._public_item(row, labels)
            by_job.setdefault(item['job_id'], []).append(item)
        items = []
        for child in state['jobs']:
            if child['job_id'] and not child.get('delivery_unavailable'):
                public_rows = by_job.get(child['job_id'], [])
                templates = self.application.repository.get(child['job_id']).snapshot()['templates']
                for item in public_rows:
                    item['source_template_id'] = templates.get(item['template_key'], {}).get('source_template_id')
                items.extend(public_rows)
                continue
            for index, row in enumerate(child['files']):
                items.append({'job_id': child['job_id'], 'job_label': child['label'],
                    'template_key': None, 'workspace_template_key':
                        (child['job_id'] or 'pending-' + str(child['index'])) + ':' + str(index),
                    'filename': None, 'original_filename': row.get('original_name'),
                    'renamed': False, 'classification': 'blocked', 'status': 'blocked',
                    'reason': '子批次未能创建或任务记录无法读取',
                    'error': {'code': 'job_unavailable', 'message': '请检查工作区准备状态或原子任务记录'},
                    'backup': None, 'applied': False})
        return items

    def _warnings(self, workspace_id):
        workspace = self.get(workspace_id)
        warnings = []
        if any(row['status'] not in _TERMINAL_JOBS for row in workspace['jobs']):
            warnings.append('部分子批次尚未完成；本次仅包含当前已验收产物，请完成后再次导出')
        if workspace['preparation_status'] == 'failed':
            warnings.append('部分子批次准备失败，请检查工作区错误；本次仅包含已创建任务的产物')
        return warnings

    def _preview(self, workspace_id, payload, progress=None):
        from .api import PLAN_TTL_SECONDS, _validate_naming_rule
        facade, state = self._facade(workspace_id)
        naming_rule = payload.get('naming_rule')
        if naming_rule is not None:
            naming_rule = _validate_naming_rule(naming_rule)
        settings = load_settings(self.application.settings_path)
        if settings.load_error:
            raise _api_error(409, 'settings_recovery_required', '设置文件损坏，需先恢复')
        target = payload.get('export_root', settings.export_root)
        if (type(target) is not str or not target or not Path(target).is_absolute() or '..' in Path(target).parts):
            raise _api_error(400, 'invalid_export_root', '临时导出目录必须是无遍历的本机绝对路径')
        with facade.lock:
            try:
                report = plan_exports(facade, target, auto_version=True, naming_rule=naming_rule, progress=progress)
            except (ValueError, OSError):
                raise _api_error(409, 'export_unavailable', '无法预览全部批次导出')
            if report.rows and all((row.get('error') or {}).get('code') == 'invalid_target_directory' for row in report.rows):
                raise _api_error(400, 'invalid_export_root', '临时导出目录未通过安全校验')
            revision = facade.snapshot()['revision']
        plan_id, token = 'export-' + secrets.token_hex(16), secrets.token_urlsafe(32)
        expires = float(self.application.clock()) + PLAN_TTL_SECONDS
        self.application._store_plan(self.application._export_plans, plan_id, {
            'job_id': workspace_id, 'token_hash': sha256(token.encode()).digest(), 'expires': expires,
            'target': report.target_dir, 'rows': list(report.rows), 'revision': revision,
            'naming_rule': naming_rule, 'child_ids': [child['job_id'] for child in state['jobs']],
            'conflicts': {}, 'workspace_id': workspace_id})
        items = self._public_items(report.rows, state)
        return {'workspace_id': workspace_id, 'plan_id': plan_id, 'confirmation_token': token,
                'expires_at': expires, 'export_root': report.target_dir, 'items': items,
                'eligible_count': sum(row['classification'] not in ('blocked', 'no_op') for row in items),
                'unavailable_count': sum(row['classification'] in ('blocked', 'no_op') for row in items),
                'warnings': self._warnings(workspace_id)}

    def _commit(self, workspace_id, payload, progress=None, reserved_plan=None):
        # Membership, like artifact revisions, remains stable through the
        # confirmed write. Other workspaces and task-status reads stay free.
        with self._membership_lock(workspace_id):
            return self._commit_locked(workspace_id, payload, progress, reserved_plan)

    def _commit_locked(self, workspace_id, payload, progress=None, reserved_plan=None):
        plan_id = payload['plan_id']
        plan = reserved_plan or self.application._reserve_plan(self.application._export_plans,
                    plan_id, payload['confirmation_token'], workspace_id)
        reusable = False
        try:
            if payload['conflict_decisions']:
                reusable = True
                raise _api_error(400, 'invalid_request', '自动分配版本名的计划不接受覆盖决策')
            facade, state = self._facade(workspace_id)
            with facade.lock:
                if ([child['job_id'] for child in state['jobs']] != plan['child_ids']
                        or facade.snapshot()['revision'] != plan['revision']):
                    raise _api_error(409, 'plan_stale', '子批次在预览后已变化，请重新预览')
                try:
                    report = export_outputs(facade, plan['target'], {}, auto_version=True,
                        expected_rows=plan['rows'], expected_revision=plan['revision'],
                        naming_rule=plan['naming_rule'], progress=progress)
                except TargetChanged:
                    raise _api_error(409, 'target_changed', '目标文件或产物已变化，请重新预览导出')
                except Exception:
                    raise _api_error(409, 'export_failed', '全部批次导出失败，请重新预览后重试')
            items = self._public_items(report.rows, state)
            result = {'workspace_id': workspace_id, 'plan_id': plan_id, 'items': items,
                      'ok': report.ok and all(item['status'] in ('exported', 'skipped') for item in items),
                      'warnings': self._warnings(workspace_id)}
            result['directories'] = self.application.directory_actions.issue([('输出目录', plan['target'])]) if (
                result['ok'] and any(row['status'] == 'exported' for row in report.rows)) else []
            return result
        finally:
            self.application._finish_plan(self.application._export_plans, plan_id, plan, reusable=reusable)

    def _task_status(self, workspace_id, task_id):
        with self._task_lock:
            task = self._tasks.get(task_id)
            if not task or task['workspace_id'] != workspace_id:
                raise _api_error(404, 'export_task_not_found', '未找到该导出任务，请重新预览')
            return deepcopy(task)

    def _start_task(self, workspace_id, payload, preview):
        from .api import PLAN_TTL_SECONDS
        if preview and (type(payload.get('request_id')) is not str or not _REQUEST_RE.fullmatch(payload['request_id'])):
            raise _api_error(400, 'invalid_request', '导出预览请求编号不合法')
        signature = digest(_canonical({'workspace_id': workspace_id, 'payload': payload}))
        kind = 'preview' if preview else 'write'
        with self._task_lock:
            now = float(self.application.clock())
            for task_id, task in list(self._tasks.items()):
                if task['status'] != 'running' and task['expires_at'] < now:
                    self._tasks.pop(task_id)
                    self._task_signatures.pop(task_id, None)
                    continue
                if task['workspace_id'] != workspace_id or task['kind'] != kind:
                    continue
                same_request = task.get('request_id') == payload.get('request_id') if preview else task['plan_id'] == payload['plan_id']
                if same_request:
                    if self._task_signatures[task_id] != signature:
                        raise _api_error(409, 'preview_request_changed' if preview else 'plan_expired', '导出请求已变化，请重新预览')
                    return deepcopy(task)
            if len(self._tasks) >= self.application.limits.confirmation_plans:
                raise _api_error(429, 'export_busy', '导出任务已达到上限，请稍后重试')
            # Reserve the immutable confirmation before launching a writer.
            plan = None if preview else self.application._reserve_plan(self.application._export_plans,
                        payload['plan_id'], payload['confirmation_token'], workspace_id)
            task_id = 'export-task-' + secrets.token_hex(16)
            self._tasks[task_id] = {'task_id': task_id, 'workspace_id': workspace_id,
                'kind': kind, 'plan_id': payload.get('plan_id'), 'request_id': payload.get('request_id'),
                'status': 'running', 'phase': 'preparing', 'completed': 0, 'total': len(plan['rows']) if plan else 0,
                'verified': 0, 'verification_total': len(plan['rows']) if plan else None,
                'current_filename': None, 'result': None, 'error': None, 'expires_at': now + PLAN_TTL_SECONDS}
            self._task_signatures[task_id] = signature
        def progress(**update):
            with self._task_lock:
                self._tasks[task_id].update(update)
        def run():
            try:
                result = (self._preview(workspace_id, payload, progress) if preview else
                          self._commit(workspace_id, payload, progress, reserved_plan=plan))
                ok = preview or result['ok']
                progress(status='succeeded' if ok else 'failed', phase='completed' if ok else 'failed',
                    result=result, plan_id=result['plan_id'], current_filename=None,
                    error=None if ok else {'code': 'export_failed', 'message': '部分文件未导出，请查看结果', 'status': 409},
                    expires_at=float(self.application.clock()) + PLAN_TTL_SECONDS)
            except Exception as exc:
                error = _public_error(exc, 'export_failed')
                if error['code'] == 'export_failed':
                    error['message'] = '导出失败，请重新预览后重试'
                progress(status='failed', phase='failed', error=error,
                         expires_at=float(self.application.clock()) + PLAN_TTL_SECONDS)
        try:
            threading.Thread(target=run, name=task_id, daemon=False).start()
        except Exception:
            if plan is not None:
                self.application._finish_plan(self.application._export_plans, payload['plan_id'], plan, reusable=True)
            with self._task_lock:
                self._tasks.pop(task_id, None)
                self._task_signatures.pop(task_id, None)
            raise _api_error(503, 'export_busy', '无法启动导出任务，请重试')
        return self._task_status(workspace_id, task_id)

    def export(self, workspace_id, payload):
        from .api import _strict_object
        self._path(workspace_id)
        _strict_object(payload, ('action', 'export_root', 'naming_rule', 'request_id', 'plan_id',
                                'confirmation_token', 'conflict_decisions', 'task_id'), ('action',))
        action = payload['action']
        if action == 'status' and set(payload) == {'action', 'task_id'} and type(payload['task_id']) is str:
            return self._task_status(workspace_id, payload['task_id'])
        self._ensure_open()
        if action in ('preview', 'preview_start'):
            allowed = {'action', 'export_root', 'naming_rule'} | ({'request_id'} if action == 'preview_start' else set())
            if set(payload) - allowed:
                raise _api_error(400, 'invalid_request', '预览请求不应包含提交字段')
            return self._start_task(workspace_id, payload, True) if action == 'preview_start' else self._preview(workspace_id, payload)
        if (action not in ('commit', 'start') or set(payload) != {'action', 'plan_id', 'confirmation_token', 'conflict_decisions'}
                or type(payload['conflict_decisions']) is not dict):
            raise _api_error(400, 'invalid_request', '导出请求不合法')
        return self._start_task(workspace_id, payload, False) if action == 'start' else self._commit(workspace_id, payload)

    def download(self, workspace_id, naming_rule=None):
        from .api import _validate_naming_rule
        self._ensure_open()
        facade, _ = self._facade(workspace_id)
        if naming_rule is not None:
            naming_rule = _validate_naming_rule(naming_rule)
        app = self.application
        if not app._zips.acquire(blocking=False):
            raise _api_error(429, 'zip_busy', '已有压缩包在生成，请稍后重试')
        with app._resource_lock:
            app._active_zips += 1
        try:
            with facade.lock:
                records = facade.artifact_records()
                if not records:
                    raise _api_error(409, 'export_unavailable', '尚无已验收产物可以下载')
                if sum(int(row.get('size', 0)) for row in records) > app.limits.zip_uncompressed_bytes:
                    raise _api_error(413, 'zip_too_large', '压缩包未压缩总大小超过上限')
                names = delivery_names(facade, naming_rule=naming_rule)
                reserved = {names.get(row['template_key'], row['new_id']).casefold() for row in records}
                assigned = set()
                output = io.BytesIO()
                with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                    state = facade.snapshot()
                    for record in records:
                        raw = facade.read_artifact(record['id'])
                        source_id = state['templates'][record['template_key']]['source_template_id']
                        name = names.get(record['template_key'], record['new_id'])
                        if name.casefold() in assigned:
                            name = allocate_template_id(name, reserved | assigned, source_id)
                        if name != record['new_id']:
                            raw, _ = facade.renamed_output_bytes(record['id'], name)
                        assigned.add(name.casefold())
                        if len(raw) + sum(info.file_size for info in archive.infolist()) > app.limits.zip_uncompressed_bytes:
                            raise _api_error(413, 'zip_too_large', '压缩包未压缩总大小超过上限')
                        archive.writestr(name + '_m.bytes', raw)
                raw = output.getvalue()
                if len(raw) > app.limits.download_bytes:
                    raise _api_error(413, 'download_too_large', '下载大小超过上限')
                return raw, 'tower-batches.zip', 'application/zip'
        except Exception as exc:
            from .api import ApiError
            if isinstance(exc, ApiError):
                raise
            raise _api_error(409, 'artifact_invalid', '已验证产物无法读取，请检查各子批次结果')
        finally:
            with app._resource_lock:
                app._active_zips = max(0, app._active_zips - 1)
            app._zips.release()
