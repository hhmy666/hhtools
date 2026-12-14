"""Synchronize verified export bytes to saved local checkout directories."""
from contextlib import ExitStack, contextmanager
import ctypes
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

from repository_paths import SYNC_DIRECTORY_KEYS


STALE = '同步目标、模板内容或命名已变化，请重新预览后确认。'


def exchange_primitive():
    if os.name != 'posix':
        return None, None
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        fn, flag = getattr(libc, 'renameatx_np', None), 2
    elif sys.platform.startswith('linux'):
        fn, flag = getattr(libc, 'renameat2', None), 2
    else:
        return None, None
    if fn:
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
    return fn, flag


_EXCHANGE, _EXCHANGE_FLAG = exchange_primitive()


def directory_id(path):
    if not path.is_absolute() or path.resolve() != path or not path.is_dir():
        raise ValueError(f'同步目录不可用或已移动：{path}')
    entry = path.stat()
    return entry.st_dev, entry.st_ino


class Directory:
    """Anchor file operations to the opened directory on systems supporting dir_fd."""

    def __init__(self, path, stack):
        self.path = path
        self.identity = directory_id(path)
        self.fd = None
        if os.name == 'posix':
            self.fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, self.fd)
            entry = os.fstat(self.fd)
            if (entry.st_dev, entry.st_ino) != self.identity:
                raise ValueError(STALE)

    def verify(self):
        if directory_id(self.path) != self.identity:
            raise ValueError(STALE)

    def location(self, name):
        if self.fd is not None:
            return name
        self.verify()
        return self.path / name

    def snapshot(self, name, copy_to=None):
        location = self.location(name)
        try:
            before = os.stat(location, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f'同步目标需要是普通文件：{self.path/name}')
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
        with os.fdopen(os.open(location, flags, dir_fd=self.fd), 'rb') as stream:
            def identity(info):
                return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns
            if identity(os.fstat(stream.fileno())) != identity(before):
                raise ValueError(STALE)
            digest = hashlib.sha256()
            while chunk := stream.read(128 * 1024):
                digest.update(chunk)
                if copy_to is not None:
                    copy_to.write(chunk)
            after = os.stat(location, dir_fd=self.fd, follow_symlinks=False)
            if identity(before) != identity(after):
                raise ValueError(STALE)
        return (*identity(before), digest.hexdigest())

    def stage(self, raw):
        name = '.batch-sync-' + secrets.token_hex(16)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0)
        descriptor = os.open(self.location(name), flags, 0o666, dir_fd=self.fd)
        try:
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            self.unlink(name)
            raise
        return name

    def link(self, source, target):
        os.link(self.location(source), self.location(target), src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def move(self, source, target):
        os.rename(self.location(source), self.location(target), src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def exchange(self, first, second):
        if _EXCHANGE(self.fd, os.fsencode(first), self.fd, os.fsencode(second), _EXCHANGE_FLAG):
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number), str(self.path/second))

    def unlink(self, name):
        os.unlink(self.location(name), dir_fd=self.fd)

    def cleanup(self, name, warnings):
        try:
            self.unlink(name)
        except (ValueError, OSError) as exc:
            warnings.append(f'暂存文件未能清理：{self.path/name}（{exc}）')


def selected_directories(body, settings, stack):
    allowed = {'ids', 'namingRule', 'output', 'scope', 'targets', 'token', 'replace'}
    if set(body) - allowed:
        raise ValueError('同步请求只能选择已设置的目标库。')
    targets = body.get('targets')
    if (not isinstance(targets, list) or not 1 <= len(targets) <= len(SYNC_DIRECTORY_KEYS)
            or any(not isinstance(key, str) or key not in SYNC_DIRECTORY_KEYS for key in targets)
            or len(set(targets)) != len(targets)):
        raise ValueError('请选择本次要同步的目标库。')
    result = {}
    for key in targets:
        value = settings.get(SYNC_DIRECTORY_KEYS[key])
        if not value:
            raise ValueError('请先在设置中选择目标库目录。')
        result[key] = Directory(Path(value), stack)
    if len({directory.identity for directory in result.values()}) != len(result):
        raise ValueError('两个同步目标需要使用不同的目录。')
    return result


def make_backup(data, target, directory, name, expected):
    folder = data / '同步备份'
    folder.mkdir(exist_ok=True)
    directory_id(folder)
    # A unique job folder keeps subsequent replacements under the same name recoverable.
    folder = folder / (target + '-' + secrets.token_hex(16))
    folder.mkdir()
    backup = folder / name
    try:
        with backup.open('xb') as stream:
            if directory.snapshot(name, copy_to=stream) != expected:
                raise ValueError(STALE)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        backup.unlink(missing_ok=True)
        folder.rmdir()
        raise
    return str(backup)


