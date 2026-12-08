"""Per-job cooperative cancellation, shared with rollout workers only when needed."""

import threading
from concurrent.futures import wait


class CalibrationCancelled(Exception):
    """The user stopped this calibration; completed rows remain usable."""


class CalibrationCancellation:
    def __init__(self):
        self.requested = threading.Event()
        self._lock = threading.Lock()
        self._worker_event = None
        self._futures = set()

    def track(self, future):
        with self._lock:
            self._futures.add(future)
        def finished(value):
            with self._lock:
                self._futures.discard(value)
        future.add_done_callback(finished)

    def drain(self):
        """Stop queued dispatches and wait until this job releases CPU workers."""
        with self._lock:
            futures = tuple(self._futures)
        for future in futures:
            future.cancel()
        running = [future for future in futures if not future.cancelled()]
        if running:
            wait(running)

    def cancel(self):
        self.requested.set()
        with self._lock:
            if self._worker_event is not None:
                self._worker_event.set()

    def check(self):
        if self.requested.is_set():
            raise CalibrationCancelled()

    def worker_event(self):
        from .player_rollout_workers import new_cancel_event
        with self._lock:
            if self._worker_event is None:
                self._worker_event = new_cancel_event()
            if self.requested.is_set():
                self._worker_event.set()
            return self._worker_event
