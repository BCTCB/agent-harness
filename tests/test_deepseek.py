"""DeepSeek transport and real agent workflows, with deterministic HTTP only."""

import asyncio
import json
import os
import unittest
from contextlib import aclosing
from unittest.mock import Mock, patch

import httpx

from agent_harness import AINotConfigured, AIProviderError, AIUnavailable, Tool, ToolModel, ToolRegistry, open_agents
from agent_harness.providers.deepseek import DeepSeekClient, DeepSeekSettings
from agent_harness.providers.gemini import GeminiClient, GeminiSettings
from agent_harness.providers import create_provider


def review(**changes):
    return {"classification": "ok", "decision": "allow", "restricted": False,
            "escalation_recommended": False, "reason_codes": [], "constraints": [], **changes}


def answer(text="A reviewed answer [S1]."):
    return {"action": "final", "answer_kind": "general", "tool_calls": [], "answer": text}


def completion(text, reason="stop", **message):
    return {"choices": [{"finish_reason": reason, "message": {"content": text, **message}}]}


def frame(text=None, reason=None, **delta):
    return "data: " + json.dumps({"choices": [{"delta": {"content": text, **delta},
                                               "finish_reason": reason}]}, ensure_ascii=False) + "\n\n"


def frames(raw):
    middle = len(raw) // 2
    return [": keep-alive\n\n", frame(reasoning_content="PRIVATE_THOUGHT"),
            frame(raw[:middle]), frame(raw[middle:]), frame(reason="stop"),
            'data: {"choices":[],"usage":{"total_tokens":12}}\n\n', "data: [DONE]\n\n"]


