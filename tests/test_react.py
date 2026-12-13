"""Deterministic ReAct decisions, execution boundaries, and runtime integration."""

import asyncio
import json
import threading
import time
import unittest
from harness_fixtures import record_answer_types, record_config
from unittest.mock import AsyncMock, Mock, patch

import httpx
from pydantic import ValidationError

from agent_harness import (
    AIProviderError, AgentPair, ReActLimitExceeded, ReActLimits, ReActLoop,
    ReActTimedOut, Tool, ToolModel, ToolRegistry, open_agents,
)
from agent_harness.review.dialogue import DialogueAgent
from agent_harness.providers.gemini import GeminiSettings
from agent_harness.review.models import ReviewDecision


class Parameters(ToolModel):
    value: int


class Output(ToolModel):
    doubled: int


def final(answer="Reviewed answer"):
    return json.dumps({"action": "final", "answer": answer, "tool_calls": []})


def calls(*items):
    return json.dumps({
        "action": "tool_calls", "answer": None,
        "tool_calls": [{"name": name, "arguments": arguments} for name, arguments in items],
    })


def review(**changes):
    return ReviewDecision(
        **{
            "classification": "ok", "decision": "allow", "restricted": False,
            "escalation_recommended": False, "reason_codes": [], "constraints": [],
            **changes,
        },
    )


class _LoopFixture:
    def setup_loop(self, responses=(), *, handler=None, limits=None):
        self.handler = handler or Mock(side_effect=lambda parameters: Output(doubled=parameters.value * 2))
        self.registry = ToolRegistry()
        self.registry.register(Tool(
            name="double", description="Double a supplied integer.",
            parameters_model=Parameters, result_model=Output, handler=self.handler,
        ), allowed_agents={"dialogue"})
        self.model = AsyncMock()
        self.model.generate.side_effect = responses
        return ReActLoop(self.model, self.registry.for_agent("dialogue"), limits, answer_types=record_answer_types())


