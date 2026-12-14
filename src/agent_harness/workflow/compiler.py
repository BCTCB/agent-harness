"""Validate and freeze acyclic graphs with explicit bounded review feedback regions."""

from dataclasses import dataclass
import hashlib
import json
from typing import Literal, Mapping

from jsonschema import Draft202012Validator

from .catalog import parse_tool_catalog
from .errors import WorkflowIssue, WorkflowValidationError, pointer
from .references import assignable, node_references, reference_schema
from .regions import REVIEW_SCHEMA, region_issues, slot_schema
from .schema_types import ObjectSchema
from .specs import (AppConfigSpec, ConditionNodeSpec, EndNodeSpec, GenerateNodeSpec,
                    InputReference, NodeReference, ReviewNodeSpec, RevisionReference,
                    StartNodeSpec, ToolCatalogSpec, ToolNodeSpec)
from .validation import parse_config

COMPILER_VERSION = "workflow-1.0"
REVIEW_COMPILER_VERSION = "workflow-1.1"


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True)
class ModelProfileBinding:
    """Host-supplied actual model description; excludes credentials and local paths."""
    provider: str
    model: str
    parameters_json: str
    output_capability: Literal["json_object", "json_schema"]

    def __post_init__(self):
        parameters = json.loads(self.parameters_json)
        if not isinstance(parameters, dict) or not self.provider or not self.model:
            raise ValueError("Model profile requires provider, model and a parameter object")
        if self.output_capability not in {"json_object", "json_schema"}:
            raise ValueError("Unsupported model output capability")
        object.__setattr__(self, "parameters_json", canonical_json(parameters))

    def description(self):
        return {"provider": self.provider, "model": self.model, "parameters": json.loads(self.parameters_json),
                "output_capability": self.output_capability}


@dataclass(frozen=True)
class CompiledWorkflow:
    """Only immutable strings and tuples; properties return detached parsed copies."""
    compiler_version: str
    semantic_hash: str
    config_json: str
    catalog_json: str
    model_bindings_json: str
    node_schemas_json: str
    mode: Literal["simulate", "live"]
    topological_order: tuple[str, ...]

    @property
    def config(self):
        return AppConfigSpec.model_validate_json(self.config_json)

    @property
    def catalog(self):
        return ToolCatalogSpec.model_validate_json(self.catalog_json)

    @property
    def node_schemas(self):
        return {key: ObjectSchema.model_validate(value) for key, value in json.loads(self.node_schemas_json).items()}