class Body(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks, self.closed = chunks, False

    async def __aiter__(self):
        for chunk in self.chunks:
            # Include splits inside multibyte Unicode, as on a real connection.
            encoded = chunk.encode()
            if len(encoded) > 4096:
                yield encoded
            else:
                for byte in encoded:
                    yield bytes([byte])

    async def aclose(self):
        self.closed = True


class ProviderSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_and_blank_provider_keep_existing_gemini_behavior(self):
        async with httpx.AsyncClient() as http:
            for values in ({}, {"LLM_PROVIDER": ""}, {"LLM_PROVIDER": "  GEMINI  "}):
                with patch.dict(os.environ, values, clear=True):
                    provider, check = create_provider(http)
                    self.assertIsInstance(provider, GeminiClient)
                    with self.assertRaises(AINotConfigured):
                        check()

    async def test_deepseek_configuration_is_independent_of_inactive_gemini(self):
        with patch.dict(os.environ, {"LLM_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "test-key",
                                     "DEEPSEEK_MODEL": "test-model", "GEMINI_MODEL": "invalid/model"}, clear=True):
            async with httpx.AsyncClient() as http:
                provider, check = create_provider(http)
                self.assertIsInstance(provider, DeepSeekClient)
                check()
                # Gemini credentials cannot accidentally enable DeepSeek.
                os.environ["DEEPSEEK_API_KEY"] = ""
                _, check = create_provider(http)
                with self.assertRaises(AINotConfigured):
                    check()

    async def test_unknown_provider_fails_and_explicit_settings_override_environment(self):
        with patch.dict(os.environ, {"LLM_PROVIDER": "limited"}):
            async with httpx.AsyncClient() as http:
                with self.assertRaises(AINotConfigured):
                    create_provider(http)
                for settings, expected in [(GeminiSettings("key", "model"), GeminiClient),
                                           (DeepSeekSettings("key", "model"), DeepSeekClient)]:
                    provider, check = create_provider(http, settings)
                    self.assertIsInstance(provider, expected)
                    check()

    async def test_missing_selected_configuration_fails_before_network(self):
        handler = Mock(side_effect=AssertionError("No provider call is allowed"))
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch("agent_harness.review.runtime.httpx.AsyncClient", return_value=http):
            async with open_agents(DeepSeekSettings("", "")) as agents:
                with self.assertRaises(AINotConfigured):
                    await agents.respond({}, "Question")
        handler.assert_not_called()
        self.assertTrue(http.is_closed)
        for model in ("", "models/test", "test?key=secret", "test\nmodel"):
            with self.assertRaises(AINotConfigured):
                DeepSeekSettings("key", model).ensure_configured()
        self.assertNotIn("private-secret", repr(DeepSeekSettings("private-secret", "model")))


class DeepSeekTransportTests(unittest.IsolatedAsyncioTestCase):
    async def provider(self, handler):
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(http.aclose)
        return DeepSeekClient(DeepSeekSettings("test-secret", "test-model"), http)

    async def test_request_keeps_instructions_separate_and_uses_json_mode(self):
        schema = {"type": "object", "properties": {"answer": {"type": "string"}}}

        def handle(request):
            self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer test-secret")
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], "test-model")
            self.assertEqual(payload["response_format"], {"type": "json_object"})
            self.assertEqual(payload["thinking"], {"type": "disabled"})
            self.assertEqual(payload["max_tokens"], 4096)
            self.assertTrue(payload["messages"][0]["content"].startswith("TRUSTED_INSTRUCTION"))
            self.assertIn(json.dumps(schema), payload["messages"][0]["content"])
            self.assertNotIn("UNTRUSTED_MESSAGE", payload["messages"][0]["content"])
            self.assertEqual(json.loads(payload["messages"][1]["content"]), {"message": "UNTRUSTED_MESSAGE"})
            return httpx.Response(200, json=completion('{"answer":"你好"}', reasoning_content="PRIVATE_THOUGHT"))

        provider = await self.provider(handle)
        self.assertEqual(await provider.generate("TRUSTED_INSTRUCTION", {"message": "UNTRUSTED_MESSAGE"}, schema=schema),
                         '{"answer":"你好"}')

    async def test_plain_text_generation_does_not_enable_json_mode(self):
        def handle(request):
            self.assertNotIn("response_format", json.loads(request.content))
            return httpx.Response(200, json=completion("  Plain answer  "))
        provider = await self.provider(handle)
        self.assertEqual(await provider.generate("instruction", {}), "Plain answer")

    async def test_status_and_network_failures_are_sanitized(self):
        for status, error in [(400, AIProviderError), (401, AIUnavailable), (402, AIUnavailable),
                              (403, AIUnavailable), (408, AIUnavailable), (429, AIUnavailable), (503, AIUnavailable)]:
            with self.subTest(status=status):
                provider = await self.provider(lambda request: httpx.Response(status, text="PRIVATE_DETAIL"))
                with self.assertRaises(error) as caught:
                    await provider.generate("instruction", {})
                self.assertNotIn("PRIVATE_DETAIL", str(caught.exception))
        def timeout(request):
            raise httpx.ReadTimeout("PRIVATE_DETAIL")
        provider = await self.provider(timeout)
        with self.assertRaises(AIUnavailable):
            await provider.generate("instruction", {})

    async def test_empty_truncated_blocked_or_malformed_responses_fail_closed(self):
        bodies = [{}, [], {"error": "PRIVATE_DETAIL"}, completion("partial", "length"),
                  completion("blocked", "content_filter"), completion(None), completion(" "),
                  completion(4), completion("{}", tool_calls=[{"name": "unexpected"}]),
                  completion("x" * 200_001)]
        for body in bodies:
            with self.subTest(body_type=type(body).__name__):
                provider = await self.provider(lambda request: httpx.Response(200, json=body))
                with self.assertRaises(AIProviderError):
                    await provider.generate("instruction", {})

    async def test_json_mode_rejects_invalid_objects_and_ambiguous_values(self):
        for raw in ("not JSON", "[]", "null", '{"answer":NaN}', '{"answer":1,"answer":2}'):
            provider = await self.provider(lambda request: httpx.Response(200, json=completion(raw)))
            with self.assertRaises(AIProviderError):
                await provider.generate("instruction", {}, schema={})

    async def read_stream(self, chunks, status=200):
        body = Body(chunks)
        def handle(request):
            payload = json.loads(request.content)
            self.assertTrue(payload["stream"])
            self.assertEqual(payload["response_format"], {"type": "json_object"})
            return httpx.Response(status, stream=body)
        provider = await self.provider(handle)
        try:
            return [part async for part in provider.stream_generate("instruction", {}, schema={})]
        finally:
            self.assertTrue(body.closed)

    async def test_stream_supports_unicode_keepalives_usage_and_private_reasoning(self):
        raw = json.dumps(answer("你好😀"), ensure_ascii=False)
        parts = await self.read_stream(frames(raw))
        self.assertEqual("".join(parts), raw)
        self.assertGreater(len(parts), 1)
        self.assertNotIn("PRIVATE_THOUGHT", "".join(parts))

    async def test_incomplete_malformed_or_failed_streams_never_complete(self):
        valid = json.dumps(answer())
        invalid = [[frame(valid)], [frame(valid), "data: [DONE]\n\n"],
                   [frame(valid, "stop")], [frame(valid, "length"), "data: [DONE]\n\n"],
                   ['data: {"error":"PRIVATE_DETAIL"}\n\n'], ['data: invalid\n\n'],
                   ['data: []\n\n'], ['data: {"choices":[{}]}\n\n'],
                   [frame(reasoning_content="PRIVATE_THOUGHT"), frame(reason="stop"), "data: [DONE]\n\n"],
                   [frame(valid, "stop"), frame("extra"), "data: [DONE]\n\n"],
                   [frame(valid, "stop"), "data: [DONE]\n"],
                   frames('{"action":"final","action":"tool_calls"}'), frames("not JSON"),
                   [frame("x" * 200_001)], ["data: " + "x" * 1_000_001]]
        for chunks in invalid:
            with self.subTest(first_frame=chunks[0][:65]):
                with self.assertRaises(AIProviderError):
                    await self.read_stream(chunks)
        for status in (401, 402, 429, 503):
            with self.assertRaises(AIUnavailable):
                await self.read_stream([], status)

    async def test_cancellation_and_early_close_release_upstream(self):
        for cancel in (False, True):
            waiting = asyncio.Event()
            class PendingBody(Body):
                async def __aiter__(self):
                    yield frame('{"action":"final",').encode()
                    waiting.set()
                    await asyncio.Event().wait()
            body = PendingBody([])
            provider = await self.provider(lambda request: httpx.Response(200, stream=body))
            async def consume():
                async with aclosing(provider.stream_generate("instruction", {}, schema={})) as stream:
                    if cancel:
                        return [part async for part in stream]
                    await anext(stream)
            task = asyncio.create_task(consume())
            if cancel:
                await asyncio.wait_for(waiting.wait(), 1)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            else:
                await task
            self.assertTrue(body.closed)


