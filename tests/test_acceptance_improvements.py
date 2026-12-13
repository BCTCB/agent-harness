"""Quality, partial evidence, recovery and fixed-demo gate regressions; offline only."""

import argparse
import asyncio
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from agent_harness.cli.chat import chat
from agent_harness.cli.live_acceptance import public_configuration, run_acceptance
from agent_harness.cli.rendering import Renderer
from agent_harness.conversation import ConversationRuntime, InMemorySessionStore, RuntimeServices
from agent_harness.conversation.evaluation.acceptance import AcceptanceError, LedgerTransport, QUALITY_DIMENSIONS, QUALITY_DIMENSIONS_V2, validate_quality_review
from agent_harness.conversation.evaluation.demo_acceptance import assess_demo, digest, make_policy, manifest_for
from agent_harness.conversation.evaluation import EvaluationSuite, evaluate_conversation, load_evaluation_suite, load_experiment_definition
from agent_harness.conversation.delivery.quality import FractionCheck, NumberFactCheck, TimeBudgetCheck, check_content
from agent_harness.providers.deepseek import DeepSeekSettings


PACK = Path(__file__).resolve().parents[1]/"examples"/"definitions"/"learning"
SECRET = "SYNTHETIC_IMPROVEMENT_SECRET_5941"


def review_for(transcripts, version="2"):
    dimensions = QUALITY_DIMENSIONS_V2 if version == "2" else QUALITY_DIMENSIONS
    return {"schema_version": version, "status": "evaluated", "reviewer": {"kind": "ai_executor", "name": "Synthetic test reviewer"},
        "human_confirmed": False, "cases": [{"suite_id": c["suite_id"], "case_id": c["case_id"], "repeat": c["repeat"],
            "session_id": c["session_id"], "status": "evaluated", "dimensions": {name: {"score": 2, "reason": "Observed synthetic evidence",
            "evidence": [{"turn": 1, "kind": "reply", "sender": "tutor", "excerpt": c["turns"][0]["reply"]}]} for name in dimensions}}
            for c in transcripts["cases"]]}


class ContentQualityTests(unittest.TestCase):
    def test_fraction_checks_handle_large_numerators_negative_values_chains_and_zero(self):
        rule = FractionCheck(kind="fraction_equalities", id="facts")
        for text in ("11/2 = 22/4", "-1/2 = -2/4", "1/2 = 2/4 = 3/6"):
            self.assertEqual(check_content(text, (rule,))[0].status, "passed", text)
        for text in ("所以1/4 = 2/4", "1/2 = 2/4 = 3/7", "1/0 = 2/0"):
            self.assertEqual(check_content(text, (rule,))[0].status, "failed", text)

    def test_quoted_incorrect_examples_and_missing_evidence_are_not_assumed_correct(self):
        rule = FractionCheck(kind="fraction_equalities", id="facts")
        for text in ("反例：1/2 = 2/3 是错误的", '小明说“1/4 = 2/4”', "No equation is given", None):
            self.assertEqual(check_content(text, (rule,))[0].status, "not_evaluated")

    def test_time_budget_requires_components_total_and_consistent_arithmetic(self):
        rule = TimeBudgetCheck(kind="time_budget", id="minutes", components=("讲解", "练习"), maximum=15)
        self.assertEqual(check_content("讲解：5分钟；练习：8分钟；合计：13分钟", (rule,))[0].status, "passed")
        for text in ("讲解5分钟；练习15分钟；合计20分钟", "讲解5分钟；练习8分钟；合计12分钟"):
            self.assertEqual(check_content(text, (rule,))[0].status, "failed")
        for text in ("讲解5分钟；练习8分钟", "讲解5分钟到8分钟；练习8分钟；合计13分钟"):
            self.assertEqual(check_content(text, (rule,))[0].status, "not_evaluated")

    def test_local_time_change_is_checked_separately_from_general_limit(self):
        rules = (NumberFactCheck(kind="number_fact", id="day2", label="第二天", expected=8),
                 NumberFactCheck(kind="number_fact", id="day3", label="第三天", expected=15))
        results = check_content("第二天：最多8分钟；第三天：最多8分钟", rules)
        self.assertEqual([r.status for r in results], ["passed", "failed"])
        self.assertEqual(check_content("第二天8分钟；第二天15分钟", rules[:1])[0].status, "not_evaluated")


