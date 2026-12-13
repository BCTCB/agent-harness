"""Exercise real Langfuse/OTel spans without a cloud account or network calls."""

import asyncio
import json
import os
import unittest
from contextlib import aclosing
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_harness import AgentPair, AIProviderError, Tool, ToolModel, ToolRegistry
from agent_harness import observability as tracing
from agent_harness.review.dialogue import DialogueAgent
from agent_harness.providers.gemini import GeminiClient, GeminiSettings
from agent_harness.providers.deepseek import DeepSeekClient, DeepSeekSettings
from agent_harness.review.reviewer import ReviewAgent


def review(**changes):
    return {"classification": "ok", "decision": "allow", "restricted": False,
            "escalation_recommended": False, "reason_codes": [], "constraints": [], **changes}


def content(text):
    return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": text}]}}]}


def sse(text, *, stopped=False):
    body = content(text)
    if not stopped:
        del body["candidates"][0]["finishReason"]
    return "data: " + json.dumps(body) + "\n\n"


class Parameters(ToolModel):
    value: int


class TraceTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.exporter = InMemorySpanExporter()
        cls.provider = TracerProvider()
        with patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "true", "LANGFUSE_SAMPLE_RATE": "1",
                                     "LANGFUSE_MEDIA_UPLOAD_ENABLED": "false"}):
            cls.client = Langfuse(public_key="pk-lf-test-" + uuid4().hex, secret_key="sk-lf-test",
                                 tracer_provider=cls.provider, span_exporter=cls.exporter)

    @classmethod
    def tearDownClass(cls):
        cls.client.shutdown()
        cls.provider.shutdown()

    def setUp(self):
        self.client.flush()
        self.exporter.clear()
        # Existing content assertions remain intact under the now-explicit opt-in.
        self.enterContext(patch.dict(os.environ, {"AGENT_HARNESS_CAPTURE_CONTENT": "true"}))
        self.enterContext(patch.object(tracing, "_client", self.client))
        self.enterContext(patch.object(tracing, "_initialized", True))

    def spans(self):
        self.client.flush()
        return self.exporter.get_finished_spans()

    async def test_deepseek_workflow_uses_existing_trace_hierarchy_and_correlation(self):
        for streaming in (False, True):
            self.client.flush()
            self.exporter.clear()
            def respond(request):
                body = json.loads(request.content)
                payload = json.loads(body["messages"][1]["content"])
                raw = json.dumps(review() if "stage" in payload else {
                    "action": "final", "answer_kind": "general", "tool_calls": [], "answer": "Reviewed answer",
                })
                if body.get("stream"):
                    chunks = [
                        {"choices": [{"delta": {"reasoning_content": "PRIVATE_THOUGHT"}, "finish_reason": None}]},
                        {"choices": [{"delta": {"content": raw}, "finish_reason": "stop"}]},
                    ]
                    return httpx.Response(200, text="".join("data: " + json.dumps(item) + "\n\n" for item in chunks)
                                          + "data: [DONE]\n\n")
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
                    "content": raw, "reasoning_content": "PRIVATE_THOUGHT",
                }}]})
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
                model = DeepSeekClient(DeepSeekSettings("PRIVATE_KEY", "test-model"), http)
                agents = AgentPair(DialogueAgent(model), ReviewAgent(model))
                with tracing.observation("turn"):
                    with tracing.trace_attributes(user_id="deepseek-user", session_id="deepseek-session"):
                        result = await agents.respond({}, "Question", **({"on_draft": lambda event: None} if streaming else {}))
            self.assertEqual(result.reply, "Reviewed answer")
            spans = self.spans()
            by_id = {span.context.span_id: span for span in spans}
            generations = [span for span in spans if span.name.startswith("deepseek.")]
            self.assertEqual(len(generations), 3)
            self.assertEqual(sum(span.name == "deepseek.stream_generate" for span in generations), int(streaming))
            for span in generations:
                self.assertIn(by_id[span.parent.span_id].name, {"review.input", "review.output", "dialogue.draft"})
                self.assertEqual(span.attributes["user.id"], "deepseek-user")
                self.assertEqual(span.attributes["session.id"], "deepseek-session")
                self.assertEqual(span.attributes["langfuse.observation.model.name"], "test-model")
                self.assertNotIn("PRIVATE_KEY", str(span.attributes))
                self.assertNotIn("PRIVATE_THOUGHT", str(span.attributes))

    async def test_deepseek_cancelled_stream_keeps_partial_trace_and_closes_upstream(self):
        waiting = asyncio.Event()
        class Body(httpx.AsyncByteStream):
            closed = False
            async def __aiter__(self):
                yield b'data: {"choices":[{"delta":{"content":"partial"},"finish_reason":null}]}\n\n'
                waiting.set()
                await asyncio.Event().wait()
            async def aclose(self):
                self.closed = True
        body = Body()
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=body))) as http:
            model = DeepSeekClient(DeepSeekSettings("key", "test-model"), http)
            async def consume():
                with tracing.observation("turn"):
                    async with aclosing(model.stream_generate("instruction", {}, schema={})) as stream:
                        return [part async for part in stream]
            task = asyncio.create_task(consume())
            await asyncio.wait_for(waiting.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(body.closed)
        spans = self.spans()
        self.assertEqual(len(spans), 2)
        generation = next(span for span in spans if span.name == "deepseek.stream_generate")
        self.assertEqual(generation.attributes["langfuse.observation.output"], "partial")
        self.assertTrue(all(span.attributes["langfuse.observation.level"] == "WARNING" for span in spans))

    async def test_full_agent_trace_includes_tools_reviews_generations_and_revision(self):
        output_reviews = 0

        def respond(request):
            nonlocal output_reviews
            payload = json.loads(json.loads(request.content)["contents"][0]["parts"][0]["text"])
            if "stage" in payload:
                decision = review()
                if payload["stage"] == "output":
                    output_reviews += 1
                    if output_reviews == 1:
                        decision = review(decision="revise", constraints=["Be clearer"])
                raw = json.dumps(decision)
            elif not payload["observations"]:
                raw = json.dumps({"action": "tool_calls", "answer": None,
                                  "tool_calls": [{"name": "echo", "arguments": {"value": 7}}]})
            else:
                raw = json.dumps({"action": "final", "answer": "Reviewed answer", "tool_calls": []})
            return httpx.Response(200, json=content(raw))

        tools = ToolRegistry()
        tools.register(Tool(name="echo", description="Echo a number", parameters_model=Parameters,
                            result_model=Parameters, handler=lambda args: args), allowed_agents={"dialogue"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            model = GeminiClient(GeminiSettings("fake-key", "test-model"), http)
            agents = AgentPair(DialogueAgent(model, tools.for_agent("dialogue")), ReviewAgent(model))
            with tracing.observation("turn"):
                with tracing.trace_attributes(user_id="user-a", session_id="session-a", metadata={"requestId": "a"}):
                    result = await agents.respond({}, "Question")
        self.assertEqual(result.reply, "Reviewed answer")
        spans = self.spans()
        root = next(span for span in spans if span.name == "turn")
        by_id = {span.context.span_id: span for span in spans}
        self.assertEqual([span.name for span in spans].count("review.output"), 2)
        self.assertEqual([span.name for span in spans].count("gemini.generate"), 6)
        self.assertIn("dialogue.revise", [span.name for span in spans])
        tool = next(span for span in spans if span.name == "tool.echo")
        self.assertEqual(by_id[tool.parent.span_id].name, "dialogue.draft")
        self.assertEqual(json.loads(tool.attributes["langfuse.observation.output"])["data"], {"value": 7})
        for span in spans:
            self.assertEqual(span.context.trace_id, root.context.trace_id)
            self.assertEqual(span.attributes["user.id"], "user-a")
            self.assertEqual(span.attributes["session.id"], "session-a")
            self.assertEqual(span.attributes["langfuse.trace.metadata.requestId"], "a")
            self.assertGreaterEqual(span.end_time, span.start_time)
            if span.name.startswith("gemini."):
                self.assertEqual(span.attributes["langfuse.observation.model.name"], "test-model")
                self.assertIn(by_id[span.parent.span_id].name,
                              {"review.input", "review.output", "dialogue.draft", "dialogue.revise"})

    async def test_tool_result_failures_are_errors_even_without_an_exception(self):
        registry = ToolRegistry()
        registry.register(Tool(name="echo", description="Echo", parameters_model=Parameters,
                               result_model=Parameters, handler=lambda args: args), allowed_agents={"dialogue"})
        for name, arguments, agent in [("echo", {"value": 1}, "reviewer"),
                                       ("missing", {}, "dialogue"), ("echo", {}, "dialogue")]:
            result = await registry.execute(name, arguments, agent_name=agent)
            span = self.spans()[-1]
            self.assertFalse(result.success)
            self.assertEqual(span.attributes["langfuse.observation.level"], "ERROR")
            self.assertEqual(span.attributes["langfuse.observation.status_message"], result.error.code)
            self.assertEqual(span.status.status_code.name, "ERROR")

    async def test_concurrent_tasks_keep_distinct_trace_and_session_context(self):
        async def run(identity):
            with tracing.observation("turn"):
                with tracing.trace_attributes(user_id=identity, session_id=identity):
                    await asyncio.sleep(0)
                    with tracing.observation("child"):
                        await asyncio.sleep(0)

        await asyncio.gather(run("a"), run("b"))
        spans = self.spans()
        traces = {span.attributes["session.id"]: span.context.trace_id for span in spans}
        self.assertNotEqual(traces["a"], traces["b"])
        for span in spans:
            self.assertEqual(span.context.trace_id, traces[span.attributes["user.id"]])

    async def test_stream_is_open_until_consumed_and_records_complete_output(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text=sse("Hello ") + sse("world", stopped=True)),
        )) as http:
            model = GeminiClient(GeminiSettings("fake-key", "test-model"), http)
            async with aclosing(model.stream_generate("instruction", {}, schema={})) as stream:
                self.assertEqual(await anext(stream), "Hello ")
                self.assertFalse(self.spans())
                self.assertEqual([part async for part in stream], ["world"])
        span, = self.spans()
        self.assertEqual(span.name, "gemini.stream_generate")
        self.assertEqual(span.attributes["langfuse.observation.output"], "Hello world")

    async def test_cancelled_stream_ends_and_keeps_partial_output(self):
        waiting = asyncio.Event()

        class Body(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield sse("partial").encode()
                waiting.set()
                await asyncio.Event().wait()

        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=Body()),
        )) as http:
            model = GeminiClient(GeminiSettings("fake-key", "test-model"), http)

            async def consume():
                with tracing.observation("turn"):
                    async with aclosing(model.stream_generate("instruction", {}, schema={})) as stream:
                        return [part async for part in stream]

            task = asyncio.create_task(consume())
            await asyncio.wait_for(waiting.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        spans = self.spans()
        self.assertEqual(len(spans), 2)
        generation = next(span for span in spans if span.name == "gemini.stream_generate")
        self.assertEqual(generation.attributes["langfuse.observation.output"], "partial")
        self.assertTrue(all(span.attributes["langfuse.observation.level"] == "WARNING" for span in spans))

    async def test_decoder_failure_closes_stream_and_restores_parent_context(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text=sse('{"action":"final","action":"final"}')),
        )) as http:
            model = GeminiClient(GeminiSettings("fake-key", "test-model"), http)
            with tracing.observation("turn"):
                with self.assertRaises(AIProviderError):
                    await DialogueAgent(model).draft({}, "Question", {})
                with tracing.observation("sibling"):
                    pass
        spans = self.spans()
        root = next(span for span in spans if span.name == "turn")
        sibling = next(span for span in spans if span.name == "sibling")
        self.assertEqual(sibling.parent.span_id, root.context.span_id)
        self.assertEqual(len(spans), 4)


class TracingFailureTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(tracing, "_initialized", False))
        self.enterContext(patch.object(tracing, "_client", None))

    def test_missing_credentials_and_explicit_disable_do_not_initialize_sdk(self):
        for values in [{"LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": ""},
                       {"LANGFUSE_PUBLIC_KEY": "fake", "LANGFUSE_SECRET_KEY": "fake", "LANGFUSE_TRACING_ENABLED": "false"}]:
            tracing._initialized = False
            with patch.dict(os.environ, values), patch("langfuse.Langfuse") as constructor:
                with tracing.observation("disabled") as span:
                    span.update(output="answer")
                constructor.assert_not_called()

    def test_initialization_failure_is_logged_once_and_does_not_stop_work(self):
        with patch.dict(os.environ, {"LANGFUSE_PUBLIC_KEY": "fake", "LANGFUSE_SECRET_KEY": "fake",
                                     "LANGFUSE_TRACING_ENABLED": "true"}):
            with patch("langfuse.Langfuse", side_effect=RuntimeError("unavailable")) as constructor:
                with self.assertLogs(tracing.logger, level="WARNING"):
                    for _ in range(2):
                        with tracing.observation("work"):
                            pass
                constructor.assert_called_once()

    def test_update_and_exit_failures_preserve_original_business_error(self):
        span = Mock()
        span.update.side_effect = RuntimeError("update failed")
        manager = Mock()
        manager.__enter__ = Mock(return_value=span)
        manager.__exit__ = Mock(side_effect=RuntimeError("end failed"))
        tracing._client = Mock(start_as_current_observation=Mock(return_value=manager))
        tracing._initialized = True
        original = ValueError("business failure")
        with self.assertLogs(tracing.logger, level="WARNING"):
            with self.assertRaises(ValueError) as caught:
                with tracing.observation("work") as observation:
                    observation.update(output="answer")
                    raise original
        self.assertIs(caught.exception, original)
        manager.__exit__.assert_called_once()

    def test_start_failure_does_not_skip_business_work(self):
        tracing._client = Mock(start_as_current_observation=Mock(side_effect=RuntimeError("start failed")))
        tracing._initialized = True
        executed = []
        with self.assertLogs(tracing.logger, level="WARNING"):
            with tracing.observation("work"):
                executed.append(True)
        self.assertEqual(executed, [True])
