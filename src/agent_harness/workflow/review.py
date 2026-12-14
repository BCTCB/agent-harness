"""Structured checks and a workflow adapter for the unchanged ReviewVerdict."""

from copy import deepcopy
import hashlib
import json

from pydantic import Field, ValidationError

from agent_harness.conversation.delivery import ASSESSMENTS, REVIEW_PROTOCOL, ReviewVerdict, parse_review
from agent_harness.conversation.errors import ActionValidationError
from ._base import DataPath, Spec, Text
from .compiler import canonical_json
from .models import CheckRecord, execution_error, new_id, timestamp
from .specs import NodeReference
from .references import resolve_reference


class ToolCitation(Spec):
    call_id: Text
    candidate_path: DataPath
    result_path: DataPath
    excerpt: Text


class WorkflowReviewResponse(Spec):
    review: ReviewVerdict
    tool_evidence: list[ToolCitation] = Field(max_length=32)


def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def select(value, path):
    for part in path:
        value = value[part]
    return value


def rules_hash(config, region):
    node = next(node for node in config.workflow.nodes if node.id == region.review_node_id)
    role = next(role for role in config.roles if role.id == node.role_id)
    return digest({"region": region.model_dump(mode="json"), "review_node": node.model_dump(mode="json"),
                   "review_role": role.model_dump(mode="json"), "check_version": "sum_lte-1"})


def check_values(spec, candidate, limit):
    result = {"status": "unknown", "reason": "missing_or_ambiguous_structured_values",
              "actual_sum": None, "reported_total": None, "limit": limit if type(limit) is int else None}
    try:
        items = select(candidate, spec.candidate_items_path)
        reported = select(candidate, spec.reported_total_path)
        values = [select(item, spec.value_path) for item in items]
    except (KeyError, IndexError, TypeError):
        return result
    result["reported_total"] = deepcopy(reported)
    if (not isinstance(items, list) or not values or any(type(value) is not int or value < 0 for value in values)
        or type(reported) is not int or type(limit) is not int or limit <= 0):
        return result
    total = sum(values)
    result["actual_sum"] = total
    result["status"] = "passed" if total == reported and total <= limit else "failed"
    result["reason"] = "sum_and_limit_hold" if result["status"] == "passed" else "reported_total_mismatch" if total != reported else "duration_limit_exceeded"
    return result


def run_checks(region, candidate, rule_hash, resolve):
    return [CheckRecord(check_id=new_id(), run_id=candidate.run_id, candidate_id=candidate.candidate_id,
                candidate_hash=candidate.candidate_hash, rules_hash=rule_hash, rule_id=spec.id,
                required=spec.required, created_at=timestamp(), **check_values(spec, candidate.data, resolve(spec.limit_ref)))
            for spec in region.checks]


def eligible_tool_ids(execution, nodes, executions, tools, visited=None):
    """Only this execution's calls and explicitly consumed node data qualify.

    A prior revision's private Agent calls do not acquire current provenance just
    because the old candidate is supplied through a revision slot.
    """
    visited = set() if visited is None else visited
    if execution.execution_id in visited:
        return set()
    visited.add(execution.execution_id)
    result = {call.call_id for call in tools if call.run_id == execution.run_id and
              call.execution_id == execution.execution_id and call.status == "completed"}
    node = nodes[execution.node_id]
    refs = node.inputs.values() if node.type == "agent" else node.arguments.values() if node.type == "tool" else []
    for ref in refs:
        if isinstance(ref, NodeReference):
            previous = [item for item in executions if item.run_id == execution.run_id and item.node_id == ref.node_id
                        and item.status == "completed" and item.finished_at <= execution.started_at]
            if not previous:
                raise execution_error("invalid_tool_source", "Consumed source execution is missing", node.id)
            result.update(eligible_tool_ids(previous[-1], nodes, executions, tools, visited))
    return result