@contextmanager
def publish_file(directory, name, raw, expected, sha, warnings):
    """Retain the displaced inode until the whole batch and its SQLite receipt commit."""
    directory.verify()
    if directory.snapshot(name) != expected:
        raise ValueError(STALE)
    staged = directory.stage(raw)
    displaced = None
    applied = False
    exchanged = False
    preserve_staged = False
    try:
        staged_snapshot = directory.snapshot(staged)
        if staged_snapshot[-1] != sha:
            raise ValueError('同步文件暂存校验失败。')
        if expected is not None and _EXCHANGE:
            # An atomic swap retains both inodes even on process interruption.
            directory.exchange(staged, name)
            displaced = staged
            exchanged = applied = True
            if directory.snapshot(displaced) != expected:
                raise ValueError(STALE)
        elif expected is not None:
            # Move the actual incumbent aside, then validate it. Linking the staged
            # bytes into an empty slot cannot overwrite a concurrent checkout update.
            spare = '.batch-original-' + secrets.token_hex(16)
            directory.link(staged, spare)
            directory.unlink(spare)
            directory.move(name, spare)
            displaced = spare
            if directory.snapshot(spare) != expected:
                raise ValueError(STALE)
        if not exchanged:
            directory.link(staged, name)
            applied = True
        if directory.snapshot(name) != staged_snapshot:
            raise ValueError(STALE)
        yield
    except BaseException:
        try:
            if applied and directory.snapshot(name) != staged_snapshot:
                raise ValueError('同步期间目标又被修改。')
            if exchanged:
                directory.exchange(staged, name)
                displaced = None
            elif applied:
                directory.unlink(name)
            if displaced is not None:
                directory.link(displaced, name)
        except (ValueError, OSError) as exc:
            preserve_staged = displaced == staged
            detail = f'；原文件保存在 {directory.path/displaced}' if displaced else ''
            raise ValueError(f'同步回滚遇到外部更改，请核对 {directory.path/name}{detail}。') from exc
        if displaced is not None and displaced != staged:
            directory.cleanup(displaced, warnings)
        raise
    else:
        if displaced is not None and displaced != staged:
            directory.cleanup(displaced, warnings)
    finally:
        # A failed rollback leaves the displaced inode available for manual recovery.
        if not preserve_staged:
            directory.cleanup(staged, warnings)


def synchronize(store, body, confirm, content_digest):
    replace = body.get('replace', False)
    if type(replace) is not bool:
        raise ValueError('备份后替换需要明确确认。')
    with store.history_lock, store.export_lock, ExitStack() as opened:
        settings = store.get_settings()
        directories = selected_directories(body,settings,opened)
        plans = store.plan_delivery(body,settings['namingRules'])
        evidence = [body.get('scope'), [(key,str(d.path),d.identity) for key,d in directories.items()]]
        rows, evidence_by_file = [], []
        for cid, base, name, prior in plans:
            _, _, sha = store.payload(store.candidate_details(cid, name), name, prior)
            filename = name + '_m.bytes'
            previous = {}
            for key, directory in directories.items():
                snapshot = directory.snapshot(filename)
                previous[key] = snapshot
                status = 'create' if snapshot is None else 'same' if snapshot[-1] == sha else 'conflict'
                rows.append(dict(name=filename, target=key, path=str(directory.path/filename), status=status))
            evidence.append((cid, base, name, sha, previous))
            evidence_by_file.append((sha, previous))
        token = hmac.new(store.export_key, json.dumps(['sync-v1', evidence], ensure_ascii=False).encode(),
                         hashlib.sha256).hexdigest()
        if not confirm:
            return {'rows': rows, 'token': token}
        provided = body.get('token')
        if not isinstance(provided, str) or not re.fullmatch('[a-f0-9]{64}', provided) or not hmac.compare_digest(token, provided):
            raise ValueError(STALE)

        warnings = []
        with ExitStack() as published, store.lock, store.db:
            row_iter = iter(rows)
            for (cid, base, name, prior), (sha, previous) in zip(plans, evidence_by_file):
                raw, _, current_sha = store.payload(store.candidate_details(cid, name), name, prior)
                if current_sha != sha:
                    raise ValueError(STALE)
                issued = False
                for key, directory in directories.items():
                    row = next(row_iter)
                    filename = row['name']
                    directory.verify()
                    if directory.snapshot(filename) != previous[key]:
                        raise ValueError(STALE)
                    if row['status'] == 'conflict' and not replace:
                        row['status'] = 'skipped'
                        continue
                    if row['status'] != 'same':
                        if row['status'] == 'conflict':
                            row['backup'] = make_backup(store.data, key, directory, filename, previous[key])
                        published.enter_context(publish_file(directory, filename, raw, previous[key], sha, warnings))
                        row['status'] = 'replaced' if previous[key] else 'created'
                    issued = True
                if issued:
                    store.claim_name(cid, base, name, sha)
                    store.record_delivery_content(cid, sha, content_digest(raw))
            for directory in directories.values():
                directory.verify()
        counts = {status: sum(row['status'] == status for row in rows)
                  for status in ('created', 'replaced', 'same', 'skipped')}
        return dict(rows=rows, warnings=warnings, **counts)
