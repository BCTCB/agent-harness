"""P0 parsing and local contract checks, without graph compilation or execution."""

import json
from typing import Literal

from pydantic import ValidationError

from .errors import WorkflowIssue, WorkflowValidationError, pointer
from .schema_types import ArraySchema, ObjectSchema, schema_issues
from .specs import (
    AppConfigSpec, ConditionNodeSpec, EndNodeSpec, GenerateNodeSpec, InputReference,
    LiteralArgument, NodeReference, RevisionReference,
    ReviewNodeSpec, StartNodeSpec, ToolCatalogSpec, ToolNodeSpec, WorkflowAppSpec,
)

MAX_IMPORT_BYTES = 2 * 1024 * 1024


def _location(raw, parts):
    """Remove Pydantic union tags while retaining actual JSON property names."""
    result = []
    current = raw
    for part in parts:
        if isinstance(current, dict) and part in current:
            result.append(part)
            current = current[part]
        elif isinstance(current, list) and isinstance(part, int) and 0 <= part < len(current):
            result.append(part)
            current = current[part]
        elif part not in {"start", "agent", "generate", "review", "tool", "condition", "end",
                          "input", "node", "revision", "reference", "literal", "object", "array",
                          "string", "integer", "number", "boolean", "str", "int", "float", "bool"}:
            result.append(part)
    return result


def _owner(raw, path):
    current = raw
    node_id = edge_id = None
    for i, part in enumerate(path):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and isinstance(part, int) and part < len(current):
            current = current[part]
            if isinstance(current, dict) and i and path[i - 1] == "nodes":
                node_id = current.get("id")
            elif isinstance(current, dict) and i and path[i - 1] == "edges":
                edge_id = current.get("id")
        else:
            break
    return node_id, edge_id


def _parse(model, raw):
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        issues = []
        for error in exc.errors(include_input=False, include_url=False):
            path = _location(raw, error["loc"])
            node_id, edge_id = _owner(raw, path)
            code = "invalid_config"
            if "schemas" in path:
                code = "unsupported_schema"
            elif any(key in path for key in ("inputs", "value_ref", "result_ref", "ref", "candidate_ref", "limit_ref")):
                code = "invalid_reference"
            elif any(key in path for key in ("execution", "max_revisions", "max_context_chars")):
                code = "invalid_budget"
            issues.append(WorkflowIssue(code=code, message=error["msg"], node_id=node_id,
                                        edge_id=edge_id, field_path=pointer(path)))
        raise WorkflowValidationError(issues) from exc


def parse_config(raw: dict, *, catalog: ToolCatalogSpec, mode: Literal["simulate", "live"] = "simulate") -> AppConfigSpec:
    config = _parse(AppConfigSpec, raw)
    issues = config_issues(config, catalog=catalog, mode=mode)
    if issues:
        raise WorkflowValidationError(issues)
    return config


def parse_workflow_app(raw: dict, *, catalog: ToolCatalogSpec,
                       mode: Literal["simulate", "live"] = "simulate") -> WorkflowAppSpec:
    app = _parse(WorkflowAppSpec, raw)
    prefix = "/application/config"
    issues = config_issues(app.application.config, catalog=catalog, mode=mode)
    if issues:
        raise WorkflowValidationError([issue.model_copy(update={"field_path": prefix + issue.field_path})
                                       for issue in issues])
    return app


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON property: " + key)
        result[key] = value
    return result


def _nonfinite(value):
    raise ValueError("Non-finite JSON number: " + value)


def load_workflow_app(text: str | bytes, *, catalog: ToolCatalogSpec,
                      mode: Literal["simulate", "live"] = "simulate") -> WorkflowAppSpec:
    size = len(text.encode("utf-8")) if isinstance(text, str) else len(text)
    if size > MAX_IMPORT_BYTES:
        raise WorkflowValidationError([WorkflowIssue(code="import_too_large", message="Import exceeds 2 MiB", field_path="")])
    try:
        raw = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_nonfinite)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise WorkflowValidationError([WorkflowIssue(code="invalid_json", message=str(exc), field_path="")]) from exc
    return parse_workflow_app(raw, catalog=catalog, mode=mode)


