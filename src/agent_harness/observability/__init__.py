"""Optional, fail-open Langfuse tracing shared by agents and their host."""

import asyncio
import logging
import json
import math
import os
import re
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator

logger = logging.getLogger(__name__)
_client: Any = None
_initialized = False
_capture_content: ContextVar[bool | None] = ContextVar("trace_capture_content", default=None)
_active_observation: ContextVar[Any] = ContextVar("active_observation", default=None)
_usage_capture: ContextVar[Any] = ContextVar("model_usage_capture", default=None)
_tracing_disabled: ContextVar[bool] = ContextVar("tracing_disabled", default=False)
_METADATA_FIELDS = {
    "requestId", "agent", "event_version", "event_id", "kind", "created_at", "definition_version",
    "definition_hash", "team_id", "session_id", "turn_id", "agent_id", "instance_id", "call_id",
    "parent_call_id", "previous_call_id", "frame_id", "recipient", "prompt_hash", "source",
    "model_profile", "elapsed_seconds", "status", "error_code", "model_calls", "model_called", "persisted", "usage",
}
_SECRET_KEYS = {"apikey", "authorization", "password", "secret", "secretkey", "accesstoken",
                "refreshtoken", "credential", "credentials", "cookie", "setcookie", "privatekey"}
_REASONING_KEYS = {"reasoning", "reasoningcontent", "thought", "thoughts", "privatereasoning", "chainofthought"}


def _warn(message):
    try:
        logger.warning(message)  # Exception text/tracebacks can contain credentials or provider payloads.
    except (Exception, asyncio.CancelledError):
        pass


def content_capture_enabled() -> bool:
    override = _capture_content.get()
    return override if override is not None else os.getenv("AGENT_HARNESS_CAPTURE_CONTENT", "false").strip().lower() in {"true", "1", "yes", "on"}


@contextmanager
def tracing_disabled() -> Iterator[None]:
    """Keep explicitly offline experiments offline, without changing other tasks."""
    token = _tracing_disabled.set(True)
    try:
        yield
    finally:
        _tracing_disabled.reset(token)


@contextmanager
def capture_content(enabled: bool) -> Iterator[None]:
    """Explicit, task-local opt-in for content; secrets/reasoning remain filtered."""
    if not isinstance(enabled, bool):
        raise TypeError("enabled must be a bool")
    token = _capture_content.set(enabled)
    try:
        yield
    finally:
        _capture_content.reset(token)


def _scrub(value, *, depth=0):
    if depth > 20:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            normalized = re.sub(r"[^a-z0-9]", "", key.lower())
            if normalized in _REASONING_KEYS:
                continue
            result[key] = "[REDACTED]" if normalized in _SECRET_KEYS or normalized.endswith("apikey") else _scrub(item, depth=depth+1)
        return result
    if isinstance(value, (list, tuple)):
        return [_scrub(item, depth=depth+1) for item in value]
    if isinstance(value, str):
        text = value
        for key, secret in os.environ.items():
            if secret and (key.upper().endswith(("_API_KEY", "_SECRET_KEY", "_PASSWORD", "_ACCESS_TOKEN"))):
                text = text.replace(secret, "[REDACTED]")
        text = re.sub(r"(?i)\bBearer\s+[^\s,;\"']+", "Bearer [REDACTED]", text)
        text = re.sub(r"(?i)\b(api[_-]?key|password|secret[_-]?key|access[_-]?token)\s*[:=]\s*[^\s,;\"']+", r"\1=[REDACTED]", text)
        if depth < 20 and text.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(text)
                cleaned = _scrub(parsed, depth=depth+1)
                if cleaned != parsed:
                    return json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
            except (ValueError, TypeError, RecursionError):
                pass
        return text
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return "[UNSUPPORTED]"


def filter_attributes(attributes: dict, *, capture: bool | None = None) -> dict:
    """One filter for span creation, updates and propagated trace attributes."""
    enabled = content_capture_enabled() if capture is None else capture
    result = {}
    for key, value in attributes.items():
        if key in {"input", "output"}:
            if enabled:
                result[key] = _scrub(value)
        elif key == "metadata" and isinstance(value, dict):
            metadata = {}
            for name, item in value.items():
                if enabled:
                    metadata[name] = item
                elif name in _METADATA_FIELDS:
                    if name == "source" and isinstance(item, dict):
                        metadata[name] = {part: text for part, text in item.items()
                                          if part in {"definition_path", "prompt_path"} and (text is None or isinstance(text, str))}
                    elif name == "usage" and isinstance(item, dict):
                        metadata[name] = {part: count for part, count in item.items()
                                          if part in {"input_tokens", "output_tokens", "total_tokens"}
                                          and (count is None or isinstance(count, int) and not isinstance(count, bool) and count >= 0)}
                    elif item is None or isinstance(item, (str, int, float, bool)):
                        metadata[name] = item
            result[key] = _scrub(metadata)
        elif key == "status_message":
            result[key] = _scrub(value) if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", value) else "operation_failed"
        elif key in {"model", "version", "level", "user_id", "session_id", "trace_name", "environment"}:
            result[key] = _scrub(value)
        elif key == "model_parameters" and isinstance(value, dict):
            parameters = {name: item for name, item in value.items()
                          if name in {"temperature", "maxOutputTokens", "max_tokens", "top_p", "top_k", "seed"}
                          and isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(item)}
            thinking = value.get("thinking")
            if isinstance(thinking, dict) and thinking.get("type") in {"enabled", "disabled"}:
                parameters["thinking"] = {"type": thinking["type"]}
            result[key] = parameters
        elif key == "usage_details" and isinstance(value, dict):
            result[key] = {name: item for name, item in value.items() if name in {"input", "output", "total"}
                           and isinstance(item, int) and not isinstance(item, bool) and item >= 0}
    return result


