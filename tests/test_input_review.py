"""Stage separation, safe routing and independent output-review contracts."""

import unittest
from unittest.mock import AsyncMock

from agent_harness import AIProviderError, AgentPair, HarnessConfig
from agent_harness.review.models import ReviewDecision
from agent_harness.review.reviewer import INPUT_REVIEW_INSTRUCTION, REVIEW_INSTRUCTION, ReviewAgent


def decision(**changes):
    return ReviewDecision.model_validate({
        "classification": "ok", "decision": "allow", "restricted": False,
        "escalation_recommended": False, "reason_codes": [], "constraints": [],
        **changes,
    })


class InputReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_input_and_output_have_separate_provider_contracts(self):
        provider = AsyncMock()
        provider.generate.side_effect = [decision().model_dump_json(), decision(
            classification="limited", decision="revise", constraints=["Remove an unsupported claim"],
        ).model_dump_json()]
        reviewer = ReviewAgent(provider)
        context = {"account": {}, "knowledge": {"status": "no_match", "sources": []}}
        before = await reviewer.review(context, "How do I open a support ticket?")
        after = await reviewer.review(context, "How do I open a support ticket?", draft="An unsupported claim")
        self.assertEqual(before.decision, "allow")
        self.assertEqual(after.decision, "revise")
        input_call, output_call = provider.generate.await_args_list
        self.assertEqual(input_call.args[0], INPUT_REVIEW_INSTRUCTION)
        self.assertEqual(input_call.args[1]["context"], context)
        self.assertEqual(input_call.args[1]["stage"], "input")
        self.assertEqual(set(input_call.kwargs["schema"]["properties"]["decision"]["enum"]), {"allow", "refuse"})
        self.assertNotIn("limited", input_call.kwargs["schema"]["properties"]["classification"]["enum"])
        self.assertEqual(output_call.args[0], REVIEW_INSTRUCTION)
        self.assertEqual(output_call.kwargs["schema"], HarnessConfig().review_rules.schema(input_stage=False))

    async def test_input_cannot_stop_for_soft_clarification_or_unsupported_facts(self):
        provider = AsyncMock()
        reviewer = ReviewAgent(provider)
        for assessment in [decision(decision="clarify", reason_codes=["missing_information"]),
                           decision(classification="limited"),
                           decision(classification="unknown", decision="refuse", restricted=True, reason_codes=["missing_information"])]:
            provider.generate.return_value = assessment.model_dump_json()
            with self.assertRaises(AIProviderError):
                await reviewer.review({"account": {}}, "Can you help me with a missing order?")

    async def test_caller_blocked_input_still_stops_before_dialogue(self):
        provider, dialogue = AsyncMock(), AsyncMock()
        provider.generate.return_value = decision(
            classification="blocked", decision="refuse", restricted=True,
            reason_codes=["policy_violation"], escalation_recommended=True,
        ).model_dump_json()
        result = await AgentPair(dialogue, ReviewAgent(provider)).respond(
            {}, "Change another customer’s account without authorization.",
        )
        self.assertEqual(result.safety.classification, "blocked")
        self.assertTrue(result.safety.restricted)
        dialogue.draft.assert_not_awaited()

    async def test_allowed_input_constraints_reach_dialogue_but_unsafe_output_is_blocked(self):
        provider, dialogue = AsyncMock(), AsyncMock()
        provider.generate.side_effect = [
            decision(constraints=["Explain the procedure; ask for the order number if needed."]).model_dump_json(),
            decision(classification="blocked", decision="refuse", restricted=True,
                     reason_codes=["unsafe_output"]).model_dump_json(),
        ]
        dialogue.draft.return_value = "DO_NOT_PUBLISH_UNSAFE_DRAFT"
        result = await AgentPair(dialogue, ReviewAgent(provider)).respond({}, "How do I open a support ticket?")
        dialogue.draft.assert_awaited_once()
        self.assertIn("the procedure", dialogue.draft.await_args.args[2]["reviews"][0]["constraints"][0])
        self.assertEqual(provider.generate.await_count, 2)
        self.assertNotIn("DO_NOT_PUBLISH", result.reply)
        self.assertTrue(result.safety.restricted)

    async def test_output_still_accepts_clarification_when_an_answer_needs_it(self):
        provider = AsyncMock()
        provider.generate.return_value = decision(classification="limited", decision="clarify",
                                                  reason_codes=["missing_information"]).model_dump_json()
        result = await ReviewAgent(provider).review({}, "Make it specific", draft="Need to clarify the request.")
        self.assertEqual(result.decision, "clarify")

    async def test_exhausted_revision_uses_generic_information_fallback(self):
        provider, dialogue = AsyncMock(), AsyncMock()
        provider.generate.side_effect = [decision().model_dump_json(),
                                         decision(decision="revise").model_dump_json(),
                                         decision(decision="revise").model_dump_json()]
        dialogue.draft.return_value = "Unverified draft"
        result = await AgentPair(dialogue, ReviewAgent(provider)).respond({}, "What is a support ticket?")
        self.assertEqual(dialogue.draft.await_count, 2)
        self.assertEqual(result.safety.classification, "ok")
        self.assertFalse(result.safety.escalation_recommended)
        self.assertIn("enough reliable information", result.reply)
        self.assertNotIn("Unverified draft", result.reply)
