"""Version 1 workflow configuration. Parsing never executes a node or a tool."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue

from ._base import DataPath, Identifier, Spec, Text
from .schema_types import ObjectSchema


class ArrayProjectionSpec(Spec):
    """Project one declared path from each item of a bounded array."""
    kind: Literal["array_field"]
    path: DataPath = Field(min_length=1)


class _Reference(Spec):
    path: DataPath
    projection: ArrayProjectionSpec | None = None


class InputReference(_Reference):
    source: Literal["input"]


class NodeReference(_Reference):
    source: Literal["node"]
    node_id: Identifier


class RevisionReference(_Reference):
    source: Literal["revision"]
    region_id: Identifier
    slot: Literal["candidate", "feedback", "approved_candidate"]


ReferenceSpec = Annotated[InputReference | NodeReference | RevisionReference, Field(discriminator="source")]


class LiteralArgument(Spec):
    source: Literal["literal"]
    value: JsonValue


ToolArgumentSpec = Annotated[InputReference | NodeReference | RevisionReference | LiteralArgument,
                             Field(discriminator="source")]


class RoleSpec(Spec):
    id: Identifier
    name: Text
    model_profile: Identifier
    prompt: Text
    max_context_chars: int = Field(default=24000, ge=1, le=64000)
    allowed_tools: list[Identifier] = Field(default_factory=list)


class ToolBindingSpec(Spec):
    tool_id: Identifier
    version: Text
    enabled: bool


class _Node(Spec):
    id: Identifier
    name: Text


class StartNodeSpec(_Node):
    type: Literal["start"]
    input_schema_id: Identifier


class _AgentNode(_Node):
    type: Literal["agent"]
    role_id: Identifier
    task: Text
    inputs: dict[Identifier, ReferenceSpec]
    tool_mode: Literal["auto", "off"]


class GenerateNodeSpec(_AgentNode):
    operation: Literal["generate"]
    output_schema_id: Identifier
    revision_region_id: Identifier | None = None


class ReviewNodeSpec(_AgentNode):
    operation: Literal["review"]
    output_schema_id: Literal["platform.review_result.v1"]
    revision_region_id: Identifier


AgentNodeSpec = Annotated[GenerateNodeSpec | ReviewNodeSpec, Field(discriminator="operation")]


class ToolNodeSpec(_Node):
    type: Literal["tool"]
    tool_id: Identifier
    arguments: dict[Identifier, ToolArgumentSpec]


class ConditionNodeSpec(_Node):
    type: Literal["condition"]
    value_ref: ReferenceSpec
    operator: Literal["eq"]
    expected: str | int | float | bool
    revision_region_id: Identifier | None = None


class EndNodeSpec(_Node):
    type: Literal["end"]
    outcome: Literal["success", "failure"]
    result_ref: ReferenceSpec
    delivery_region_id: Identifier | None = None


NodeSpec = Annotated[StartNodeSpec | AgentNodeSpec | ToolNodeSpec | ConditionNodeSpec | EndNodeSpec,
                     Field(discriminator="type")]


class EdgeSpec(Spec):
    id: Identifier
    source: Identifier
    target: Identifier
    branch: Literal["next", "pass", "revise", "reject", "feedback"]


class SumLteCheckSpec(Spec):
    id: Identifier
    kind: Literal["sum_lte"]
    candidate_items_path: DataPath
    value_path: DataPath
    reported_total_path: DataPath
    limit_ref: ReferenceSpec
    required: bool


class RevisionRegionSpec(Spec):
    id: Identifier
    candidate_ref: NodeReference
    review_node_id: Identifier
    route_node_id: Identifier
    revision_node_id: Identifier
    feedback_edge_id: Identifier
    max_revisions: int = Field(default=1, ge=0, le=3)
    review_instruction: Text
    checks: list[SumLteCheckSpec]


class WorkflowSpec(Spec):
    workflow_schema_version: Literal["1"]
    entry_node: Identifier
    nodes: list[NodeSpec] = Field(min_length=1, max_length=64)
    edges: list[EdgeSpec] = Field(max_length=128)
    revision_regions: list[RevisionRegionSpec]


class ExecutionPolicySpec(Spec):
    max_model_attempts: int = Field(default=8, ge=1, le=32)
    max_tool_calls: int = Field(default=8, ge=0, le=32)
    timeout_seconds: int = Field(default=60, ge=1, le=300)
    tool_timeout_seconds: int = Field(default=10, ge=1, le=300)
    protocol_retries: int = Field(default=0, ge=0, le=1)
    require_approval: bool


class AppConfigSpec(Spec):
    app_schema_version: Literal["1"]
    roles: list[RoleSpec]
    schemas: dict[Identifier, ObjectSchema]
    tools_schema_version: Literal["1"]
    tool_bindings: list[ToolBindingSpec]
    workflow: WorkflowSpec
    execution: ExecutionPolicySpec


class NodePosition(Spec):
    x: float
    y: float


class ViewportSpec(NodePosition):
    zoom: float = Field(gt=0, le=4)


class EditorLayout(Spec):
    nodes: dict[Identifier, NodePosition]
    viewport: ViewportSpec


class ApplicationSpec(Spec):
    name: Text
    description: str
    config: AppConfigSpec
    editor_layout: EditorLayout


class WorkflowAppSpec(Spec):
    format_version: Literal["1"]
    kind: Literal["agent-harness-workflow-app"]
    application: ApplicationSpec


class ToolCatalogEntrySpec(Spec):
    """Server-owned metadata; handlers are registered separately in a later phase."""
    tool_id: Identifier
    version: Text
    name: Text
    description: Text
    parameters_schema: ObjectSchema
    result_schema: ObjectSchema
    read_only: Literal[True]
    supported_modes: list[Literal["simulate", "live"]] = Field(min_length=1, max_length=2)


class ToolCatalogSpec(Spec):
    catalog_schema_version: Literal["1"]
    tools: list[ToolCatalogEntrySpec]
