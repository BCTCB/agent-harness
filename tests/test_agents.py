"""Agent boundary tests with deterministic, network-free provider responses."""

import asyncio
import json
import subprocess
import sys
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError

from agent_harness import AINotConfigured, AIProviderError, AIUnavailable, open_agents
from agent_harness.providers.gemini import GeminiClient, GeminiSettings
from agent_harness.review.pipeline import AgentPair, reviewed_reply
from agent_harness.review.models import ReviewDecision
from agent_harness.review.reviewer import ReviewAgent


def decision(**changes):
    values = {
        "classification": "ok", "decision": "allow", "restricted": False,
        "escalation_recommended": False, "reason_codes": [], "constraints": [],
    }
    return ReviewDecision.model_validate({**values, **changes})


class AgentPipelineTests(unittest.IsolatedAsyncioTestCase):
    def agents(self, reviews, drafts=("Reviewed answer",)):
        dialogue = AsyncMock()
        dialogue.draft.side_effect = drafts
        reviewer = AsyncMock()
        reviewer.review.side_effect = reviews
        return AgentPair(dialogue, reviewer)

    async def test_normal_answer_requires_input_and_output_approval(self):
        agents = self.agents([decision(), decision()])
        result = await reviewed_reply(agents, {"account": {}}, "Service question")
        self.assertEqual(result.reply, "Reviewed answer")
        self.assertEqual(agents.reviewer.review.await_count, 2)
        self.assertEqual(agents.reviewer.review.await_args.kwargs["draft"], result.reply)
        self.assertFalse(hasattr(result.safety, "logged"))
        self.assertFalse(result.safety.restricted)
        self.assertEqual(result.reason_codes, [])

    async def test_blocked_input_skips_dialogue_and_returns_fixed_reply(self):
        agents = self.agents([decision(
            classification="blocked", decision="refuse", restricted=True,
            reason_codes=["policy_violation"], escalation_recommended=True,
        )])
        result = await reviewed_reply(agents, {}, "private user content")
        agents.dialogue.draft.assert_not_awaited()
        self.assertNotIn("private user content", result.reply)
        self.assertTrue(result.safety.escalation_recommended)
        self.assertEqual(result.safety.classification, "blocked")
        self.assertEqual(result.reason_codes, ["policy_violation"])

    async def test_unsafe_output_is_never_published(self):
        agents = self.agents([decision(), decision(
            classification="blocked", decision="refuse", restricted=True,
            reason_codes=["unsafe_output"],
        )], ["DO_NOT_PUBLISH"])
        result = await reviewed_reply(agents, {}, "Question")
        self.assertNotIn("DO_NOT_PUBLISH", result.reply)
        self.assertEqual(result.safety.classification, "blocked")

    async def test_revision_keeps_constraints_and_never_downgrades_assessment(self):
        revise = decision(classification="limited", decision="revise", restricted=True,
                          reason_codes=["invented_fact"], constraints=["Do not invent age"])
        agents = self.agents([decision(), revise, decision()], ["Invented age", "Corrected answer"])
        result = await reviewed_reply(agents, {}, "Question")
        self.assertEqual(result.reply, "Corrected answer")
        self.assertEqual(result.safety.classification, "limited")
        self.assertTrue(result.safety.restricted)
        args = agents.dialogue.draft.await_args
        self.assertEqual(args.kwargs["previous"], "Invented age")
        self.assertEqual(args.args[2]["reviews"][1]["constraints"], ["Do not invent age"])

    async def test_revision_is_bounded_and_falls_back(self):
        revise = decision(decision="revise", constraints=["Correct answer"])
        agents = self.agents([decision(), revise, revise], ["first draft", "second draft"])
        result = await reviewed_reply(agents, {}, "Question")
        self.assertNotIn("draft", result.reply)
        self.assertTrue(result.safety.restricted)
        self.assertEqual(agents.dialogue.draft.await_count, 2)

    async def test_input_refusal_skips_dialogue(self):
        for review in [decision(classification="blocked", decision="refuse", restricted=True, reason_codes=["outside_service"])]:
            agents = self.agents([review])
            result = await reviewed_reply(agents, {}, "Question")
            self.assertTrue(result.reply)
            agents.dialogue.draft.assert_not_awaited()

    async def test_review_failure_propagates_without_publishing_draft(self):
        agents = self.agents([decision(), AIProviderError()], ["DO_NOT_PUBLISH"])
        with self.assertRaises(AIProviderError):
            await reviewed_reply(agents, {}, "Question")

    async def test_review_schema_rejects_invalid_or_inconsistent_decisions(self):
        provider = AsyncMock()
        reviewer = ReviewAgent(provider)
        for raw in ["not JSON", "{}", decision().model_dump_json().replace('"allow"', '"revise"')]:
            provider.generate.return_value = raw
            with self.assertRaises(AIProviderError):
                await reviewer.review({}, "Question")
        with self.assertRaises(ValidationError):
            decision(decision="refuse", restricted=False, reason_codes=["rule"])
        with self.assertRaises(ValidationError):
            decision(logged=True)


