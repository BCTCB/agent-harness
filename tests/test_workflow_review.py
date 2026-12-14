"""Real bounded review runtime with controlled model clients, no network."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import unittest

from agent_harness.studio.fixtures import fixture_client
from agent_harness.workflow import (compile_workflow, builtin_tool_registry, ModelProfileBinding,
    WorkflowModelBinding, WorkflowRuntime, MemoryResultStore, WorkflowValidationError)
from agent_harness.workflow.models import WorkflowExecutionError, WorkflowPersistenceError
from agent_harness.workflow.review import validate_approval, parse_workflow_review, review_request

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ModelProfileBinding("fixture", "review-tests", "{}", "json_schema")
INPUTS = {"topic": "分数加减法", "level": "初学", "duration": 15}


def config(tools=True):
    c = json.loads((ROOT / "docs/studio/examples/learning.workflow.json").read_text())["application"]["config"]
    for role in c["roles"]:
        role["model_profile"] = "default"
    if not tools:
        for node in c["workflow"]["nodes"]:
            if node["type"] == "agent":
                node["tool_mode"] = "off"
    return c


class ReviewRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def execute(self, scenario="revise", raw=None, client=None, store=None):
        self.registry = builtin_tool_registry()
        self.plan = compile_workflow(config() if raw is None else raw, catalog=self.registry.catalog, model_profiles={"default": PROFILE})
        self.store = MemoryResultStore() if store is None else store
        return await WorkflowRuntime(model_bindings={"default": WorkflowModelBinding(PROFILE, client or fixture_client("learning_" + scenario + "_v1"))},
            tool_registry=self.registry, store=self.store).run(self.plan, INPUTS, snapshot_id="frozen-revision-test")

    async def test_direct_approval_binds_current_candidate_and_actual_tool_calls(self):
        r = await self.execute("pass")
        self.assertEqual((r.run.status, r.run.model_attempts, r.run.tool_calls, r.run.agent_steps), ("completed", 4, 2, 3))
        self.assertEqual(r.run.output["total"], 15)
        self.assertEqual(r.run.approval_id, r.approvals[0].approval_id)
        self.assertEqual(r.approvals[0].snapshot_id, "frozen-revision-test")
        self.assertEqual(r.approvals[0].candidate_execution_id, r.candidates[0].execution_id)
        self.assertEqual(r.reviews[0].tool_citations[0]["call_id"], r.tool_executions[-1].call_id)

    async def test_eighteen_to_fifteen_preserves_both_candidates_and_skips_first_model_review(self):
        r = await self.execute()
        self.assertEqual([c.data["total"] for c in r.candidates], [18, 15])
        self.assertEqual([c.revision for c in r.candidates], [0, 1])
        self.assertEqual(r.candidates[1].previous_candidate_id, r.candidates[0].candidate_id)
        self.assertEqual((r.run.model_attempts, r.run.tool_calls, r.run.agent_steps), (6, 4, 5))
        self.assertEqual([check.status for check in r.checks], ["failed", "passed"])
        self.assertIsNone(r.reviews[0].attempt_id)
        self.assertIsNone(r.reviews[0].review)
        self.assertEqual(len({e.execution_id for e in r.executions}), len(r.executions))
        self.assertEqual(r.approvals[0].candidate_id, r.candidates[-1].candidate_id)
        self.assertTrue(set(r.candidates[0].tool_call_ids).isdisjoint(r.candidates[1].tool_call_ids))

    async def test_without_tools_four_model_calls_and_five_agent_steps(self):
        r = await self.execute(raw=config(False))
        self.assertEqual((r.run.status, r.run.model_attempts, r.run.agent_steps, r.run.tool_calls), ("completed", 4, 5, 0))

    async def test_exhaustion_and_refusal_never_deliver_candidate(self):
        for scenario, code in (("exhaust", "revision_exhausted"), ("reject", "review_rejected")):
            with self.subTest(scenario=scenario):
                r = await self.execute(scenario)
                self.assertEqual((r.run.status, r.run.error.code), ("failed", code))
                self.assertIsNone(r.run.output)
                self.assertIsNone(r.run.approval_id)
                self.assertFalse(r.approvals)
                self.assertTrue(r.candidates)

    async def test_zero_revisions_does_not_enter_revision_node(self):
        raw = config(); raw["workflow"]["revision_regions"][0]["max_revisions"] = 0
        r = await self.execute(raw=raw)
        self.assertEqual(r.run.error.code, "revision_exhausted")
        self.assertEqual(len(r.candidates), 1)
        self.assertFalse(any(e.node_id == "revise" for e in r.executions))

    async def test_three_revisions_preserve_distinct_candidates_and_executions(self):
        raw = config(); raw["workflow"]["revision_regions"][0]["max_revisions"] = 3
        raw["execution"]["max_model_attempts"] = 32
        r = await self.execute("exhaust", raw=raw)
        self.assertEqual(r.run.error.code, "revision_exhausted")
        self.assertEqual([c.revision for c in r.candidates], [0, 1, 2, 3])
        self.assertEqual([c.previous_candidate_id for c in r.candidates[1:]], [c.candidate_id for c in r.candidates[:-1]])
        self.assertEqual((r.run.tool_calls, r.run.model_attempts), (8, 9))
        self.assertEqual(len({review.execution_id for review in r.reviews}), 4)

    async def test_unknown_required_check_does_not_call_independent_model(self):
        raw = config(False); raw["schemas"]["learning_plan"]["required"].remove("total")
        delegate = fixture_client("learning_pass_v1")
        class MissingTotal:
            async def generate(self, instruction, data, *, schema=None):
                value = json.loads(await delegate.generate(instruction, data, schema=schema))
                if "sections" in value:
                    del value["total"]
                return json.dumps(value)
        r = await self.execute(raw=raw, client=MissingTotal())
        self.assertEqual((r.checks[0].status, r.run.error.code), ("unknown", "check_unknown"))
        self.assertFalse(any(a.purpose == "review" for a in r.model_attempts))

    async def test_revisions_share_tool_and_model_budgets(self):
        for field, value, code in (("max_tool_calls", 3, "tool_budget_exceeded"), ("max_model_attempts", 4, "model_budget_exceeded")):
            raw = config(); raw["execution"][field] = value
            r = await self.execute(raw=raw)
            self.assertEqual(r.run.error.code, code)
            self.assertIsNone(r.run.output)
            self.assertFalse(r.approvals)
            self.assertEqual(r.run.tool_calls if field == "max_tool_calls" else r.run.model_attempts, value)

    async def test_false_review_candidate_and_invented_excerpt_cannot_approve(self):
        for corruption in ("candidate", "excerpt", "tool", "assessment"):
            delegate = fixture_client("learning_pass_v1")
            class CorruptReview:
                async def generate(self, instruction, data, *, schema=None):
                    value = json.loads(await delegate.generate(instruction, data, schema=schema))
                    if data.get("stage") == "delivery_review":
                        if corruption == "candidate": value["review"]["candidate_id"] = "another-candidate"
                        if corruption == "excerpt": value["review"]["knowledge_correctness"]["evidence"][0]["excerpt"] = "invented evidence absent from sources"
                        if corruption == "tool": value["tool_evidence"][0]["call_id"] = "invented-call"
                        if corruption == "assessment": value["review"]["knowledge_correctness"]["status"] = "unknown"
                    return json.dumps(value)
            r = await self.execute("pass", client=CorruptReview())
            self.assertEqual(r.run.error.code, "invalid_tool_evidence" if corruption == "tool" else "invalid_review")
            self.assertIsNone(r.run.output)
            self.assertFalse(r.approvals)

    async def test_old_candidate_tool_call_cannot_be_cited_for_revision(self):
        delegate = fixture_client("learning_revise_v1")
        seen = []
        class OldCall:
            async def generate(self, instruction, data, *, schema=None):
                value = json.loads(await delegate.generate(instruction, data, schema=schema))
                if "tool_observations" in data and data["tool_observations"]:
                    seen.extend(item["call_id"] for item in data["tool_observations"])
                if data.get("stage") == "delivery_review": value["tool_evidence"][0]["call_id"] = seen[1]
                return json.dumps(value)
        r = await self.execute(client=OldCall())
        self.assertEqual(r.run.error.code, "invalid_tool_evidence")
        self.assertIsNone(r.run.output)

    def audit_args(self, r):
        return dict(plan=self.plan, snapshot_id="frozen-revision-test", approval=r.approvals[-1], candidate=r.candidates[-1],
            checks=[c for c in r.checks if c.candidate_id == r.candidates[-1].candidate_id], review=r.reviews[-1],
            attempts=r.model_attempts, executions=r.executions, tools=r.tool_executions, inputs=INPUTS, output=r.run.output)

    async def test_final_audit_rejects_changed_object_rules_check_or_review_source(self):
        r = await self.execute("pass")
        validate_approval(**self.audit_args(r))
        for corruption in ("output", "rules", "check", "source", "candidate", "numeric_type", "role", "inputs", "raw_response"):
            changed = r.model_copy(deep=True); args = self.audit_args(changed)
            if corruption == "output": args["output"] = {**changed.run.output, "total": 999}
            if corruption == "rules": changed.approvals[0].rules_hash = "0" * 64
            if corruption == "check": changed.checks[0].status = "unknown"
            if corruption == "source": next(a for a in changed.model_attempts if a.purpose == "review").purpose = "generate"
            if corruption == "candidate": changed.candidates[0].data["sections"][0]["minutes"] += 1
            if corruption == "numeric_type": args["output"] = deepcopy(changed.run.output); args["output"]["sections"][0]["minutes"] = float(args["output"]["sections"][0]["minutes"])
            if corruption == "role": next(a for a in changed.model_attempts if a.purpose == "review").role_id = "planner"
            if corruption == "inputs": args["inputs"] = {**INPUTS, "duration": 10}
            if corruption == "raw_response": next(a for a in changed.model_attempts if a.purpose == "review").response_text = None
            with self.subTest(corruption=corruption), self.assertRaises(WorkflowExecutionError): validate_approval(**args)

    async def test_failed_tool_cannot_masquerade_as_successful_fact(self):
        r = await self.execute("pass"); args = self.audit_args(r)
        r.tool_executions[-1].status = "failed"
        with self.assertRaises(WorkflowExecutionError): validate_approval(**args)

    async def test_approval_persistence_failure_never_returns_completion(self):
        class Broken(MemoryResultStore):
            async def save_approval(self, record): raise OSError("controlled persistence failure")
        with self.assertRaises(WorkflowPersistenceError): await self.execute("pass", store=Broken())

    async def test_review_protocol_recovery_is_recorded_and_charged_to_same_budget(self):
        delegate = fixture_client("learning_pass_v1")
        class Recover:
            invalid = True
            async def generate(self, instruction, data, *, schema=None):
                value = json.loads(await delegate.generate(instruction, data, schema=schema))
                if data.get("stage") == "delivery_review" and self.invalid:
                    self.invalid = False
                    value["review"]["candidate_id"] = "wrong-candidate"
                return json.dumps(value)
        raw = config(); raw["execution"]["protocol_retries"] = 1
        r = await self.execute("pass", raw=raw, client=Recover())
        self.assertEqual(r.run.status, "completed")
        self.assertEqual(r.run.model_attempts, 5)
        self.assertEqual([a.status for a in r.model_attempts if a.purpose == "review"], ["failed", "completed"])
        self.assertEqual(r.approvals[0].review_attempt_id, r.model_attempts[-1].attempt_id)


class RegionCompilerTests(unittest.TestCase):
    def test_invalid_entries_routes_overlap_feedback_and_review_sources_are_located(self):
        registry = builtin_tool_registry()
        changes = [lambda c: c["workflow"]["nodes"][4].update(expected="revise"),
                   lambda c: c["workflow"]["edges"][-1].update(target="generate"),
                   lambda c: c["workflow"]["edges"][2].update(target="success"),
                   lambda c: c["workflow"]["nodes"][3].update(role_id="planner"),
                   lambda c: c["workflow"]["nodes"][3]["inputs"].update(candidate={"source":"node","node_id":"generate","path":[]}),
                   lambda c: c["workflow"]["revision_regions"].append({**deepcopy(c["workflow"]["revision_regions"][0]),"id":"overlap"})]
        for change in changes:
            raw = config(); change(raw)
            with self.subTest(change=change), self.assertRaises(WorkflowValidationError) as caught:
                compile_workflow(raw, catalog=registry.catalog, model_profiles={"default": PROFILE})
            self.assertTrue(all(issue.field_path for issue in caught.exception.issues))
