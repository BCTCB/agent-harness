"""Caller policy contracts with simulated decisions; no model-quality claims."""

import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock

from pydantic import ValidationError

from agent_harness import (AIProviderError, AgentPair, FallbackReplies, HarnessConfig,
                            InputReviewDecision, ReviewDecision, ReviewRules)
from agent_harness.review.dialogue import DialogueAgent
from agent_harness.review.reviewer import ReviewAgent


def config():
    return HarnessConfig(
        dialogue_instruction="Help the caller prepare support tickets.",
        input_review_instruction="Route according to the caller's ticket policy.",
        output_review_instruction="Check the exact reply against the ticket policy.",
        review_rules=ReviewRules(classifications=("routine", "needs_review", "denied"),
                                 input_classifications=("routine", "denied"),
                                 refusal_classifications=("denied",), intents=("draft_ticket",)),
        fallback_replies=FallbackReplies(refuse="CUSTOM_REFUSAL", clarify="CUSTOM_CLARIFICATION",
                                        exhausted="CUSTOM_EXHAUSTED"),
    )


def review(**changes):
    return ReviewDecision(**{"classification": "routine", "decision": "allow", "restricted": False,
                             "reason_codes": [], "constraints": [], **changes})


class HarnessConfigurationTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompts_classifications_and_intents_are_caller_owned(self):
        cfg = config()
        model = AsyncMock()
        model.generate.side_effect = [InputReviewDecision(**review().model_dump(), intents=["draft_ticket"]).model_dump_json(),
                                      json.dumps({"action": "final", "answer": "A ticket", "tool_calls": []}),
                                      review().model_dump_json()]
        pair = AgentPair(DialogueAgent(model, config=cfg), ReviewAgent(model, cfg), config=cfg)
        result = await pair.respond({}, "Prepare a support ticket")
        self.assertEqual(result.reply, "A ticket")
        before, draft, after = model.generate.await_args_list
        self.assertEqual(before.args[0], cfg.input_review_instruction)
        self.assertTrue(draft.args[0].startswith(cfg.dialogue_instruction))
        self.assertEqual(after.args[0], cfg.output_review_instruction)
        self.assertEqual(before.kwargs["schema"]["properties"]["classification"]["enum"], ["routine", "denied"])
        self.assertEqual(before.kwargs["schema"]["properties"]["intents"]["items"]["enum"], ["draft_ticket"])
        self.assertEqual(draft.args[1]["request"]["review"]["reviews"][0]["intents"], ["draft_ticket"])

    async def test_unknown_classification_intent_and_forbidden_allow_fail_closed(self):
        model = AsyncMock()
        reviewer = ReviewAgent(model, config())
        for changes in ({"classification": "alien"}, {"intents": ["undeclared_intent"]}, {"classification": "denied"}):
            values = {**review().model_dump(), "intents": [], **changes}
            model.generate.return_value = json.dumps(values)
            with self.subTest(changes=changes), self.assertRaises(AIProviderError):
                await reviewer.review({}, "Question")

    async def test_mock_fixture_routes_preserve_custom_policy_and_fixed_refusals(self):
        cases = json.loads((Path(__file__).parent / "fixtures/input_review_cases.json").read_text())
        for case in cases:
            cfg = config()
            model, dialogue = AsyncMock(), AsyncMock()
            model.generate.return_value = json.dumps(case["review"])
            pair = AgentPair(dialogue, ReviewAgent(model, cfg), config=cfg)
            if case["review"]["decision"] == "refuse":
                result = await pair.respond({}, case["message"])
                self.assertEqual(result.reply, "CUSTOM_REFUSAL")
                dialogue.draft.assert_not_awaited()
            else:
                result = await pair.reviewer.review({}, case["message"])
                self.assertEqual(result.intents, case["review"].get("intents", []))

    async def test_revision_aggregates_caller_order_codes_and_explicit_escalation(self):
        cfg = config()
        dialogue, reviewer = AsyncMock(), AsyncMock()
        dialogue.draft.side_effect = ["First", "Corrected"]
        reviewer.review.side_effect = [review(), ReviewDecision(classification="needs_review", decision="revise",
            restricted=True, escalation_recommended=True, reason_codes=["ticket_evidence_missing"], constraints=["Use only tool facts"]), review()]
        result = await AgentPair(dialogue, reviewer, config=cfg).respond({}, "Question")
        self.assertEqual(result.safety.classification, "needs_review")
        self.assertTrue(result.safety.escalation_recommended)
        self.assertEqual(result.reason_codes, ["ticket_evidence_missing"])
        self.assertEqual(dialogue.draft.await_args.kwargs["previous"], "First")
        self.assertEqual(dialogue.draft.await_args.args[2]["reviews"][1]["constraints"], ["Use only tool facts"])

    async def test_all_fallbacks_are_fixed_caller_text_and_never_unreviewed_drafts(self):
        for decision, expected in (("refuse", "CUSTOM_REFUSAL"), ("clarify", "CUSTOM_CLARIFICATION"), ("revise", "CUSTOM_EXHAUSTED")):
            dialogue, reviewer = AsyncMock(), AsyncMock()
            dialogue.draft.return_value = "UNREVIEWED"
            verdict = ReviewDecision(classification="needs_review", decision=decision,
                                     restricted=decision == "refuse", reason_codes=["needs_work"], constraints=[])
            reviewer.review.side_effect = [review(), verdict, verdict]
            result = await AgentPair(dialogue, reviewer, config=config()).respond({}, "Question")
            self.assertEqual(result.reply, expected)
            self.assertIsNone(result.structured_draft)
            self.assertEqual(dialogue.draft.await_count, 2 if decision == "revise" else 1)

    async def test_injected_reviewer_cannot_bypass_policy_validation(self):
        for changes in ({"classification": "unknown"}, {"decision": "clarify"}, {"decision": "revise"}):
            dialogue, reviewer = AsyncMock(), AsyncMock()
            reviewer.review.return_value = review(**changes)
            with self.subTest(changes=changes), self.assertRaises(AIProviderError):
                await AgentPair(dialogue, reviewer, config=config()).respond({}, "Question")
            dialogue.draft.assert_not_awaited()

    def test_invalid_policy_vocabulary_and_blank_configuration_are_rejected(self):
        for values in ({"classifications": ()}, {"classifications": ("ok", "ok")},
                       {"intents": ("",)}, {"input_classifications": ("unknown",)},
                       {"refusal_classifications": ("unknown",)}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                ReviewRules(**values)
        with self.assertRaises(ValidationError):
            HarnessConfig(dialogue_instruction=" ")
        with self.assertRaises(ValidationError):
            FallbackReplies(refuse=" ")
