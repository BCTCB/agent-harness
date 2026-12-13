"""Asynchronous DeepSeek chat transport with the existing JSON ReAct protocol."""

import json
import os
import re
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

import httpx

from agent_harness.errors import AINotConfigured, AIProviderError, AIUnavailable
from agent_harness.observability.diagnostics import ModelFailure, parse_json_object, safe_finish_reason
from agent_harness.observability import observation, record_model_usage

_URL = "https://api.deepseek.com/chat/completions"
_MAX_TEXT = 200_000


@dataclass(frozen=True)
class DeepSeekSettings:
    api_key: str = field(repr=False)
    model: str

    @classmethod
    def from_environment(cls):
        return cls(os.getenv("DEEPSEEK_API_KEY", "").strip(), os.getenv("DEEPSEEK_MODEL", "").strip())

    def ensure_configured(self):
        if not self.api_key or not re.fullmatch(r"[A-Za-z0-9._-]+", self.model):
            raise AINotConfigured


def _validate_json(text: str, *, http_status=None) -> None:
    # JSON mode ensures syntax, not the business schema. ReviewDecision, _Step
    # and the tool registry validate the actual fields before accepting a result.
    _, failure = parse_json_object(text, stage="content_json", provider="deepseek", http_status=http_status)
    if failure is not None:
        raise AIProviderError(failure=failure) from None


def _record_usage(body):
    usage = body.get("usage") if isinstance(body, dict) else None
    if isinstance(usage, dict):
        record_model_usage(input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                           total_tokens=usage.get("total_tokens"))


def _completion_text(body: dict, *, http_status: int, require_json: bool) -> str:
    """Validate one parsed response without I/O or usage/tracing side effects.

    Acceptance diagnostics use this same validation so a captured HTTP 200
    cannot disagree with the actual adapter's rejection reason.
    """
    def reject(stage, reason, **fields):
        raise AIProviderError(failure=ModelFailure(stage=stage, reason=reason, provider="deepseek",
            http_status=http_status, **fields))
    if "error" in body:
        reject("response_shape", "provider_error")
    if "choices" not in body:
        reject("response_shape", "missing_field", field="choices")
    if not isinstance(body["choices"], list):
        reject("response_shape", "invalid_field_type", field="choices")
    if not body["choices"]:
        reject("response_shape", "empty_choices", field="choices")
    choice = body["choices"][0]
    if not isinstance(choice, dict):
        reject("response_shape", "invalid_field_type", field="choices[0]")
    if "finish_reason" not in choice:
        reject("response_shape", "missing_field", field="choices[0].finish_reason")
    if choice["finish_reason"] != "stop":
        reject("completion", "unexpected_finish_reason", field="choices[0].finish_reason",
               finish_reason=safe_finish_reason(choice["finish_reason"]))
    if "message" not in choice:
        reject("response_shape", "missing_field", field="choices[0].message")
    message = choice["message"]
    if not isinstance(message, dict):
        reject("response_shape", "invalid_field_type", field="choices[0].message")
    if message.get("tool_calls"):
        reject("completion", "unexpected_tool_calls", field="choices[0].message.tool_calls", finish_reason="stop")
    if "content" not in message:
        reject("response_shape", "missing_field", field="choices[0].message.content")
    text = message["content"]
    if not isinstance(text, str):
        reject("content", "invalid_field_type", field="choices[0].message.content")
    if not text.strip():
        reject("content", "empty_content", content_chars=len(text))
    if len(text) > _MAX_TEXT:
        reject("content", "content_too_large", content_chars=len(text))
    text = text.strip()
    if require_json:
        _validate_json(text, http_status=http_status)
    return text