def review_request(config, region, candidate, execution, checks, tools):
    node = next(node for node in config.workflow.nodes if node.id == region.review_node_id)
    role = next(role for role in config.roles if role.id == node.role_id)
    facts = [call.model_dump(mode="json") for call in tools if call.call_id in candidate.tool_call_ids
             and call.run_id == candidate.run_id and call.status == "completed"]
    if len(facts) != len(candidate.tool_call_ids):
        raise execution_error("invalid_tool_source", "Candidate tool evidence is missing or unsuccessful", node.id)
    data = {"stage": "delivery_review", "candidate_id": candidate.candidate_id,
            "candidate": canonical_json(candidate.data),
            "task": canonical_json({key: value for key, value in execution.inputs.items() if key != "candidate"}),
            "history": [], "consultations": [{"request": fact["call_id"], "content": canonical_json(fact)} for fact in facts],
            "content_checks": [check.model_dump(mode="json") for check in checks], "tool_facts": facts}
    instruction = role.prompt + "\n" + node.task + "\n" + region.review_instruction + "\n" + REVIEW_PROTOCOL
    instruction += ("\nWorkflow adapter: return {review: ReviewVerdict, tool_evidence: []}. "
                    "For each tool fact cited as consultation evidence, provide its actual call_id, "
                    "result_path, candidate_path and an exact excerpt present in BOTH fields. "
                    "Only the supplied successful tool_facts are eligible. Never invent a call or cite a previous candidate's private calls.")
    return instruction, data, WorkflowReviewResponse.model_json_schema()


def parse_workflow_review(value, data, candidate, tools):
    try:
        response = WorkflowReviewResponse.model_validate_json(canonical_json(value))
        review = parse_review(canonical_json(value["review"]), data)
    except (ValidationError, ActionValidationError, ValueError) as exc:
        raise execution_error("invalid_review", "Independent review has invalid assessments, evidence or candidate identity") from exc
    calls = {call.call_id: call for call in tools}
    cited = [evidence for name in ASSESSMENTS for evidence in getattr(review, name).evidence if evidence.source == "consultation"]
    if cited and not response.tool_evidence:
        raise execution_error("invalid_tool_evidence", "Consultation evidence requires concrete workflow tool citations")
    for citation in response.tool_evidence:
        call = calls.get(citation.call_id)
        if (call is None or citation.call_id not in candidate.tool_call_ids or call.run_id != candidate.run_id
            or call.status != "completed" or not call.charged):
            raise execution_error("invalid_tool_evidence", "Cited tool call is not successful current-candidate evidence")
        try:
            result = select(call.output, citation.result_path)
            used = select(candidate.data, citation.candidate_path)
        except (KeyError, IndexError, TypeError) as exc:
            raise execution_error("invalid_tool_evidence", "Tool evidence path does not exist") from exc
        if (citation.excerpt not in (result if isinstance(result, str) else canonical_json(result))
            or citation.excerpt not in (used if isinstance(used, str) else canonical_json(used))
            or not any(citation.excerpt in evidence.excerpt for evidence in cited)):
            raise execution_error("invalid_tool_evidence", "Tool excerpt is not present in both actual result and candidate use")
    for evidence in cited:
        if not any(citation.excerpt in evidence.excerpt for citation in response.tool_evidence):
            raise execution_error("invalid_tool_evidence", "Tool consultation excerpt has no matching concrete citation")
    return response


