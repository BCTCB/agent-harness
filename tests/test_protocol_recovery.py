"""Explicit recovery is bounded, charged, traceable and never replays actions."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from agent_harness.cli.live_acceptance import run_acceptance
from agent_harness.conversation import ConversationRuntime, EventEmitter, RuntimeServices, SQLiteSessionStore, load_definition
from agent_harness.conversation.evaluation.acceptance import AcceptanceError, LedgerTransport
from agent_harness.conversation.definitions.compiler import _content_hash
from agent_harness.conversation.definitions.specs import RuntimeSpec
from agent_harness.observability.diagnostics import ModelFailure
from agent_harness.errors import AIProviderError, AIUnavailable
from test_deepseek_strict_actions import completion, SECRET


PACK = Path(__file__).resolve().parents[1]/"examples/definitions/learning"
GOOD = '{"action":"reply","content":"Approved protocol result"}'
BAD = '{"action":"reply","content":"UNTRUSTED_FAILURE_TEXT","recipient":null}'


def definition(*, maximum=8, timeout=30):
    team = load_definition(PACK/"team.json", model_profiles={"default"})
    team = team.model_copy(update={"runtime": RuntimeSpec(max_model_calls_per_turn=maximum, timeout_seconds=timeout)})
    return team.model_copy(update={"content_hash": _content_hash(team.model_dump(mode="json", exclude={"content_hash"}))})


class Sequence:
    def __init__(self, steps):
        self.steps, self.requests = list(steps), []

    async def generate(self, instruction, data, *, schema):
        self.requests.append((instruction, data))
        item = self.steps.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return await item()
        return item


class ProtocolRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, client, *, retries=0, team=None, events=None, store=None):
        runtime = ConversationRuntime(RuntimeServices({"default": client}), protocol_retries=retries, events=events, store=store)
        self.addAsyncCleanup(runtime.aclose)
        session = await runtime.create_session(team if team is not None else definition())
        result = await runtime.respond(session.session_id, "Original user request")
        return result, await runtime.store.get_turn(result.turn_id)

    async def test_default_zero_retains_fail_closed_behavior(self):
        client = Sequence([BAD, GOOD])
        result, _ = await self.run_case(client)
        self.assertEqual((result.status, result.model_calls), ("failed", 1))
        self.assertEqual(len(client.requests), 1)

    async def test_retry_has_a_new_call_id_charges_budget_and_keeps_failed_evidence(self):
        client = Sequence([BAD, GOOD])
        events = []
        result, turn = await self.run_case(client, retries=1, events=EventEmitter([events.append], trace=False))
        self.assertEqual((result.status, result.reply, result.model_calls), ("completed", "Approved protocol result", 2))
        self.assertEqual([c.status for c in turn.calls], ["failed", "completed"])
        self.assertNotEqual(turn.calls[0].call_id, turn.calls[1].call_id)
        self.assertEqual(turn.calls[1].previous_call_id, turn.calls[0].call_id)
        self.assertEqual(turn.calls[0].failure.stage, "action_schema")
        self.assertEqual(len([m for m in turn.messages if m.kind == "request"]), 1)
        self.assertEqual(client.requests[0][1]["budget"]["remaining_model_calls"], 8)
        self.assertEqual(client.requests[1][1]["budget"]["remaining_model_calls"], 7)
        self.assertIn("invalid_action", client.requests[1][0])
        self.assertNotIn("UNTRUSTED_FAILURE_TEXT", json.dumps(client.requests))
        self.assertIn("agent_failed", [e.kind for e in events])
        self.assertEqual([e.kind for e in events if e.kind.startswith("turn_")], ["turn_started", "turn_completed"])

    async def test_recovery_limit_and_original_budget_independently_terminate(self):
        for retries, maximum, expected in ((2, 8, 3), (3, 1, 1), (3, 2, 2)):
            client = Sequence([BAD]*8)
            result, turn = await self.run_case(client, retries=retries, team=definition(maximum=maximum))
            self.assertEqual((result.status, result.reply, result.model_calls), ("failed", None, expected))
            self.assertEqual(len(client.requests), expected)
            self.assertTrue(all(c.status == "failed" for c in turn.calls))

    async def test_permission_http_transport_and_outer_response_failures_never_retry(self):
        failures = [
            '{"action":"delegate","recipient":"unregistered","content":"question"}',
            AIUnavailable(failure=ModelFailure(stage="transport", reason="timeout", provider="deepseek")),
            AIProviderError(failure=ModelFailure(stage="http", reason="http_status", http_status=400)),
            AIProviderError(failure=ModelFailure(stage="response_json", reason="invalid_json")),
        ]
        for failure in failures:
            client = Sequence([failure, GOOD])
            result, _ = await self.run_case(client, retries=3)
            self.assertEqual(result.status, "failed")
            self.assertEqual(len(client.requests), 1)

    async def test_completed_child_is_not_reexecuted_when_parent_output_needs_recovery(self):
        client = Sequence(['{"action":"delegate","recipient":"checker","content":"Consult"}', GOOD, BAD, GOOD])
        result, turn = await self.run_case(client, retries=1)
        self.assertEqual((result.status, result.model_calls), ("completed", 4))
        self.assertEqual([data["agent_id"] for _, data in client.requests], ["tutor", "checker", "tutor", "tutor"])
        self.assertEqual(len(client.requests[-1][1]["delegation_results"]), 1)
        self.assertEqual(len([m for m in turn.messages if m.kind == "delegate"]), 1)
        self.assertEqual(len([m for m in turn.messages if m.kind == "reply"]), 2)

    async def test_recovery_mode_reserves_calls_to_finish_active_parent_frames(self):
        client = Sequence([BAD, '{"action":"delegate","recipient":"checker","content":"Consult"}', GOOD, GOOD])
        result, _ = await self.run_case(client, retries=1, team=definition(maximum=5))
        self.assertEqual((result.status, result.model_calls), ("completed", 4))
        # Two calls remain before the final root response: another delegation
        # could not return to its parent, so only a reply is offered.
        self.assertEqual(client.requests[-1][1]["budget"]["remaining_model_calls"], 2)
        self.assertEqual(client.requests[-1][1]["recipients"], [])

    async def test_original_deadline_cancels_stalled_recovery_without_another_attempt(self):
        async def stalled():
            await asyncio.sleep(10)
        client = Sequence([BAD, stalled, GOOD])
        result, _ = await self.run_case(client, retries=3, team=definition(timeout=.03))
        self.assertEqual((result.status, result.error_code, result.model_calls), ("failed", "timeout", 2))
        self.assertEqual(len(client.requests), 2)

    async def test_external_cancellation_records_active_retry_and_never_starts_another(self):
        entered = asyncio.Event()
        async def stalled():
            entered.set()
            await asyncio.sleep(10)
        client = Sequence([BAD, stalled, GOOD])
        async with ConversationRuntime(RuntimeServices({"default": client}), protocol_retries=3) as runtime:
            session = await runtime.create_session(definition())
            task = asyncio.create_task(runtime.respond(session.session_id, "Original user request"))
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            turn = (await runtime.store.list_turns(session.session_id))[0]
            self.assertEqual((turn.status, turn.model_calls), ("cancelled", 2))
            self.assertEqual([c.status for c in turn.calls], ["failed", "cancelled"])
        self.assertEqual(len(client.requests), 2)

    async def test_recovered_attempts_round_trip_through_sqlite(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"sessions.sqlite3"
            async with SQLiteSessionStore(path) as store:
                async with ConversationRuntime(RuntimeServices({"default": Sequence([BAD, GOOD])}),
                                               protocol_retries=1, store=store) as runtime:
                    session = await runtime.create_session(definition())
                    result = await runtime.respond(session.session_id, "Original user request")
                    turn = await store.get_turn(result.turn_id)
                    self.assertEqual(result.status, "completed")
            async with SQLiteSessionStore(path) as store:
                restored = await store.get_turn(turn.turn_id)
                self.assertEqual(restored.calls, turn.calls)
                self.assertEqual(restored.model_calls, 2)

    async def test_acceptance_exposes_recovered_rejections_instead_of_hiding_attempts(self):
        attempted = []
        def handler(request):
            attempted.append(True)
            bad = {"action": "reply", "content": "Synthetic", "recipient": None}
            return httpx.Response(200, json=completion(bad if len(attempted) == 2 else None))
        original = LedgerTransport
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(provider="deepseek", suite=[(str(PACK/"team.json"), str(PACK/"online.json"))],
                output=str(root/"batch"), ledger=str(root/"ledger.json"), repeats=1, max_requests=3,
                max_calls_per_suite=2, case=["simple"], action_output="strict_tools", protocol_retries=1)
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "synthetic-model"}), \
                 patch("agent_harness.cli.live_acceptance.LedgerTransport", transport):
                self.assertEqual(await run_acceptance(args), 0)
            result = json.loads((root/"batch/results.json").read_text())
            ledger = json.loads((root/"ledger.json").read_text())
            self.assertEqual(result["protocol_recovery"], {"retry_limit": 1, "rejected_attempts": 1, "recovered_turns": 1, "unrecovered_turns": 0})
            self.assertEqual(len(attempted), 3)
            self.assertEqual([r.get("model_outcome") for r in ledger["requests"][1:]], ["rejected", "accepted"])
            calls = result["reports"][0]["report"]["cases"][0]["turns"][0]["calls"]
            self.assertEqual(sum(c["usage"]["total_tokens"] for c in calls), 10)
            self.assertNotEqual(calls[0]["call_id"], calls[1]["call_id"])

    def test_invalid_retry_limits_fail_before_runtime_initialization(self):
        for value in (True, -1, 4, "2"):
            with self.assertRaises(ValueError):
                ConversationRuntime(RuntimeServices(), protocol_retries=value)

    async def test_fail_fast_retains_failed_progress_and_stops_independent_cases(self):
        attempted = []
        def handler(request):
            attempted.append(True)
            body = completion() if len(attempted) == 1 else completion({"action": "reply", "content": "text", "recipient": None})
            return httpx.Response(200, json=body)
        original = LedgerTransport
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(provider="deepseek", suite=[(str(PACK/"team.json"), str(PACK/"online.json"))],
                output=str(root/"batch"), ledger=str(root/"ledger.json"), repeats=1, max_requests=60,
                max_calls_per_suite=14, case=[], action_output="strict_tools", protocol_retries=1, fail_fast=True)
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "synthetic-model"}), \
                 patch("agent_harness.cli.live_acceptance.LedgerTransport", transport):
                with self.assertRaises(AcceptanceError) as caught:
                    await run_acceptance(args)
            self.assertEqual(caught.exception.code, "fixed_run_failed_fast")
            result = json.loads((root/"batch/results.json").read_text())
            self.assertEqual(result["online_status"], "failed")
            self.assertEqual(result["blocker"], "fixed_run_failed_fast")
            self.assertEqual(result["summary"]["attempted_normal_turns"], 1)
            self.assertEqual(result["summary"]["unstarted_normal_turns"], 5)
            self.assertEqual(len(attempted), 3)

    async def test_batch_call_ceiling_is_shared_across_suites(self):
        attempted = []
        def handler(request):
            attempted.append(True)
            return httpx.Response(200, json=completion())
        original = LedgerTransport
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            packs = PACK.parent
            args = argparse.Namespace(provider="deepseek", suite=[(str(packs/n/"team.json"), str(packs/n/"online.json")) for n in ("health", "learning")],
                output=str(root/"batch"), ledger=str(root/"ledger.json"), repeats=1, max_requests=60,
                max_calls_per_suite=20, max_batch_calls=1, case=["simple"], action_output="strict_tools", protocol_retries=3)
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "synthetic-model"}), \
                 patch("agent_harness.cli.live_acceptance.LedgerTransport", transport):
                self.assertEqual(await run_acceptance(args), 5)
            result = json.loads((root/"batch/results.json").read_text())
            self.assertEqual(result["blocker"], "batch_model_call_budget_exhausted")
            self.assertEqual(result["summary"]["attempted_normal_turns"], 1)
            self.assertEqual(result["summary"]["unstarted_normal_turns"], 1)
            self.assertEqual(len(attempted), 2)  # Historical probe plus one actual model attempt.


if __name__ == "__main__":
    unittest.main()
