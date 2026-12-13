"""Small asynchronous Gemini transport shared by the two agents."""

import json
import os
import re
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any

import httpx

from agent_harness.errors import AINotConfigured, AIProviderError, AIUnavailable
from agent_harness.observability import observation, record_model_usage


@dataclass(frozen=True)
class GeminiSettings:
    api_key: str = field(repr=False)
    model: str

    @classmethod
    def from_environment(cls):
        return cls(os.getenv("GEMINI_API_KEY", "").strip(), os.getenv("GEMINI_MODEL", "").strip())

    def ensure_configured(self):
        if not self.api_key or not re.fullmatch(r"[A-Za-z0-9._-]+", self.model):
            raise AINotConfigured


def _record_usage(body):
    usage = body.get("usageMetadata") if isinstance(body, dict) else None
    if isinstance(usage, dict):
        record_model_usage(input_tokens=usage.get("promptTokenCount"), output_tokens=usage.get("candidatesTokenCount"),
                           total_tokens=usage.get("totalTokenCount"))


class GeminiClient:
    supports_streaming = True

    def __init__(self, settings: GeminiSettings, client: httpx.AsyncClient):
        self.settings = settings
        self.client = client

    async def generate(
        self, instruction: str, data: dict[str, Any], *, schema: dict | None = None
    ) -> str:
        with observation("gemini.generate", as_type="generation", model=self.settings.model,
                         model_parameters={"temperature": 0.2, "maxOutputTokens": 4096},
                         input={"instruction": instruction, "data": data, "schema": schema}) as span:
            result = await self._generate(instruction, data, schema=schema)
            span.update(output=result)
            return result

    async def _generate(
        self, instruction: str, data: dict[str, Any], *, schema: dict | None = None
    ) -> str:
        self.settings.ensure_configured()
        generation = {"temperature": 0.2, "maxOutputTokens": 4096}
        if schema is not None:
            generation.update(responseMimeType="application/json", responseJsonSchema=schema)
        try:
            response = await self.client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.model}:generateContent",
                headers={"x-goog-api-key": self.settings.api_key},
                json={
                    "systemInstruction": {"parts": [{"text": instruction}]},
                    "contents": [{"role": "user", "parts": [{"text": json.dumps(data)}]}],
                    "generationConfig": generation,
                },
            )
        except httpx.RequestError:
            raise AIUnavailable from None
        if response.status_code in (401, 403, 408, 429) or response.status_code >= 500:
            raise AIUnavailable
        if not response.is_success:
            raise AIProviderError
        try:
            body = response.json()
            _record_usage(body)
            if body.get("promptFeedback", {}).get("blockReason"):
                raise AIProviderError
            candidate = body["candidates"][0]
            if candidate.get("finishReason") != "STOP":
                raise AIProviderError
            # Thought parts are never user-facing output or review evidence.
            result = "".join(
                part["text"] for part in candidate["content"]["parts"]
                if "text" in part and not part.get("thought", False)
            ).strip()
            if not result:
                raise AIProviderError
            return result
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise AIProviderError from None

    async def stream_generate(self, instruction: str, data: dict[str, Any], *, schema: dict):
        """Trace one complete stream and retain partial text on failure/cancellation."""
        with observation("gemini.stream_generate", as_type="generation", model=self.settings.model,
                         model_parameters={"temperature": 0.2, "maxOutputTokens": 4096},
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
        """Yield non-thought provider text; require a complete successful STOP."""
        self.settings.ensure_configured()
        stopped, has_text = False, False
        try:
            async with self.client.stream(
                "POST", f"https://generativelanguage.googleapis.com/v1beta/models/{self.settings.model}:streamGenerateContent",
                params={"alt": "sse"}, headers={"x-goog-api-key": self.settings.api_key},
                json={"systemInstruction": {"parts": [{"text": instruction}]},
                      "contents": [{"role": "user", "parts": [{"text": json.dumps(data)}]}],
                      "generationConfig": {"temperature": 0.2, "maxOutputTokens": 4096,
                                           "responseMimeType": "application/json", "responseJsonSchema": schema}},
            ) as response:
                if response.status_code in (401, 403, 408, 429) or response.status_code >= 500:
                    raise AIUnavailable
                if not response.is_success:
                    raise AIProviderError
                lines, size = [], 0
                async for line in response.aiter_lines():
                    size += len(line)
                    if size > 1_000_000:
                        raise AIProviderError
                    if line.startswith("data:"):
                        lines.append(line[5:].lstrip(" "))
                    elif not line and lines:
                        payload = "\n".join(lines)
                        lines, size = [], 0
                        if payload == "[DONE]":
                            break
                        body = json.loads(payload)
                        _record_usage(body)
                        if body.get("promptFeedback", {}).get("blockReason") or "error" in body:
                            raise AIProviderError
                        candidates = body.get("candidates", [])
                        if not candidates:
                            continue  # Usage-only frames contain no model text.
                        candidate = candidates[0]
                        reason = candidate.get("finishReason")
                        if reason is not None and reason != "STOP":
                            raise AIProviderError
                        stopped = stopped or reason == "STOP"
                        for part in candidate.get("content", {}).get("parts", []):
                            if isinstance(part.get("text"), str) and not part.get("thought", False):
                                has_text = has_text or bool(part["text"])
                                yield part["text"]
                if lines or not stopped or not has_text:
                    raise AIProviderError
        except httpx.RequestError:
            raise AIUnavailable from None
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise AIProviderError from None
