"""Bounded, reusable workers for independent Seeds; no changes to rollout math."""

import atexit
import hashlib
import json
import multiprocessing
import os
import threading
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed, wait
from functools import lru_cache
from pathlib import Path

from player_engine.production_model import MODELS
from player_engine.simulation import build_engine
from .calibration_control import CalibrationCancelled


_POOL = None
_MANAGER = None
_POOL_LOCK = threading.Lock()
_COMPARISONS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="calibration-dispatch")
_CONFIG_FILES = (
    "config_client_game", "config_client_level_fuuu_dup", "config_client_tile",
    "config_client_level_tile", "config_level", "config_level_list",
)


def config_signature(directory):
    return tuple(
        (name, path.stat().st_mtime_ns, path.stat().st_size)
        for name in _CONFIG_FILES
        for path in (Path(directory) / f"{name}.csv",)
    )


@lru_cache(maxsize=2)
def _engine(directory, model_digest, signature):
    data = (MODELS / "online-player-model.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != model_digest:
        raise RuntimeError("玩家模型在本次计算期间已改变，请使用同一版本重新运行")
    return build_engine(json.loads(data), config_directory=Path(directory))


def _check_cancel(event):
    if event is not None and event.is_set():
        raise CalibrationCancelled()


def worker_count():
    return max(1, os.cpu_count() or 1)


def submit_comparison(estimator, *args, cancellation=None, **kwargs):
    # These threads only prepare/wait for process-pool jobs, never run CPU trials.
    # Four in-flight duplicate batches keep the CPU queue full across barriers.
    future = _COMPARISONS.submit(estimator.compare, *args, **kwargs)
    if cancellation is not None:
        cancellation.track(future)
    return future


def new_cancel_event():
    global _MANAGER
    with _POOL_LOCK:
        if _MANAGER is None:
            _MANAGER = multiprocessing.get_context("spawn").Manager()
        return _MANAGER.Event()


def _run_candidate(directory, model_digest, signature, board, entry, params, trials, entropy, labels, cancel_event=None):
    _check_cancel(cancel_event)
    if config_signature(directory) != signature:
        raise RuntimeError("仿真配置在本次计算期间已改变，请核对后重新运行")
    try:
        return _engine(directory, model_digest, signature)(
            board, entry, params, trials, entropy, materialized_labels=labels,
            progress=(lambda done, total: _check_cancel(cancel_event)) if cancel_event is not None else None,
        )
    except ValueError:
        return None  # Same unavailable-candidate handling as serial rollout.


def shutdown_rollout_workers():
    global _POOL, _MANAGER
    with _POOL_LOCK:
        pool, _POOL = _POOL, None
        manager, _MANAGER = _MANAGER, None
    if pool is not None:
        pool.shutdown(wait=True, cancel_futures=True)
    if manager is not None:
        manager.shutdown()


def _shutdown():
    _COMPARISONS.shutdown(wait=True, cancel_futures=True)
    shutdown_rollout_workers()


atexit.register(_shutdown)


def candidate_rollouts(directory, model_digest, signature, board, entry, jobs, trials, entropy, progress=None, cancel_event=None, source_job=None):
    global _POOL
    _check_cancel(cancel_event)
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = ProcessPoolExecutor(
                max_workers=worker_count(),
                mp_context=multiprocessing.get_context("spawn"),
            )
        pool = _POOL
    tasks = [(board, params, labels) for params, labels in jobs]
    if source_job is not None:
        tasks.insert(0, source_job)
    futures = {}
    results = [None] * len(tasks)
    seed_completed = 0
    try:
        for index, (task_board, params, labels) in enumerate(tasks):
            future = pool.submit(_run_candidate, directory, model_digest, signature,
                                 task_board, entry, params, trials, entropy, labels, cancel_event)
            futures[future] = index
        for future in as_completed(futures):
            index = futures[future]
            results[index] = future.result()
            seed_index = index - int(source_job is not None)
            seed_completed += seed_index >= 0
            if progress:
                progress(seed_index, seed_completed, len(jobs))
    except BaseException:
        if cancel_event is not None:
            cancel_event.set()
        for future in futures:
            future.cancel()
        if cancel_event is not None:
            wait([future for future in futures if not future.cancelled()])
        raise
    return (results[0], results[1:]) if source_job is not None else results