class ReActTests(_LoopFixture, unittest.IsolatedAsyncioTestCase):
    async def test_final_answer_needs_no_tools(self):
        loop = self.setup_loop([final("  Answer  ")])
        self.assertEqual(await loop.run("instruction", {"message": "Question"}), "Answer")
        self.handler.assert_not_called()
        self.assertEqual(self.model.generate.await_count, 1)
        payload = self.model.generate.await_args.args[1]
        self.assertEqual(payload["tools"][0]["name"], "double")
        self.assertEqual(payload["request"], {"message": "Question"})
        self.assertEqual(payload["observations"], [])

    async def test_records_hint_on_tool_step_does_not_select_the_final_reply_mode(self):
        from agent_harness.react import current_tool_evidence, react_turn

        tool_step = json.loads(calls(("double", {"value": 3})))
        tool_step["answer_kind"] = "records"
        loop = self.setup_loop([json.dumps(tool_step), final("Six")])
        with react_turn():
            self.assertEqual(await loop.run("instruction", {}), "Six")
            self.assertEqual(current_tool_evidence()["answerKind"], "general")
        self.handler.assert_called_once()
        observed = self.model.generate.await_args.args[1]["observations"]
        self.assertEqual(observed[0]["result"]["data"], {"doubled": 6})

    async def test_records_hint_on_tool_step_does_not_bypass_tool_authorization(self):
        tool_step = json.loads(calls(("private", {"value": 1})))
        tool_step["answer_kind"] = "records"
        loop = self.setup_loop([json.dumps(tool_step), final("Unavailable")])
        forbidden = Mock()
        self.registry.register(Tool(name="private", description="Private", parameters_model=Parameters,
                                    result_model=Output, handler=forbidden), allowed_agents={"reviewer"})
        self.assertEqual(await loop.run("instruction", {}), "Unavailable")
        forbidden.assert_not_called()
        observed = self.model.generate.await_args.args[1]["observations"]
        self.assertEqual(observed[0]["result"]["error"]["code"], "permission_denied")

    async def test_records_final_can_leave_prose_to_the_host_renderer(self):
        from agent_harness.react import current_tool_evidence, react_turn

        for answer in (None, "", " "):
            loop = self.setup_loop([calls(("double", {"value": 3})), json.dumps({
                "action": "final", "answer_kind": "records", "answer": answer, "tool_calls": [],
            })])
            with react_turn():
                self.assertEqual(await loop.run("instruction", {}), "")
                self.assertEqual(current_tool_evidence()["answerKind"], "records")
                self.assertEqual(len(current_tool_evidence()["toolObservations"]), 1)

    async def test_multiple_calls_feed_results_then_allow_dependent_step(self):
        loop = self.setup_loop([
            calls(("double", {"value": 2}), ("double", {"value": 3})),
            calls(("double", {"value": 4})), final("Eight"),
        ])
        self.assertEqual(await loop.run("instruction", {}), "Eight")
        payloads = [call.args[1] for call in self.model.generate.await_args_list]
        self.assertEqual(payloads[0]["observations"], [])
        observations = payloads[1]["observations"]
        self.assertEqual([item["call_id"] for item in observations], [1, 2])
        self.assertEqual([item["result"]["data"]["doubled"] for item in observations], [4, 6])
        self.assertEqual(payloads[2]["observations"][2]["result"]["data"], {"doubled": 8})
        self.assertEqual([item["remainingToolCalls"] for item in payloads], [8, 6, 5])

    async def test_invalid_arguments_return_observation_and_can_be_corrected(self):
        loop = self.setup_loop([
            calls(("double", {"value": "2"})), calls(("double", {"value": 2})), final(),
        ])
        await loop.run("instruction", {})
        self.handler.assert_called_once()
        observation = self.model.generate.await_args_list[1].args[1]["observations"][0]
        self.assertEqual(observation["result"]["error"]["code"], "invalid_arguments")
        self.assertIsNone(observation["result"]["data"])

    async def test_unknown_and_forbidden_tools_cannot_execute_or_leak_metadata(self):
        loop = self.setup_loop([
            calls(("missing", {}), ("private", {"value": 2})), final(),
        ])
        forbidden = Mock()
        self.registry.register(Tool(
            name="private", description="PRIVATE_DESCRIPTION",
            parameters_model=Parameters, result_model=Output, handler=forbidden,
        ), allowed_agents={"reviewer"})
        await loop.run("instruction", {})
        payload = self.model.generate.await_args.args[1]
        self.assertNotIn("PRIVATE_DESCRIPTION", json.dumps(payload))
        errors = [item["result"]["error"]["code"] for item in payload["observations"]]
        self.assertEqual(errors, ["tool_not_found", "permission_denied"])
        self.assertEqual(payload["remainingToolCalls"], 6)
        self.handler.assert_not_called()
        forbidden.assert_not_called()

    async def test_handler_and_result_errors_are_fed_back_without_exception_details(self):
        for outcome, code in [(RuntimeError("PRIVATE_EXCEPTION"), "execution_failed"),
                              ({"doubled": "PRIVATE_OUTPUT"}, "invalid_result")]:
            handler = Mock(side_effect=outcome) if isinstance(outcome, Exception) else Mock(return_value=outcome)
            loop = self.setup_loop([calls(("double", {"value": 2})), final()], handler=handler)
            await loop.run("instruction", {})
            payload = self.model.generate.await_args.args[1]
            self.assertEqual(payload["observations"][0]["result"]["error"]["code"], code)
            self.assertNotIn("PRIVATE_", json.dumps(payload))

    async def test_exact_budget_still_permits_final_answer(self):
        loop = self.setup_loop([calls(("double", {"value": 1})), final()], limits=ReActLimits(max_tool_calls=1))
        await loop.run("instruction", {})
        payload = self.model.generate.await_args.args[1]
        self.assertEqual(payload["remainingToolCalls"], 0)
        self.assertEqual(payload["tools"], [])

    async def test_oversized_batch_is_rejected_before_any_execution(self):
        loop = self.setup_loop([
            calls(("double", {"value": 1}), ("double", {"value": 2})),
        ], limits=ReActLimits(max_tool_calls=1))
        with self.assertRaises(ReActLimitExceeded):
            await loop.run("instruction", {})
        self.handler.assert_not_called()

    async def test_repeated_failures_terminate_at_budget(self):
        loop = self.setup_loop(
            [calls(("double", {"value": "wrong"}))] * 3,
            limits=ReActLimits(max_tool_calls=2),
        )
        with self.assertRaises(ReActLimitExceeded):
            await loop.run("instruction", {})
        self.assertEqual(self.model.generate.await_count, 3)
        self.handler.assert_not_called()

    async def test_zero_budget_disables_calls(self):
        loop = self.setup_loop([calls(("double", {"value": 1}))], limits=ReActLimits(max_tool_calls=0))
        with self.assertRaises(ReActLimitExceeded):
            await loop.run("instruction", {})
        self.assertEqual(self.model.generate.await_args.args[1]["tools"], [])
        self.handler.assert_not_called()

    async def test_malformed_decisions_fail_closed_before_execution(self):
        malformed = [
            "not JSON", "{}", final(" "), final().replace('"tool_calls": []', '"tool_calls": [], "agent_name": "reviewer"'),
            calls(), calls(("double", [])), calls(("double", {"value": float("nan")})),
            json.dumps({"action": "final", "answer": "answer", "tool_calls": [{"name": "double", "arguments": {"value": 1}}]}),
            json.dumps({"action": "tool_calls", "answer": "premature answer", "tool_calls": [{"name": "double", "arguments": {"value": 1}}]}),
            json.dumps({"action": "tool_calls", "answer_kind": "records", "answer": "premature answer",
                        "tool_calls": [{"name": "double", "arguments": {"value": 1}}]}),
            json.dumps({"action": "tool_calls", "answer_kind": "unknown", "answer": None,
                        "tool_calls": [{"name": "double", "arguments": {"value": 1}}]}),
        ]
        for raw in malformed:
            with self.subTest(raw=raw):
                loop = self.setup_loop([raw])
                with self.assertRaises(AIProviderError):
                    await loop.run("instruction", {})
                self.handler.assert_not_called()

    async def test_provider_failure_propagates_without_tool_execution(self):
        loop = self.setup_loop([AIProviderError()])
        with self.assertRaises(AIProviderError):
            await loop.run("instruction", {})
        self.handler.assert_not_called()

    async def test_overall_timeout_cancels_stalled_model(self):
        loop = self.setup_loop(limits=ReActLimits(timeout_seconds=0.02))
        cancelled = asyncio.Event()

        async def stalled(*args, **kwargs):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        self.model.generate.side_effect = stalled
        with self.assertRaises(ReActTimedOut):
            await loop.run("instruction", {})
        self.assertTrue(cancelled.is_set())
        self.handler.assert_not_called()

    async def test_late_provider_response_cannot_publish_or_start_tools(self):
        for response in [final("Too late"), calls(("double", {"value": 1}))]:
            loop = self.setup_loop(limits=ReActLimits(timeout_seconds=0.01))

            async def late(*args, **kwargs):
                # Simulate provider code delaying the event loop's timeout callback.
                time.sleep(0.02)
                return response

            self.model.generate.side_effect = late
            with self.assertRaises(ReActTimedOut):
                await loop.run("instruction", {})
            self.handler.assert_not_called()

    async def test_tool_timeout_cancels_async_handler_and_stops_loop(self):
        cancelled = asyncio.Event()

        async def stalled(parameters):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        loop = self.setup_loop([calls(("double", {"value": 1})), final()], handler=stalled,
                               limits=ReActLimits(tool_timeout_seconds=0.02))
        with self.assertRaises(ReActTimedOut):
            await loop.run("instruction", {})
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.model.generate.await_count, 1)

    async def test_sync_handler_cannot_block_timeout_or_trigger_retry(self):
        release = threading.Event()
        started = threading.Event()

        def blocked(parameters):
            started.set()
            release.wait(timeout=2)
            return Output(doubled=2)

        loop = self.setup_loop([calls(("double", {"value": 1})), final()], handler=blocked,
                               limits=ReActLimits(tool_timeout_seconds=0.02))
        try:
            with self.assertRaises(ReActTimedOut):
                await loop.run("instruction", {})
            self.assertTrue(started.is_set())
            self.assertFalse(release.is_set())
            self.assertEqual(self.model.generate.await_count, 1)
        finally:
            release.set()

    async def test_external_cancellation_propagates_to_handler(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def stalled(parameters):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        loop = self.setup_loop([calls(("double", {"value": 1}))], handler=stalled)
        task = asyncio.create_task(loop.run("instruction", {}))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cancelled.is_set())

    def test_invalid_limits_are_rejected(self):
        for values in [
            {"max_tool_calls": -1}, {"max_tool_calls": 33}, {"max_tool_calls": True},
            {"max_tool_calls": "2"}, {"timeout_seconds": 0}, {"timeout_seconds": float("inf")},
            {"tool_timeout_seconds": -1}, {"tool_timeout_seconds": float("nan")}, {"unknown": 1},
        ]:
            with self.subTest(values=values), self.assertRaises(ValidationError):
                ReActLimits(**values)


