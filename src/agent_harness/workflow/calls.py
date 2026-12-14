"""Host transport correlation for a single already-reserved model attempt."""

from contextvars import ContextVar

current_model_attempt = ContextVar("workflow_model_attempt", default=None)
