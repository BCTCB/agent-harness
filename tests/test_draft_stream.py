"""Real incremental JSON/SSE decoding and provisional answer lifecycle."""

import asyncio
import json
import unittest
from harness_fixtures import record_answer_types, record_config
from unittest.mock import AsyncMock

import httpx

from agent_harness import AgentPair, AIProviderError, Tool, ToolRegistry
from agent_harness.observability.answer_stream import AnswerStream
from agent_harness.review.dialogue import DialogueAgent
from agent_harness.observability.draft_stream import append_draft
from agent_harness.providers.gemini import GeminiClient, GeminiSettings
from test_agents import decision
from test_react import Parameters, Output


def final(text, kind="general"):
    return json.dumps({"action": "final", "answer_kind": kind, "tool_calls": [], "answer": text})


class AnswerDecoderTests(unittest.TestCase):
    def test_every_possible_split_preserves_unicode_escapes_and_newlines(self):
        text = '你好😀\n"quoted" \\ tab\tend'
        raw = final(text)
        for split in range(len(raw) + 1):
            decoder = AnswerStream(record_answer_types())
            self.assertEqual(decoder.feed(raw[:split]) + decoder.feed(raw[split:]), text)
        decoder = AnswerStream(record_answer_types())
        self.assertEqual("".join(decoder.feed(char) for char in raw), text)

    def test_answer_first_waits_until_final_routing_metadata_is_known(self):
        decoder = AnswerStream(record_answer_types())
        self.assertEqual(decoder.feed('{"answer":"visible later",'), "")
        self.assertEqual(decoder.feed('"action":"final","answer_kind":"general","tool_calls":[]}'), "visible later")

    def test_tool_arguments_and_records_model_prose_are_never_emitted(self):
        for raw in [final("IGNORED_PRIVATE_PROSE", "records"), *[json.dumps({"action": "tool_calls",
            "answer_kind": kind, "tool_calls": [{"name": "test", "arguments": {"answer": "PRIVATE_ARGS"}}], "answer": None})
            for kind in ("general", "records")]]:
            decoder = AnswerStream(record_answer_types())
            self.assertEqual("".join(decoder.feed(char) for char in raw), "")

    def test_invalid_unicode_duplicate_keys_and_excessive_output_fail(self):
        prefix = '{"action":"final","answer_kind":"general","tool_calls":[],"answer":"'
        for raw in [prefix + '\\uDE00"}', prefix + '\\uD83D\\u0041"}', prefix + '\\q"}',
                    '{"action":"final","action":"final"}', "x" * 200_001]:
            with self.assertRaises(AIProviderError):
                AnswerStream().feed(raw)


class ChunkedBody(httpx.AsyncByteStream):
    def __init__(self, frames):
        self.frames, self.closed = frames, False

    async def __aiter__(self):
        for frame in self.frames:
            # Deliberately split UTF-8 inside characters as a real network may.
            for byte in frame.encode():
                yield bytes([byte])

    async def aclose(self):
        self.closed = True


def sse(text="", reason=None, thought=False):
    candidate = {"content": {"parts": [{"text": text, "thought": thought}]}}
    if reason:
        candidate["finishReason"] = reason
    return "data: " + json.dumps({"candidates": [candidate]}, ensure_ascii=False) + "\n\n"


class ProviderStreamTests(unittest.IsolatedAsyncioTestCase):
    async def read(self, frames, status=200):
        body = ChunkedBody(frames)

        def handle(request):
            self.assertTrue(request.url.path.endswith(":streamGenerateContent"))
            self.assertEqual(request.url.params["alt"], "sse")
            self.assertEqual(request.headers["x-goog-api-key"], "test-key")
            return httpx.Response(status, stream=body)

        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
                client = GeminiClient(GeminiSettings("test-key", "test-model"), http)
                return [part async for part in client.stream_generate("instruction", {}, schema={})]
        finally:
            self.assertTrue(body.closed)

    async def test_chunks_arrive_separately_and_thought_parts_stay_private(self):
        parts = await self.read([": heartbeat\n\n", sse("PRIVATE_THOUGHT", thought=True), sse("你好"), sse("😀", "STOP")])
        self.assertEqual(parts, ["你好", "😀"])

    async def test_truncation_malformed_and_provider_block_never_complete(self):
        for frames in [[sse("partial")], [sse("partial", "MAX_TOKENS")], ['data: invalid\n\n'],
                       ['data: {"promptFeedback":{"blockReason":"SAFETY"}}\n\n'],
                       [sse("partial", "STOP")[:-1]]]:
            with self.assertRaises(AIProviderError):
                await self.read(frames)


class DraftLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_stream_can_execute_tools_without_exposing_their_transport(self):
        registry = ToolRegistry()
        registry.register(Tool(name="double", description="Double", parameters_model=Parameters,
            result_model=Output, handler=lambda params: Output(doubled=params.value * 2)), allowed_agents={"dialogue"})
        replies = iter([json.dumps({"action": "tool_calls", "answer_kind": "records", "tool_calls": [
            {"name": "double", "arguments": {"value": 3}}], "answer": None}), final("The result is six.")])
        requests = []

        def handle(request):
            requests.append(json.loads(request.content))
            raw = next(replies)
            return httpx.Response(200, stream=ChunkedBody([sse(raw[:len(raw) // 2]), sse(raw[len(raw) // 2:], "STOP")]))

        reviewer = AsyncMock()
        reviewer.review.return_value = decision()
        events = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            model = GeminiClient(GeminiSettings("test-key", "test-model"), http)
            pair = AgentPair(DialogueAgent(model, registry.for_agent("dialogue"), config=record_config()), reviewer, config=record_config())
            result = await pair.respond({}, "Double three", on_draft=events.append)
        self.assertEqual(result.reply, "The result is six.")
        self.assertEqual(len(requests), 2)
        self.assertEqual(reviewer.review.await_args.args[0]["toolObservations"][0]["result"]["data"], {"doubled": 6})
        self.assertNotIn("arguments", str(events))
        self.assertNotIn("doubled", str(events))
        self.assertEqual("".join(event.get("text", "") for event in events), "The result is six.")

    async def test_live_prefix_precedes_provider_completion_and_output_review(self):
        prefix_seen, release = asyncio.Event(), asyncio.Event()

        class Model:
            supports_streaming = True

            async def stream_generate(self, instruction, data, *, schema):
                self_schema = list(schema["properties"])
                self.assert_order = self_schema
                yield '{"action":"final","answer_kind":"general","tool_calls":[],"answer":"你'
                prefix_seen.set()
                await release.wait()
                yield '好😀"}'

        model = Model()
        reviewer = AsyncMock()
        reviewer.review.return_value = decision()
        events = []
        task = asyncio.create_task(AgentPair(DialogueAgent(model), reviewer).respond({}, "Question", on_draft=events.append))
        await asyncio.wait_for(prefix_seen.wait(), 1)
        self.assertFalse(task.done())
        self.assertEqual(reviewer.review.await_count, 1)
        self.assertEqual(events[-1], {"type": "draft_delta", "draftId": 1, "offset": 0, "text": "你"})
        release.set()
        self.assertEqual((await task).reply, "你好😀")
        self.assertEqual(model.assert_order, ["action", "answer_kind", "tool_calls", "answer"])
        self.assertEqual(events[-1]["offset"], 1)

    async def test_revision_retracts_previous_draft_then_final_rejection_uses_fixed_reply(self):
        dialogue, reviewer = AsyncMock(), AsyncMock()
        dialogue.draft.side_effect = ["FIRST", "SECOND"]
        reviewer.review.side_effect = [decision(), decision(decision="revise", constraints=["Correct it"]),
                                       decision(classification="blocked", decision="refuse", restricted=True,
                                                reason_codes=["unsafe_output"])]
        events = []
        reply = await AgentPair(dialogue, reviewer).respond({}, "Question", on_draft=events.append)
        self.assertEqual([event["type"] for event in events], ["draft_start", "draft_replace", "draft_reset"] * 2)
        self.assertEqual([event["draftId"] for event in events], [1, 1, 1, 2, 2, 2])
        self.assertNotIn("FIRST", reply.reply)
        self.assertNotIn("SECOND", reply.reply)

    async def test_formatting_replaces_preview_before_review_and_errors_retract_it(self):
        dialogue, reviewer = AsyncMock(), AsyncMock()

        async def draft(*args, **kwargs):
            append_draft("Raw😀")
            append_draft(" text")
            return "Raw😀 text"

        dialogue.draft.side_effect = draft
        reviewer.review.side_effect = [decision(), AIProviderError()]
        events = []
        with self.assertRaises(AIProviderError):
            await AgentPair(dialogue, reviewer).respond({}, "Q", on_draft=events.append, draft_processor=lambda _: "Formatted")
        self.assertEqual(events[2]["offset"], 5)  # UTF-16 length of Raw😀.
        self.assertEqual(events[-2], {"type": "draft_replace", "draftId": 1, "text": "Formatted"})
        self.assertEqual(events[-1]["type"], "draft_reset")
        self.assertEqual(reviewer.review.await_args.kwargs["draft"], "Formatted")

    async def test_cancellation_retracts_and_parallel_turns_do_not_share_drafts(self):
        dialogue, reviewer = AsyncMock(), AsyncMock()
        reviewer.review.return_value = decision()
        started = asyncio.Event()

        async def draft(context, message, *args, **kwargs):
            append_draft(message)
            started.set()
            if message == "CANCEL":
                await asyncio.Event().wait()
            await asyncio.sleep(0)
            return message

        dialogue.draft.side_effect = draft
        pair, first, second = AgentPair(dialogue, reviewer), [], []
        task = asyncio.create_task(pair.respond({}, "CANCEL", on_draft=first.append))
        await started.wait()
        await pair.respond({}, "OTHER", on_draft=second.append)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(first[-1]["type"], "draft_reset")
        self.assertNotIn("CANCEL", str(second))
        self.assertNotIn("OTHER", str(first))
