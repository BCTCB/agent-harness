"""Opt-in strict action transport; provider functions never execute host tools.

DeepSeek documents strict function output at /beta/chat/completions. The one
function below carries the existing reply/delegate value back to the runtime;
it neither registers a business tool nor changes the conversation action types.
"""

import json

import httpx

from agent_harness.providers.deepseek import DeepSeekClient, DeepSeekSettings, _record_usage
from agent_harness.observability.diagnostics import ModelFailure, parse_json_object, safe_finish_reason
from agent_harness.errors import AIProviderError, AIUnavailable
from agent_harness.observability import observation
from agent_harness.conversation.execution.messages import action_schema, parse_action


STRICT_ACTION_URL = "https://api.deepseek.com/beta/chat/completions"
ACTION_FUNCTION = "emit_action"
_MAX_ARGUMENTS = 200_000


def strict_action_parameters(schema):
    """Project the existing action schema to DeepSeek's strict subset.

    The canonical local schema remains authoritative. The remote projection
    inlines its references, maps string const to enum and omits length keywords
    unsupported by DeepSeek. The existing patterns also enforce these lengths.
    """
    try:
        if schema == action_schema(()):
            recipients = ()
        else:
            recipients = tuple(schema["$defs"]["DelegateAction"]["properties"]["recipient"]["enum"])
            if schema != action_schema(recipients):
                raise ValueError
        definitions = schema.get("$defs", {})
        def project(value):
            if isinstance(value, list):
                return [project(item) for item in value]
            if not isinstance(value, dict):
                return value
            if "$ref" in value:
                return project(definitions[value["$ref"].removeprefix("#/$defs/")])
            result = {key: project(item) for key, item in value.items()
                      if key not in {"$defs", "title", "minLength", "maxLength", "const"}}
            if "const" in value:
                result["enum"] = [value["const"]]
            return result
        return {"type": "object", "properties": {"value": project(schema)},
                "required": ["value"], "additionalProperties": False}
    except (ValueError, TypeError, KeyError, AttributeError):
        raise AIProviderError(failure=ModelFailure(stage="client", reason="invalid_action")) from None


def strict_arguments(body):
    """Return only the synthetic generated arguments for explicit capture."""
    try:
        arguments = body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
        return arguments if isinstance(arguments, str) else None
    except (KeyError, IndexError, TypeError):
        return None


def strict_completion_text(body, *, http_status):
    """Decode exactly one emit_action result, failing closed on every mismatch."""
    def reject(stage, reason, **fields):
        raise AIProviderError(failure=ModelFailure(stage=stage, reason=reason, provider="deepseek",
                                                   http_status=http_status, **fields))
    if "error" in body:
        reject("response_shape", "provider_error")
    choices = body.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        reject("response_shape", "invalid_field_type", field="choices")
    choice = choices[0]
    if choice.get("finish_reason") != "tool_calls":
        reject("completion", "unexpected_finish_reason", field="choices[0].finish_reason",
               finish_reason=safe_finish_reason(choice.get("finish_reason")))
    message = choice.get("message")
    if not isinstance(message, dict):
        reject("response_shape", "invalid_field_type", field="choices[0].message")
    if message.get("content") not in (None, ""):
        reject("completion", "unexpected_tool_calls", field="choices[0].message.content")
    calls = message.get("tool_calls")
    if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
        reject("completion", "unexpected_tool_calls", field="choices[0].message.tool_calls")
    call = calls[0]
    function = call.get("function")
    if (call.get("type") != "function" or not isinstance(function, dict) or
            function.get("name") != ACTION_FUNCTION):
        reject("completion", "unexpected_tool_calls", field="choices[0].message.tool_calls")
    arguments = function.get("arguments")
    if not isinstance(arguments, str):
        reject("content", "invalid_field_type", field="choices[0].message.tool_calls")
    if len(arguments) > _MAX_ARGUMENTS:
        reject("content", "content_too_large", content_chars=len(arguments))
    value, failure = parse_json_object(arguments, stage="content_json", provider="deepseek", http_status=http_status)
    if failure is not None:
        raise AIProviderError(failure=failure)
    if set(value) != {"value"} or not isinstance(value["value"], dict):
        reject("action_schema", "invalid_action", content_chars=len(arguments))
    # Reuse the full local contract, including omitted recipient on replies.
    # Runtime independently applies its current recipient permissions next.
    action = parse_action(json.dumps(value["value"], ensure_ascii=False, allow_nan=False))
    return action.model_dump_json()


class StrictDeepSeekActionClient:
    supports_streaming = False
    supports_delivery_review = False

    def __init__(self, settings: DeepSeekSettings, client: httpx.AsyncClient):
        self.settings, self.client = settings, client

    async def generate(self, instruction, data, *, schema=None):
        self.settings.ensure_configured()
        parameters = strict_action_parameters(schema)
        payload = {"model": self.settings.model, "temperature": .2, "max_tokens": 4096,
                   "thinking": {"type": "disabled"},
                   "messages": [{"role": "system", "content": instruction +
                       "\nTransport: call emit_action exactly once. Put the protocol's action object in its value argument. Do not emit a text message."},
                       {"role": "user", "content": json.dumps(data, ensure_ascii=False, allow_nan=False)}],
                   "tools": [{"type": "function", "function": {"name": ACTION_FUNCTION,
                       "description": "Return one conversation action. This function does not execute an external operation.",
                       "strict": True, "parameters": parameters}}],
                   "tool_choice": {"type": "function", "function": {"name": ACTION_FUNCTION}}}
        with observation("deepseek.strict_action", as_type="generation", model=self.settings.model,
                         model_parameters={"temperature": .2, "max_tokens": 4096, "action_output": "strict_tools"},
                         input={"instruction": instruction, "data": data, "schema": schema}) as span:
            try:
                response = await self.client.post(STRICT_ACTION_URL,
                    headers={"Authorization": f"Bearer {self.settings.api_key}"}, json=payload)
                DeepSeekClient._check_status(response)
                body, failure = parse_json_object(response.content, stage="response_json", provider="deepseek",
                                                  http_status=response.status_code)
                if failure is not None:
                    raise AIProviderError(failure=failure)
                _record_usage(body)
                result = strict_completion_text(body, http_status=response.status_code)
            except httpx.TimeoutException:
                raise AIUnavailable(failure=ModelFailure(stage="transport", reason="timeout", provider="deepseek")) from None
            except httpx.RequestError:
                raise AIUnavailable(failure=ModelFailure(stage="transport", reason="network_error", provider="deepseek")) from None
            span.update(output=result)
            return result
