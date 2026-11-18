"""Turn-local progress signals contain stages only, never model or user data."""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable

ProgressCallback = Callable[[str], None]
_callback: ContextVar[ProgressCallback | None] = ContextVar("agent_progress", default=None)


@contextmanager
def progress_events(callback: ProgressCallback | None):
    token = _callback.set(callback)
    try:
        yield
    finally:
        _callback.reset(token)


def report_progress(stage: str) -> None:
    callback = _callback.get()
    if callback is not None:
        callback(stage)