def validate_approval(*, plan, snapshot_id, approval, candidate, checks, review, attempts, executions, tools, inputs, output):
    """Recompute candidate/checks and verify the exact saved independent call."""
    config = plan.config
    region = next(region for region in config.workflow.revision_regions if region.id == approval.region_id)
    source = next((item for item in executions if item.execution_id == candidate.execution_id), None)
    reviewer = next((item for item in executions if item.execution_id == review.execution_id), None)
    attempt = next((item for item in attempts if item.attempt_id == review.attempt_id), None)
    nodes = {node.id: node for node in config.workflow.nodes}
    completed = {item.node_id: item for item in executions if item.status == "completed"}
    def resolve(ref):
        return resolve_reference(ref, run_id=candidate.run_id, inputs=inputs, executions=completed,
                                 revision_slots={(region.id, "candidate"): candidate.data})
    identity = (approval.run_id == candidate.run_id == review.run_id and approval.snapshot_id == snapshot_id
        and approval.semantic_hash == plan.semantic_hash and candidate.region_id == region.id and approval.candidate_id == candidate.candidate_id == review.candidate_id
        and approval.candidate_execution_id == candidate.execution_id and approval.candidate_hash == candidate.candidate_hash == digest(candidate.data)
        and approval.rules_hash == review.rules_hash == rules_hash(config, region)
        and approval.review_id == review.review_id and approval.review_execution_id == review.execution_id
        and approval.review_attempt_id == review.attempt_id and approval.check_ids == review.check_ids == [check.check_id for check in checks])
    if not identity or source is None or reviewer is None or attempt is None:
        raise execution_error("invalid_approval", "Approval does not bind the current candidate, rules and actual executions")
    if (source.run_id != candidate.run_id or source.status != "completed" or source.node_id != (region.candidate_ref.node_id if candidate.revision == 0 else region.revision_node_id)
        or not 0 <= candidate.revision <= region.max_revisions or (candidate.previous_candidate_id is None) != (candidate.revision == 0)
        or digest(select(source.output, region.candidate_ref.path)) != candidate.candidate_hash or digest(output) != candidate.candidate_hash
        or set(candidate.tool_call_ids) != eligible_tool_ids(source, nodes, executions, tools)):
        raise execution_error("delivery_source_mismatch", "Delivered object or tool sources differ from the approved candidate")
    reviewer_node = nodes[region.review_node_id]
    if (reviewer.run_id != candidate.run_id or reviewer.node_id != region.review_node_id or reviewer.status != "completed"
        or digest(reviewer.inputs["candidate"]) != candidate.candidate_hash or reviewer.output != {"verdict": review.verdict, "feedback": review.feedback}
        or attempt.run_id != candidate.run_id or attempt.execution_id != reviewer.execution_id or attempt.status != "completed"
        or not attempt.charged or attempt.purpose != "review" or attempt.node_id != reviewer.node_id or attempt.role_id != reviewer_node.role_id
        or attempt.model_profile != next(role.model_profile for role in config.roles if role.id == reviewer_node.role_id)):
        raise execution_error("invalid_review_source", "Approval's independent model call has the wrong source")
    if digest(reviewer.inputs) != digest({key: resolve(ref) for key, ref in reviewer_node.inputs.items()}):
        raise execution_error("invalid_review_source", "Review input differs from frozen task inputs and current candidate")
    if len(checks) != len(region.checks):
        raise execution_error("invalid_checks", "Approval is missing a declared check")
    for spec, check in zip(region.checks, checks):
        expected = check_values(spec, candidate.data, resolve(spec.limit_ref))
        if (check.run_id != candidate.run_id or check.candidate_id != candidate.candidate_id or check.candidate_hash != candidate.candidate_hash
            or check.rules_hash != approval.rules_hash or check.rule_id != spec.id or check.rule_version != "sum_lte-1" or check.required != spec.required
            or any(getattr(check, key) != value for key, value in expected.items()) or spec.required and check.status != "passed"):
            raise execution_error("invalid_checks", "Required checks are unknown, failed or no longer match the candidate")
    _, data, _ = review_request(config, region, candidate, reviewer, checks, tools)
    try:
        raw = json.loads(attempt.response_text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise execution_error("invalid_review_source", "Saved independent response is missing or corrupt") from exc
    response = parse_workflow_review(raw, data, candidate, tools)
    if (response.review != review.review or review.verdict != "pass" or review.review.decision != "allow"
        or response.tool_evidence != [ToolCitation.model_validate(item) for item in review.tool_citations]):
        raise execution_error("invalid_review_source", "Saved approval differs from the actual independent review response")