class DeepSeekClient:
    supports_streaming = True

    def __init__(self, settings: DeepSeekSettings, client: httpx.AsyncClient):
        self.settings = settings
        self.client = client

    def _payload(self, instruction: str, data: dict[str, Any], schema: dict | None) -> dict:
        self.settings.ensure_configured()
        if schema is not None:
            instruction += (
                "\nReturn exactly one JSON object matching the following JSON schema. "
                "Do not include markdown or private reasoning. Preserve the requested key order.\n"
                + json.dumps(schema, ensure_ascii=False, allow_nan=False)
            )
        payload = {
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": json.dumps(data, ensure_ascii=False, allow_nan=False)},
            ],
            "temperature": 0.2, "max_tokens": 4096,
            "thinking": {"type": "disabled"},
        }
        if schema is not None:
            payload["response_format"] = {"type": "json_object"}
        return payload

    @staticmethod
    def _check_status(response: httpx.Response) -> None:
        failure = ModelFailure(stage="http", reason="http_status", provider="deepseek", http_status=response.status_code)
        if response.status_code in (401, 402, 403, 408, 429) or response.status_code >= 500:
            raise AIUnavailable(failure=failure)
        if not response.is_success:
            raise AIProviderError(failure=failure)

    async def generate(
        self, instruction: str, data: dict[str, Any], *, schema: dict | None = None,
    ) -> str:
        with observation("deepseek.generate", as_type="generation", model=self.settings.model,
                         model_parameters={"temperature": 0.2, "max_tokens": 4096,
                                           "thinking": {"type": "disabled"}},
                         input={"instruction": instruction, "data": data, "schema": schema}) as span:
            payload = self._payload(instruction, data, schema)
            try:
                response = await self.client.post(
                    _URL, headers={"Authorization": f"Bearer {self.settings.api_key}"}, json=payload,
                )
                self._check_status(response)
                body, failure = parse_json_object(response.content, stage="response_json", provider="deepseek",
                                                  http_status=response.status_code)
                if failure is not None:
                    raise AIProviderError(failure=failure)
                _record_usage(body)
                text = _completion_text(body, http_status=response.status_code, require_json=schema is not None)
            except httpx.TimeoutException:
                raise AIUnavailable(failure=ModelFailure(stage="transport", reason="timeout", provider="deepseek")) from None
            except httpx.RequestError:
                raise AIUnavailable(failure=ModelFailure(stage="transport", reason="network_error", provider="deepseek")) from None
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                raise AIProviderError(failure=ModelFailure(stage="response_shape", reason="invalid_field_type", provider="deepseek")) from None
            span.update(output=text)
            return text

    async def stream_generate(self, instruction: str, data: dict[str, Any], *, schema: dict):
        with observation("deepseek.stream_generate", as_type="generation", model=self.settings.model,
                         model_parameters={"temperature": 0.2, "max_tokens": 4096,
                                           "thinking": {"type": "disabled"}},
                         input={"instruction": instruction, "data": data, "schema": schema}) as span:
            parts = []
            try:
                async with aclosing(self._stream_generate(instruction, data, schema=schema)) as stream:
                    async for part in stream:
                        parts.append(part)
                        yield part
            finally:
                span.update(output="".join(parts))

    async def _stream_generate(self, instruction: str, data: dict[str, Any], *, schema: dict):
        payload = self._payload(instruction, data, schema)
        payload["stream"] = True
        stopped, done = False, False
        parts, text_size = [], 0
        try:
            async with self.client.stream(
                "POST", _URL, headers={"Authorization": f"Bearer {self.settings.api_key}"}, json=payload,
            ) as response:
                self._check_status(response)
                lines, frame_size = [], 0
                async for line in response.aiter_lines():
                    frame_size += len(line)
                    if frame_size > 1_000_000:
                        raise AIProviderError
                    if line.startswith("data:"):
                        lines.append(line[5:].lstrip(" "))
                    elif not line:
                        frame_size = 0
                        if not lines:
                            continue  # Comments/keep-alive frames contain no text.
                        raw = "\n".join(lines)
                        lines = []
                        if raw == "[DONE]":
                            done = True
                            break
                        body = json.loads(raw)
                        _record_usage(body)
                        if "error" in body:
                            raise AIProviderError
                        choices = body["choices"]
                        if not choices:
                            continue  # A usage-only frame carries no model text.
                        choice = choices[0]
                        reason = choice.get("finish_reason")
                        if reason not in (None, "stop"):
                            raise AIProviderError
                        delta = choice["delta"]
                        if delta.get("tool_calls"):
                            raise AIProviderError
                        text = delta.get("content")
                        if text is not None and not isinstance(text, str):
                            raise AIProviderError
                        if stopped and (text or reason is not None):
                            raise AIProviderError
                        stopped = stopped or reason == "stop"
                        # reasoning_content is never passed to drafts or tracing.
                        if text:
                            text_size += len(text)
                            if text_size > _MAX_TEXT:
                                raise AIProviderError
                            parts.append(text)
                            yield text
                if lines or not done or not stopped or not "".join(parts).strip():
                    raise AIProviderError
                _validate_json("".join(parts))
        except httpx.RequestError:
            raise AIUnavailable from None
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise AIProviderError from None