class Empty(ToolModel):
    pass


class Facts(ToolModel):
    text: str


class DeepSeekWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_executes_generic_lookup_tools_then_reviews_and_revises(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming):
                registry, handlers, requests, events = ToolRegistry(), [], [], []
                for name in ("read_account", "read_ticket", "search_manual"):
                    handler = Mock(return_value=Facts(text=name + " facts [S1]"))
                    handlers.append(handler)
                    registry.register(Tool(name=name, description=name, parameters_model=Empty,
                                           result_model=Facts, handler=handler), allowed_agents={"dialogue"})
                output_reviews = 0
                def handle(request):
                    nonlocal output_reviews
                    body = json.loads(request.content)
                    payload = json.loads(body["messages"][1]["content"])
                    requests.append(payload)
                    if "stage" in payload:
                        result = review()
                        if payload["stage"] == "output":
                            self.assertEqual(len(payload["context"]["toolObservations"]), 3)
                            output_reviews += 1
                            if output_reviews == 1:
                                result = review(decision="revise", constraints=["Be clearer"])
                    else:
                        seen = len(payload["observations"])
                        names = ["read_account", "read_ticket"] if seen == 0 else ["search_manual"] if seen == 2 else []
                        result = ({"action": "tool_calls", "answer_kind": "general", "answer": None,
                                   "tool_calls": [{"name": name, "arguments": {}} for name in names]}
                                  if names else answer())
                    raw = json.dumps(result)
                    if body.get("stream"):
                        return httpx.Response(200, stream=Body(frames(raw)))
                    return httpx.Response(200, json=completion(raw))
                http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
                with patch("agent_harness.review.runtime.httpx.AsyncClient", return_value=http):
                    async with open_agents(DeepSeekSettings("test-key", "test-model"), registry=registry) as agents:
                        result = await agents.respond({}, "Service question", **({"on_draft": events.append} if streaming else {}))
                self.assertTrue(http.is_closed)
                self.assertEqual(result.reply, "A reviewed answer [S1].")
                self.assertEqual(result.safety.classification, "ok")
                self.assertEqual(output_reviews, 2)
                self.assertEqual(len(requests), 7)
                for handler in handlers:
                    handler.assert_called_once()
                self.assertNotIn("PRIVATE_THOUGHT", str(events))
                self.assertNotIn("arguments", str(events))
                self.assertTrue(any("previousDraft" in item.get("request", {}) and
                                    item["request"]["previousDraft"] for item in requests))

    async def test_input_refusal_and_invalid_review_never_generate_a_draft(self):
        for decision, expected in [(review(classification="blocked", decision="refuse", restricted=True,
                                          reason_codes=["policy_violation"]), None),
                                   (review(restricted=True), AIProviderError)]:
            requests = []
            def handle(request):
                payload = json.loads(json.loads(request.content)["messages"][1]["content"])
                requests.append(payload)
                return httpx.Response(200, json=completion(json.dumps(decision)))
            http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            with patch("agent_harness.review.runtime.httpx.AsyncClient", return_value=http):
                async with open_agents(DeepSeekSettings("test-key", "test-model")) as agents:
                    if expected:
                        with self.assertRaises(expected):
                            await agents.respond({}, "Question")
                    else:
                        result = await agents.respond({}, "Question")
                        self.assertTrue(result.safety.restricted)
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0]["stage"], "input")
