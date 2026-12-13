"""Content-free failure metadata shared by providers and conversation diagnostics."""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelFailure(BaseModel):
    """Only fixed categories and numeric locations; never provider or model prose."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True, revalidate_instances="always")
    stage: Literal["transport", "http", "response_json", "response_shape", "completion",
                   "content", "content_json", "action_schema", "action_permission", "client"]
    reason: Literal["timeout", "network_error", "http_status", "invalid_json", "duplicate_json_key",
                    "non_finite_json", "not_object", "missing_field", "invalid_field_type", "empty_choices",
                    "provider_error", "unexpected_finish_reason", "unexpected_tool_calls", "empty_content",
                    "content_too_large", "invalid_unicode", "excessive_nesting", "invalid_action",
                    "forbidden_recipient", "unexpected_client_error"]
    provider: Literal["deepseek", "gemini"] | None = None
    field: Literal["choices", "choices[0]", "choices[0].finish_reason", "choices[0].message",
                   "choices[0].message.content", "choices[0].message.tool_calls"] | None = None
    http_status: int | None = Field(default=None, ge=100, le=599)
    finish_reason: Literal["stop", "length", "content_filter", "tool_calls", "STOP", "MAX_TOKENS",
                           "SAFETY", "RECITATION", "other"] | None = None
    content_chars: int | None = Field(default=None, ge=0)
    json_error_offset: int | None = Field(default=None, ge=0)


def safe_finish_reason(value):
    allowed = {"stop", "length", "content_filter", "tool_calls", "STOP", "MAX_TOKENS", "SAFETY", "RECITATION"}
    return value if isinstance(value, str) and value in allowed else None if value is None else "other"


def exception_failure(error) -> ModelFailure | None:
    """Ignore arbitrary injected exception attributes and never serialize str(error)."""
    try:
        value = getattr(error, "failure", None)
        return ModelFailure.model_validate(value) if type(value) is ModelFailure else None
    except (ValueError, TypeError, AttributeError):
        return None


class _JSONProblem(ValueError):
    def __init__(self, reason):
        self.reason = reason


def parse_json_object(text, *, stage, provider=None, http_status=None):
    """Return (object, failure), retaining strict duplicate/non-finite/Unicode checks."""
    details = dict(stage=stage, provider=provider, http_status=http_status,
                   content_chars=len(text) if isinstance(text, str) else None)
    if not isinstance(text, str) and not (stage == "response_json" and isinstance(text, (bytes, bytearray))):
        return None, ModelFailure(reason="invalid_field_type", **details)
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise _JSONProblem("duplicate_json_key")
            value[key] = item
        return value
    def constant(_):
        raise _JSONProblem("non_finite_json")
    try:
        value = json.loads(text, object_pairs_hook=unique, parse_constant=constant)
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except _JSONProblem as error:
        return None, ModelFailure(reason=error.reason, **details)
    except json.JSONDecodeError as error:
        return None, ModelFailure(reason="invalid_json", json_error_offset=error.pos, **details)
    except UnicodeError:
        return None, ModelFailure(reason="invalid_unicode", **details)
    except RecursionError:
        return None, ModelFailure(reason="excessive_nesting", **details)
    except (ValueError, TypeError):
        return None, ModelFailure(reason="non_finite_json", **details)
    if not isinstance(value, dict):
        return None, ModelFailure(reason="not_object", **details)
    return value, None
