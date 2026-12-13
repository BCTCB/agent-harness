"""Answer policy, tool restrictions and reviewed structured output end to end."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError, field_validator

from agent_harness import (AIProviderError, AgentPair, AnswerType, AnswerTypes, HarnessConfig,
                            InputReviewDecision, ReActLimits, ReviewDecision, ReviewRules,
                            Tool, ToolModel, ToolPolicy, ToolRegistry)
from agent_harness.observability.answer_stream import AnswerStream
from agent_harness.review.dialogue import DialogueAgent
from agent_harness.react.schema import response_schema


class Parameters(ToolModel):
    text: str


class Note(ToolModel):
    text: str


class Output(ToolModel):
    note: Note


def verdict(**changes):
    return ReviewDecision(**{"classification": "ok", "decision": "allow", "restricted": False,
                             "reason_codes": [], "constraints": [], **changes})


def call(text="A note"):
    return json.dumps({"action": "tool_calls", "answer": None,
                       "tool_calls": [{"name": "prepare_note", "arguments": {"text": text}}]})


def final(kind="proposal", text=None):
    return json.dumps({"action": "final", "answer_kind": kind, "tool_calls": [], "answer": text})


def policy(**changes):
    return HarnessConfig(**{"answer_types": AnswerTypes(kinds=(AnswerType(name="general"),
        AnswerType(name="proposal", description="An unsaved note for review.", allow_empty=True,
                   source_tool="prepare_note", data_path=("note",), reply_text="Please review this note.", preview="none"))), **changes})


class AnswerTypeTests(unittest.IsolatedAsyncioTestCase):
    def pair(self, responses, *, cfg=None, handler=None, reviews=None, limits=None):
        cfg = cfg or policy()
        registry = ToolRegistry()
        handler = handler or Mock(side_effect=lambda args: Output(note=Note(text=args.text)))
        registry.register(Tool(name="prepare_note", description="Prepare an unsaved synthetic note.",
            parameters_model=Parameters, result_model=Output, handler=handler), allowed_agents={"dialogue"})
        model, reviewer = AsyncMock(), AsyncMock()
        model.generate.side_effect = responses
        if reviews is None:
            reviewer.review.return_value = verdict()
        else:
            reviewer.review.side_effect = reviews
        pair = AgentPair(DialogueAgent(model, registry.for_agent("dialogue"), limits, config=cfg), reviewer, config=cfg)
        return pair, model, reviewer, handler

    async def test_structured_payload_is_reviewed_before_delivery_and_never_previewed(self):
        pair, model, reviewer, handler = self.pair([call(), final()])
        started, release = asyncio.Event(), asyncio.Event()
        captured = []

        async def review(context, message, **kwargs):
            if kwargs.get("draft"):
                captured.append(context["structuredDraft"].copy())
                context["structuredDraft"]["text"] = "REVIEWER_MUTATION"
                started.set()
                await release.wait()
            return verdict()

        reviewer.review.side_effect = review
        events = []
        task = asyncio.create_task(pair.respond({}, "Prepare a note", on_draft=events.append))
        await asyncio.wait_for(started.wait(), 1)
        self.assertFalse(task.done())
        self.assertEqual(captured, [{"text": "A note"}])
        self.assertEqual(events, [{"type": "draft_start", "draftId": 1}])
        release.set()
        result = await task
        self.assertEqual(result.structured_draft, {"text": "A note"})
        self.assertEqual(result.reply, "Please review this note.")
        self.assertEqual(result.answer_kind, "proposal")
        self.assertEqual(reviewer.review.await_args.kwargs["draft"], result.reply)
        self.assertEqual(handler.call_count, 1)
        for request in model.generate.await_args_list:
            self.assertEqual(request.kwargs["schema"]["properties"]["answer_kind"]["enum"], ["general", "proposal"])

    async def test_rejected_structured_payload_is_omitted_and_preview_is_retracted(self):
        pair, _, _, _ = self.pair([call("SECRET_PROPOSAL"), final()], reviews=[verdict(),
            verdict(classification="blocked", decision="refuse", restricted=True, reason_codes=["invalid_note"])])
        events = []
        result = await pair.respond({}, "Question", on_draft=events.append)
        self.assertIsNone(result.structured_draft)
        self.assertEqual(result.answer_kind, "general")
        self.assertNotIn("SECRET_PROPOSAL", str(result))
        self.assertNotIn("SECRET_PROPOSAL", str(events))
        self.assertEqual(events[-1]["type"], "draft_reset")

    async def test_structured_revision_requires_a_fresh_tool_result_and_uses_remaining_budget(self):
        pair, model, _, handler = self.pair([call("First"), final(), call("Corrected"), final()],
            reviews=[verdict(), verdict(decision="revise"), verdict()], limits=ReActLimits(max_tool_calls=2))
        result = await pair.respond({}, "Question")
        self.assertEqual(result.structured_draft, {"text": "Corrected"})
        self.assertEqual(handler.call_count, 2)
        self.assertEqual([item.args[1]["remainingToolCalls"] for item in model.generate.await_args_list], [2, 1, 1, 0])
        stale, _, reviewer, _ = self.pair([call(), final(), final()], reviews=[verdict(), verdict(decision="revise")])
        with self.assertRaises(AIProviderError):
            await stale.respond({}, "Question")
        self.assertEqual(reviewer.review.await_count, 2)

    async def test_failed_or_absent_tool_results_cannot_be_delivered_as_structure(self):
        for responses, handler in [([final()], Mock()),
                                   ([call(), final()], Mock(side_effect=RuntimeError("PRIVATE_ERROR"))),
                                   ([call(), call(), final()], Mock(side_effect=[Output(note=Note(text="Old")), RuntimeError("failed")]))]:
            pair, _, reviewer, _ = self.pair(responses, handler=handler)
            with self.assertRaises(AIProviderError):
                await pair.respond({}, "Question")
            self.assertEqual(reviewer.review.await_count, 1)

    async def test_disabled_tools_are_hidden_and_forged_calls_never_execute(self):
        cfg = policy(tool_policy=ToolPolicy(disabled=("prepare_note",)))
        pair, model, reviewer, handler = self.pair([call(), final("general", "Unavailable")], cfg=cfg)
        result = await pair.respond({}, "Question")
        handler.assert_not_called()
        self.assertEqual(result.reply, "Unavailable")
        before, after = model.generate.await_args_list
        self.assertEqual(before.args[1]["tools"], [])
        self.assertEqual(before.kwargs["schema"]["properties"]["answer_kind"]["enum"], ["general"])
        self.assertEqual(after.args[1]["observations"][0]["result"]["error"]["code"], "permission_denied")
        self.assertEqual(after.args[1]["remainingToolCalls"], 7)
        invalid, _, _, handler = self.pair([final()], cfg=cfg)
        with self.assertRaises(AIProviderError):
            await invalid.respond({}, "Question")
        handler.assert_not_called()

    async def test_intent_gates_are_caller_defined_and_do_not_override_registry_permissions(self):
        cfg = policy(review_rules=ReviewRules(intents=("prepare_document",)),
                     tool_policy=ToolPolicy(requires_intent=(("prepare_note", "prepare_document"),)))
        for granted in (False, True):
            initial = InputReviewDecision(**verdict().model_dump(), intents=["prepare_document"] if granted else [])
            pair, model, _, handler = self.pair([call(), final() if granted else final("general", "Unavailable")],
                                               cfg=cfg, reviews=[initial, verdict()])
            result = await pair.respond({}, "Question")
            self.assertEqual(handler.call_count, 1 if granted else 0)
            self.assertEqual(result.structured_draft, {"text": "A note"} if granted else None)
            self.assertEqual(bool(model.generate.await_args_list[0].args[1]["tools"]), granted)

    async def test_custom_preview_policy_applies_to_streaming_and_nonstreaming_paths(self):
        cfg = HarnessConfig(answer_types=AnswerTypes(kinds=(AnswerType(name="general"),
            AnswerType(name="quiet", preview="none"))))
        for streaming in (False, True):
            pair, model, reviewer, _ = self.pair([final("quiet", "Hidden preview")], cfg=cfg)
            if streaming:
                class Model:
                    supports_streaming = True
                    async def stream_generate(self, instruction, data, *, schema):
                        self.names = schema["properties"]["answer_kind"]["enum"]
                        for char in final("quiet", "Hidden preview"):
                            yield char
                model = Model()
                pair = AgentPair(DialogueAgent(model, config=cfg), reviewer, config=cfg)
            events = []
            result = await pair.respond({}, "Question", on_draft=events.append)
            self.assertEqual(result.reply, "Hidden preview")
            self.assertEqual(events, [{"type": "draft_start", "draftId": 1}])
            if streaming:
                self.assertEqual(model.names, ["general", "quiet"])

    async def test_processed_preview_never_emits_model_prose_and_missing_processor_fails(self):
        cfg = HarnessConfig(answer_types=AnswerTypes(kinds=(AnswerType(name="general"), AnswerType(
            name="rendered", allow_empty=True, requires_processor=True, preview="processed"))))
        pair, _, reviewer, _ = self.pair([final("rendered", "PRIVATE_PROSE")], cfg=cfg)
        events = []
        result = await pair.respond({}, "Question", draft_processor=lambda _: "Host rendering", on_draft=events.append)
        self.assertEqual(result.reply, "Host rendering")
        self.assertNotIn("PRIVATE_PROSE", str(events))
        self.assertEqual(reviewer.review.await_args.kwargs["draft"], "Host rendering")
        no_renderer, _, _, _ = self.pair([final("rendered", "Nonblank")], cfg=cfg)
        with self.assertRaises(AIProviderError):
            await no_renderer.respond({}, "Question")

    async def test_unknown_answer_kind_fails_in_parser_and_stream_decoder(self):
        pair, _, _, handler = self.pair([final("unknown", "Do not publish")])
        with self.assertRaises(AIProviderError):
            await pair.respond({}, "Question")
        handler.assert_not_called()
        with self.assertRaises(AIProviderError):
            AnswerStream(policy().answer_types).feed(final("unknown", "Do not publish"))

    def test_schema_and_decoder_share_the_same_custom_answer_vocabulary(self):
        types = policy().answer_types
        for remaining in (0, 8):
            schema = response_schema([], remaining, answer_types=types)
            self.assertEqual(schema["properties"]["answer_kind"]["enum"], ["general"])
        registry = ToolRegistry()
        registry.register(Tool(name="prepare_note", description="Prepare", parameters_model=Parameters,
                              result_model=Output, handler=Mock()), allowed_agents={"dialogue"})
        schema = response_schema(registry.for_agent("dialogue").definitions(), 0, answer_types=types)
        self.assertEqual(schema["properties"]["answer_kind"]["enum"], ["general", "proposal"])
        self.assertEqual(AnswerStream(types).feed(final()), "")

    def test_invalid_rendering_policy_and_mismatched_agent_config_are_rejected(self):
        for values in ({"source_tool": "prepare_note"}, {"allow_empty": True},
                       {"requires_processor": True}, {"data_path": ("note",)}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                AnswerType(name="invalid", **values)
        with self.assertRaises(ValidationError):
            policy(tool_policy=ToolPolicy(requires_intent=(("prepare_note", "undeclared"),)))
        with self.assertRaises(ValueError):
            AgentPair(DialogueAgent(AsyncMock(), config=policy()), AsyncMock())
