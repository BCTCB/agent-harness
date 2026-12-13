"""Unapproved content never crosses the delivery boundary or enters history."""

import asyncio
from copy import deepcopy
import json
import io
from pathlib import Path
import tempfile
from datetime import datetime, timezone
import unittest

from agent_harness.conversation import (ConversationRuntime, DeliverySpec, EventEmitter,
    RuntimeServices, SQLiteSessionStore, load_definition)
from agent_harness.conversation import InMemorySessionStore, Turn, SessionStoreError
from agent_harness.conversation.definitions.compiler import _content_hash
from agent_harness.conversation.delivery import validate_delivery_audit
from agent_harness.conversation.delivery.quality import NumberFactCheck
from agent_harness.conversation.definitions.specs import ContextSpec, RuntimeSpec
from agent_harness.errors import AIUnavailable
from agent_harness.cli.chat import chat
from agent_harness.cli.rendering import Renderer


PACK = Path(__file__).resolve().parents[1]/"examples/definitions/learning"


def reply(text):
    return json.dumps({"action": "reply", "content": text})


def definition(*, maximum=8, timeout=30, revisions=1, fractions=True):
    team = load_definition(PACK/"team.json", model_profiles={"default"})
    agents = []
    for agent in team.agents:
        agent = agent.model_copy(update={"context": ContextSpec(history="user_visible")})
        agent = agent.model_copy(update={"content_hash": _content_hash(agent.model_dump(mode="json", exclude={"content_hash"}))})
        agents.append(agent)
    team = team.model_copy(update={"agents": tuple(agents),
        "runtime": RuntimeSpec(max_model_calls_per_turn=maximum, timeout_seconds=timeout),
        "delivery": DeliverySpec(reviewer_agent="checker", instruction="Check facts, constraints and fulfillment from the supplied evidence.",
                                 max_revisions=revisions, fraction_equalities=fractions)})
    return team.model_copy(update={"content_hash": _content_hash(team.model_dump(mode="json", exclude={"content_hash"}))})


def verdict(data, decision="allow", *, knowledge="passed", candidate_id=None, fabricated=False):
    assessment = {"status": "passed", "reason": "The observed candidate meets this criterion.",
                  "evidence": [{"source": "candidate", "excerpt": "FABRICATED_FRAGMENT" if fabricated else data["candidate"]}]}
    result = {"candidate_id": candidate_id or data["candidate_id"], "decision": decision,
              "knowledge_correctness": deepcopy(assessment), "constraint_adherence": deepcopy(assessment),
              "task_fulfillment": deepcopy(assessment), "feedback": "Use supported facts and honor the user's constraints."}
    result["knowledge_correctness"]["status"] = knowledge
    return json.dumps(result)


class Sequence:
    def __init__(self, steps):
        self.steps, self.requests = list(steps), []

    async def generate(self, instruction, data, *, schema=None):
        self.requests.append((instruction, deepcopy(data)))
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step):
            result = step(data)
            return await result if asyncio.iscoroutine(result) else result
        return step


class DeliveryGateTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, client, *, team=None, checks=(), protocol_retries=0, store=None, events=None):
        runtime = ConversationRuntime(RuntimeServices({"default": client}), store=store, protocol_retries=protocol_retries, events=events)
        self.addAsyncCleanup(runtime.aclose)
        session = await runtime.create_session(team or definition())
        result = await runtime.respond(session.session_id, "Explain equal fractions and respect my limits.", content_checks=checks)
        return runtime, session, result, await runtime.store.get_turn(result.turn_id)

    async def test_false_fraction_is_revised_before_any_review_and_only_approved_text_is_published(self):
        client = Sequence([reply("1/4 = 2/4"), reply("1/2 = 2/4"), verdict])
        _, _, result, turn = await self.run_case(client)
        self.assertEqual((result.status, result.reply, result.model_calls), ("completed", "1/2 = 2/4", 3))
        self.assertEqual([r.decision for r in turn.delivery_checks], ["revise", "allow"])
        self.assertEqual([c.purpose for c in turn.calls], ["conversation", "conversation", "delivery_review"])
        self.assertEqual([m.content for m in turn.messages if m.kind == "reply" and m.recipient is None], ["1/2 = 2/4"])
        self.assertEqual(turn.delivery_checks[0].checks[0].status, "failed")
        self.assertNotIn("stage", client.requests[0][1])
        self.assertEqual(client.requests[-1][1]["stage"], "delivery_review")
        self.assertEqual(client.requests[-1][1]["candidate_id"], turn.calls[1].call_id)

    async def test_review_revision_keeps_completed_consultation_and_never_replays_it(self):
        client = Sequence(['{"action":"delegate","recipient":"checker","content":"Consult first"}', reply("Consultation result"),
                           reply("Draft needing improvement"), lambda data: verdict(data, "revise", knowledge="unknown"),
                           reply("Improved supported draft"), verdict])
        _, _, result, turn = await self.run_case(client)
        self.assertEqual((result.status, result.reply, result.model_calls), ("completed", "Improved supported draft", 6))
        self.assertEqual(len([m for m in turn.messages if m.kind == "delegate"]), 1)
        revised = client.requests[4][1]
        self.assertEqual(len(revised["delegation_results"]), 1)
        self.assertEqual(revised["recipients"], [])
        self.assertEqual(revised["delivery_feedback"]["review"]["decision"], "revise")
        self.assertEqual([r.decision for r in turn.delivery_checks], ["revise", "allow"])

    async def test_repeated_content_failure_exhausts_revision_and_never_enters_successful_history(self):
        client = Sequence([reply("1/4 = 2/4"), reply("1/4 = 2/4"), reply("A new request"), verdict])
        runtime, session, result, turn = await self.run_case(client)
        self.assertEqual((result.status, result.error_code, result.reply), ("failed", "delivery_rejected", None))
        self.assertEqual(result.model_calls, 2)
        self.assertEqual([r.decision for r in turn.delivery_checks], ["revise", "refuse"])
        self.assertFalse(any(m.kind == "reply" and m.recipient is None for m in turn.messages))
        followup = await runtime.respond(session.session_id, "A completely new request")
        self.assertEqual(followup.status, "completed")
        self.assertNotIn("history", client.requests[2][1])

    async def test_explicit_review_refusal_is_terminal_without_spending_a_revision(self):
        client = Sequence([reply("Unverifiable assertion"), lambda data: verdict(data, "refuse", knowledge="unknown")])
        _, _, result, turn = await self.run_case(client)
        self.assertEqual((result.status, result.error_code, result.model_calls), ("failed", "delivery_rejected", 2))
        self.assertEqual(turn.delivery_checks[0].decision, "refuse")

    async def test_ambiguous_inline_fraction_gets_specific_repair_guidance_without_relaxing_check(self):
        ambiguous = 'Use “multiply both terms”: 1/2 = 2/4.\n2/3 = 4/6'
        repaired = 'Use “multiply both terms”.\n1/2 = 2/4\n2/3 = 4/6'
        client = Sequence([reply(ambiguous), reply(repaired), verdict])
        _, _, result, turn = await self.run_case(client)
        self.assertEqual((result.status, result.reply, result.model_calls), ("completed", repaired, 3))
        self.assertEqual(turn.delivery_checks[0].checks[0].status, "not_evaluated")
        self.assertEqual(turn.delivery_checks[1].checks[0].status, "passed")
        instruction = client.requests[1][0]
        self.assertIn("EVERY asserted fraction equality on a separate line", instruction)
        self.assertIn("anywhere on the same line", instruction)
        self.assertNotIn("expected", repr(client.requests[1][1]))

    async def test_time_limit_is_not_replaced_by_shorter_activity_duration(self):
        check = NumberFactCheck(kind="number_fact", id="limit", label="Day3", expected=10, unit="minutes")
        client = Sequence([reply("Plan 9 minutes. Day3:9minutes"), reply("Plan 9 minutes. Day3:10minutes"), verdict])
        _, _, result, turn = await self.run_case(client, team=definition(fractions=False), checks=(check,))
        self.assertEqual((result.status, result.reply, result.model_calls), ("completed", "Plan 9 minutes. Day3:10minutes", 3))
        self.assertEqual(turn.delivery_checks[0].checks[0].status, "failed")
        self.assertEqual(turn.delivery_checks[1].checks[0].status, "passed")
        self.assertIn("upper limit from a shorter planned duration", client.requests[1][0])
        self.assertIn("A failed observed number is incorrect", client.requests[1][0])
        self.assertNotIn("expected", repr(client.requests[1][1]))

    async def test_unknown_required_check_cannot_be_approved_by_a_permissive_reviewer(self):
        check = NumberFactCheck(kind="number_fact", id="limit", label="Limit", expected=8, unit="minutes")
        client = Sequence([reply("No explicit number"), reply("Still no number")])
        _, _, result, turn = await self.run_case(client, checks=(check,))
        self.assertEqual(result.error_code, "delivery_rejected")
        self.assertTrue(all(r.checks[0].status == "not_evaluated" for r in turn.delivery_checks))
        self.assertFalse(any(c.purpose == "delivery_review" for c in turn.calls))

    async def test_invalid_review_id_evidence_or_unknown_allow_fails_closed(self):
        for review in (lambda data: verdict(data, candidate_id="another-candidate"),
                       lambda data: verdict(data, fabricated=True),
                       lambda data: verdict(data, knowledge="unknown"),
                       lambda data: '{"action":"delegate","recipient":"tutor","content":"bypass"}'):
            client = Sequence([reply("Correct candidate"), review])
            _, _, result, turn = await self.run_case(client)
            self.assertEqual((result.status, result.reply), ("failed", None))
            self.assertEqual(turn.calls[-1].purpose, "delivery_review")
            self.assertEqual(turn.calls[-1].status, "failed")

    async def test_model_mutation_cannot_change_authoritative_review_inputs(self):
        def mutate(data):
            data["candidate"] = "A different candidate"
            return verdict(data)
        _, _, result, _ = await self.run_case(Sequence([reply("Original candidate"), mutate]))
        self.assertEqual((result.status, result.reply), ("failed", None))

    async def test_review_protocol_recovery_is_charged_and_has_separate_ids(self):
        client = Sequence([reply("Correct candidate"), lambda data: '{', verdict])
        _, _, result, turn = await self.run_case(client, protocol_retries=1)
        self.assertEqual((result.status, result.model_calls), ("completed", 3))
        self.assertEqual([c.status for c in turn.calls], ["completed", "failed", "completed"])
        self.assertEqual(turn.calls[2].previous_call_id, turn.calls[1].call_id)
        self.assertEqual(turn.calls[2].candidate_call_id, turn.calls[0].call_id)

    async def test_review_revisions_share_original_call_budget(self):
        client = Sequence([reply("Candidate"), lambda data: verdict(data, "revise", knowledge="unknown")])
        _, _, result, turn = await self.run_case(client, team=definition(maximum=2))
        self.assertEqual((result.status, result.error_code, result.model_calls), ("failed", "model_call_budget_exceeded", 2))
        self.assertIsNone(result.reply)
        self.assertEqual(turn.delivery_checks[-1].decision, "revise")

    async def test_cancelled_or_timed_out_review_never_releases_a_candidate(self):
        entered = asyncio.Event()
        async def wait(data):
            entered.set()
            await asyncio.sleep(10)
        client = Sequence([reply("Unapproved pending candidate"), wait])
        async with ConversationRuntime(RuntimeServices({"default": client})) as runtime:
            session = await runtime.create_session(definition())
            task = asyncio.create_task(runtime.respond(session.session_id, "A request"))
            await asyncio.wait_for(entered.wait(), 1)
            running = (await runtime.store.list_turns(session.session_id))[0]
            self.assertEqual((running.status, running.reply), ("running", None))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            cancelled = (await runtime.store.list_turns(session.session_id))[0]
            self.assertEqual(cancelled.status, "cancelled")
            self.assertEqual(cancelled.calls[-1].purpose, "delivery_review")
            self.assertFalse(any(m.kind == "reply" and m.recipient is None for m in cancelled.messages))
        timed = Sequence([reply("Pending"), wait])
        _, _, result, _ = await self.run_case(timed, team=definition(timeout=.03))
        self.assertEqual((result.error_code, result.reply), ("timeout", None))

    async def test_provider_failure_during_review_does_not_return_the_draft(self):
        _, _, result, _ = await self.run_case(Sequence([reply("Pending"), AIUnavailable()]))
        self.assertEqual((result.status, result.reply, result.error_code), ("failed", None, "model_unavailable"))

    async def test_metadata_and_public_result_do_not_expose_rejected_drafts_or_review_feedback(self):
        events = []
        client = Sequence([reply("PRIVATE_REJECTED_DRAFT"), lambda data: verdict(data, "revise", knowledge="unknown"),
                           reply("Approved final"), verdict])
        _, _, result, _ = await self.run_case(client, events=EventEmitter([events.append], trace=False))
        metadata = json.dumps([e.model_dump(mode="json") for e in events])
        self.assertNotIn("PRIVATE_REJECTED_DRAFT", metadata)
        self.assertNotIn("Approved final", metadata)
        self.assertNotIn("PRIVATE_REJECTED_DRAFT", result.model_dump_json())
        self.assertIn("delivery_checked", [e.kind for e in events])

    async def test_requirements_stay_host_owned_and_review_sees_retained_user_history(self):
        client = Sequence([reply("Limit: 8 minutes"), verdict, reply("Limit: 8 minutes"), verdict])
        runtime, session, first, _ = await self.run_case(client)
        check = NumberFactCheck(kind="number_fact", id="limit", label="Limit", expected=8, unit="minutes")
        second = await runtime.respond(session.session_id, "Keep my previous limit", content_checks=(check,))
        self.assertEqual((first.status, second.status), ("completed", "completed"))
        review = client.requests[-1][1]
        self.assertEqual(len(review["history"]), 1)
        self.assertNotIn('"expected"', json.dumps(review))
        self.assertNotIn('"expected"', json.dumps(client.requests[-2][1]))

    async def test_sqlite_restore_preserves_gate_and_rejects_a_changed_final_reply(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"sessions.sqlite3"
            async with SQLiteSessionStore(path) as store:
                client = Sequence([reply("1/2 = 2/4"), verdict])
                async with ConversationRuntime(RuntimeServices({"default": client}), store=store) as runtime:
                    session = await runtime.create_session(definition())
                    first = await runtime.respond(session.session_id, "Explain fractions")
                    saved = await store.get_turn(first.turn_id)
                    self.assertEqual(first.status, "completed")
                    with self.assertRaises(ValueError):
                        validate_delivery_audit(saved.model_copy(update={"reply": "A different reply"}), session.team.delivery)
            async with SQLiteSessionStore(path) as store:
                client = Sequence([reply("1/2 = 2/4"), verdict])
                async with ConversationRuntime(RuntimeServices({"default": client}), store=store) as runtime:
                    restored = await runtime.restore_session(session.session_id)
                    self.assertIsNotNone(restored.team.delivery)
                    result = await runtime.respond(restored.session_id, "Continue")
                    self.assertEqual((result.status, result.model_calls), ("completed", 2))
                    self.assertEqual((await store.get_turn(first.turn_id)).delivery_checks, saved.delivery_checks)

    async def test_both_stores_refuse_completed_turns_without_gate_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            for store in (InMemorySessionStore(), SQLiteSessionStore(Path(directory)/"test.sqlite3")):
                try:
                    async with ConversationRuntime(RuntimeServices({"default": Sequence([])}), store=store) as runtime:
                        session = await runtime.create_session(definition())
                        now = datetime.now(timezone.utc)
                        running = Turn(session_id=session.session_id, turn_id="unapproved-turn", user_message="A task", status="running", started_at=now)
                        await store.begin_turn(running)
                        finished = Turn(session_id=session.session_id, turn_id=running.turn_id, user_message=running.user_message,
                            status="completed", started_at=now, finished_at=now, reply="Unreviewed", model_calls=0)
                        with self.assertRaises(SessionStoreError):
                            await store.finish_turn(finished)
                        cancelled = Turn(session_id=session.session_id, turn_id=running.turn_id, user_message=running.user_message,
                            status="cancelled", started_at=now, finished_at=now, error_code="cancelled", error_message="Cancelled.")
                        await store.finish_turn(cancelled)
                finally:
                    if isinstance(store, SQLiteSessionStore):
                        await store.aclose()

    async def test_chat_retry_retains_original_host_content_requirements(self):
        check = NumberFactCheck(kind="number_fact", id="limit", label="Limit", expected=5, unit="minutes")
        client = Sequence([reply("No limit"), reply("Still missing"), reply("Limit: 5 minutes"), verdict])
        runtime, session, result, _ = await self.run_case(client, checks=(check,))
        self.assertEqual(result.status, "failed")
        await chat(runtime, session, stdin=io.StringIO("/retry\n/exit\n"),
                   renderer=Renderer(io.StringIO(), io.StringIO()), new_session=None)
        turns = await runtime.store.list_turns(session.session_id)
        self.assertEqual(turns[-1].status, "completed")
        self.assertEqual(turns[-1].content_requirements, (check,))


if __name__ == "__main__":
    unittest.main()
