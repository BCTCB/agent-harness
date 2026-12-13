"""Turn-local provisional text, distinct from an approved/persisted reply."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable

DraftCallback = Callable[[dict], None]


@dataclass
class _Draft:
    callback: DraftCallback
    identifier: int = 0
    text: str = ""


_current: ContextVar[_Draft | None] = ContextVar("provisional_draft", default=None)


@contextmanager
def draft_events(callback: DraftCallback | None):
    token = _current.set(_Draft(callback) if callback else None)
    try:
        yield
    finally:
        _current.reset(token)


def streaming_draft() -> bool:
    return _current.get() is not None


def start_draft():
    if (state := _current.get()) is not None:
        state.identifier += 1
        state.text = ""
        state.callback({"type": "draft_start", "draftId": state.identifier})


def append_draft(text: str):
    if text and (state := _current.get()) is not None:
        # Browser string offsets use UTF-16 units, including for emoji.
        offset = len(state.text.encode("utf-16-le")) // 2
        state.text += text
        state.callback({"type": "draft_delta", "draftId": state.identifier, "offset": offset, "text": text})


def replace_draft(text: str):
    if (state := _current.get()) is not None and state.text != text:
        state.text = text
        state.callback({"type": "draft_replace", "draftId": state.identifier, "text": text})


def reset_draft():
    if (state := _current.get()) is not None and state.identifier:
        state.text = ""
        state.callback({"type": "draft_reset", "draftId": state.identifier})
