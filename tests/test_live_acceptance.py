"""Acceptance invariants with synthetic clients/HTTP only; never live credentials."""

import argparse
from contextlib import asynccontextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import httpx

from agent_harness import observability
from agent_harness.cli.live_acceptance import run_acceptance
from agent_harness.conversation.evaluation.acceptance import (AcceptanceError, LedgerTransport, QUALITY_DIMENSIONS, RequestLedger,
    distribution, response_diagnostic, summarize, validate_quality_review)
from agent_harness.conversation.evaluation import (EvaluationError, EvaluationSuite, evaluate_conversation,
    load_evaluation_suite, load_experiment_definition, validate_evaluation)
from agent_harness.conversation.agents.factory import RuntimeServices, open_provider
from agent_harness.conversation.errors import ModelCallBudgetExceeded
from agent_harness.providers.deepseek import DeepSeekSettings


PACKS = Path(__file__).resolve().parents[1] / "examples" / "definitions"
SECRET = "SYNTHETIC_ACCEPTANCE_SECRET_2819"
ENDPOINT = "https://api.deepseek.com/chat/completions"


class AcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ledger_path = self.root / "requests.json"
        self.suite = load_evaluation_suite(PACKS / "learning" / "online.json")
        self.team = load_experiment_definition(PACKS / "learning" / "team.json")

    def transport(self, ledger, handler):
        return LedgerTransport(ledger, batch="test", provider="deepseek", model="test-model", endpoint=ENDPOINT,
                               inner=httpx.MockTransport(handler))

    def args(self, **changes):
        values = dict(provider="deepseek", suite=[(str(PACKS/"learning"/"team.json"), str(PACKS/"learning"/"online.json"))],
                      output=str(self.root/"batch"), ledger=str(self.ledger_path), repeats=2, max_requests=60, max_calls_per_suite=14)
        return argparse.Namespace(**{**values, **changes})

    async def test_live_only_samples_have_no_answers_and_cannot_run_offline(self):
        for name in ("health", "learning"):
            suite = load_evaluation_suite(PACKS/name/"online.json")
            team = load_experiment_definition(PACKS/name/"team.json")
            self.assertEqual(len(suite.cases), 4)
            self.assertEqual(len(suite.cases[2].turns), 3)
            self.assertTrue(all(not c.script and c.execution == "live_only" for c in suite.cases))
            self.assertEqual(len(validate_evaluation(team, suite, live=True)), 4)
            with self.assertRaises(EvaluationError):
                await evaluate_conversation(team, suite)

    async def test_claiming_consultation_without_delegate_fails_required_route(self):
        class ClaimsOnly:
            async def generate(self, *args, **kwargs):
                return '{"action":"reply","content":"我咨询过协作者了。"}'
        report = await evaluate_conversation(self.team, self.suite, live=True,
            services=RuntimeServices({"default": ClaimsOnly()}), case_ids=("consult",))
        self.assertFalse(report.passed)
        turn = report.cases[0].turns[0]
        self.assertEqual(turn.routes, ())
        self.assertFalse(next(c.passed for c in turn.checks if c.name == "required_routes"))

    async def test_legal_extra_routes_need_no_exact_call_sequence_and_preserve_three_turns(self):
        data = self.suite.model_dump(mode="json")
        class Collaborates:
            async def generate(self, instruction, data, *, schema=None):
                if data["agent_id"] == "tutor" and not data.get("delegation_results"):
                    return '{"action":"delegate","recipient":"checker","content":"check"}'
                return '{"action":"reply","content":"response"}'
        report = await evaluate_conversation(self.team, EvaluationSuite.model_validate_json(json.dumps(data)), live=True,
            services=RuntimeServices({"default": Collaborates()}), max_model_calls=30)
        self.assertTrue(report.passed)
        self.assertEqual([t.calls[0].history_turns for t in report.cases[2].turns], [0, 1, 2])
        self.assertTrue(all(c.elapsed_seconds is not None for case in report.cases for t in case.turns for c in t.calls))

    async def test_invalid_required_role_and_empty_script_contract_rejected(self):
        data = self.suite.model_dump(mode="json")
        data["cases"][1]["turns"][0]["required_routes"][0]["recipient"] = "absent"
        with self.assertRaises(EvaluationError):
            validate_evaluation(self.team, EvaluationSuite.model_validate_json(json.dumps(data)), live=True)
        data = self.suite.model_dump(mode="json")
        data["cases"][0]["execution"] = "scripted"
        with self.assertRaises(ValueError):
            EvaluationSuite.model_validate_json(json.dumps(data))

    async def test_http_failure_and_timeout_count_before_send_without_secret_capture(self):
        seen = []
        def handler(request):
            seen.append(len(json.loads(self.ledger_path.read_text())["requests"]))
            if len(seen) == 1:
                return httpx.Response(402, json={"error": {"message": SECRET}})
            raise httpx.ReadTimeout(SECRET)
        with RequestLedger(self.ledger_path, 2).locked() as ledger:
            async with httpx.AsyncClient(transport=self.transport(ledger, handler)) as http:
                await http.post(ENDPOINT, headers={"Authorization": "Bearer " + SECRET})
                with self.assertRaises(httpx.ReadTimeout):
                    await http.post(ENDPOINT)
                with self.assertRaises(ModelCallBudgetExceeded):
                    await http.post(ENDPOINT)
            self.assertEqual(seen, [1, 2])
            self.assertEqual([r["status"] for r in ledger.data["requests"]], ["response_headers_received", "timeout"])
        self.assertNotIn(SECRET, self.ledger_path.read_text())

    async def test_restart_cannot_reset_budget_or_repeat_probe_and_rejects_parallel_run(self):
        with RequestLedger(self.ledger_path, 2).locked() as ledger:
            ledger.reserve(phase="probe", batch="first", provider="p", model="m", endpoint=ENDPOINT)
            with self.assertRaises(AcceptanceError):
                with RequestLedger(self.ledger_path, 60).locked():
                    pass
        with RequestLedger(self.ledger_path, 60).locked() as ledger:
            self.assertEqual(ledger.remaining, 1)
            with self.assertRaises(AcceptanceError):
                ledger.reserve(phase="probe", batch="second", provider="p", model="m", endpoint=ENDPOINT)
            ledger.reserve(phase="acceptance", batch="second", provider="p", model="m", endpoint=ENDPOINT)
            with self.assertRaises(ModelCallBudgetExceeded):
                ledger.reserve(phase="acceptance", batch="second", provider="p", model="m", endpoint=ENDPOINT)

    async def test_endpoint_mismatch_never_sends_or_captures_headers(self):
        def handler(request):
            self.fail("wrong endpoint must not be reached")
        with RequestLedger(self.ledger_path).locked() as ledger:
            async with httpx.AsyncClient(transport=self.transport(ledger, handler)) as http:
                with self.assertRaises(AcceptanceError):
                    await http.post("https://example.invalid/", headers={"Authorization": SECRET})
            self.assertEqual(ledger.remaining, 60)

    async def test_protocol_diagnostic_distinguishes_invalid_json_duplicate_keys_and_finish_reason(self):
        for text, valid, duplicate in [('{"action":"reply","content":"a","content":"b"}', True, True),
                                       ('{"action":"reply","content":"bad\\q"}', False, False),
                                       ('[]', True, False), ('{"value":NaN}', False, False)]:
            response = httpx.Response(200, json={"model": "test-model", "choices": [{"finish_reason": "stop", "message": {"content": text}}]})
            diagnostic, content = response_diagnostic(response, "deepseek")
            self.assertEqual((diagnostic["content_json_valid"], diagnostic["duplicate_json_keys"]), (valid, duplicate))
            self.assertEqual(content, text)
        diagnostic, content = response_diagnostic(httpx.Response(401, json={"error": {"message": SECRET}}), "deepseek")
        self.assertIsNone(content)
        self.assertNotIn(SECRET, json.dumps(diagnostic))

    async def test_response_capture_redacts_secret_and_keeps_protocol_metadata_separate(self):
        captures = []
        def handler(request):
            return httpx.Response(200, json={"model": SECRET, "choices": [{"finish_reason": "length", "message": {"content": SECRET}}]})
        with RequestLedger(self.ledger_path).locked() as ledger:
            transport = LedgerTransport(ledger, batch="test", provider="deepseek", model="test-model", endpoint=ENDPOINT,
                inner=httpx.MockTransport(handler), redactions=(SECRET,), response_sink=lambda sequence, value: captures.append(value))
            async with httpx.AsyncClient(transport=transport) as http:
                await http.post(ENDPOINT)
            self.assertEqual(captures[0]["generated_content"], "[REDACTED]")
            self.assertEqual(ledger.data["requests"][0]["protocol"]["finish_reason"], "length")
            self.assertEqual(ledger.data["requests"][0]["protocol"]["returned_model"], "[REDACTED]")
            self.assertNotIn(SECRET, self.ledger_path.read_text())

    async def test_corrupt_ledger_is_never_reinitialized_and_prior_batch_never_overwritten(self):
        self.ledger_path.write_text('{"schema_version":"99"}')
        with self.assertRaises(AcceptanceError):
            with RequestLedger(self.ledger_path).locked():
                pass
        self.assertEqual(json.loads(self.ledger_path.read_text())["schema_version"], "99")
        (self.root/"batch").mkdir()
        with self.assertRaises(FileExistsError):
            await run_acceptance(self.args())

    async def test_missing_configuration_writes_unevaluated_artifacts_with_zero_requests(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "DEEPSEEK_MODEL": ""}), \
             patch("agent_harness.cli.live_acceptance.open_provider", side_effect=AssertionError("no HTTP")):
            self.assertEqual(await run_acceptance(self.args()), 4)
        result = json.loads((self.root/"batch"/"results.json").read_text())
        quality = json.loads((self.root/"batch"/"quality-review.json").read_text())
        self.assertEqual((result["online_status"], result["task_requests_total"]), ("blocked", 0))
        self.assertEqual(result["summary"]["planned_normal_turns"], 12)
        self.assertEqual(result["summary"]["normal_completion_rate"], 0)
        self.assertIsNone(quality["reviewer"])
        self.assertTrue(all(d["score"] is None for c in quality["cases"] for d in c["dimensions"].values()))

    async def test_full_acceptance_uses_existing_provider_usage_transcripts_and_no_remote_trace(self):
        requests = []
        def handler(request):
            payload = json.loads(request.content)
            data = json.loads(payload["messages"][1]["content"])
            requests.append(data)
            action = {"action": "reply", "content": "SYNTHETIC_TRANSPORT_RESPONSE"}
            if data.get("agent_id") == "tutor" and "实际向 checker" in data["task"] and not data.get("delegation_results"):
                action = {"action": "delegate", "recipient": "checker", "content": "SYNTHETIC_CONSULTATION"}
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(action)}}],
                                            "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}})
        original = LedgerTransport
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        sdk = MagicMock()
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "test-model", "LANGFUSE_TRACING_ENABLED": "true", "AGENT_HARNESS_CAPTURE_CONTENT": "true"}), \
             patch("agent_harness.cli.live_acceptance.LedgerTransport", transport), \
             patch.object(observability, "_client", sdk), patch.object(observability, "_initialized", True):
            self.assertEqual(await run_acceptance(self.args()), 0)
        self.assertEqual(len(requests), 17)  # 1 probe + twice (6 turns + 2 consultation calls)
        result = json.loads((self.root/"batch"/"results.json").read_text())
        self.assertEqual(result["summary"]["provider_usage_acceptance_calls_only"]["total_tokens"]["total"], 16*13)
        self.assertEqual(result["probe"]["usage"]["total_tokens"], 13)
        self.assertTrue(all(c["started"] == 2 for c in result["actual_repetitions"]))
        transcripts = (self.root/"batch"/"transcripts.json").read_text()
        self.assertIn("SYNTHETIC_CONSULTATION", transcripts)
        self.assertNotIn("SYNTHETIC_CONSULTATION", json.dumps(result))
        self.assertNotIn(SECRET, "".join(p.read_text() for p in self.root.rglob("*.json")))
        sdk.start_as_current_observation.assert_not_called()

    async def test_failed_probe_stops_without_acceptance_and_never_retries_on_new_batch(self):
        seen = []
        def handler(request):
            seen.append(True)
            return httpx.Response(401, json={"error": SECRET})
        original = LedgerTransport
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "test-model"}), \
             patch("agent_harness.cli.live_acceptance.LedgerTransport", transport):
            self.assertEqual(await run_acceptance(self.args()), 5)
            self.assertEqual(await run_acceptance(self.args(output=str(self.root/"second"))), 5)
        self.assertEqual(len(seen), 1)
        self.assertEqual(json.loads(self.ledger_path.read_text())["requests"][0]["http_status"], 401)

    async def test_summary_excludes_expected_failure_and_does_not_estimate_unknown_usage(self):
        suite = load_evaluation_suite(PACKS/"learning"/"demo.json")
        report = await evaluate_conversation(self.team, suite)
        batch = {"repeat": 1, "report": report.model_dump(mode="json"),
                 "expectations": {c.id: [t.expected_status for t in c.turns] for c in suite.cases}}
        result = summarize([batch], 4)
        self.assertEqual(result["normal_completion_rate"], 1)
        self.assertEqual(result["completed_normal_turns"], 4)
        self.assertEqual(len(result["expected_failure_turns"]), 1)
        self.assertEqual(result["framework_blocked_route_attempts"], 1)
        self.assertIsNone(result["provider_usage_acceptance_calls_only"]["total_tokens"]["total"])
        self.assertEqual(result["provider_usage_acceptance_calls_only"]["total_tokens"]["unknown_calls"], 7)
        self.assertEqual(distribution([])["p95"], None)
        self.assertEqual(distribution([1, 2, 3, 4])["p50"], 2)

    async def test_partial_budget_reports_unstarted_work_and_no_fabricated_turns(self):
        class Reply:
            async def generate(self, *args, **kwargs):
                return '{"action":"reply","content":"Synthetic"}'
        report = await evaluate_conversation(self.team, self.suite, live=True, services=RuntimeServices({"default": Reply()}), max_model_calls=1)
        result = summarize([{"repeat": 1, "report": report.model_dump(mode="json"),
                            "expectations": {c.id: [t.expected_status for t in c.turns] for c in self.suite.cases}}], 6)
        self.assertEqual((result["unstarted_normal_turns"], result["observed_turns"]), (5, 1))
        self.assertEqual(result["normal_completion_rate"], 1/6)

    async def test_quality_review_requires_declared_reviewer_and_exact_observed_evidence(self):
        transcripts = {"cases": [{"suite_id": "s", "case_id": "c", "repeat": 1,
            "turns": [{"status": "completed", "reply": "observed", "messages": [{"kind": "reply", "sender": "a", "content": "observed"}]}]}]}
        review = {"reviewer": {"kind": "ai_executor"}, "human_confirmed": False, "cases": [
            {"suite_id": "s", "case_id": "c", "repeat": 1, "dimensions": {name: {"score": 2, "reason": "supported",
                "evidence": [{"turn": 1, "kind": "reply", "sender": "a", "excerpt": "observed"}]} for name in QUALITY_DIMENSIONS}}]}
        self.assertTrue(validate_quality_review(review, transcripts))
        for mutate in (lambda r: r.update(human_confirmed=True),
                       lambda r: r["cases"][0]["dimensions"][QUALITY_DIMENSIONS[0]]["evidence"][0].update(excerpt="invented"),
                       lambda r: r["cases"][0]["dimensions"][QUALITY_DIMENSIONS[0]].update(score=True),
                       lambda r: r["cases"][0]["dimensions"][QUALITY_DIMENSIONS[0]].update(evidence=[])):
            invalid = deepcopy(review)
            mutate(invalid)
            with self.assertRaises(AcceptanceError):
                validate_quality_review(invalid, transcripts)
        review["cases"][0]["dimensions"][QUALITY_DIMENSIONS[0]] = {"score": None, "reason": "not_evaluated", "evidence": []}
        self.assertTrue(validate_quality_review(review, transcripts))