@dataclass
class UsageCapture:
    usage: dict[str, int] | None = None


@contextmanager
def capture_model_usage() -> Iterator[UsageCapture]:
    """A fresh container per model call, including its wait_for child task."""
    capture = UsageCapture()
    token = _usage_capture.set(capture)
    try:
        yield capture
    finally:
        _usage_capture.reset(token)


def record_model_usage(*, input_tokens=None, output_tokens=None, total_tokens=None):
    values = {name: value for name, value in (("input_tokens", input_tokens), ("output_tokens", output_tokens),
                                             ("total_tokens", total_tokens))
              if isinstance(value, int) and not isinstance(value, bool) and value >= 0}
    if not values:
        return
    capture = _usage_capture.get()
    if capture is not None:
        capture.usage = {**(capture.usage or {}), **values}
        values = capture.usage
    observation = _active_observation.get()
    if observation is not None:
        observation.update(usage_details={name.removesuffix("_tokens"): value for name, value in values.items()})


def initialize_observability() -> Any:
    """Initialize once per process; blank credentials leave tracing disabled."""
    global _client, _initialized
    if _tracing_disabled.get():
        return None
    if _initialized:
        return _client
    _initialized = True
    if os.getenv("LANGFUSE_TRACING_ENABLED", "true").strip().lower() not in {"true", "1", "yes", "on"}:
        return None
    public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
    secret_key = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
    if not public_key or not secret_key:
        return None
    try:
        from langfuse import Langfuse
        from langfuse.span_filter import is_langfuse_span

        _client = Langfuse(
            public_key=public_key, secret_key=secret_key,
            base_url=os.getenv("LANGFUSE_BASE_URL", "").strip() or "https://cloud.langfuse.com",
            should_export_span=is_langfuse_span, timeout=5,
        )
    except (Exception, asyncio.CancelledError):
        _warn("Langfuse initialization failed; tracing is disabled")
    return _client


def shutdown_observability() -> None:
    """Flush and stop the exporter after application work has finished."""
    global _client, _initialized
    client, _client = _client, None
    _initialized = False
    if client is not None:
        try:
            client.shutdown()
        except (Exception, asyncio.CancelledError):
            _warn("Langfuse shutdown failed")


@asynccontextmanager
async def observability_lifespan():
    """Keep blocking exporter shutdown off the application's event loop."""
    initialize_observability()
    try:
        yield
    finally:
        await asyncio.to_thread(shutdown_observability)


class Observation:
    """Protect application results from telemetry update failures."""

    def __init__(self, span: Any = None, *, capture: bool | None = None):
        self._span = span
        self._capture = content_capture_enabled() if capture is None else capture

    def update(self, **attributes: Any) -> None:
        if self._span is not None:
            try:
                self._span.update(**filter_attributes(attributes, capture=self._capture))
            except (Exception, asyncio.CancelledError):
                _warn("Langfuse observation update failed")


@contextmanager
def observation(name: str, *, as_type: str = "span", **attributes: Any) -> Iterator[Observation]:
    """Keep the active OTel context for the entire operation, including awaits."""
    manager = None
    capture = content_capture_enabled()
    current = Observation(capture=capture)
    client = initialize_observability()
    if client is not None:
        try:
            manager = client.start_as_current_observation(name=_scrub(name), as_type=as_type, **filter_attributes(attributes, capture=capture))
            current = Observation(manager.__enter__(), capture=capture)
        except (Exception, asyncio.CancelledError):
            manager = None
            _warn("Langfuse observation start failed")
    token = _active_observation.set(current)
    try:
        yield current
    except BaseException as error:
        cancelled = isinstance(error, (asyncio.CancelledError, GeneratorExit))
        current.update(
            level="WARNING" if cancelled else "ERROR",
            status_message="cancelled" if cancelled else type(error).__name__,
        )
        raise
    finally:
        _active_observation.reset(token)
        if manager is not None:
            try:
                # Errors are recorded above. Never let telemetry suppress or replace them.
                manager.__exit__(None, None, None)
            except (Exception, asyncio.CancelledError):
                _warn("Langfuse observation end failed")


@contextmanager
def trace_attributes(**attributes: Any) -> Iterator[None]:
    """Propagate correlation fields without changing application control flow."""
    manager = None
    if initialize_observability() is not None:
        try:
            from langfuse import propagate_attributes

            manager = propagate_attributes(**filter_attributes(attributes))
            manager.__enter__()
        except (Exception, asyncio.CancelledError):
            manager = None
            _warn("Langfuse attribute propagation failed")
    try:
        yield
    finally:
        if manager is not None:
            try:
                manager.__exit__(None, None, None)
            except (Exception, asyncio.CancelledError):
                _warn("Langfuse attribute cleanup failed")
