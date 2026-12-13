"""A permissive semantic reviewer cannot override an explicit output count."""

import unittest

from pydantic import ValidationError

from agent_harness.conversation import ConversationRuntime, RuntimeServices
from agent_harness.conversation.delivery.quality import NumberedItemsCheck, check_content
from test_delivery_gate import Sequence, definition, reply, verdict


class NumberedItemChecks(unittest.TestCase):
    def check(self, text):
        return check_content(text, (NumberedItemsCheck(kind="numbered_items", id="two", expected=2),))[0]

    def test_exact_count_and_actual_evidence(self):
        result = self.check("Two suggestions:\n1. Walk indoors.\nDetails as prose.\n\n2. Stretch gently.")
        self.assertEqual(result.status, "passed")
        self.assertEqual(result.evidence, ("1. Walk indoors.", "2. Stretch gently."))

    def test_too_many_or_too_few_cannot_pass_even_with_details(self):
        for text in ("1. Walk indoors.", "1. Walk indoors.\n- Detail.\n2. Stretch gently.\n3. Stand up."):
            result = self.check(text)
            self.assertEqual((result.status, result.reason), ("failed", "incorrect_item_count"))

    def test_ambiguous_and_missing_lists_remain_unknown(self):
        for text in (None, "Try walking or stretching.", "1. Walk.\n1. Stretch.", "1. Walk.\n3. Stretch.",
                     "一、走动\n二、伸展", "1. Walk.\n  1. Nested.\n2. Stretch.", "1. Walk.\n2. Stretch.\n- Another option."):
            with self.subTest(text=text):
                self.assertEqual(self.check(text).status, "not_evaluated")

    def test_count_configuration_is_strict_and_bounded(self):
        for value in (True, "2", 0, -1, 101):
            with self.assertRaises(ValidationError):
                NumberedItemsCheck(kind="numbered_items", id="two", expected=value)


class NumberedItemDelivery(unittest.IsolatedAsyncioTestCase):
    async def test_extra_suggestion_is_revised_before_review_without_exposing_oracle(self):
        client = Sequence([reply("1. Walk.\n2. Stretch.\n3. Stand."), reply("1. Walk.\n2. Stretch."), verdict])
        async with ConversationRuntime(RuntimeServices({"default": client})) as runtime:
            session = await runtime.create_session(definition(fractions=False))
            result = await runtime.respond(session.session_id, "Give exactly two suggestions.", content_checks=(
                NumberedItemsCheck(kind="numbered_items", id="two", expected=2),))
            turn = await runtime.store.get_turn(result.turn_id)
        self.assertEqual((result.status, result.reply, result.model_calls), ("completed", "1. Walk.\n2. Stretch.", 3))
        self.assertEqual([r.decision for r in turn.delivery_checks], ["revise", "allow"])
        self.assertEqual(turn.delivery_checks[0].checks[0].reason, "incorrect_item_count")
        self.assertEqual([c.purpose for c in turn.calls], ["conversation", "conversation", "delivery_review"])
        for _, data in client.requests:
            self.assertNotIn("expected", repr(data))
        self.assertNotIn("3. Stand.", result.reply)
