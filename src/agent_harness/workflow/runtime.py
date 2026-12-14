"""Serial workflow execution, bounded revisions and exact approved delivery."""

import asyncio
from copy import deepcopy
from dataclasses import dataclass, field
import json

from agent_harness.conversation.execution.deepseek_actions import StrictDeepSeekActionClient
from .compiler import CompiledWorkflow
from .errors import WorkflowIssue, WorkflowValidationError
from .executor import WorkflowNodeExecutor
from .models import (NodeExecution, RunBudget, RunRecord, RunResult, WorkflowExecutionError,
                     WorkflowPersistenceError, CandidateRecord, ReviewRecord, ApprovalRecord, execution_error, new_id, persist, timestamp)
from .references import resolve_reference
from .schema_types import validate_instance
from .specs import ConditionNodeSpec, EndNodeSpec, GenerateNodeSpec, ReviewNodeSpec, RevisionReference, LiteralArgument, StartNodeSpec, ToolNodeSpec
from .review import digest, rules_hash, run_checks, eligible_tool_ids, review_request, parse_workflow_review, validate_approval
from .tools import ToolRunner


def _equal(left, right):
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    return left == right


@dataclass
class RegionState:
    candidate: CandidateRecord | None = None
    review: ReviewRecord | None = None
    approval: ApprovalRecord | None = None
    checks: list = field(default_factory=list)
    feedback: dict | None = None
    revisions: int = 0
    failure_code: str = "review_rejected"


