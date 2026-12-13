"""Independent installation and offline acceptance of the public harness."""

import asyncio
import base64
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import unquote, urlparse

import httpx
from pydantic import field_validator

import agent_harness
from agent_harness import (AIProviderError, AgentPair, AnswerType, AnswerTypes, DialogueAgent,
                           InputReviewDecision, ReActLimits, Tool, ToolModel, ToolPolicy,
                           ToolRegistry, current_tool_evidence, open_agents)
from agent_harness.providers.deepseek import DeepSeekSettings
from agent_harness.providers.gemini import GeminiSettings
from test_answer_types import Note, Output, Parameters, call, final, policy, verdict

ROOT = Path(__file__).resolve().parents[1]


class HarnessAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def pair(self, responses=(), *, cfg=None, handler=None, allowed_agents=None, limits=None):
        cfg = cfg or policy()
        registry = ToolRegistry()
        handler = handler or Mock(side_effect=lambda args: Output(note=Note(text=args.text)))
        registry.register(Tool(name="prepare_note", description="Prepare an unsaved note.", parameters_model=Parameters,
                              result_model=Output, handler=handler),
                          allowed_agents={"dialogue"} if allowed_agents is None else allowed_agents)
        model, reviewer = AsyncMock(), AsyncMock()
        model.generate.side_effect = responses
        reviewer.review.return_value = verdict()
        pair = AgentPair(DialogueAgent(model, registry.for_agent("dialogue"), limits, config=cfg), reviewer, config=cfg)
        return pair, model, reviewer, handler

    def test_installed_distribution_and_isolated_import_use_only_the_new_package(self):
        actual = Path(agent_harness.__file__).resolve()
        dist = importlib.metadata.distribution("agent-harness")
        self.assertEqual(dist.metadata["Name"], "agent-harness")
        origin = json.loads(dist.read_text("direct_url.json") or "{}")
        if origin.get("dir_info", {}).get("editable", False):
            # Development installs must point at this checkout, never another copy.
            expected = ROOT / "src/agent_harness/__init__.py"
            self.assertTrue(expected.is_file(), "Copied tests require a wheel install, not an editable checkout")
            self.assertEqual(Path(unquote(urlparse(origin["url"]).path)).resolve(), ROOT)
        else:
            # A wheel must import the recorded files inside the active environment.
            expected = Path(dist.locate_file("agent_harness/__init__.py")).resolve()
            installed_roots = {Path(sysconfig.get_path(name)).resolve() for name in ("purelib", "platlib")}
            self.assertTrue(any(expected.is_relative_to(path) for path in installed_roots))
            package_files = [item for item in dist.files or []
                             if str(item).startswith("agent_harness/") and str(item).endswith(".py")]
            self.assertTrue(package_files)
            for item in package_files:
                self.assertIsNotNone(item.hash, str(item))
                self.assertEqual(item.hash.mode, "sha256")
                digest = hashlib.sha256(Path(dist.locate_file(item)).read_bytes()).digest()
                self.assertEqual(base64.urlsafe_b64encode(digest).rstrip(b"=").decode(), item.hash.value, str(item))
        self.assertEqual(actual, expected)
        self.assertIsNone(importlib.util.find_spec("fitness_agents"))
        with self.assertRaises(importlib.metadata.PackageNotFoundError):
            importlib.metadata.distribution("fitness-agents")
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-I", "-c",
                "import agent_harness; print(agent_harness.__file__)"], cwd=directory, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()).resolve(), expected)

    def test_minimal_example_runs_one_tool_then_draft_review_and_result(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-I", str(ROOT / "examples/minimal.py")],
                cwd=directory, capture_output=True, text=True,
                env={**os.environ, "LANGFUSE_TRACING_ENABLED": "false"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "reply": "3 * 2 = 6", "classification": "ok",
            "steps": ["input_review", "tool", "draft", "output_review", "result"],
        })

    def test_offline_demo_uses_one_generic_tool_type_and_delivers_only_the_reviewed_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-I", str(ROOT / "examples/offline_demo.py")],
                cwd=directory, capture_output=True, text=True,
                env={**os.environ, "LANGFUSE_TRACING_ENABLED": "false"})
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["structured_draft"]["title"], "Shipment follow-up")
        self.assertEqual(output["tool_calls"], 2)
        self.assertEqual(output["output_reviews"], 2)
        self.assertEqual(output["generation_budgets"], [2, 1, 1, 0])
        self.assertEqual([note["title"] for note in output["reviewed_notes"]], ["Note", "Shipment follow-up"])
        self.assertEqual(output["draft_events"], [{"type": "draft_start", "draftId": 1},
                                               {"type": "draft_reset", "draftId": 1},
                                               {"type": "draft_start", "draftId": 2}])

    async def test_public_runtime_propagates_custom_answer_and_review_config_to_both_providers(self):
        for settings in (GeminiSettings("fake", "test-model"), DeepSeekSettings("fake", "test-model")):
            cfg = policy(dialogue_instruction="CUSTOM_DIALOGUE", input_review_instruction="CUSTOM_INPUT",
                         output_review_instruction="CUSTOM_OUTPUT")
            registry = ToolRegistry()
            handler = Mock(side_effect=lambda args: Output(note=Note(text=args.text)))
            registry.register(Tool(name="prepare_note", description="Prepare", parameters_model=Parameters,
                                  result_model=Output, handler=handler), allowed_agents={"dialogue"})
            seen = []

            def transport(request):
                body = json.loads(request.content)
                gemini = "contents" in body
                payload = json.loads(body["contents"][0]["parts"][0]["text"] if gemini else body["messages"][1]["content"])
                instruction = body["systemInstruction"]["parts"][0]["text"] if gemini else body["messages"][0]["content"]
                seen.append(payload)
                if "stage" in payload:
                    expected = "CUSTOM_INPUT" if payload["stage"] == "input" else "CUSTOM_OUTPUT"
                    if gemini:
                        self.assertEqual(instruction, expected)
                    else:
                        self.assertTrue(instruction.startswith(expected + "\nReturn exactly one JSON object"))
                        wire_schema = json.loads(instruction.rsplit("\n", 1)[1])
                        self.assertEqual(wire_schema, cfg.review_rules.schema(input_stage=payload["stage"] == "input"))
                    if payload["stage"] == "output":
                        self.assertEqual(payload["context"]["structuredDraft"], {"text": "A note"})
                    raw = verdict().model_dump_json()
                else:
                    self.assertTrue(instruction.startswith("CUSTOM_DIALOGUE"))
                    raw = call() if not payload["observations"] else final()
                return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": raw}]}}]}
                                      if gemini else {"choices": [{"finish_reason": "stop", "message": {"content": raw}}]})

            http = httpx.AsyncClient(transport=httpx.MockTransport(transport))
            with patch("agent_harness.review.runtime.httpx.AsyncClient", return_value=http):
                async with open_agents(settings, config=cfg, registry=registry) as pair:
                    result = await pair.respond({}, "Prepare a note")
            self.assertEqual(result.structured_draft, {"text": "A note"})
            self.assertEqual(len(seen), 4)
            self.assertTrue(http.is_closed)
            handler.assert_called_once()

    async def test_disabled_tools_cannot_even_run_parameter_validators(self):
        validations, handler = Mock(), Mock()

        class ObservedParameters(ToolModel):
            text: str
            @field_validator("text")
            @classmethod
            def observed(cls, text):
                validations(text)
                return text

        cfg = policy(tool_policy=ToolPolicy(disabled=("prepare_note",)))
        registry = ToolRegistry()
        registry.register(Tool(name="prepare_note", description="Prepare", parameters_model=ObservedParameters,
                              result_model=Output, handler=handler), allowed_agents={"dialogue"})
        model, reviewer = AsyncMock(), AsyncMock()
        model.generate.side_effect = [call(), final("general", "Unavailable")]
        reviewer.review.return_value = verdict()
        pair = AgentPair(DialogueAgent(model, registry.for_agent("dialogue"), config=cfg), reviewer, config=cfg)
        await pair.respond({}, "Question")
        validations.assert_not_called()
        handler.assert_not_called()

    async def test_caller_intent_never_grants_registry_authorization(self):
        from agent_harness import ReviewRules
        cfg = policy(review_rules=ReviewRules(intents=("prepare_document",)),
                     tool_policy=ToolPolicy(requires_intent=(("prepare_note", "prepare_document"),)))
        pair, model, reviewer, handler = self.pair([call(), final("general", "Unavailable")], cfg=cfg,
                                                  allowed_agents={"reviewer"})
        reviewer.review.side_effect = [InputReviewDecision(**verdict().model_dump(), intents=["prepare_document"]), verdict()]
        await pair.respond({}, "Question")
        handler.assert_not_called()
        self.assertEqual(model.generate.await_args.args[1]["observations"][0]["result"]["error"]["code"], "permission_denied")
        self.assertEqual(model.generate.await_args_list[0].kwargs["schema"]["properties"]["answer_kind"]["enum"], ["general"])

    async def test_cancellation_during_structured_output_review_retracts_and_cleans_the_turn(self):
        pair, model, reviewer, _ = self.pair()
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def generate(instruction, data, **kwargs):
            return final() if data["observations"] else call(data["request"]["message"])

        async def review(context, message, **kwargs):
            if kwargs.get("draft") and message == "CANCEL":
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
            return verdict()

        model.generate.side_effect, reviewer.review.side_effect = generate, review
        events = []
        task = asyncio.create_task(pair.respond({}, "CANCEL", on_draft=events.append))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cancelled.is_set())
        self.assertEqual(events[-1]["type"], "draft_reset")
        self.assertEqual(current_tool_evidence(), {"toolObservations": [], "answerKind": "general"})
        result = await pair.respond({}, "NEXT")
        self.assertEqual(result.structured_draft, {"text": "NEXT"})
        self.assertEqual(len(reviewer.review.await_args.args[0]["toolObservations"]), 1)

    async def test_exhausted_structured_revision_never_delivers_either_proposal(self):
        pair, model, reviewer, _ = self.pair([call("First"), final(), call("Second"), final()])
        reviewer.review.side_effect = [verdict(), verdict(decision="revise"), verdict(decision="revise")]
        events = []
        result = await pair.respond({}, "Question", on_draft=events.append)
        self.assertIsNone(result.structured_draft)
        self.assertEqual(model.generate.await_count, 4)
        self.assertEqual([e["draftId"] for e in events if e["type"] == "draft_reset"], [1, 2])
        self.assertNotIn("Second", result.reply)

    async def test_revision_can_use_only_the_unspent_portion_of_the_same_tool_budget(self):
        batch = json.loads(call("Revision one"))
        batch["tool_calls"].extend(json.loads(call("Revision two"))["tool_calls"])
        pair, model, reviewer, handler = self.pair([call("First"), final(), json.dumps(batch), final()],
                                                  limits=ReActLimits(max_tool_calls=3))
        reviewer.review.side_effect = [verdict(), verdict(decision="revise"), verdict()]
        result = await pair.respond({}, "Question")
        self.assertEqual(handler.call_count, 3)
        self.assertEqual(result.structured_draft, {"text": "Revision two"})
        self.assertEqual([item.args[1]["remainingToolCalls"] for item in model.generate.await_args_list], [3, 2, 2, 0])
        self.assertEqual([item["call_id"] for item in reviewer.review.await_args.args[0]["toolObservations"]], [1, 2, 3])

    async def test_concurrent_structured_turns_and_later_request_never_share_tool_evidence(self):
        async def prepare(args):
            await asyncio.sleep(0)
            return Output(note=Note(text=args.text))

        pair, model, reviewer, _ = self.pair(handler=prepare, limits=ReActLimits(max_tool_calls=1))
        async def generate(instruction, data, **kwargs):
            await asyncio.sleep(0)
            return final() if data["observations"] else call(data["request"]["message"])
        model.generate.side_effect = generate
        results = await asyncio.gather(pair.respond({}, "FIRST"), pair.respond({}, "SECOND"))
        results.append(await pair.respond({}, "THIRD"))
        self.assertEqual([r.structured_draft for r in results], [{"text": s} for s in ("FIRST", "SECOND", "THIRD")])
        output_reviews = [item for item in reviewer.review.await_args_list if item.kwargs.get("draft")]
        for item in output_reviews:
            self.assertEqual(len(item.args[0]["toolObservations"]), 1)
            self.assertEqual(item.args[0]["structuredDraft"], {"text": item.args[1]})
            self.assertEqual(item.args[0]["toolObservations"][0]["result"]["data"], {"note": {"text": item.args[1]}})
        self.assertEqual(current_tool_evidence()["toolObservations"], [])

    async def test_structured_source_path_must_exist_and_resolve_to_an_object(self):
        for path in (("missing",), ("note", "text")):
            cfg = policy(answer_types=AnswerTypes(kinds=(AnswerType(name="general"), AnswerType(
                name="proposal", allow_empty=True, source_tool="prepare_note", data_path=path,
                reply_text="Review", preview="none"))))
            pair, _, reviewer, _ = self.pair([call(), final()], cfg=cfg)
            with self.assertRaises(AIProviderError):
                await pair.respond({}, "Question")
            self.assertEqual(reviewer.review.await_count, 1)

    async def test_streaming_structured_type_never_exposes_model_prose_or_tool_payload(self):
        pair, _, reviewer, _ = self.pair()
        class Model:
            supports_streaming = True
            async def stream_generate(self, instruction, data, *, schema):
                raw = final(text="PRIVATE_MODEL_PROSE") if data["observations"] else call("PRIVATE_NOTE")
                for char in raw:
                    yield char
        pair.dialogue.react.model = Model()
        events = []
        result = await pair.respond({}, "Question", on_draft=events.append)
        self.assertEqual(result.structured_draft, {"text": "PRIVATE_NOTE"})
        self.assertEqual(events, [{"type": "draft_start", "draftId": 1}])
        self.assertEqual(reviewer.review.await_args.args[0]["structuredDraft"], {"text": "PRIVATE_NOTE"})
        self.assertEqual(reviewer.review.await_args.kwargs["draft"], "Please review this note.")
