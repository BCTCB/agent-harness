"""HTTP request contracts; the server owns snapshots, budgets and credentials."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from agent_harness.workflow._base import Spec, Text
from agent_harness.workflow import (AppConfigSpec, ApplicationSpec, EditorLayout, WorkflowSpec,
                                    StartNodeSpec, GenerateNodeSpec, ReviewNodeSpec, ToolNodeSpec,
                                    ConditionNodeSpec, EndNodeSpec)

UUIDText = Annotated[str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]


class APIWorkflowSpec(WorkflowSpec):
    # OpenAPI discriminator mappings require string refs, while nested Pydantic
    # discriminators emit an inline mapping for agent. Preserve all concrete types
    # as anyOf in HTTP docs; the formal P0 parser still applies at the boundary.
    nodes: list[StartNodeSpec | GenerateNodeSpec | ReviewNodeSpec | ToolNodeSpec | ConditionNodeSpec | EndNodeSpec] = Field(min_length=1, max_length=64)


class APIAppConfigSpec(AppConfigSpec):
    workflow: APIWorkflowSpec


class APIApplicationSpec(ApplicationSpec):
    config: APIAppConfigSpec


class DraftUpdate(Spec):
    edit_version: int = Field(ge=1)
    config: APIAppConfigSpec


class LayoutUpdate(Spec):
    edit_version: int = Field(ge=1)
    editor_layout: EditorLayout


class RevisionCreate(Spec):
    edit_version: int = Field(ge=1)
    notes: str = Field(default="", max_length=4000)
    mode: Literal["simulate", "live"] = "simulate"


class RevisionSelection(Spec):
    revision_id: UUIDText


class DraftRestore(RevisionSelection):
    edit_version: int = Field(ge=1)


class DraftSource(Spec):
    kind: Literal["draft"]
    edit_version: int = Field(ge=1)


class RevisionSource(Spec):
    kind: Literal["revision"]
    revision_id: UUIDText


class RunCreate(Spec):
    application_id: UUIDText
    source: Annotated[DraftSource | RevisionSource, Field(discriminator="kind")]
    mode: Literal["simulate", "live"]
    fixture_id: str | None = None
    inputs: dict[str, JsonValue]

    @model_validator(mode="after")
    def fixture_mode(self):
        if self.mode == "simulate" and self.fixture_id is None:
            raise ValueError("Simulation requires fixture_id")
        if self.mode == "live" and self.fixture_id is not None:
            raise ValueError("Live mode forbids fixture_id")
        return self


class CopyApplication(Spec):
    name: Text


class ApplicationMetadata(Spec):
    name: Text
    description: str


class BudgetLimitUpdate(Spec):
    edit_version: int = Field(ge=1)
    model_limit: int = Field(ge=0, le=1000000000)
    tool_limit: int = Field(ge=0, le=1000000000)
    authorization: Text = Field(max_length=1000)


class PreflightRequest(Spec):
    source: Annotated[DraftSource | RevisionSource, Field(discriminator="kind")]
    mode: Literal["simulate", "live"]