class WorkflowRuntime:
    def __init__(self, *, model_bindings, tool_registry, store):
        self.model_bindings = dict(model_bindings)
        self.tool_registry, self.store = tool_registry, store

    async def run(self, plan: CompiledWorkflow, inputs: dict, *, run_id: str | None = None, snapshot_id: str | None = None, deadline_seconds: float | None = None) -> RunResult:
        config, catalog = plan.config, plan.catalog
        nodes = {node.id: node for node in config.workflow.nodes}
        outgoing = {key: {} for key in nodes}
        for edge in config.workflow.edges:
            outgoing[edge.source][edge.branch] = edge.target
        record = RunRecord(run_id=new_id() if run_id is None else run_id, semantic_hash=plan.semantic_hash, mode=plan.mode,
                           status="running", started_at=timestamp())
        executions, attempts, tool_records = [], [], []
        candidates, checks, reviews, approvals = [], [], [], []
        regions = {region.id: region for region in config.workflow.revision_regions}
        states = {key: RegionState() for key in regions}
        snapshot_id = plan.semantic_hash if snapshot_id is None else snapshot_id
        budget = RunBudget(config.execution)
        if deadline_seconds is not None:
            budget.deadline = min(budget.deadline, asyncio.get_running_loop().time() + deadline_seconds)
        completed = {}
        current = None
        await persist(self.store.save_run, record)
        try:
            expected_profiles = json.loads(plan.model_bindings_json)
            clients = {}
            for key, description in expected_profiles.items():
                if key not in self.model_bindings or self.model_bindings[key].profile.description() != description:
                    raise execution_error("model_binding_mismatch", "Runtime model binding differs from the compiled snapshot")
                client = self.model_bindings[key].client
                if isinstance(client, StrictDeepSeekActionClient):
                    raise execution_error("unsupported_model_client", "Legacy action clients cannot execute workflow nodes")
                clients[key] = client
            enabled = {binding.tool_id for binding in config.tool_bindings if binding.enabled}
            handlers = self.tool_registry.snapshot(catalog, enabled)
            tools = ToolRunner(run_id=record.run_id, mode=plan.mode, config=config, catalog=catalog,
                               handlers=handlers, budget=budget, store=self.store, records=tool_records)
            executor = WorkflowNodeExecutor(run_id=record.run_id, config=config, clients=clients, tools=tools,
                                            budget=budget, store=self.store, attempts=attempts)
            validate_instance(config.schemas[nodes[config.workflow.entry_node].input_schema_id], inputs)
            # A detached input snapshot protects references from caller/client mutation.
            inputs = deepcopy(inputs)

            def resolve(ref):
                slots = {}
                for key, state in states.items():
                    if state.candidate is not None:
                        slots[(key, "candidate")] = state.candidate.data
                    if state.feedback is not None:
                        slots[(key, "feedback")] = state.feedback
                    if state.approval is not None and state.approval.candidate_id == state.candidate.candidate_id:
                        slots[(key, "approved_candidate")] = state.candidate.data
                return resolve_reference(ref, run_id=record.run_id, inputs=inputs, executions=completed, revision_slots=slots)

            def audit(state, output):
                validate_approval(plan=plan, snapshot_id=snapshot_id, approval=state.approval, candidate=state.candidate,
                    checks=state.checks, review=state.review, attempts=attempts, executions=executions,
                    tools=tool_records, inputs=inputs, output=output)

            cursor = config.workflow.entry_node
            while True:
                budget.remaining()
                node = nodes[cursor]
                current = NodeExecution(run_id=record.run_id, execution_id=new_id(), node_id=node.id,
                                        node_type=node.type, status="running", started_at=timestamp())
                executions.append(current)
                await persist(self.store.save_execution, current)
                branch = "next"
                if isinstance(node, StartNodeSpec):
                    current.inputs = deepcopy(inputs)
                    current.output = deepcopy(inputs)
                elif isinstance(node, GenerateNodeSpec):
                    budget.agent_steps += 1
                    for region in regions.values():
                        if node.id == region.revision_node_id:
                            state = states[region.id]
                            if state.review is None or state.review.verdict != "revise" or state.revisions >= region.max_revisions:
                                raise execution_error("revision_exhausted", "Revision entry has no authorized remaining revision", node.id)
                            state.revisions += 1
                            branch = "feedback"
                    current.inputs = {key: resolve(ref) for key, ref in node.inputs.items()}
                    await persist(self.store.save_execution, current)
                    current.output = await executor.generate(node, current)
                elif isinstance(node, ReviewNodeSpec):
                    budget.agent_steps += 1
                    region, state = regions[node.revision_region_id], states[node.revision_region_id]
                    if state.candidate is None:
                        raise execution_error("missing_candidate", "Review has no current candidate", node.id)
                    current.inputs = {key: resolve(ref) for key, ref in node.inputs.items()}
                    if current.inputs["candidate"] != state.candidate.data:
                        raise execution_error("invalid_review_source", "Review does not read the current exact candidate", node.id)
                    await persist(self.store.save_execution, current)
                    rule_hash = rules_hash(config, region)
                    state.checks = run_checks(region, state.candidate, rule_hash, resolve)
                    for check in state.checks:
                        checks.append(check)
                        await persist(self.store.save_check, check)
                    blocked = [check for check in state.checks if check.required and check.status != "passed"]
                    response, attempt_id = None, None
                    if blocked:
                        verdict = "reject" if any(check.status == "unknown" for check in blocked) else "revise"
                        feedback = "; ".join(f"{check.rule_id}: {check.reason} (sum={check.actual_sum}, total={check.reported_total}, limit={check.limit})" for check in blocked)
                        state.failure_code = "check_unknown" if verdict == "reject" else "checks_failed"
                    else:
                        request = review_request(config, region, state.candidate, current, state.checks, tool_records)
                        value = await executor.generate(node, current, review_request=request,
                            validate_review=lambda value: parse_workflow_review(value, request[1], state.candidate, tool_records))
                        response = parse_workflow_review(value, request[1], state.candidate, tool_records)
                        attempt_id = attempts[-1].attempt_id
                        verdict = {"allow": "pass", "revise": "revise", "refuse": "reject"}[response.review.decision]
                        feedback = response.review.feedback
                        state.failure_code = "review_rejected"
                    review = ReviewRecord(review_id=new_id(), run_id=record.run_id, candidate_id=state.candidate.candidate_id,
                        execution_id=current.execution_id, rules_hash=rule_hash, check_ids=[check.check_id for check in state.checks],
                        attempt_id=attempt_id, verdict=verdict, feedback=feedback, review=response.review if response else None,
                        tool_citations=[citation.model_dump(mode="json") for citation in response.tool_evidence] if response else [], created_at=timestamp())
                    reviews.append(review); state.review = review
                    state.feedback = {"verdict": verdict, "feedback": feedback}
                    await persist(self.store.save_review, review)
                    current.output = deepcopy(state.feedback)
                elif isinstance(node, ToolNodeSpec):
                    current.inputs = {key: deepcopy(arg.value) if isinstance(arg, LiteralArgument) else resolve(arg)
                                      for key, arg in node.arguments.items()}
                    await persist(self.store.save_execution, current)
                    tool = await tools.execute(node=node, execution_id=current.execution_id, tool_id=node.tool_id,
                                               arguments=current.inputs, owner="node")
                    if tool.status != "completed":
                        raise WorkflowExecutionError(tool.error)
                    current.output = deepcopy(tool.output)
                elif isinstance(node, ConditionNodeSpec):
                    value = resolve(node.value_ref)
                    branch = "pass" if _equal(value, node.expected) else "reject" if value == "reject" else "revise"
                    current.inputs = {"value": value, "expected": node.expected}
                    if node.revision_region_id is not None:
                        region, state = regions[node.revision_region_id], states[node.revision_region_id]
                        if state.review is None or state.review.candidate_id != state.candidate.candidate_id or state.review.execution_id != completed[region.review_node_id].execution_id:
                            raise execution_error("invalid_review_source", "Route does not have a review of its current candidate", node.id)
                        if branch == "revise" and state.revisions >= region.max_revisions:
                            branch = "reject"
                            state.failure_code = "revision_exhausted"
                            state.feedback = {"verdict": "reject", "feedback": "revision_exhausted: " + state.review.feedback}
                        current.inputs.update({"candidate_id": state.candidate.candidate_id, "review_id": state.review.review_id,
                                               "revisions": state.revisions, "max_revisions": region.max_revisions})
                    current.output = {"value": value, "branch": branch}
                elif isinstance(node, EndNodeSpec):
                    current.output = resolve(node.result_ref)
                    if node.outcome == "failure":
                        if isinstance(node.result_ref, RevisionReference):
                            state = states[node.result_ref.region_id]
                            raise execution_error(state.failure_code, state.feedback["feedback"], node.id)
                        raise execution_error("workflow_rejected", "Workflow reached a failure end", node.id)
                    if node.delivery_region_id is not None:
                        state = states[node.delivery_region_id]
                        if state.approval is None:
                            raise execution_error("approval_required", "Current candidate has no independent approval", node.id)
                        audit(state, current.output)
                        record.approval_id = state.approval.approval_id
                    elif config.execution.require_approval or regions:
                        raise execution_error("approval_required", "Delivery requires a bound approval", node.id)
                budget.remaining()
                current.status, current.finished_at = "completed", timestamp()
                current.tool_call_ids = sorted(eligible_tool_ids(current, nodes, executions, tool_records))
                await persist(self.store.save_execution, current)
                completed[node.id] = current.model_copy(deep=True)
                for region in regions.values():
                    state = states[region.id]
                    if node.id in {region.candidate_ref.node_id, region.revision_node_id}:
                        data = deepcopy(current.output)
                        for part in region.candidate_ref.path:
                            data = data[part]
                        previous = state.candidate.candidate_id if state.candidate is not None else None
                        candidate = CandidateRecord(candidate_id=new_id(), run_id=record.run_id, region_id=region.id,
                            execution_id=current.execution_id, revision=state.revisions, previous_candidate_id=previous,
                            data=data, candidate_hash=digest(data), tool_call_ids=current.tool_call_ids, created_at=timestamp())
                        candidates.append(candidate)
                        await persist(self.store.save_candidate, candidate)
                        state.candidate = candidate; state.review = None; state.approval = None; state.feedback = None; state.checks = []
                    if node.id == region.review_node_id and state.review.verdict == "pass":
                        review = state.review
                        approval = ApprovalRecord(approval_id=new_id(), run_id=record.run_id, snapshot_id=snapshot_id,
                            semantic_hash=plan.semantic_hash, region_id=region.id, candidate_id=state.candidate.candidate_id,
                            candidate_execution_id=state.candidate.execution_id, candidate_hash=state.candidate.candidate_hash,
                            rules_hash=review.rules_hash, check_ids=review.check_ids, review_id=review.review_id,
                            review_execution_id=review.execution_id, review_attempt_id=review.attempt_id, created_at=timestamp())
                        state.approval = approval
                        audit(state, state.candidate.data)
                        await persist(self.store.save_approval, approval)
                        approvals.append(approval)
                if isinstance(node, EndNodeSpec):
                    record.output = deepcopy(current.output)
                    record.status = "completed"
                    break
                cursor = outgoing[node.id][branch]
        except WorkflowPersistenceError:
            # Never return completed after unconfirmed persistence, or switch stores.
            raise
        except asyncio.CancelledError as cancelled:
            record.status = "cancelled"
            if current is not None and current.status == "running":
                current.status, current.finished_at = "cancelled", timestamp()
                try:
                    await persist(self.store.save_execution, current)
                except WorkflowPersistenceError as exc:
                    raise cancelled from exc
            record.model_attempts, record.tool_calls, record.agent_steps = budget.model_attempts, budget.tool_calls, budget.agent_steps
            record.finished_at = timestamp()
            try:
                await persist(self.store.save_run, record)
            except WorkflowPersistenceError as exc:
                raise cancelled from exc
            raise
        except (WorkflowExecutionError, WorkflowValidationError) as exc:
            record.status = "failed"
            record.error = exc.issue if isinstance(exc, WorkflowExecutionError) else exc.issues[0]
            record.output = None
            if current is not None and current.status == "running":
                current.status, current.error, current.finished_at = "failed", record.error, timestamp()
                await persist(self.store.save_execution, current)
        record.model_attempts, record.tool_calls, record.agent_steps = budget.model_attempts, budget.tool_calls, budget.agent_steps
        record.finished_at = timestamp()
        await persist(self.store.save_run, record)
        return RunResult(run=record, executions=executions, model_attempts=attempts, tool_executions=tool_records,
                         candidates=candidates, checks=checks, reviews=reviews, approvals=approvals)
