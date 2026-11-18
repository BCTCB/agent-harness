"""Progress reflects real stages and is isolated across concurrent agent turns."""

import asyncio
import unittest
from unittest.mock import AsyncMock

from agent_harness import AgentPair, ReviewDecision


def approved(**overrides):
    return ReviewDecision(**{"classification": "ok", "decision": "allow", "restricted": False,
        "escalation_recommended": False, "reason_codes": [], "constraints": [], **overrides})


class ProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_revision_events_are_reported_without_draft_or_feedback_data(self):
        dialogue, reviewer = AsyncMock(), AsyncMock()
        dialogue.draft.side_effect = ["PRIVATE_DRAFT", "Reviewed answer"]
        reviewer.review.side_effect = [approved(), approved(decision="revise", constraints=["PRIVATE_FEEDBACK"]), approved()]
        stages = []
        result = await AgentPair(dialogue, reviewer).respond({}, "PRIVATE_MESSAGE", on_event=stages.append)
        self.assertEqual(stages, ["input_review", "generating", "output_review", "revising", "output_review"])
        self.assertEqual(result.reply, "Reviewed answer")
        self.assertNotIn("PRIVATE", str(stages))

    async def test_concurrent_callbacks_are_never_shared(self):
        dialogue, reviewer = AsyncMock(), AsyncMock()
        dialogue.draft.return_value = "Answer"

        async def review(*args, **kwargs):
            await asyncio.sleep(0)
            return approved()

        reviewer.review.side_effect = review
        pair = AgentPair(dialogue, reviewer)
        first, second = [], []
        await asyncio.gather(pair.respond({}, "First", on_event=first.append), pair.respond({}, "Second", on_event=second.append))
        self.assertEqual(first, ["input_review", "generating", "output_review"])
        self.assertEqual(second, first)
        await pair.respond({}, "No callback")
        self.assertEqual(len(first), 3)