def compile_workflow(config: AppConfigSpec | dict, *, catalog: ToolCatalogSpec,
                     model_profiles: Mapping[str, ModelProfileBinding],
                     mode: Literal["simulate", "live"] = "simulate") -> CompiledWorkflow:
    if mode not in {"simulate", "live"}:
        raise ValueError("Mode must be simulate or live")
    catalog = parse_tool_catalog(catalog.model_dump(mode="json"))
    raw = config.model_dump(mode="json") if isinstance(config, AppConfigSpec) else config
    config = parse_config(raw, catalog=catalog, mode=mode)
    issues = []

    def add(code, path, message, node=None, edge=None):
        issues.append(WorkflowIssue(code=code, message=message, field_path=pointer(path), node_id=node, edge_id=edge))

    nodes = {node.id: node for node in config.workflow.nodes}
    indexes = {node.id: i for i, node in enumerate(config.workflow.nodes)}
    feedbacks = region_issues(config, nodes, add)
    if issues:
        raise WorkflowValidationError(issues)
    incoming = {key: [] for key in nodes}
    outgoing = {key: [] for key in nodes}
    for edge in config.workflow.edges:
        if edge.id not in feedbacks:
            incoming[edge.target].append(edge)
            outgoing[edge.source].append(edge)
    regions = {region.id: region for region in config.workflow.revision_regions}
    version = REVIEW_COMPILER_VERSION if regions else COMPILER_VERSION
    starts = [node for node in nodes.values() if isinstance(node, StartNodeSpec)]
    if len(starts) != 1 or not isinstance(nodes[config.workflow.entry_node], StartNodeSpec):
        add("invalid_entry", ("workflow", "entry_node"), "Exactly one start node must be the entry")
    if not any(isinstance(node, EndNodeSpec) for node in nodes.values()):
        add("missing_end", ("workflow", "nodes"), "Workflow requires an end node")
    for i, node in enumerate(config.workflow.nodes):
        path = ("workflow", "nodes", i)
        branches = [edge.branch for edge in config.workflow.edges if edge.source == node.id]
        required = [] if isinstance(node, EndNodeSpec) else ["pass", "revise", "reject"] if isinstance(node, ConditionNodeSpec) else ["next"]
        if any(region.revision_node_id == node.id for region in regions.values()):
            required = ["feedback"]
        if sorted(branches) != sorted(required):
            add("invalid_branches", path, "Expected exits: " + ", ".join(required), node.id)
        if isinstance(node, StartNodeSpec) and incoming[node.id]:
            add("invalid_entry", path, "Start node cannot have incoming edges", node.id)
        if node.id != config.workflow.entry_node and not incoming[node.id]:
            add("unreachable_node", path, "Node has no incoming path", node.id)
    pending = {key: len(value) for key, value in incoming.items()}
    ready = sorted(key for key in nodes if pending[key] == 0)
    order = []
    while ready:
        key = ready.pop(0)
        order.append(key)
        for edge in outgoing[key]:
            pending[edge.target] -= 1
            if pending[edge.target] == 0:
                ready.append(edge.target)
                ready.sort()
    if len(order) != len(nodes):
        add("ordinary_cycle", ("workflow", "edges"), "Ordinary graph must be acyclic")
    reached = set()

    def reach(key):
        if key in reached:
            return
        reached.add(key)
        for edge in outgoing[key]:
            reach(edge.target)

    reach(config.workflow.entry_node)
    for key in nodes.keys() - reached:
        add("unreachable_node", ("workflow", "nodes", indexes[key]), "Node is not reachable from entry", key)
    if issues:
        raise WorkflowValidationError(issues)

    # A referenced execution must dominate the consumer on every incoming path.
    dominators = {}
    for key in order:
        parents = [edge.source for edge in incoming[key]]
        dominators[key] = {key} | (set.intersection(*(dominators[p] for p in parents)) if parents else set())
    bindings = {b.tool_id: b for b in config.tool_bindings}
    tools = {(t.tool_id, t.version): t for t in catalog.tools}
    schemas = {}
    for key in order:
        node = nodes[key]
        if isinstance(node, StartNodeSpec):
            schemas[key] = config.schemas[node.input_schema_id]
        elif isinstance(node, GenerateNodeSpec):
            schemas[key] = config.schemas[node.output_schema_id]
        elif isinstance(node, ToolNodeSpec):
            schemas[key] = tools[(node.tool_id, bindings[node.tool_id].version)].result_schema
        elif isinstance(node, ReviewNodeSpec):
            schemas[key] = REVIEW_SCHEMA
        elif isinstance(node, ConditionNodeSpec):
            # Resolved below, after its predecessor's fields are checked.
            schemas[key] = None
        else:
            schemas[key] = None
        for suffix, ref in node_references(node):
            path = ("workflow", "nodes", indexes[key], *suffix)
            if isinstance(ref, RevisionReference):
                region = regions[ref.region_id]
                allowed = ({region.review_node_id} if ref.slot == "candidate" else set()) | {region.revision_node_id}
                if ref.slot == "feedback":
                    allowed = {region.revision_node_id} | {edge.target for edge in config.workflow.edges if edge.source == region.route_node_id and edge.branch == "reject"}
                if ref.slot == "approved_candidate":
                    allowed = {n.id for n in nodes.values() if isinstance(n, EndNodeSpec) and n.outcome == "success" and n.delivery_region_id == region.id}
                if key not in allowed:
                    add("unavailable_revision_slot", path, "Slot is unavailable at this region phase", key)
                    continue
                source_schema = slot_schema(ref, config, nodes)
            else:
                source = config.workflow.entry_node if isinstance(ref, InputReference) else ref.node_id
                if source == key or source not in dominators[key]:
                    add("unavailable_reference", path, "Source must precede this node on every path", key)
                    continue
                if schemas[source] is None:
                    add("invalid_reference", path, "Source node does not expose data", key)
                    continue
                source_schema = schemas[source]
            try:
                actual = reference_schema(ref, source_schema)
            except ValueError as exc:
                add("unavailable_reference", path, str(exc), key)
                continue
            if isinstance(node, ToolNodeSpec):
                expected = tools[(node.tool_id, bindings[node.tool_id].version)].parameters_schema.properties[suffix[1]]
                if not assignable(actual, expected):
                    add("reference_type_mismatch", path, "Source Schema is not contained by the tool parameter Schema", key)
            elif isinstance(node, ConditionNodeSpec):
                if actual.type in {"array", "object"} or not Draft202012Validator(actual.model_dump()).is_valid(node.expected):
                    add("condition_type_mismatch", path, "Condition requires a scalar and a matching expected value", key)
                else:
                    schemas[key] = ObjectSchema.model_validate({"type": "object", "properties": {
                        "value": actual.model_dump(), "branch": {"type": "string", "enum": ["pass", "revise", "reject"]}},
                        "required": ["value", "branch"]})
        if isinstance(node, (GenerateNodeSpec, ReviewNodeSpec)):
            role = next(role for role in config.roles if role.id == node.role_id)
            if role.model_profile not in model_profiles:
                add("unknown_model_profile", ("workflow", "nodes", indexes[key], "role_id"), "Model profile is not bound by host", key)
    for i, region in enumerate(config.workflow.revision_regions):
        for j, check in enumerate(region.checks):
            path = ("workflow", "revision_regions", i, "checks", j, "limit_ref")
            ref = check.limit_ref
            source = config.workflow.entry_node if isinstance(ref, InputReference) else ref.node_id if isinstance(ref, NodeReference) else None
            if source is None or source not in dominators[region.candidate_ref.node_id] - {region.candidate_ref.node_id}:
                add("invalid_check_source", path, "Check limit must precede the original candidate")
                continue
            try:
                if reference_schema(ref, schemas[source]).type != "integer":
                    raise ValueError("sum_lte limit must be an integer")
            except ValueError as exc:
                add("invalid_check_source", path, str(exc))
    if issues:
        raise WorkflowValidationError(issues)
    used_profiles = {role.model_profile for role in config.roles if any(isinstance(n, (GenerateNodeSpec, ReviewNodeSpec)) and n.role_id == role.id for n in nodes.values())}
    descriptions = {key: model_profiles[key].description() for key in sorted(used_profiles)}
    selected_catalog = ToolCatalogSpec(catalog_schema_version=catalog.catalog_schema_version,
                                      tools=[tools[(b.tool_id, b.version)] for b in sorted(config.tool_bindings, key=lambda b: b.tool_id)])
    # Declaration order has no execution meaning. Field paths/array data retain order.
    semantic = config.model_dump(mode="json")
    for key, attr in (("roles", "id"), ("tool_bindings", "tool_id")):
        semantic[key].sort(key=lambda item: item[attr])
    for role in semantic["roles"]:
        role["allowed_tools"].sort()
    semantic["workflow"]["nodes"].sort(key=lambda item: item["id"])
    semantic["workflow"]["edges"].sort(key=lambda item: item["id"])
    catalog_json = canonical_json(selected_catalog.model_dump(mode="json"))
    digest = hashlib.sha256(canonical_json({"config": semantic, "tools": json.loads(catalog_json),
                                           "models": descriptions, "compiler_version": version}).encode()).hexdigest()
    return CompiledWorkflow(compiler_version=version, semantic_hash=digest,
                            config_json=canonical_json(config.model_dump(mode="json")), catalog_json=catalog_json,
                            model_bindings_json=canonical_json(descriptions),
                            node_schemas_json=canonical_json({key: schema.model_dump() for key, schema in schemas.items() if schema is not None}),
                            mode=mode, topological_order=tuple(order))
