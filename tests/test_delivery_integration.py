"""Definition, evaluation, request accounting and independent acceptance coverage."""

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from agent_harness.cli.live_acceptance import public_configuration, run_acceptance
from agent_harness.conversation import DeliverySpec, RuntimeServices, load_definition
from agent_harness.conversation.evaluation.acceptance import AcceptanceError, LedgerTransport
from agent_harness.conversation.evaluation.demo_acceptance import assess_demo, make_policy, manifest_for
from agent_harness.conversation.evaluation import evaluate_conversation, load_evaluation_suite
from agent_harness.providers.deepseek import DeepSeekSettings
from agent_harness.conversation.errors import DefinitionError, AgentInitializationError
from test_acceptance_improvements import review_for
from test_delivery_gate import verdict


PACKS = Path(__file__).resolve().parents[1]/"examples/definitions"
SECRET = "SYNTHETIC_DELIVERY_CREDENTIAL_8382"


class DeliveryIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_offline_quality_packs_cover_approval_revision_exhaustion_and_refusal(self):
        for name in ("health-quality", "learning-quality"):
            team = load_definition(PACKS/name/"team.json", model_profiles={"default"})
            suite = load_evaluation_suite(PACKS/name/"demo.json")
            report = await evaluate_conversation(team, suite)
            self.assertTrue(report.passed)
            self.assertEqual([c.turns[0].result.status for c in report.cases], ["completed", "completed", "failed", "failed"])
            self.assertEqual([r.decision for r in report.cases[1].turns[0].delivery_checks], ["revise", "allow"])
            self.assertEqual(report.cases[-1].turns[0].result.error_code, "delivery_rejected")

    def test_legacy_hashes_and_serialization_are_unchanged_when_delivery_is_disabled(self):
        expected = {"health": "8dab33a0ae9a5dcfc270efa91126c99676c80fe747ea4c39d94b134a196be043",
                    "learning": "171d9b3bf878e2aee029c90def70f226aba8125e12148df0554f0a782ac2002a"}
        for name, content_hash in expected.items():
            team = load_definition(PACKS/name/"team.json", model_profiles={"default"})
            self.assertEqual(team.content_hash, content_hash)
            self.assertNotIn("delivery", team.model_dump())

    def test_reviewer_must_be_registered_distinct_and_have_user_visible_history(self):
        for reviewer in ("missing", "tutor", "checker"):
            with tempfile.TemporaryDirectory() as directory:
                target = Path(directory)/"team.json"
                data = json.loads((PACKS/"learning/team.json").read_text())
                data["agents_dir"] = str((PACKS/"learning/agents").resolve())
                data["delivery"] = {"reviewer_agent": reviewer, "instruction": "Check correctness."}
                target.write_text(json.dumps(data))
                with self.assertRaises(DefinitionError):
                    load_definition(target, model_profiles={"default"})
        for changes in ({"max_revisions": 3}, {"max_revisions": True}, {"fraction_equalities": "true"}, {"unknown": True}):
            with self.assertRaises(ValidationError):
                DeliverySpec(reviewer_agent="checker", instruction="Check", **changes)

    async def test_action_only_transport_is_rejected_before_any_paid_call_even_when_bounded(self):
        class ActionOnly:
            supports_delivery_review = False
            async def generate(self, *args, **kwargs):
                raise AssertionError("No generation may precede unsupported review configuration")
        team = load_definition(PACKS/"learning-quality/team.json", model_profiles={"default"})
        suite = load_evaluation_suite(PACKS/"learning-quality/online.json")
        with self.assertRaises(AgentInitializationError):
            await evaluate_conversation(team, suite, live=True, services=RuntimeServices({"default": ActionOnly()}), case_ids=("simple",))

    async def run_synthetic_acceptance(self, root, *, malformed_review=False, policy=False, repeats=1, maximum=10):
        attempts = []
        def handler(request):
            data = json.loads(json.loads(request.content)["messages"][1]["content"])
            attempts.append(data)
            if data.get("stage") == "delivery_review":
                prior = sum(d.get("stage") == "delivery_review" for d in attempts)
                content = verdict(data, fabricated=True) if malformed_review and prior == 1 else verdict(data)
            else:
                content = json.dumps({"action": "reply", "content": "Limit: 5 minutes"})
            return httpx.Response(200, json={"model": "synthetic-returned-model", "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}})
        original = LedgerTransport
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        samples = {"schema_version": "1", "id": "gated_synthetic", "sample_version": "v1", "data_origin": "synthetic", "cases": [{
            "id": "bounded", "description": "Synthetic limit", "live_eligible": True, "execution": "live_only", "turns": [{
                "message": "State Limit: 5 minutes.", "max_model_calls": 8,
                "content_checks": [{"kind": "number_fact", "id": "limit", "label": "Limit", "unit": "minutes", "expected": 5}]}]}]}
        samples_path = root/"samples.json";samples_path.write_text(json.dumps(samples))
        definition = PACKS/"learning-quality/team.json"
        team = load_definition(definition, model_profiles={"default"});suite = load_evaluation_suite(samples_path)
        args = argparse.Namespace(provider="deepseek", suite=[(str(definition), str(samples_path))], case=[],
            output=str(root/"batch"), ledger=str(root/"ledger.json"), repeats=repeats, max_requests=maximum,
            max_calls_per_suite=8, protocol_retries=1)
        registered = None
        if policy:
            configuration = public_configuration("deepseek", DeepSeekSettings("", "synthetic-model"), protocol_retries=1)
            registered = make_policy(configuration, [manifest_for(team, suite, samples_path)])
            args.policy = str(root/"policy.json");Path(args.policy).write_text(registered.model_dump_json())
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "synthetic-model"}), \
             patch("agent_harness.cli.live_acceptance.LedgerTransport", transport):
            status = await run_acceptance(args)
        return status, attempts, registered

    async def test_review_attempts_have_actual_usage_and_http_ledger_correlation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status, attempts, _ = await self.run_synthetic_acceptance(root, malformed_review=True)
            self.assertEqual(status, 0)
            ledger = json.loads((root/"ledger.json").read_text());result = json.loads((root/"batch/results.json").read_text())
            calls = result["reports"][0]["report"]["cases"][0]["turns"][0]["calls"]
            self.assertEqual(len(attempts), 4)  # probe, candidate, rejected review, approved review
            self.assertEqual([c["purpose"] for c in calls], ["conversation", "delivery_review", "delivery_review"])
            self.assertEqual([r.get("model_outcome") for r in ledger["requests"][1:]], ["accepted", "rejected", "accepted"])
            self.assertEqual([r["call_id"] for r in ledger["requests"][1:]], [c["call_id"] for c in calls])
            self.assertEqual(sum(c["usage"]["total_tokens"] for c in calls), 15)
            self.assertEqual(result["delivery_gate"]["review_model_calls"], 2)
            self.assertEqual(result["delivery_gate"]["approved_candidates"], 1)
            self.assertNotIn('"expected"', json.dumps(attempts))
            self.assertNotIn(SECRET, "".join(p.read_text() for p in root.rglob("*.json")))

    async def test_formal_gate_recomputes_delivery_provenance_and_rejects_deleted_requirements(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status, _, policy = await self.run_synthetic_acceptance(root, policy=True, repeats=2)
            self.assertEqual(status, 0)
            result = json.loads((root/"batch/results.json").read_text());transcripts = json.loads((root/"batch/transcripts.json").read_text())
            review = review_for(transcripts)
            decision = assess_demo(result, transcripts, review, policy)
            self.assertTrue(decision["formal_demo_ready"])
            self.assertTrue(decision["checks"]["configured_delivery_gate_valid"])
            missing = deepcopy(transcripts);missing["cases"][0]["turns"][0]["delivery_checks"] = []
            self.assertFalse(assess_demo(result, missing, review, policy)["formal_demo_ready"])
            deleted = deepcopy(transcripts);turn = deleted["cases"][0]["turns"][0]
            turn["content_requirements"] = []
            for record in turn["delivery_checks"]:record["checks"] = []
            changed_result = deepcopy(result)
            changed_result["reports"][0]["report"]["cases"][0]["turns"][0]["delivery_checks"] = turn["delivery_checks"]
            self.assertFalse(assess_demo(changed_result, deleted, review, policy)["checks"]["configured_delivery_gate_valid"])

    async def test_registered_minimum_budget_includes_independent_review_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status, attempts, _ = await self.run_synthetic_acceptance(root, policy=True, repeats=2, maximum=4)
            self.assertEqual(status, 5)
            self.assertEqual(attempts, [])
            result = json.loads((root/"batch/results.json").read_text())
            self.assertEqual(result["blocker"], "insufficient_budget_for_registered_run")


if __name__ == "__main__":
    unittest.main()
