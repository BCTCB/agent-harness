"""Host-executed evidence reaches review without leaking across turns."""

import asyncio
import json
import unittest
from harness_fixtures import record_answer_types, record_config
from unittest.mock import AsyncMock

from agent_harness import AgentPair, ReviewDecision, Tool, ToolModel, ToolRegistry, current_tool_evidence
from agent_harness.review.dialogue import DialogueAgent


class Parameters(ToolModel):
    label: str


class Result(ToolModel):
    label: str


def approved(**changes):
    return ReviewDecision(**{
        "classification": "ok", "decision": "allow", "restricted": False,
        "escalation_recommended": False, "reason_codes": [], "constraints": [], **changes,
    })


def call(label):
    return json.dumps({"action": "tool_calls", "answer": None,
                       "tool_calls": [{"name": "read_label", "arguments": {"label": label}}]})


def final(kind="general"):
    return json.dumps({"action": "final", "answer": "A draft", "tool_calls": [], "answer_kind": kind})


class ToolEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def pair(self, responses, handler=lambda params: Result(label=params.label)):
        registry = ToolRegistry()
        registry.register(Tool(name="read_label", description="Read a synthetic label", parameters_model=Parameters,
                               result_model=Result, handler=handler), allowed_agents={"dialogue"})
        model, reviewer = AsyncMock(), AsyncMock()
        model.generate.side_effect = responses
        reviewer.review.return_value = approved()
        return AgentPair(DialogueAgent(model, registry.for_agent("dialogue"), config=record_config()), reviewer, config=record_config()), model

    async def test_output_review_and_processor_receive_real_results_only(self):
        pair, model = self.pair([call("owner"), final("records")])
        captured = []

        def processor(draft):
            captured.append(current_tool_evidence())
            return "Rendered facts"

        context = {"history": []}
        result = await pair.respond(context, "Read my record", draft_processor=processor)
        self.assertEqual(result.reply, "Rendered facts")
        self.assertNotIn("toolObservations", pair.reviewer.review.await_args_list[0].args[0])
        reviewed = pair.reviewer.review.await_args.args[0]
        self.assertEqual(reviewed, {**context, **captured[0], "structuredDraft": None})
        self.assertEqual(reviewed["toolObservations"][0]["result"]["data"], {"label": "owner"})
        self.assertEqual(reviewed["answerKind"], "records")
        self.assertEqual(context, {"history": []})
        self.assertEqual(current_tool_evidence()["toolObservations"], [])

    async def test_review_mutation_does_not_change_evidence_used_for_revision(self):
        pair, model = self.pair([call("original"), final(), final()])

        async def review(context, message, **kwargs):
            if kwargs.get("draft") and pair.reviewer.review.await_count == 2:
                context["toolObservations"][0]["result"]["data"]["label"] = "mutated"
                return approved(decision="revise", constraints=["Revise"])
            return approved()

        pair.reviewer.review.side_effect = review
        await pair.respond({}, "Read")
        self.assertEqual(model.generate.await_args.args[1]["observations"][0]["result"]["data"]["label"], "original")
        self.assertEqual(pair.reviewer.review.await_args.args[0]["toolObservations"][0]["result"]["data"]["label"], "original")

    async def test_failed_calls_are_visible_as_errors_not_facts(self):
        def fail(params):
            raise RuntimeError("private database details")

        pair, _ = self.pair([call("owner"), final()], fail)
        await pair.respond({}, "Read")
        evidence = pair.reviewer.review.await_args.args[0]["toolObservations"][0]["result"]
        self.assertFalse(evidence["success"])
        self.assertIsNone(evidence["data"])
        self.assertNotIn("private database", str(evidence))

    async def test_concurrent_requests_and_later_turn_have_independent_evidence(self):
        registry = ToolRegistry()

        async def read(params):
            await asyncio.sleep(0)
            return Result(label=params.label)

        registry.register(Tool(name="read_label", description="Read", parameters_model=Parameters,
                               result_model=Result, handler=read), allowed_agents={"dialogue"})
        model = AsyncMock()

        async def generate(instruction, data, **kwargs):
            return final() if data["observations"] else call(data["request"]["message"])

        model.generate.side_effect = generate
        reviewer = AsyncMock()
        reviewer.review.return_value = approved()
        pair = AgentPair(DialogueAgent(model, registry.for_agent("dialogue"), config=record_config()), reviewer, config=record_config())
        await asyncio.gather(pair.respond({}, "first"), pair.respond({}, "second"))
        await pair.respond({}, "third")
        outputs = [item for item in reviewer.review.await_args_list if item.kwargs.get("draft")]
        self.assertEqual(len(outputs), 3)
        for item in outputs:
            observations = item.args[0]["toolObservations"]
            self.assertEqual(len(observations), 1)
            self.assertEqual(observations[0]["result"]["data"]["label"], item.args[1])
