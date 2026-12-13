"""Character limits include protocol/metadata and trim only full old turns."""

import json
import unittest

from pydantic import ValidationError

from agent_harness.conversation import (ContextBudgetExceeded, ContextBuilder, HistoryTurn, RecipientInfo,
                                        CollaborationMessage)
from agent_harness.conversation.execution.messages import ACTION_PROTOCOL
from agent_harness.conversation.definitions.specs import ContextSpec
from test_conversation_agents import request, resolved


def configured(*, history="user_visible", max_chars=24000, **changes):
    return resolved(**changes).model_copy(update={"context": ContextSpec(history=history, max_chars=max_chars)})


class ContextBuilderTests(unittest.TestCase):
    def test_counts_exact_logical_instruction_payload_and_schema_characters(self):
        spec = configured(prompt="Exact Unicode 指令。\n")
        prepared = ContextBuilder().build(spec, request('A "quoted" question\n第二行'))
        canonical = lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        self.assertEqual(prepared.instruction, spec.prompt + "\n\n" + ACTION_PROTOCOL)
        self.assertEqual(prepared.input_chars, len(prepared.instruction) + len(canonical(prepared.data)) + len(canonical(prepared.schema)))
        self.assertIn("指令", prepared.instruction)
        self.assertNotEqual(len(prepared.payload_json.encode("utf-8")), len(prepared.payload_json))

    def test_exact_limit_accepts_and_one_character_less_rejects_without_changing_input(self):
        call = request("Current task")
        required = ContextBuilder().build(configured(), call).input_chars
        self.assertEqual(ContextBuilder().build(configured(max_chars=required), call).input_chars, required)
        with self.assertRaises(ContextBudgetExceeded) as error:
            ContextBuilder().build(configured(max_chars=required - 1), call)
        self.assertEqual((error.exception.required_chars, error.exception.max_chars), (required, required - 1))

    def test_user_visible_adds_complete_pairs_and_keeps_current_task_separate(self):
        history = (HistoryTurn(user="Old question", assistant="Old final reply"),)
        call = request("Current question").model_copy(update={"history": history})
        prepared = ContextBuilder().build(configured(), call)
        self.assertEqual(prepared.data["history"], [{"user": "Old question", "assistant": "Old final reply"}])
        self.assertEqual(prepared.data["task"], "Current question")
        self.assertNotIn("Old question", prepared.instruction)
        self.assertEqual(prepared.history_turns, 1)

    def test_none_omits_supplied_history_but_keeps_explicit_messages(self):
        message = CollaborationMessage(sender="beta", recipient="alpha", content="Explicit fact")
        call = request(messages=(message,)).model_copy(update={"history": (HistoryTurn(user="private", assistant="old"),)})
        prepared = ContextBuilder().build(configured(history="none"), call)
        self.assertNotIn("history", prepared.data)
        self.assertEqual(prepared.data["messages"], [message.model_dump()])
        self.assertEqual(prepared.history_turns, 0)

    def test_trims_oldest_whole_turns_to_the_newest_contiguous_suffix(self):
        history = tuple(HistoryTurn(user=f"Question {index}", assistant="Reply " + "字" * 20) for index in range(3))
        base = request("Current").model_copy(update={"history": history[1:]})
        limit = ContextBuilder().build(configured(), base).input_chars
        prepared = ContextBuilder().build(configured(max_chars=limit), base.model_copy(update={"history": history}))
        self.assertEqual(prepared.history_turns, 2)
        self.assertEqual(prepared.data["history"], [turn.model_dump() for turn in history[1:]])
        self.assertEqual(prepared.input_chars, limit)

    def test_oversized_recent_history_is_dropped_without_selecting_older_turns(self):
        base = request("Current")
        old = HistoryTurn(user="Small", assistant="Small")
        recent = HistoryTurn(user="Recent", assistant="x" * 4000)
        limit = ContextBuilder().build(configured(), base).input_chars + 100
        prepared = ContextBuilder().build(configured(max_chars=limit), base.model_copy(update={"history": (old, recent)}))
        self.assertNotIn("history", prepared.data)
        self.assertEqual(prepared.history_turns, 0)
        self.assertEqual(prepared.data["task"], "Current")

    def test_required_protocol_messages_and_recipient_metadata_are_never_trimmed(self):
        message = CollaborationMessage(sender="beta", recipient="alpha", content="Fact " * 100)
        recipient = RecipientInfo(id="beta", description="A collaborator " * 30)
        spec = configured(recipients=("beta",))
        call = request(messages=(message,))
        prepared = ContextBuilder().build(spec, call, recipients=(recipient,))
        with self.assertRaises(ContextBudgetExceeded):
            ContextBuilder().build(configured(max_chars=prepared.input_chars - 1, recipients=("beta",)), call, recipients=(recipient,))
        self.assertEqual(prepared.data["messages"][0]["content"], message.content)
        self.assertEqual(prepared.data["recipients"][0]["description"], recipient.description)

    def test_copies_cannot_mutate_prepared_context_and_history_is_deeply_immutable(self):
        history = HistoryTurn(user="Question", assistant="Reply")
        call = request().model_copy(update={"history": (history,)})
        prepared = ContextBuilder().build(configured(), call)
        data = prepared.data
        data["history"][0]["assistant"] = "Changed"
        schema = prepared.schema
        schema.clear()
        self.assertEqual(prepared.data["history"][0]["assistant"], "Reply")
        self.assertTrue(prepared.schema)
        with self.assertRaises(ValidationError):
            history.assistant = "Changed"

    def test_catalog_and_message_permissions_are_checked_before_building(self):
        with self.assertRaises(ValueError):
            ContextBuilder().build(configured(), request(), recipients=(RecipientInfo(id="beta", description="Other"),))
        with self.assertRaises(ValueError):
            ContextBuilder().build(configured(), request(messages=(CollaborationMessage(sender="beta", recipient="gamma", content="Other"),)))