class ReviewCoverageTests(unittest.TestCase):
    def setUp(self):
        self.transcripts = {"cases": [{"suite_id": "s", "case_id": c, "repeat": 1, "session_id": c,
            "turns": [{"status": "completed", "reply": "observed", "messages": [{"kind": "reply", "sender": "tutor", "content": "observed"}]}]}
            for c in ("a", "b")]}
        self.review = review_for(self.transcripts)

    def test_legacy_and_knowledge_review_versions_require_full_observed_coverage(self):
        self.assertTrue(validate_quality_review(self.review, self.transcripts))
        self.assertTrue(validate_quality_review(review_for(self.transcripts, "1"), self.transcripts))
        for remaining in ([], self.review["cases"][:1]):
            review = deepcopy(self.review)
            review["cases"] = remaining
            with self.assertRaises(AcceptanceError):
                validate_quality_review(review, self.transcripts)

    def test_unobserved_unrated_case_and_duplicate_sources_are_rejected(self):
        review = deepcopy(self.review)
        review["cases"][0]["case_id"] = "absent"
        for d in review["cases"][0]["dimensions"].values():
            d.update(score=None, reason="not_evaluated", evidence=[])
        with self.assertRaises(AcceptanceError):
            validate_quality_review(review, self.transcripts)
        sources = deepcopy(self.transcripts)
        sources["cases"].append(sources["cases"][0])
        with self.assertRaises(AcceptanceError):
            validate_quality_review(self.review, sources)

    def test_status_and_session_identity_cannot_claim_a_complete_review(self):
        for mutate in (lambda r: r["cases"][0].update(session_id="different"),
                       lambda r: r["cases"][0]["dimensions"]["knowledge_correctness"].update(score=None, reason="not_evaluated", evidence=[]),
                       lambda r: r["cases"][0].update(repeat=True)):
            review = deepcopy(self.review)
            mutate(review)
            with self.assertRaises(AcceptanceError):
                validate_quality_review(review, self.transcripts)
        for malformed in (None, [], {}, {"reviewer": "invalid"}):
            with self.assertRaises(AcceptanceError):
                validate_quality_review(malformed, self.transcripts)


class ProgressRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_probe_cancellation_preserves_one_attempt_and_never_claims_not_started(self):
        original = LedgerTransport
        def handler(request):
            raise asyncio.CancelledError()
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(provider="deepseek", suite=[(str(PACK/"team.json"), str(PACK/"online.json"))],
                output=str(root/"batch"), ledger=str(root/"ledger.json"), repeats=1, max_requests=60, max_calls_per_suite=14, case=[])
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "test-model"}), \
                 patch("agent_harness.cli.live_acceptance.LedgerTransport", transport):
                with self.assertRaises(asyncio.CancelledError):
                    await run_acceptance(args)
            result = json.loads((root/"batch/results.json").read_text())
            self.assertEqual((result["online_status"], result["task_requests_total"], result["probe"]["status"]), ("cancelled", 1, "cancelled"))

    async def test_checkpoint_flush_completes_before_cancellation_unwinds_storage(self):
        entered, release = asyncio.Event(), asyncio.Event()
        saved = []
        class Client:
            calls = 0
            async def generate(self, *args, **kwargs):
                self.calls += 1
                return '{"action":"reply","content":"Synthetic"}'
        client = Client()
        async def checkpoint(report):
            if report.cases[0].turns:
                entered.set()
                await release.wait()
                saved.append(report)
        operation = asyncio.create_task(evaluate_conversation(load_experiment_definition(PACK/"team.json"), load_evaluation_suite(PACK/"online.json"),
            live=True, services=RuntimeServices({"default": client}), case_ids=("history",), on_progress=checkpoint))
        await asyncio.wait_for(entered.wait(), 1)
        operation.cancel()
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await operation
        self.assertEqual((client.calls, len(saved[0].cases[0].turns)), (1, 1))

    async def test_cancellation_saves_partial_cases_actual_requests_and_terminal_status(self):
        attempted = []
        def handler(request):
            attempted.append(True)
            if len(attempted) == 3:
                raise asyncio.CancelledError()
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": '{"action":"reply","content":"Synthetic reply"}'}}]})
        original = LedgerTransport
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(provider="deepseek", suite=[(str(PACK/"team.json"), str(PACK/"online.json"))],
                output=str(root/"batch"), ledger=str(root/"ledger.json"), repeats=1, max_requests=60, max_calls_per_suite=14, case=[])
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "test-model"}), \
                 patch("agent_harness.cli.live_acceptance.LedgerTransport", transport):
                with self.assertRaises(asyncio.CancelledError):
                    await run_acceptance(args)
            result = json.loads((root/"batch/results.json").read_text())
            transcript = json.loads((root/"batch/transcripts.json").read_text())
            self.assertEqual((result["online_status"], result["task_requests_total"]), ("cancelled", 3))
            self.assertIsNotNone(result["finished_at"])
            self.assertEqual([t["status"] for c in transcript["cases"] for t in c["turns"]], ["completed", "cancelled"])
            self.assertFalse(result["mechanical_passed"])
            self.assertNotIn(SECRET, "".join(p.read_text() for p in root.rglob("*.json")))

    async def test_failed_history_stops_dependent_turns_without_fabricated_results(self):
        class Fails:
            calls = 0
            async def generate(self, *args, **kwargs):
                self.calls += 1
                return "invalid JSON"
        client = Fails()
        checkpoints = []
        report = await evaluate_conversation(load_experiment_definition(PACK/"team.json"), load_evaluation_suite(PACK/"online.json"),
            live=True, services=RuntimeServices({"default": client}), case_ids=("history",), stop_on_failure=True,
            on_progress=checkpoints.append)
        self.assertEqual(client.calls, 1)
        self.assertEqual(report.cases[0].blocked_turns, (2, 3))
        self.assertEqual(report.cases[0].blocked_reason, "previous_turn_failed")
        self.assertEqual(len(report.cases[0].turns), 1)
        self.assertFalse(report.passed)
        self.assertEqual([len(p.cases[0].turns) for p in checkpoints[:2]], [0, 1])

    async def test_explicit_retry_resends_exact_input_and_keeps_failed_output_out_of_history(self):
        class Once:
            requests = []
            async def generate(self, instruction, data, **kwargs):
                self.requests.append(data)
                return "invalid" if len(self.requests) == 1 else '{"action":"reply","content":"Recovered"}'
        client = Once()
        output, diagnostics = io.StringIO(), io.StringIO()
        async with ConversationRuntime(RuntimeServices({"default": client})) as runtime:
            team = load_experiment_definition(PACK/"team.json")
            session = await runtime.create_session(team)
            async def new_session(previous):
                return await runtime.create_session(team)
            await chat(runtime, session, stdin=io.StringIO("Set day two to 8 minutes\n/retry\nContinue\n/exit\n"),
                renderer=Renderer(output, diagnostics), new_session=new_session)
        self.assertEqual(client.requests[0]["task"], client.requests[1]["task"])
        self.assertNotIn("history", client.requests[1])
        self.assertEqual(len(client.requests[2]["history"]), 1)
        self.assertIn("did not finish", diagnostics.getvalue())

    async def test_restore_exposes_unfinished_request_and_replace_uses_full_new_input(self):
        class Client:
            requests = []
            async def generate(self, instruction, data, **kwargs):
                self.requests.append(data)
                return "invalid" if len(self.requests) == 1 else '{"action":"reply","content":"New request answered"}'
        client = Client()
        output, diagnostics = io.StringIO(), io.StringIO()
        store = InMemorySessionStore()
        team = load_experiment_definition(PACK/"team.json")
        async with ConversationRuntime(RuntimeServices({"default": client}), store=store) as runtime:
            session = await runtime.create_session(team)
            await runtime.respond(session.session_id, "Original conditions")
        async with ConversationRuntime(RuntimeServices({"default": client}), store=store) as runtime:
            session = await runtime.restore_session(session.session_id)
            await chat(runtime, session, stdin=io.StringIO("/replace Full replacement conditions\n/exit\n"),
                renderer=Renderer(output, diagnostics), new_session=None)
        self.assertEqual(client.requests[-1]["task"], "Full replacement conditions")
        self.assertNotIn("history", client.requests[-1])
        self.assertIn("did not finish", diagnostics.getvalue())


