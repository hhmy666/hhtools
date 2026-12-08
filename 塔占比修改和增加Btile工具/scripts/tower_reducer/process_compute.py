"""Spawned CPU computation with a narrow, parent-owned storage boundary.

Children have source bytes and a job proxy, never a repository or signing key.
The parent executes every manifest update and independently verifies/registers
output through the existing Job implementation. Spawn avoids inheriting live
HTTP sockets, repository locks and other jobs' state.
"""
from __future__ import annotations

import multiprocessing
import logging
import threading
import time

from .cancellation import SearchCancelled, cancellation_scope


class InlineComputeBackend:
    """Explicit in-process dependency for embedders and deterministic tests."""
    name = 'inline'

    def run_template(self, application, job, key, cancelled):
        application._run_template(job, key)

    def active_pids(self):
        return {}

    def close(self):
        pass


class _RemoteLock:
    def __init__(self, job):
        self.job = job

    def __enter__(self):
        self.job._call('lock_acquire')
        return self

    def __exit__(self, *exc):
        self.job._call('lock_release')


class _JobProxy:
    def __init__(self, connection, key, raw):
        self._connection = connection
        self._key = key
        self._raw = raw
        self.lock = _RemoteLock(self)

    def _call(self, method, *args, **kwargs):
        self._connection.send(('call', method, args, kwargs))
        response = self._connection.recv()
        if response[0] == 'ok':
            return response[1]
        if response[0] == 'cancelled':
            raise SearchCancelled()
        if response[0] == 'api_error':
            from .api import ApiError
            raise ApiError(*response[1:])
        raise RuntimeError('parent rejected computation operation')

    def snapshot(self):
        return self._call('snapshot')

    def read_source(self, key):
        if key != self._key:
            raise ValueError('source does not belong to this computation')
        return self._raw

    def update_template(self, key, **updates):
        return self._call('update_template', key, **updates)

    def add_log(self, message, key=None):
        return self._call('add_log', message, key)

    def register_output(self, key, output, plan, new_id):
        from .storage import _pack
        return self._call('register_output', key, output, _pack(plan), new_id)


def run_template_worker(connection, cancelled, key, raw):
    """Run unchanged algorithms without constructing application/storage state."""
    from .api import Application
    outcome = ('failed',)
    try:
        processor = Application.__new__(Application)
        with cancellation_scope(cancelled.is_set):
            processor._run_template(_JobProxy(connection, key, raw), key)
        outcome = ('done',)
    except SearchCancelled:
        outcome = ('cancelled',)
    except BaseException:
        logging.exception('生成子进程未完成；任务将标记为处理失败')
    finally:
        try:
            connection.send(outcome)
        except (BrokenPipeError, EOFError, OSError):
            pass
        connection.close()


class ProcessComputeBackend:
    """A spawned child per template, with one parent coordinator per active job.

    ``worker_target`` is an explicit process-entry dependency: it must implement
    the same local pipe protocol and is useful for constrained hosting/tests.
    No runtime monkeypatch detection or implicit inline fallback is performed.
    """
    name = 'process'

    def __init__(self, *, worker_target=run_template_worker):
        self.context = multiprocessing.get_context('spawn')
        self.worker_target = worker_target
        self._lock = threading.Lock()
        self._processes = {}
        self._closed = False

    def active_pids(self):
        with self._lock:
            return {job_id: process.pid for job_id, process in self._processes.items()
                    if process.pid is not None and process.is_alive()}

    def run_template(self, application, job, key, cancelled):
        raw = job.read_source(key)
        parent, child = self.context.Pipe()
        stop = self.context.Event()
        process = self.context.Process(target=self.worker_target,
            args=(child, stop, key, raw), name='tower-compute-' + job.job_id[-8:])
        # multiprocessing's exit handler also reaps these on orderly parent
        # interpreter exit; Application.close handles normal server shutdown.
        process.daemon = True
        held_locks = 0
        stopping_at = None
        try:
            with self._lock:
                if self._closed:
                    raise SearchCancelled()
                process.start()
                self._processes[job.job_id] = process
            child.close()
            while True:
                if cancelled():
                    stop.set()
                    if stopping_at is None:
                        stopping_at = time.monotonic()
                    if time.monotonic() - stopping_at >= 2:
                        raise SearchCancelled()
                if parent.poll(.05):
                    message = parent.recv()
                    kind = message[0]
                    if kind == 'done':
                        if cancelled():
                            raise SearchCancelled()
                        return
                    if kind == 'cancelled':
                        raise SearchCancelled()
                    if kind != 'call' or len(message) != 4:
                        raise RuntimeError('computation failed')
                    _, method, args, kwargs = message
                    try:
                        if cancelled() and method != 'lock_release':
                            raise SearchCancelled()
                        if method == 'lock_acquire' and not args and not kwargs:
                            job.lock.acquire()
                            held_locks += 1
                            result = None
                        elif method == 'lock_release' and not args and not kwargs and held_locks:
                            job.lock.release()
                            held_locks -= 1
                            result = None
                        elif method == 'snapshot' and not args and not kwargs:
                            result = job.snapshot()
                        elif method == 'register_output' and len(args) == 4 and args[0] == key and not kwargs:
                            from .storage import _unpack
                            result = job.register_output(key, args[1], _unpack(args[2]), args[3])
                        elif method == 'update_template' and len(args) == 1 and args[0] == key:
                            result = job.update_template(key, **kwargs)
                        elif method == 'add_log' and len(args) == 2 and args[1] == key and not kwargs:
                            result = job.add_log(*args)
                        else:
                            raise ValueError('operation outside computation capability')
                        parent.send(('ok', result))
                    except SearchCancelled:
                        parent.send(('cancelled',))
                        raise
                    except Exception as error:
                        from .api import ApiError
                        if isinstance(error, ApiError):
                            parent.send(('api_error', error.status, error.code, error.message, error.details))
                        else:
                            parent.send(('error',))
                elif not process.is_alive():
                    # Poll once more to drain the child's final message before
                    # interpreting a clean/abrupt exit as a computation failure.
                    if parent.poll():
                        continue
                    raise RuntimeError('computation exited before completion')
        except (EOFError, BrokenPipeError, OSError) as error:
            if cancelled():
                raise SearchCancelled() from error
            raise RuntimeError('computation connection closed') from error
        finally:
            stop.set()
            while held_locks:
                job.lock.release()
                held_locks -= 1
            child.close()
            parent.close()
            if process.pid is not None:
                process.join(.2)
                if process.is_alive():
                    process.terminate()
                    process.join(1)
                if process.is_alive():
                    process.kill()
                    process.join(1)
            with self._lock:
                if self._processes.get(job.job_id) is process:
                    self._processes.pop(job.job_id)
            if process.pid is not None and not process.is_alive():
                process.close()

    def close(self):
        with self._lock:
            self._closed = True
            processes = tuple(self._processes.values())
        for process in processes:
            try:
                if process.is_alive():
                    process.terminate()
            except (ValueError, OSError):
                pass  # The owning coordinator may have reaped it concurrently.