class ReActPipelineTests(_LoopFixture, unittest.IsolatedAsyncioTestCase):
    def agents(self, responses, reviews, *, limits=None):
        self.setup_loop(responses, limits=limits)
        dialogue = DialogueAgent(self.model, self.registry.for_agent("dialogue"), limits, config=record_config())
        reviewer = AsyncMock()
        reviewer.review.side_effect = reviews
        return AgentPair(dialogue, reviewer, config=record_config())

    async def test_null_records_prose_is_rendered_from_tools_before_review(self):
        from agent_harness.react import current_tool_evidence

        for prose in (None, ""):
            agents = self.agents([calls(("double", {"value": 3})), json.dumps({
                "action": "final", "answer_kind": "records", "answer": prose, "tool_calls": [],
            })], [review(), review()])
            def render(draft):
                evidence = current_tool_evidence()
                self.assertEqual(evidence["answerKind"], "records")
                self.assertEqual(draft, "")
                value = evidence["toolObservations"][0]["result"]["data"]["doubled"]
                return f"Saved record: {value}."
            result = await agents.respond({}, "My records", draft_processor=render)
            self.assertEqual(result.reply, "Saved record: 6.")
            self.assertEqual(agents.reviewer.review.await_args.kwargs["draft"], "Saved record: 6.")

    async def test_null_records_prose_requires_a_nonempty_host_rendered_reply(self):
        rendered = json.dumps({"action": "final", "answer_kind": "records", "answer": None, "tool_calls": []})
        for processor in (None, lambda draft: ""):
            agents = self.agents([rendered], [review()])
            with self.assertRaises(AIProviderError):
                await agents.respond({}, "My records", draft_processor=processor)
            self.assertEqual(agents.reviewer.review.await_count, 1)

    async def test_host_rendered_records_still_require_output_review_approval(self):
        rendered = json.dumps({"action": "final", "answer_kind": "records", "answer": None, "tool_calls": []})
        agents = self.agents([rendered], [review(), review(classification="blocked", decision="refuse",
                              restricted=True, reason_codes=["unsafe_output"])])
        result = await agents.respond({}, "My records", draft_processor=lambda draft: "REJECTED_RECORDS")
        self.assertNotIn("REJECTED_RECORDS", result.reply)
        self.assertTrue(result.safety.restricted)
        self.assertEqual(agents.reviewer.review.await_args.kwargs["draft"], "REJECTED_RECORDS")

    async def test_tool_based_draft_must_be_approved_before_publication(self):
        agents = self.agents([calls(("double", {"value": 2})), final("DO_NOT_PUBLISH")], [
            review(), review(classification="blocked", decision="refuse", restricted=True, reason_codes=["unsafe_output"]),
        ])
        result = await agents.respond({}, "Question")
        self.assertNotIn("DO_NOT_PUBLISH", result.reply)
        self.assertTrue(result.safety.restricted)
        self.assertEqual(agents.reviewer.review.await_args.kwargs["draft"], "DO_NOT_PUBLISH")

    async def test_input_refusal_never_calls_model_or_tools(self):
        agents = self.agents([], [review(classification="blocked", decision="refuse", restricted=True,
                                        reason_codes=["policy_violation"])])
        await agents.respond({}, "Question")
        self.model.generate.assert_not_awaited()
        self.handler.assert_not_called()

    async def test_revisions_share_budget_observations_and_reset_on_next_turn(self):
        agents = self.agents([
            calls(("double", {"value": 1})), final("First"), final("Corrected"),
            calls(("double", {"value": 3})), final("Next answer"),
        ], [review(), review(decision="revise"), review(), review(), review()],
            limits=ReActLimits(max_tool_calls=1))
        first = await agents.respond({}, "First question")
        second = await agents.respond({}, "Second question")
        self.assertEqual(first.reply, "Corrected")
        self.assertEqual(second.reply, "Next answer")
        payloads = [call.args[1] for call in self.model.generate.await_args_list]
        self.assertEqual(payloads[2]["remainingToolCalls"], 0)
        self.assertEqual(payloads[2]["request"]["previousDraft"], "First")
        self.assertEqual(payloads[2]["observations"][0]["result"]["data"], {"doubled": 2})
        self.assertEqual(payloads[3]["remainingToolCalls"], 1)
        self.assertEqual(payloads[3]["observations"], [])

    async def test_revision_cannot_reset_exhausted_budget(self):
        agents = self.agents([
            calls(("double", {"value": 1})), final("First"), calls(("double", {"value": 2})),
        ], [review(), review(decision="revise")], limits=ReActLimits(max_tool_calls=1))
        with self.assertRaises(ReActLimitExceeded):
            await agents.respond({}, "Question")
        self.handler.assert_called_once()
        self.assertEqual(agents.reviewer.review.await_count, 2)

    async def test_revision_cannot_reset_expired_deadline(self):
        agents = self.agents([final("First"), final("Too late")], [], limits=ReActLimits(timeout_seconds=0.02))

        async def reviewer(context, message, **kwargs):
            if "draft" in kwargs:
                await asyncio.sleep(0.04)
                return review(decision="revise")
            return review()

        agents.reviewer.review.side_effect = reviewer
        with self.assertRaises(ReActTimedOut):
            await agents.respond({}, "Question")
        self.assertEqual(self.model.generate.await_count, 1)

    async def test_concurrent_turns_keep_budgets_and_observations_separate(self):
        agents = self.agents([], [], limits=ReActLimits(max_tool_calls=1))

        async def model(instruction, data, **kwargs):
            await asyncio.sleep(0)
            value = data["request"]["context"]["value"]
            if not data["observations"]:
                self.assertEqual(data["remainingToolCalls"], 1)
                return calls(("double", {"value": value}))
            self.assertEqual(data["remainingToolCalls"], 0)
            self.assertEqual(len(data["observations"]), 1)
            self.assertEqual(data["observations"][0]["result"]["data"], {"doubled": value * 2})
            return final(str(value * 2))

        self.model.generate.side_effect = model
        agents.reviewer.review.side_effect = None
        agents.reviewer.review.return_value = review()
        results = await asyncio.gather(agents.respond({"value": 2}, "A"), agents.respond({"value": 3}, "B"))
        self.assertEqual([result.reply for result in results], ["4", "6"])

    async def test_public_runtime_uses_registry_and_structured_provider_requests(self):
        self.setup_loop()
        payloads = []

        def transport(request):
            body = json.loads(request.content)
            payload = json.loads(body["contents"][0]["parts"][0]["text"])
            payloads.append(payload)
            if "stage" in payload:
                result = review().model_dump_json()
            elif not payload["observations"]:
                self.assertEqual(body["generationConfig"]["responseJsonSchema"]["properties"]["action"]["enum"], ["final", "tool_calls"])
                result = calls(("double", {"value": 4}))
            else:
                self.assertEqual(payload["observations"][0]["result"]["data"], {"doubled": 8})
                result = final("Eight")
            return httpx.Response(200, json={"candidates": [{
                "finishReason": "STOP", "content": {"parts": [{"text": result}]},
            }]})

        client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
        self.addAsyncCleanup(client.aclose)
        with patch("agent_harness.review.runtime.httpx.AsyncClient", return_value=client):
            async with open_agents(GeminiSettings("test", "test-model"), registry=self.registry) as agents:
                result = await agents.respond({}, "Double four")
        self.assertEqual(result.reply, "Eight")
        self.assertEqual(len(payloads), 4)
        self.assertEqual(payloads[-1]["draft"], "Eight")
        self.assertTrue(client.is_closed)
