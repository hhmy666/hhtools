"""Cooperative job cancellation, scoped to the current generation worker."""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Optional


class SearchCancelled(RuntimeError):
    """The user stopped this generation; this is not a search-limit result."""


_cancel_requested: ContextVar[Optional[Callable[[], bool]]] = ContextVar(
    'generation_cancel_requested', default=None)


def check_cancelled():
    callback = _cancel_requested.get()
    if callback is not None and callback():
        raise SearchCancelled('generation stopped')


@contextmanager
def cancellation_scope(callback):
    """Install the worker's live stop signal, restoring any outer scope on exit."""
    token = _cancel_requested.set(callback)
    try:
        yield
    finally:
        _cancel_requested.reset(token)
