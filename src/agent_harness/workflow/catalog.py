"""Server-owned, versioned tool metadata. No handlers or calls are implemented here."""

import json
from importlib.resources import files

from .errors import WorkflowIssue, WorkflowValidationError
from .schema_types import schema_issues
from .specs import ToolCatalogSpec


def parse_tool_catalog(raw: dict) -> ToolCatalogSpec:
    from .validation import _parse
    catalog = _parse(ToolCatalogSpec, raw)
    seen = set()
    issues = []
    for i, tool in enumerate(catalog.tools):
        key = (tool.tool_id, tool.version)
        if key in seen:
            issues.append(WorkflowIssue(code="duplicate_tool_version", message="Duplicate tool/version",
                                        field_path=f"/tools/{i}/version"))
        seen.add(key)
        if len(set(tool.supported_modes)) != len(tool.supported_modes):
            issues.append(WorkflowIssue(code="invalid_tool_modes", message="Supported modes must be unique",
                                        field_path=f"/tools/{i}/supported_modes"))
        issues.extend(schema_issues(tool.parameters_schema, ("tools", i, "parameters_schema")))
        issues.extend(schema_issues(tool.result_schema, ("tools", i, "result_schema")))
    if issues:
        raise WorkflowValidationError(issues)
    return catalog


def builtin_tool_catalog() -> ToolCatalogSpec:
    """Return fresh validated metadata, never a shared mutable catalog."""
    resource = files("agent_harness.workflow").joinpath("schemas/builtin-tools.catalog.json")
    return parse_tool_catalog(json.loads(resource.read_text(encoding="utf-8")))