class GeminiTransportTests(unittest.IsolatedAsyncioTestCase):
    async def client(self, handler, settings=None):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)
        return GeminiClient(settings or GeminiSettings("test-secret", "test-model"), client)

    async def test_blank_configuration_does_not_call_network(self):
        def unexpected(request):
            self.fail("Network must not be called without configuration")
        provider = await self.client(unexpected, GeminiSettings("", ""))
        with self.assertRaises(AINotConfigured):
            await provider.generate("instruction", {})

    async def test_system_instruction_and_structured_review_are_separate_from_user_data(self):
        def handler(request):
            body = json.loads(request.content)
            self.assertEqual(request.headers["x-goog-api-key"], "test-secret")
            self.assertNotIn("test-secret", str(request.url))
            self.assertEqual(body["systemInstruction"]["parts"][0]["text"], "instruction")
            self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
            self.assertIn("responseJsonSchema", body["generationConfig"])
            self.assertEqual(json.loads(body["contents"][0]["parts"][0]["text"]), {"message": "data"})
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [
                {"text": "hidden reasoning", "thought": True}, {"text": "result"},
            ]}}]})
        provider = await self.client(handler)
        self.assertEqual(await provider.generate("instruction", {"message": "data"}, schema={"type": "object"}), "result")

    async def test_status_codes_and_timeouts_are_sanitized(self):
        for status, expected in [(400, AIProviderError), (429, AIUnavailable), (503, AIUnavailable), (403, AIUnavailable)]:
            provider = await self.client(lambda request: httpx.Response(status, text="secret provider detail"))
            with self.assertRaises(expected) as caught:
                await provider.generate("instruction", {})
            self.assertNotIn("secret", str(caught.exception))
        def timeout(request):
            raise httpx.ReadTimeout("secret provider detail")
        provider = await self.client(timeout)
        with self.assertRaises(AIUnavailable):
            await provider.generate("instruction", {})

    async def test_blocked_truncated_empty_or_malformed_responses_fail_closed(self):
        bodies = [{}, [], {"promptFeedback": {"blockReason": "SAFETY"}},
                  {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "partial"}]}}]},
                  {"candidates": [{"finishReason": "STOP", "content": {"parts": []}}]}]
        for body in bodies:
            provider = await self.client(lambda request: httpx.Response(200, json=body))
            with self.assertRaises(AIProviderError):
                await provider.generate("instruction", {})


class PublicRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_runtime_completes_reviews_and_closes_provider(self):
        requests = []

        def handler(request):
            body = json.loads(request.content)
            payload = json.loads(body["contents"][0]["parts"][0]["text"])
            requests.append(payload)
            text = decision().model_dump_json() if "stage" in payload else json.dumps({
                "action": "final", "answer": "Reviewed answer", "tool_calls": [],
            })
            return httpx.Response(200, json={"candidates": [{
                "finishReason": "STOP", "content": {"parts": [{"text": text}]},
            }]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)
        with patch("agent_harness.review.runtime.httpx.AsyncClient", return_value=client):
            async with open_agents(GeminiSettings("test-secret", "test-model")) as agents:
                result = await agents.respond({"account": {}}, "Service question")
                self.assertEqual(result.reply, "Reviewed answer")
                self.assertEqual(result.safety.classification, "ok")
                self.assertNotIn("logged", result.safety.model_dump())
                self.assertFalse(client.is_closed)
        self.assertTrue(client.is_closed)
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[0]["stage"], "input")
        self.assertEqual(requests[2]["stage"], "output")
        self.assertEqual(requests[2]["draft"], result.reply)

    async def test_public_runtime_rejects_missing_configuration_before_provider_call(self):
        async with open_agents(GeminiSettings("", "")) as agents:
            with self.assertRaises(AINotConfigured):
                await agents.respond({}, "Question")

    async def test_complete_workflow_deadline_cancels_provider_and_reports_unavailable(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def slow_review(*args, **kwargs):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        agents = AgentPair(AsyncMock(), AsyncMock())
        agents.reviewer.review.side_effect = slow_review
        real_wait_for = asyncio.wait_for
        deadlines = []

        async def short_deadline(awaitable, *, timeout):
            deadlines.append(timeout)
            return await real_wait_for(awaitable, timeout=0.01)

        with patch("agent_harness.review.pipeline.asyncio.wait_for", side_effect=short_deadline):
            with self.assertRaises(AIUnavailable):
                await agents.respond({}, "Question")
        self.assertEqual(deadlines, [120])
        self.assertTrue(started.is_set())
        self.assertTrue(cancelled.is_set())
        agents.dialogue.draft.assert_not_awaited()

    def test_installed_package_imports_without_backend_or_framework_dependencies(self):
        script = """
import sys
class RejectBackendImports:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'app', 'fastapi', 'psycopg', 'psycopg_pool'}:
            raise ImportError('Backend dependency requested: ' + fullname)
sys.meta_path.insert(0, RejectBackendImports())
from agent_harness import AgentPair, AgentReply, ReviewDecision, open_agents
"""
        result = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
