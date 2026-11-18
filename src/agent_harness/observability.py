"""Optional, fail-open Langfuse tracing shared by agents and their host."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager, contextmanager
from typing import Any, Iterator

logger = logging.getLogger(__name__)
_client: Any = None
_initialized = False


def initialize_observability() -> Any:
    """Initialize once per process; blank credentials leave tracing disabled."""
    global _client, _initialized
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
    except Exception:
        logger.warning("Langfuse initialization failed; tracing is disabled", exc_info=True)
    return _client


def shutdown_observability() -> None:
    """Flush and stop the exporter after application work has finished."""
    global _client, _initialized
    client, _client = _client, None
    _initialized = False
    if client is not None:
        try:
            client.shutdown()
        except Exception:
            logger.warning("Langfuse shutdown failed", exc_info=True)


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

    def __init__(self, span: Any = None):
        self._span = span

    def update(self, **attributes: Any) -> None:
        if self._span is not None:
            try:
                self._span.update(**attributes)
            except Exception:
                logger.warning("Langfuse observation update failed", exc_info=True)


@contextmanager
def observation(name: str, *, as_type: str = "span", **attributes: Any) -> Iterator[Observation]:
    """Keep the active OTel context for the entire operation, including awaits."""
    manager = None
    current = Observation()
    client = initialize_observability()
    if client is not None:
        try:
            manager = client.start_as_current_observation(name=name, as_type=as_type, **attributes)
            current = Observation(manager.__enter__())
        except Exception:
            manager = None
            logger.warning("Langfuse observation start failed", exc_info=True)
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
        if manager is not None:
            try:
                # Errors are recorded above. Never let telemetry suppress or replace them.
                manager.__exit__(None, None, None)
            except Exception:
                logger.warning("Langfuse observation end failed", exc_info=True)


@contextmanager
def trace_attributes(**attributes: Any) -> Iterator[None]:
    """Propagate correlation fields without changing application control flow."""
    manager = None
    if initialize_observability() is not None:
        try:
            from langfuse import propagate_attributes

            manager = propagate_attributes(**attributes)
            manager.__enter__()
        except Exception:
            manager = None
            logger.warning("Langfuse attribute propagation failed", exc_info=True)
    try:
        yield
    finally:
        if manager is not None:
            try:
                manager.__exit__(None, None, None)
            except Exception:
                logger.warning("Langfuse attribute cleanup failed", exc_info=True)