def config_issues(config: AppConfigSpec, *, catalog: ToolCatalogSpec,
                  mode: Literal["simulate", "live"] = "simulate") -> list[WorkflowIssue]:
    """Local names, data shapes and tool authorization; no path/dominance claims."""
    from jsonschema import Draft202012Validator
    issues = []

    def add(code, path, message, node_id=None, edge_id=None):
        issues.append(WorkflowIssue(code=code, message=message, field_path=pointer(path),
                                    node_id=node_id, edge_id=edge_id))

    def unique(items, attribute, path):
        seen = set()
        for i, item in enumerate(items):
            key = getattr(item, attribute)
            if key in seen:
                add("duplicate_id", (*path, i, attribute), "Duplicate identifier: " + key)
            seen.add(key)

    unique(config.roles, "id", ("roles",))
    unique(config.tool_bindings, "tool_id", ("tool_bindings",))
    unique(config.workflow.nodes, "id", ("workflow", "nodes"))
    unique(config.workflow.edges, "id", ("workflow", "edges"))
    unique(config.workflow.revision_regions, "id", ("workflow", "revision_regions"))
    for key, schema in config.schemas.items():
        if key.startswith("platform."):
            add("reserved_schema", ("schemas", key), "Platform schemas cannot be overridden")
        issues.extend(schema_issues(schema, ("schemas", key)))

    definitions = {(tool.tool_id, tool.version): tool for tool in catalog.tools}
    bindings = {binding.tool_id: binding for binding in config.tool_bindings}
    roles = {role.id: role for role in config.roles}
    nodes = {node.id: node for node in config.workflow.nodes}
    regions = {region.id: region for region in config.workflow.revision_regions}
    edges = {edge.id: edge for edge in config.workflow.edges}

    for i, binding in enumerate(config.tool_bindings):
        definition = definitions.get((binding.tool_id, binding.version))
        if definition is None:
            add("unknown_tool_version", ("tool_bindings", i, "version"), "Tool/version is absent from the server catalog")
        elif binding.enabled and mode not in definition.supported_modes:
            add("unsupported_tool_mode", ("tool_bindings", i, "tool_id"), "Tool does not support " + mode)
    for i, role in enumerate(config.roles):
        if len(set(role.allowed_tools)) != len(role.allowed_tools):
            add("invalid_tool_authorization", ("roles", i, "allowed_tools"), "Tool grants must be unique")
        for j, tool_id in enumerate(role.allowed_tools):
            if tool_id not in bindings:
                add("invalid_tool_authorization", ("roles", i, "allowed_tools", j), "Authorized tool requires an application binding")

    def node_schema(node_id):
        node = nodes[node_id]
        if isinstance(node, StartNodeSpec):
            return config.schemas.get(node.input_schema_id)
        if isinstance(node, GenerateNodeSpec):
            return config.schemas.get(node.output_schema_id)
        if isinstance(node, ToolNodeSpec) and node.tool_id in bindings:
            tool = definitions.get((node.tool_id, bindings[node.tool_id].version))
            return tool.result_schema if tool else None
        # P4 defines the full review-result adapter. These two fields are fixed now.
        if isinstance(node, ReviewNodeSpec):
            return ObjectSchema.model_validate({"type": "object", "properties": {
                "verdict": {"type": "string", "enum": ["pass", "revise", "reject"]},
                "feedback": {"type": "string"}}, "required": ["verdict", "feedback"]})
        return None

    starts = [node for node in config.workflow.nodes if isinstance(node, StartNodeSpec)]

    def walk(schema, path):
        for part in path:
            if isinstance(schema, ObjectSchema) and isinstance(part, str):
                schema = schema.properties[part]
            elif isinstance(schema, ArraySchema) and isinstance(part, int) and part < schema.maxItems:
                schema = schema.items
            else:
                raise KeyError(part)
        return schema

    def reference(ref, path, owner):
        schema = None
        if isinstance(ref, InputReference):
            schema = node_schema(starts[0].id) if len(starts) == 1 else None
        elif isinstance(ref, NodeReference):
            if ref.node_id not in nodes:
                add("invalid_reference", (*path, "node_id"), "Referenced node does not exist", owner)
                return None
            schema = node_schema(ref.node_id)
        elif isinstance(ref, RevisionReference):
            region = regions.get(ref.region_id)
            if region is None:
                add("invalid_reference", (*path, "region_id"), "Referenced revision region does not exist", owner)
                return None
            if ref.slot != "feedback" and region.candidate_ref.node_id in nodes:
                schema = node_schema(region.candidate_ref.node_id)
                if schema is not None:
                    try:
                        schema = walk(schema, region.candidate_ref.path)
                    except KeyError:
                        return None  # Region's own candidate_ref reports the cause below.
            # Feedback shape and lifecycle are fixed by the P4 adapter.
        if schema is None:
            return None
        try:
            result = walk(schema, ref.path)
        except KeyError:
            add("invalid_reference", (*path, "path"), "Path is not declared by the source Schema", owner)
            return None
        if ref.projection is not None:
            if not isinstance(result, ArraySchema):
                add("invalid_reference", (*path, "projection"), "Projection source must be a bounded array", owner)
                return None
            try:
                item = walk(result.items, ref.projection.path)
            except KeyError:
                add("invalid_reference", (*path, "projection", "path"), "Projected field is not declared", owner)
                return None
            result = ArraySchema(type="array", items=item, maxItems=result.maxItems, minItems=result.minItems)
        return result

    for i, node in enumerate(config.workflow.nodes):
        path = ("workflow", "nodes", i)
        if isinstance(node, (StartNodeSpec, GenerateNodeSpec)):
            key = "input_schema_id" if isinstance(node, StartNodeSpec) else "output_schema_id"
            if getattr(node, key) not in config.schemas:
                add("unknown_schema", (*path, key), "Schema is not declared", node.id)
        if isinstance(node, (GenerateNodeSpec, ReviewNodeSpec)):
            if node.role_id not in roles:
                add("unknown_role", (*path, "role_id"), "Role is not declared", node.id)
            for key, ref in node.inputs.items():
                reference(ref, (*path, "inputs", key), node.id)
        if isinstance(node, ConditionNodeSpec):
            reference(node.value_ref, (*path, "value_ref"), node.id)
        if isinstance(node, EndNodeSpec):
            reference(node.result_ref, (*path, "result_ref"), node.id)
        if isinstance(node, ToolNodeSpec):
            binding = bindings.get(node.tool_id)
            tool = definitions.get((node.tool_id, binding.version)) if binding else None
            if binding is None or not binding.enabled:
                add("tool_not_enabled", (*path, "tool_id"), "Tool node requires an enabled application binding", node.id)
            if tool is not None:
                for key in tool.parameters_schema.required:
                    if key not in node.arguments:
                        add("invalid_tool_arguments", (*path, "arguments", key), "Required tool argument is missing", node.id)
                for key, arg in node.arguments.items():
                    arg_path = (*path, "arguments", key)
                    expected = tool.parameters_schema.properties.get(key)
                    if expected is None:
                        add("invalid_tool_arguments", arg_path, "Tool argument is not declared", node.id)
                    elif isinstance(arg, LiteralArgument):
                        for error in Draft202012Validator(expected.model_dump()).iter_errors(arg.value):
                            add("invalid_tool_arguments", (*arg_path, "value", *error.absolute_path), error.message, node.id)
                    else:
                        actual = reference(arg, arg_path, node.id)
                        if actual is not None and actual.type != expected.type and not (actual.type == "integer" and expected.type == "number"):
                            add("invalid_tool_arguments", arg_path, "Reference type does not match tool parameter", node.id)
        region_id = node.delivery_region_id if isinstance(node, EndNodeSpec) else (
            node.revision_region_id if isinstance(node, (GenerateNodeSpec, ReviewNodeSpec, ConditionNodeSpec)) else None)
        if region_id is not None and region_id not in regions:
            add("unknown_revision_region", path, "Revision region is not declared", node.id)
    if config.workflow.entry_node not in nodes:
        add("unknown_node", ("workflow", "entry_node"), "Entry node is not declared")
    for i, edge in enumerate(config.workflow.edges):
        for key in ("source", "target"):
            if getattr(edge, key) not in nodes:
                add("unknown_node", ("workflow", "edges", i, key), "Edge endpoint is not declared", edge_id=edge.id)
    for i, region in enumerate(config.workflow.revision_regions):
        path = ("workflow", "revision_regions", i)
        reference(region.candidate_ref, (*path, "candidate_ref"), None)
        for key in ("review_node_id", "route_node_id", "revision_node_id"):
            if getattr(region, key) not in nodes:
                add("unknown_node", (*path, key), "Region node is not declared")
        if region.feedback_edge_id not in edges:
            add("unknown_edge", (*path, "feedback_edge_id"), "Feedback edge is not declared")
        unique(region.checks, "id", (*path, "checks"))
        for j, check in enumerate(region.checks):
            reference(check.limit_ref, (*path, "checks", j, "limit_ref"), None)
    return issues
