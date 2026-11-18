"""Asynchronous DeepSeek chat transport with the existing JSON ReAct protocol."""

import json
import os
import re
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

import httpx

from .errors import AINotConfigured, AIProviderError, AIUnavailable
from .observability import observation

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


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("Non-finite JSON value")


def _validate_json(text: str) -> None:
    # JSON mode ensures syntax, not the business schema. ReviewDecision, _Step
    # and the tool registry validate the actual fields before accepting a result.
    value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    if not isinstance(value, dict):
        raise AIProviderError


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
        if response.status_code in (401, 402, 403, 408, 429) or response.status_code >= 500:
            raise AIUnavailable
        if not response.is_success:
            raise AIProviderError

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
                body = response.json()
                if "error" in body:
                    raise AIProviderError
                choice = body["choices"][0]
                if choice.get("finish_reason") != "stop" or choice["message"].get("tool_calls"):
                    raise AIProviderError
                text = choice["message"]["content"]
                if not isinstance(text, str) or not text.strip() or len(text) > _MAX_TEXT:
                    raise AIProviderError
                text = text.strip()
                if schema is not None:
                    _validate_json(text)
            except httpx.RequestError:
                raise AIUnavailable from None
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                raise AIProviderError from None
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
