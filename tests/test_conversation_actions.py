"""Conversation action types, provider schema and parser share one contract."""

import json
import unittest

from pydantic import TypeAdapter, ValidationError

from agent_harness import AIProviderError
from agent_harness.conversation import (ActionPermissionError, ActionValidationError, AgentAction, AgentCallInput,
                                        CallBudget, CollaborationMessage, DelegateAction, ReplyAction,
                                        action_schema, parse_action)


class ConversationActionTests(unittest.TestCase):
    def test_reply_and_delegate_parse_exact_content_without_rewriting(self):
        for data, kind in [({"action": "reply", "content": "  Answer.\n"}, ReplyAction),
                           ({"action": "delegate", "recipient": "beta", "content": "  Question?\n"}, DelegateAction)]:
            action = parse_action(json.dumps(data), allowed_recipients=("beta",))
            self.assertIsInstance(action, kind)
            self.assertEqual(action.model_dump(), data)

    def test_malformed_unknown_incomplete_and_extra_fields_fail_without_fallback(self):
        invalid = ["", "not JSON", "[]", "null", '"reply"', '{}',
                   '```json\n{"action":"reply","content":"answer"}\n```',
                   '{"action":"reply","content":"answer"} trailing text',
                   '{"action":"final","content":"answer"}', '{"content":"answer"}',
                   '{"action":"reply"}', '{"action":"delegate","content":"question"}',
                   '{"action":"reply","content":null}', '{"action":"reply","content":7}',
                   json.dumps({"action": "reply", "content": " \n\t"}),
                   json.dumps({"action": "delegate", "recipient": "beta", "content": " "}),
                   '{"action":"delegate","recipient":"Beta","content":"question"}',
                   '{"action":"delegate","recipient":true,"content":"question"}',
                   '{"action":"reply","recipient":"beta","content":"answer"}',
                   '{"action":"reply","recipient":null,"content":"answer"}',
                   '{"action":"reply","sender":"beta","content":"answer"}',
                   '{"action":"reply","content":"answer","api_key":"SENSITIVE_MARKER"}',
                   '{"action":"reply","content":"\\ud800"}', None, {}, 1]
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(ActionValidationError) as error:
                parse_action(raw)
            self.assertIsInstance(error.exception, AIProviderError)
            self.assertNotIn("SENSITIVE_MARKER", str(error.exception))

    def test_duplicate_fields_and_nonfinite_numbers_are_rejected_even_in_unknown_fields(self):
        for raw in ('{"action":"reply","action":"delegate","recipient":"beta","content":"question"}',
                    '{"action":"reply","content":"first","content":"second"}',
                    '{"action":"reply","content":"answer","extra":{"key":1,"key":2}}',
                    '{"action":"reply","content":"answer","extra":NaN}',
                    '{"action":"reply","content":"answer","extra":1e999}',
                    '[' * 1200 + '0' + ']' * 1200):
            with self.subTest(raw=raw[:100]), self.assertRaises(ActionValidationError):
                parse_action(raw)

    def test_permission_validation_matches_the_dynamic_schema(self):
        valid = '{"action":"delegate","recipient":"beta","content":"question"}'
        self.assertEqual(parse_action(valid, allowed_recipients=("beta",)).recipient, "beta")
        for recipients in ((), ("gamma",)):
            with self.subTest(recipients=recipients), self.assertRaises(ActionPermissionError):
                parse_action(valid, allowed_recipients=recipients)
        self.assertEqual(action_schema(()), ReplyAction.model_json_schema())
        schema = action_schema(("beta",))
        self.assertEqual(schema["$defs"]["DelegateAction"]["properties"]["recipient"]["enum"], ["beta"])

    def test_schema_is_generated_from_types_and_returned_as_independent_data(self):
        self.assertEqual(action_schema(), TypeAdapter(AgentAction).json_schema())
        schema = action_schema(("beta",))
        for name in ("DelegateAction", "ReplyAction"):
            self.assertFalse(schema["$defs"][name]["additionalProperties"])
            self.assertIn("action", schema["$defs"][name]["required"])
            self.assertIn("content", schema["$defs"][name]["required"])
        self.assertEqual(schema["$defs"]["DelegateAction"]["required"], ["action", "recipient", "content"])
        self.assertNotIn("recipient", schema["$defs"]["ReplyAction"]["properties"])
        schema["$defs"]["DelegateAction"]["properties"]["recipient"]["enum"].append("extra")
        self.assertEqual(action_schema(("beta",))["$defs"]["DelegateAction"]["properties"]["recipient"]["enum"], ["beta"])

    def test_action_and_call_inputs_are_strict_and_immutable(self):
        action = parse_action('{"action":"reply","content":"answer"}')
        with self.assertRaises(ValidationError):
            action.content = "changed"
        for changes in ({"remaining_model_calls": True}, {"remaining_model_calls": 0},
                        {"remaining_seconds": float("inf")}, {"remaining_seconds": 0},
                        {"remaining_seconds": "10"}, {"depth": -1}, {"depth": 3}, {"max_depth": True}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                CallBudget(**{**dict(remaining_model_calls=4, remaining_seconds=10, depth=0, max_depth=2), **changes})
        budget = CallBudget(remaining_model_calls=4, remaining_seconds=10, depth=0, max_depth=2)
        self.assertTrue(budget.can_delegate)
        self.assertFalse(CallBudget(remaining_model_calls=1, remaining_seconds=10, depth=0, max_depth=2).can_delegate)
        self.assertFalse(CallBudget(remaining_model_calls=4, remaining_seconds=10, depth=2, max_depth=2).can_delegate)
        request = AgentCallInput(task="Question", budget=budget,
                                 messages=(CollaborationMessage(sender="beta", recipient="alpha", content="Fact"),))
        with self.assertRaises(ValidationError):
            request.messages[0].content = "changed"
        with self.assertRaises(ValidationError):
            request.budget.depth = 2
        with self.assertRaises(ValidationError):
            AgentCallInput(task="Question", budget=budget, messages=[])
