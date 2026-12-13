"""Real in-memory SDK export: privacy defaults, opt-in, hierarchy and usage."""

import asyncio
from contextlib import aclosing
import json
import os
from unittest.mock import AsyncMock, Mock, patch
import unittest
from uuid import uuid4

import httpx
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_harness import AgentPair, DialogueAgent, ReviewAgent
from agent_harness import observability as tracing
from agent_harness.conversation import ConversationRuntime, EventEmitter, RuntimeServices
from agent_harness.providers.deepseek import DeepSeekClient, DeepSeekSettings
from agent_harness.providers.gemini import GeminiClient, GeminiSettings
from test_conversation_agents import resolved, team


SECRET = "PRIVATE_SDK_CREDENTIAL_7428"


class PrivacyTraceTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.exporter = InMemorySpanExporter()
        cls.provider = TracerProvider()
        with patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "true", "LANGFUSE_SAMPLE_RATE": "1",
                                     "LANGFUSE_MEDIA_UPLOAD_ENABLED": "false"}):
            cls.client = Langfuse(public_key="pk-lf-test-"+uuid4().hex, secret_key="sk-lf-test",
                                 tracer_provider=cls.provider, span_exporter=cls.exporter)

    @classmethod
    def tearDownClass(cls):
        cls.client.shutdown()
        cls.provider.shutdown()

    def setUp(self):
        self.client.flush()
        self.exporter.clear()
        for patcher in (patch.object(tracing, "_client", self.client), patch.object(tracing, "_initialized", True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        scope = tracing.capture_content(False)
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)

    def spans(self):
        self.client.flush()
        return self.exporter.get_finished_spans()

    async def test_both_provider_paths_default_to_metadata_and_keep_call_parent_correlation(self):
        for provider in ("gemini", "deepseek"):
            self.exporter.clear()
            events, requests = [], []
            def handle(request):
                body = json.loads(request.content)
                data = json.loads(body["contents"][0]["parts"][0]["text"] if provider == "gemini" else body["messages"][1]["content"])
                requests.append(data)
                if data["agent_id"] == "peer":
                    action = {"action":"reply", "content":"PRIVATE_PEER_REPLY"}
                elif not data.get("delegation_results"):
                    action = {"action":"delegate", "recipient":"peer", "content":"PRIVATE_DELEGATE_TASK"}
                else:
                    action = {"action":"reply", "content":"VISIBLE_FINAL"}
                raw = json.dumps(action)
                return httpx.Response(200, json={"candidates":[{"finishReason":"STOP","content":{"parts":[{"thought":True,"text":"PRIVATE_THOUGHT"},{"text":raw}]}}]}
                    if provider == "gemini" else {"choices":[{"finish_reason":"stop","message":{"content":raw,"reasoning_content":"PRIVATE_THOUGHT"}}]})
            spec = team(resolved("lead", recipients=("peer",), prompt="PRIVATE_PROMPT"), resolved("peer", prompt="PRIVATE_PEER_PROMPT"))
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
                model = GeminiClient(GeminiSettings(SECRET, "test-model"), http) if provider == "gemini" else DeepSeekClient(DeepSeekSettings(SECRET,"test-model"),http)
                async with ConversationRuntime(RuntimeServices({"default":model}), events=EventEmitter([events.append])) as runtime:
                    session = await runtime.create_session(spec)
                    result = await runtime.respond(session.session_id, "PRIVATE_USER_TASK")
            self.assertEqual((result.reply, result.model_calls), ("VISIBLE_FINAL",3))
            spans = self.spans()
            by_id = {span.context.span_id:span for span in spans}
            root = next(span for span in spans if span.name == "conversation.turn")
            generations = [span for span in spans if span.name == provider+".generate"]
            self.assertEqual(len(generations), 3)
            for span in generations:
                self.assertEqual(by_id[span.parent.span_id].name, "conversation.agent")
                self.assertEqual(span.context.trace_id, root.context.trace_id)
                self.assertEqual(span.attributes["session.id"], session.session_id)
                self.assertNotIn("langfuse.observation.input", span.attributes)
                self.assertNotIn("langfuse.observation.output", span.attributes)
            raw = str([dict(span.attributes) for span in spans])
            for private in ("PRIVATE_PROMPT","PRIVATE_PEER_PROMPT","PRIVATE_USER_TASK","PRIVATE_DELEGATE_TASK","PRIVATE_PEER_REPLY","PRIVATE_THOUGHT","VISIBLE_FINAL",SECRET):
                self.assertNotIn(private, raw)

    async def test_actual_reported_usage_is_per_call_and_missing_or_invalid_fields_are_not_estimated(self):
        for provider in ("gemini", "deepseek"):
            events, count = [], [0]
            def handle(request):
                count[0] += 1
                raw = '{"action":"reply","content":"Final"}'
                valid = count[0] == 1
                usage = ({"promptTokenCount":10,"candidatesTokenCount":4,"totalTokenCount":14} if valid else
                         {"promptTokenCount":True,"candidatesTokenCount":-1}) if provider=="gemini" else (
                         {"prompt_tokens":10,"completion_tokens":4,"total_tokens":14} if valid else
                         {"prompt_tokens":True,"completion_tokens":-1})
                return httpx.Response(200,json={"usageMetadata":usage,"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":raw}]}}]}
                    if provider=="gemini" else {"usage":usage,"choices":[{"finish_reason":"stop","message":{"content":raw}}]})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
                model = GeminiClient(GeminiSettings(SECRET,"test-model"),http) if provider=="gemini" else DeepSeekClient(DeepSeekSettings(SECRET,"test-model"),http)
                async with ConversationRuntime(RuntimeServices({"default":model}), events=EventEmitter([events.append])) as runtime:
                    session = await runtime.create_session(team())
                    await runtime.respond(session.session_id,"One")
                    await runtime.respond(session.session_id,"Two")
            replies = [event for event in events if event.kind=="agent_replied"]
            self.assertEqual(replies[0].usage.model_dump(), {"input_tokens":10,"output_tokens":4,"total_tokens":14})
            self.assertIsNone(replies[1].usage)
            generations = [span for span in self.spans() if span.name==provider+".generate"]
            self.assertTrue(any("14" in str(span.attributes) for span in generations))

    async def test_usage_only_stream_frames_record_counters_and_never_reasoning(self):
        for provider in ("gemini", "deepseek"):
            body = ([{"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":"partial"}]}}]},
                     {"usageMetadata":{"promptTokenCount":0,"candidatesTokenCount":2,"totalTokenCount":2}}]
                    if provider=="gemini" else [{"choices":[{"finish_reason":"stop","delta":{"content":'{"action":"reply","content":"x"}'}}]},
                                              {"choices":[],"usage":{"prompt_tokens":0,"completion_tokens":2,"total_tokens":2}}])
            text = "".join("data: "+json.dumps(item)+"\n\n" for item in body)+"data: [DONE]\n\n"
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request:httpx.Response(200,text=text))) as http:
                model = GeminiClient(GeminiSettings(SECRET,"test-model"),http) if provider=="gemini" else DeepSeekClient(DeepSeekSettings(SECRET,"test-model"),http)
                with tracing.capture_model_usage() as usage:
                    async with aclosing(model.stream_generate("PRIVATE_PROMPT",{"task":"PRIVATE_TASK"},schema={})) as stream:
                        parts = [part async for part in stream]
                self.assertTrue(parts)
                self.assertEqual(usage.usage,{"input_tokens":0,"output_tokens":2,"total_tokens":2})

    async def test_explicit_content_opt_in_preserves_business_text_but_removes_secrets_and_reasoning(self):
        payload = {"task":"PRIVATE_TASK","api_key":SECRET,"nested":{"authorization":"Bearer "+SECRET,
                    "password":"PASSWORD_ONLY","reasoning_content":"PRIVATE_THOUGHT"}}
        with patch.dict(os.environ,{"GEMINI_API_KEY":SECRET}), tracing.capture_content(True):
            with tracing.observation("opt-in",input=payload) as span:
                span.update(output=json.dumps({"content":"VISIBLE_TEXT","api_key":SECRET,"reasoning_content":"PRIVATE_THOUGHT"}))
        attributes = self.spans()[-1].attributes
        self.assertIn("PRIVATE_TASK",str(attributes))
        self.assertIn("VISIBLE_TEXT",str(attributes))
        for secret in (SECRET,"PASSWORD_ONLY","PRIVATE_THOUGHT"):
            self.assertNotIn(secret,str(attributes))

    async def test_capture_decision_is_fixed_per_span_and_task_local(self):
        async def run(name, enabled):
            with tracing.capture_content(enabled):
                with tracing.observation(name,input="PRIVATE_"+name) as span:
                    await asyncio.sleep(0)
                    with tracing.capture_content(not enabled):
                        span.update(output="OUTPUT_"+name)
        await asyncio.gather(run("enabled",True),run("disabled",False))
        spans = {span.name:span for span in self.spans()}
        self.assertIn("PRIVATE_enabled",str(spans["enabled"].attributes))
        self.assertIn("OUTPUT_enabled",str(spans["enabled"].attributes))
        self.assertNotIn("PRIVATE_disabled",str(spans["disabled"].attributes))
        self.assertNotIn("OUTPUT_disabled",str(spans["disabled"].attributes))

    async def test_default_filter_applies_to_propagation_updates_and_nested_metadata(self):
        with tracing.trace_attributes(user_id="identity",session_id="session",metadata={"requestId":"r1","prompt":"PRIVATE_PROMPT"}):
            with tracing.observation("filtered",input="PRIVATE_INPUT",metadata={"task":"PRIVATE_TASK","agent_id":"lead",
                "source":{"definition_path":"/safe/team.json","task":"PRIVATE_TASK"},
                "usage":{"total_tokens":7,"prompt":"PRIVATE_PROMPT"}},
                model_parameters={"temperature":0.2,"thinking":{"type":"disabled","prompt":"PRIVATE_PROMPT"}}) as span:
                span.update(output="PRIVATE_OUTPUT",status_message="Bearer PRIVATE_RESPONSE")
        attributes = self.spans()[-1].attributes
        self.assertEqual(attributes["session.id"],"session")
        self.assertEqual(attributes["langfuse.trace.metadata.requestId"],"r1")
        self.assertIn("/safe/team.json",str(attributes))
        for private in ("PRIVATE_PROMPT","PRIVATE_TASK","PRIVATE_INPUT","PRIVATE_OUTPUT","PRIVATE_RESPONSE"):
            self.assertNotIn(private,str(attributes))

    async def test_parallel_conversation_spans_do_not_share_session_or_call_context(self):
        model = Mock()
        async def generate(*args,**kwargs):
            await asyncio.sleep(0)
            return '{"action":"reply","content":"Final"}'
        model.generate = generate
        events=[]
        async with ConversationRuntime(RuntimeServices({"default":model}),events=EventEmitter([events.append])) as runtime:
            first,second=await asyncio.gather(runtime.create_session(team()),runtime.create_session(team()))
            await asyncio.gather(runtime.respond(first.session_id,"A"),runtime.respond(second.session_id,"B"))
        roots=[span for span in self.spans() if span.name=="conversation.turn"]
        calls=[span for span in self.spans() if span.name=="conversation.agent"]
        identities={span.attributes["session.id"]:span.context.trace_id for span in roots}
        self.assertNotEqual(identities[first.session_id],identities[second.session_id])
        for span in calls:
            self.assertEqual(span.context.trace_id,identities[span.attributes["session.id"]])

    async def test_legacy_review_gate_still_withholds_unapproved_draft_with_metadata_default(self):
        model=Mock()
        async def generate(_,data,**kwargs):
            if "stage" in data:
                allowed = data["stage"] == "input"
                return json.dumps({"classification":"ok" if allowed else "blocked", "decision":"allow" if allowed else "refuse",
                    "restricted":not allowed,"reason_codes":[] if allowed else ["test_refusal"],"constraints":[]})
            return json.dumps({"action":"final","answer":"UNAPPROVED_DRAFT","tool_calls":[]})
        model.generate=generate
        result=await AgentPair(DialogueAgent(model),ReviewAgent(model)).respond({},"PRIVATE_USER_TASK")
        self.assertNotIn("UNAPPROVED_DRAFT",result.reply)
        names={span.name for span in self.spans()}
        self.assertTrue({"review.input","review.output","dialogue.draft"}.issubset(names))
        self.assertNotIn("UNAPPROVED_DRAFT",str([dict(span.attributes) for span in self.spans()]))


class PrivacyFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_environment_opt_in_is_separate_from_enabling_langfuse(self):
        span = Mock()
        manager = Mock()
        manager.__enter__ = Mock(return_value=span)
        manager.__exit__ = Mock(return_value=False)
        client = Mock(start_as_current_observation=Mock(return_value=manager))
        for enabled in (False, True):
            client.reset_mock()
            span.reset_mock()
            environment = {"LANGFUSE_TRACING_ENABLED": "true"}
            if enabled:
                environment["AGENT_HARNESS_CAPTURE_CONTENT"] = "true"
            with patch.dict(os.environ, environment, clear=True), patch.object(tracing, "_client", client), patch.object(tracing, "_initialized", True):
                with tracing.observation("environment", input="PRIVATE_TASK") as observation:
                    observation.update(output="PRIVATE_REPLY")
            self.assertEqual("input" in client.start_as_current_observation.call_args.kwargs, enabled)
            self.assertEqual("output" in span.update.call_args.kwargs, enabled)

    async def test_sdk_start_update_exit_and_cancel_failures_do_not_change_business_reply(self):
        for failure in ("start","enter","update","exit","cancel"):
            span=Mock()
            manager=Mock()
            manager.__enter__=Mock(return_value=span)
            manager.__exit__=Mock(return_value=False)
            client=Mock(start_as_current_observation=Mock(return_value=manager))
            if failure=="start": client.start_as_current_observation.side_effect=RuntimeError(SECRET)
            if failure=="enter": manager.__enter__.side_effect=RuntimeError(SECRET)
            if failure=="update": span.update.side_effect=RuntimeError(SECRET)
            if failure=="exit": manager.__exit__.side_effect=RuntimeError(SECRET)
            if failure=="cancel": client.start_as_current_observation.side_effect=asyncio.CancelledError(SECRET)
            model=Mock(generate=AsyncMock(return_value='{"action":"reply","content":"Final"}'))
            with self.subTest(failure=failure), patch.object(tracing,"_client",client), patch.object(tracing,"_initialized",True):
                with self.assertLogs(tracing.logger,level="WARNING") as logs:
                    async with ConversationRuntime(RuntimeServices({"default":model})) as runtime:
                        session=await runtime.create_session(team())
                        result=await runtime.respond(session.session_id,"Task")
                self.assertEqual((result.status,result.reply),("completed","Final"))
                self.assertNotIn(SECRET," ".join(logs.output))

    async def test_initialization_shutdown_and_propagation_errors_are_logged_without_exception_text(self):
        with patch.object(tracing,"_initialized",False), patch.object(tracing,"_client",None), patch.dict(os.environ,
            {"LANGFUSE_TRACING_ENABLED":"true","LANGFUSE_PUBLIC_KEY":"public","LANGFUSE_SECRET_KEY":SECRET}):
            with patch("langfuse.Langfuse",side_effect=RuntimeError(SECRET)), self.assertLogs(tracing.logger,level="WARNING") as logs:
                self.assertIsNone(tracing.initialize_observability())
            self.assertNotIn(SECRET," ".join(logs.output))
        client=Mock(shutdown=Mock(side_effect=RuntimeError(SECRET)))
        with patch.object(tracing,"_initialized",True), patch.object(tracing,"_client",client), self.assertLogs(tracing.logger,level="WARNING") as logs:
            with patch("langfuse.propagate_attributes",side_effect=RuntimeError(SECRET)):
                with tracing.trace_attributes(session_id="session"):
                    pass
            tracing.shutdown_observability()
        self.assertNotIn(SECRET," ".join(logs.output))

    async def test_usage_contexts_are_isolated_merge_only_reported_fields_and_never_estimate_totals(self):
        async def one(number):
            with tracing.capture_model_usage() as capture:
                tracing.record_model_usage(input_tokens=number,output_tokens=True,total_tokens=-1)
                await asyncio.sleep(0)
                tracing.record_model_usage(output_tokens=2)
            return capture.usage
        self.assertEqual(await asyncio.gather(one(3),one(9)),
                         [{"input_tokens":3,"output_tokens":2},{"input_tokens":9,"output_tokens":2}])
        with tracing.capture_model_usage() as capture:
            tracing.record_model_usage(input_tokens="7",output_tokens=False,total_tokens=float("nan"))
        self.assertIsNone(capture.usage)
