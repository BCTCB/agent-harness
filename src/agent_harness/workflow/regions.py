"""Compile explicit, disjoint bounded revision regions; no ordinary back edges."""

from .references import reference_schema, node_references
from .schema_types import ArraySchema, ObjectSchema
from .specs import (ConditionNodeSpec, EndNodeSpec, GenerateNodeSpec, InputReference,
                    NodeReference, ReviewNodeSpec, RevisionReference)

REVIEW_SCHEMA = ObjectSchema.model_validate({"type": "object", "additionalProperties": False,
    "properties": {"verdict": {"type": "string", "enum": ["pass", "revise", "reject"]},
                   "feedback": {"type": "string", "minLength": 1}}, "required": ["verdict", "feedback"]})


def region_issues(config, nodes, add):
    """The initial generator enters a closed review/route/revise region once."""
    edges = {edge.id: edge for edge in config.workflow.edges}
    owners, feedbacks = {}, set()
    for i, region in enumerate(config.workflow.revision_regions):
        path = ("workflow", "revision_regions", i)
        initial, review, route, revise = (nodes[key] for key in (region.candidate_ref.node_id,
            region.review_node_id, region.route_node_id, region.revision_node_id))
        members = {initial.id, review.id, route.id, revise.id}
        if len(members) != 4 or members & owners.keys():
            add("overlapping_revision_region", path, "Revision regions must have distinct, disjoint members")
        owners.update({key: region.id for key in members})
        if not isinstance(initial, GenerateNodeSpec) or not isinstance(revise, GenerateNodeSpec):
            add("invalid_revision_region", path, "Candidate and revision sources must generate structured objects")
            continue
        if not isinstance(review, ReviewNodeSpec) or not isinstance(route, ConditionNodeSpec):
            add("invalid_revision_region", path, "Region requires its own review and condition nodes")
            continue
        if any(node.revision_region_id != region.id for node in (review, route, revise)):
            add("invalid_revision_region", path, "Review, route and revision nodes must declare this region")
        if review.role_id in {initial.role_id, revise.role_id} or review.tool_mode != "off":
            add("invalid_reviewer", path, "Independent reviewer must use a different role and tool_mode=off", review.id)
        for consumer in (review, revise):
            for suffix, ref in node_references(consumer):
                if isinstance(ref, NodeReference) and ref.node_id in {initial.id, revise.id}:
                    add("invalid_revision_source", path, "Region consumers must use current revision slots rather than a stale node candidate", consumer.id)
        candidate = review.inputs.get("candidate")
        if candidate != RevisionReference(source="revision", region_id=region.id, slot="candidate", path=[]):
            add("invalid_review_source", path, "Review candidate input must read the current region candidate", review.id)
        for slot in ("candidate", "feedback"):
            if not any(isinstance(ref, RevisionReference) and ref.region_id == region.id and ref.slot == slot
                       for ref in revise.inputs.values()):
                add("invalid_revision_source", path, "Revision must explicitly consume current candidate and feedback", revise.id)
        if (route.expected != "pass" or route.value_ref != NodeReference(source="node", node_id=review.id, path=["verdict"])):
            add("invalid_review_route", path, "Region route must compare its review.verdict with pass", route.id)
        feedback = edges[region.feedback_edge_id]
        if (feedback.source, feedback.target, feedback.branch) != (revise.id, review.id, "feedback"):
            add("invalid_feedback_edge", path, "Declared feedback must connect revision to its review", edge=feedback.id)
        feedbacks.add(feedback.id)
        expected_in = {review.id: {(initial.id, "next"), (revise.id, "feedback")},
                       route.id: {(review.id, "next")}, revise.id: {(route.id, "revise")}}
        for key, expected in expected_in.items():
            actual = [(edge.source, edge.branch) for edge in edges.values() if edge.target == key]
            if len(actual) != len(expected) or set(actual) != expected:
                add("invalid_region_entry", path, "Region has an undeclared or missing entry", key)
        initial_out = [(edge.target, edge.branch) for edge in edges.values() if edge.source == initial.id]
        if initial_out != [(review.id, "next")]:
            add("approval_bypass", path, "Initial candidate must enter its review directly", initial.id)
        for branch in ("pass", "reject"):
            exits = [edge for edge in edges.values() if edge.source == route.id and edge.branch == branch]
            if len(exits) != 1:
                continue  # The shared branch validation reports this error.
            end = nodes[exits[0].target]
            if [(edge.source, edge.branch) for edge in edges.values() if edge.target == end.id] != [(route.id, branch)]:
                add("invalid_region_entry", path, "Region exit has an undeclared incoming path", end.id)
            if branch == "pass":
                if (not isinstance(end, EndNodeSpec) or end.outcome != "success" or end.delivery_region_id != region.id
                    or end.result_ref != RevisionReference(source="revision", region_id=region.id, slot="approved_candidate", path=[])):
                    add("approval_bypass", path, "Pass must deliver this region's entire approved candidate", end.id)
            elif not isinstance(end, EndNodeSpec) or end.outcome != "failure":
                add("invalid_review_route", path, "Reject must lead to a failure end", end.id)
        try:
            first = reference_schema(region.candidate_ref, config.schemas[initial.output_schema_id])
            revised = reference_schema(region.candidate_ref, config.schemas[revise.output_schema_id])
            if not isinstance(first, ObjectSchema) or first != revised:
                raise ValueError("Initial and revised candidates must share an identical object Schema")
            for check in region.checks:
                items = declared_path(first, check.candidate_items_path)
                if not isinstance(items, ArraySchema) or declared_path(items.items, check.value_path).type != "integer":
                    raise ValueError("sum_lte requires a declared bounded array of integer values")
                if declared_path(first, check.reported_total_path).type != "integer":
                    raise ValueError("Reported total must be an integer field")
        except (ValueError, KeyError) as exc:
            add("invalid_region_schema", path, str(exc))
    for edge in edges.values():
        if edge.branch == "feedback" and edge.id not in feedbacks:
            add("undeclared_feedback", ("workflow", "edges"), "Only declared region feedback edges are allowed", edge=edge.id)
    for node in nodes.values():
        if isinstance(node, ReviewNodeSpec) and owners.get(node.id) != node.revision_region_id:
            add("invalid_review_source", ("workflow", "nodes"), "Review node must belong to a declared region", node.id)
        if isinstance(node, (GenerateNodeSpec, ReviewNodeSpec, ConditionNodeSpec)) and node.revision_region_id is not None and owners.get(node.id) != node.revision_region_id:
            add("invalid_region_member", ("workflow", "nodes"), "Only declared members may claim a revision region", node.id)
        if isinstance(node, EndNodeSpec) and node.outcome == "success" and (config.execution.require_approval or config.workflow.revision_regions) and node.delivery_region_id is None:
            add("approval_required", ("workflow", "nodes"), "Every successful end requires a delivery region", node.id)
    return feedbacks


def declared_path(schema, path):
    """Checks may observe missing optional data as unknown, never as passed."""
    for part in path:
        if isinstance(schema, ObjectSchema) and isinstance(part, str):
            schema = schema.properties[part]
        elif isinstance(schema, ArraySchema) and isinstance(part, int) and part < schema.maxItems:
            schema = schema.items
        else:
            raise ValueError("Check path is not declared by the candidate Schema")
    return schema


def slot_schema(ref, config, nodes):
    region = next(region for region in config.workflow.revision_regions if region.id == ref.region_id)
    if ref.slot == "feedback":
        return REVIEW_SCHEMA
    initial = nodes[region.candidate_ref.node_id]
    return reference_schema(region.candidate_ref, config.schemas[initial.output_schema_id])
