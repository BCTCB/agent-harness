"""Content-free lifecycle events, isolated contexts and optional consumers."""

import asyncio
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import inspect
import logging
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agent_harness.observability import observation, trace_attributes
from agent_harness.observability.diagnostics import ModelFailure
from agent_harness.conversation.definitions.specs import ContentHash, DefinitionSource, NonBlankText, RoleId


logger = logging.getLogger(__name__)
EventKind = Literal["definition_loaded", "agent_created", "agent_disposed", "turn_started", "agent_started",
                    "agent_delegated", "agent_replied", "agent_failed", "agent_cancelled",
                    "agent_candidate", "delivery_reviewed", "delivery_checked",
                    "turn_completed", "turn_failed", "turn_cancelled"]
ErrorCode = Literal["context_budget_exceeded", "timeout", "invalid_action", "forbidden_recipient", "not_configured",
                    "model_unavailable", "model_error", "agent_registry_error", "internal_error", "invalid_input",
                    "cancelled", "model_call_budget_exceeded", "delegation_depth_exceeded", "delegation_cycle",
                    "storage_error", "agent_lifecycle_error", "delivery_rejected"]


class _EventModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, validate_default=True, hide_input_in_errors=True)


class TokenUsage(_EventModel):
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)


class ConversationEvent(_EventModel):
    event_version: Literal["1"] = "1"
    event_id: NonBlankText
    kind: EventKind
    created_at: AwareDatetime
    definition_version: Literal["1"] = "1"
    definition_hash: ContentHash | None = None
    team_id: RoleId | None = None
    session_id: NonBlankText | None = None
    turn_id: NonBlankText | None = None
    agent_id: RoleId | None = None
    instance_id: NonBlankText | None = None
    call_id: NonBlankText | None = None
    parent_call_id: NonBlankText | None = None
    previous_call_id: NonBlankText | None = None
    frame_id: NonBlankText | None = None
    recipient: RoleId | None = None
    model_profile: NonBlankText | None = None
    prompt_hash: ContentHash | None = None
    source: DefinitionSource | None = None
    elapsed_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    status: Literal["loaded", "created", "disposed", "running", "completed", "failed", "cancelled"]
    error_code: ErrorCode | None = None
    model_calls: int | None = Field(default=None, ge=0)
    model_called: bool | None = None
    persisted: bool | None = None
    usage: TokenUsage | None = None
    failure: ModelFailure | None = None
    purpose: Literal["conversation", "delivery_review"] | None = None
    candidate_call_id: NonBlankText | None = None
    delivery_decision: Literal["allow", "revise", "refuse"] | None = None


_context: ContextVar[tuple | None] = ContextVar("conversation_event_context", default=None)
_emitting: ContextVar[bool] = ContextVar("conversation_event_emitting", default=False)


def _warning(message):
    try:
        logger.warning(message)
    except (Exception, asyncio.CancelledError):
        pass


class EventEmitter:
    """Synchronous, short optional consumers; their failures never escape emit."""
    def __init__(self, consumers: Iterable[Callable[[ConversationEvent], None]] = (), *, trace: bool = True):
        self._consumers = tuple(consumers)
        if any(not callable(consumer) or inspect.iscoroutinefunction(consumer) for consumer in self._consumers):
            raise TypeError("Event consumers must be synchronous callables")
        self.trace = trace

    def with_consumer(self, consumer: Callable[[ConversationEvent], None], *, trace: bool | None = None) -> "EventEmitter":
        return EventEmitter((*self._consumers, consumer), trace=self.trace if trace is None else trace)

    def emit(self, kind: EventKind, **fields) -> ConversationEvent | None:
        if _emitting.get():
            return None
        token = _emitting.set(True)
        try:
            try:
                ambient = _context.get()
                data = dict(ambient[1]) if ambient is not None else {}
                data.update(fields)
                event = ConversationEvent(event_id=str(uuid4()), kind=kind, created_at=datetime.now(timezone.utc), **data)
            except (Exception, asyncio.CancelledError):
                _warning("Conversation event construction failed")
                return None
            for consumer in self._consumers:
                try:
                    result = consumer(event)
                    if inspect.isawaitable(result):
                        if inspect.iscoroutine(result):
                            result.close()
                        _warning("Conversation event consumer must not return an awaitable")
                except (Exception, asyncio.CancelledError):
                    _warning("Conversation event consumer failed")
            if self.trace:
                try:
                    with observation(kind, metadata=event.model_dump(mode="json")):
                        pass
                except (Exception, asyncio.CancelledError):
                    _warning("Conversation event tracing failed")
            return event
        finally:
            _emitting.reset(token)


_default_emitter = EventEmitter()


def current_emitter() -> EventEmitter:
    context = _context.get()
    return context[0] if context is not None else _default_emitter


def current_event_fields() -> dict:
    context = _context.get()
    return dict(context[1]) if context is not None else {}


@contextmanager
def event_context(emitter: EventEmitter | None = None, **fields):
    previous = _context.get()
    merged = dict(previous[1]) if previous is not None else {}
    merged.update(fields)
    selected = emitter if emitter is not None else current_emitter()
    token = _context.set((selected, merged))
    try:
        with trace_attributes(session_id=merged.get("session_id"), metadata=merged):
            yield selected
    finally:
        _context.reset(token)


def team_event_fields(team) -> dict:
    return {"definition_version": team.schema_version, "definition_hash": team.content_hash, "team_id": team.id,
            "source": team.source}


def agent_event_fields(spec) -> dict:
    return {"agent_id": spec.id, "model_profile": spec.model_profile,
            "prompt_hash": hashlib.sha256(spec.prompt.encode("utf-8")).hexdigest(), "source": spec.source}


def emit_definition_events(team, *, events: EventEmitter | None = None):
    with event_context(events, **team_event_fields(team)) as emitter:
        emitter.emit("definition_loaded", status="loaded")
        for agent in team.agents:
            emitter.emit("definition_loaded", **agent_event_fields(agent), status="loaded")