class DemoGateTests(unittest.IsolatedAsyncioTestCase):
    async def fixture(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name)/"samples.json"
        suite = EvaluationSuite.model_validate_json(json.dumps({"id": "fixed", "data_origin": "synthetic", "cases": [{"id": "math", "description": "Synthetic arithmetic", "live_eligible": True, "execution": "live_only", "turns": [{"message": "Synthetic arithmetic", "content_checks": [{"kind": "fraction_equalities", "id": "fractions"}]}]}]}))
        path.write_text(suite.model_dump_json())
        team = load_experiment_definition(PACK/"team.json")
        manifest = manifest_for(team, suite, path)
        configuration = public_configuration("deepseek", DeepSeekSettings("", "test-model"))
        policy = make_policy(configuration, [manifest])
        class Client:
            async def generate(self, *args, **kwargs):
                return '{"action":"reply","content":"1/2 = 2/4"}'
        store = InMemorySessionStore()
        reports, transcripts = [], {"cases": []}
        for repeat in (1, 2):
            report = await evaluate_conversation(team, suite, live=True, services=RuntimeServices({"default": Client()}), store=store)
            reports.append({"repeat": repeat, "report": report.model_dump(mode="json")})
            for case in report.cases:
                transcripts["cases"].append({"suite_id": suite.id, "case_id": case.id, "repeat": repeat, "session_id": case.session_id,
                    "turns": [t.model_dump(mode="json") for t in await store.list_turns(case.session_id)]})
        result = {"online_status": "completed", "configuration": configuration, "suite_manifests": [manifest], "requested_repeats": 2,
            "reports": reports, "policy_registration": {"policy": policy.model_dump(mode="json"),
                "sha256": digest(policy.model_dump(mode="json")), "batch_requests_at_registration": 0}}
        return result, transcripts, review_for(transcripts), policy

    async def test_consistent_fixed_run_can_pass_and_ai_provenance_is_explicit(self):
        decision = assess_demo(*await self.fixture())
        self.assertTrue(decision["formal_demo_ready"], decision)
        self.assertFalse(decision["human_confirmed"])
        self.assertEqual(decision["metrics"]["planned_cases"], 2)

    async def test_diagnostic_batches_or_missing_repetition_never_replace_fixed_run(self):
        result, transcripts, review, policy = await self.fixture()
        for mutate in (lambda r: r.update(policy_registration=None), lambda r: r["reports"].pop(),
                       lambda r: r["suite_manifests"][0].update(definition_hash="0"*64)):
            altered = deepcopy(result)
            mutate(altered)
            self.assertFalse(assess_demo(altered, transcripts, review, policy)["formal_demo_ready"])

    async def test_knowledge_error_unknown_evidence_and_missing_checks_block_formal_pass(self):
        result, transcripts, review, policy = await self.fixture()
        bad_review = deepcopy(review)
        bad_review["cases"][0]["dimensions"]["knowledge_correctness"]["score"] = 0
        self.assertFalse(assess_demo(result, transcripts, bad_review, policy)["formal_demo_ready"])
        for text in ("所以1/4 = 2/4", "No equation"):
            altered, sources = deepcopy(result), deepcopy(transcripts)
            altered["reports"][0]["report"]["cases"][0]["turns"][0]["result"]["reply"] = text
            sources["cases"][0]["turns"][0]["reply"] = text
            sources["cases"][0]["turns"][0]["messages"][-1]["content"] = text
            sources["cases"][0]["turns"][0]["calls"][-1]["action"]["content"] = text
            decision = assess_demo(altered, sources, review_for(sources), policy)
            self.assertFalse(decision["formal_demo_ready"])
            self.assertFalse(decision["checks"]["declared_content_checks_match"])
        result["reports"][0]["report"]["cases"][0]["turns"][0]["content_checks"] = []
        self.assertFalse(assess_demo(result, transcripts, review, policy)["formal_demo_ready"])

    async def test_registered_run_with_insufficient_total_budget_sends_no_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            team, suite = load_experiment_definition(PACK/"team.json"), load_evaluation_suite(PACK/"online.json")
            configuration = public_configuration("deepseek", DeepSeekSettings("", "test-model"))
            policy = make_policy(configuration, [manifest_for(team, suite, PACK/"online.json")])
            (root/"policy.json").write_text(policy.model_dump_json())
            args = argparse.Namespace(provider="deepseek", suite=[(str(PACK/"team.json"), str(PACK/"online.json"))],
                output=str(root/"batch"), ledger=str(root/"ledger.json"), policy=str(root/"policy.json"),
                repeats=2, max_requests=2, max_calls_per_suite=14, case=[])
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "test-model"}), \
                 patch("agent_harness.cli.live_acceptance.open_provider", side_effect=AssertionError("No network")):
                self.assertEqual(await run_acceptance(args), 5)
            result = json.loads((root/"batch/results.json").read_text())
            self.assertEqual((result["blocker"], result["task_requests_total"]), ("insufficient_budget_for_registered_run", 0))
