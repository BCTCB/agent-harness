"""Version 1 definition contracts. Parsing here performs no file or model I/O."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer


RoleId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$", min_length=1, max_length=64)]
NonBlankText = Annotated[str, Field(min_length=1, pattern=r"\S")]
ContentHash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$", min_length=64, max_length=64)]
SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"


class _SpecModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_default=True, hide_input_in_errors=True)


class _FrozenSpecModel(_SpecModel):
    model_config = ConfigDict(frozen=True)


class InlinePrompt(_SpecModel):
    text: NonBlankText


class FilePrompt(_SpecModel):
    file: NonBlankText = Field(description="Path relative to the Agent definition file; resolved by the loader.")


# Closed alternatives enforce exactly one field, including rejection of nulls.
PromptSpec = InlinePrompt | FilePrompt


class ContextSpec(_FrozenSpecModel):
    history: Literal["none", "user_visible"] = "user_visible"
    max_chars: int = Field(default=24000, gt=0, description="Input character budget, not a model token limit.")


def _validate_recipients(recipients):
    if len(recipients) != len(set(recipients)):
        raise ValueError("allowed_recipients must not contain duplicate role IDs")
    return recipients


class AgentCollaborationSpec(_SpecModel):
    # Pydantic deep-copies mutable defaults for each definition.
    allowed_recipients: list[RoleId] = Field(default=[], json_schema_extra={"uniqueItems": True})

    _unique_recipients = field_validator("allowed_recipients")(_validate_recipients)


class TeamCollaborationSpec(_FrozenSpecModel):
    mode: Literal["delegation"] = "delegation"
    max_depth: int = Field(default=3, ge=0, description="Entry depth is 0; each delegation adds 1. Zero disables delegation.")


class RuntimeSpec(_FrozenSpecModel):
    max_model_calls_per_turn: int = Field(default=8, gt=0)
    timeout_seconds: float = Field(default=120.0, gt=0, allow_inf_nan=False,
                                   description="Finite positive deadline shared by all calls in a turn.")


class DeliverySpec(_FrozenSpecModel):
    reviewer_agent: RoleId
    instruction: NonBlankText
    max_revisions: int = Field(default=1, ge=0, le=2)
    fraction_equalities: bool = False


class _DeliveryTeamModel(_SpecModel):
    delivery: DeliverySpec | None = None

    @model_serializer(mode="wrap")
    def portable_delivery(self, handler):
        # Existing ungated definition hashes and saved sessions remain valid.
        result = handler(self)
        if self.delivery is None:
            result.pop("delivery", None)
        return result


class AgentSpec(_SpecModel):
    """User-authored Agent definition; model_profile is a host-owned name only."""

    model_config = ConfigDict(json_schema_extra={"$schema": SCHEMA_DIALECT})

    schema_version: Literal["1"] = "1"
    id: RoleId
    description: NonBlankText
    prompt: PromptSpec
    model_profile: NonBlankText = "default"
    context: ContextSpec = ContextSpec()
    collaboration: AgentCollaborationSpec = AgentCollaborationSpec()


class TeamSpec(_DeliveryTeamModel):
    """User-authored team entry point. Cross-file checks belong to validation."""

    model_config = ConfigDict(json_schema_extra={"$schema": SCHEMA_DIALECT})

    schema_version: Literal["1"] = "1"
    id: RoleId
    agents_dir: NonBlankText = "agents"
    entry_agent: RoleId
    collaboration: TeamCollaborationSpec = TeamCollaborationSpec()
    runtime: RuntimeSpec = RuntimeSpec()


class DefinitionSource(_FrozenSpecModel):
    """Local diagnostics, kept separate from portable semantic content."""

    definition_path: NonBlankText
    prompt_path: NonBlankText | None = None


class ResolvedAgentSpec(_FrozenSpecModel):
    """Compiler output boundary; no file references, clients or credentials.

    The compiler supplies content_hash. Local source metadata is optional
    and excluded from the portable snapshot; it is not part of semantic hashes.
    """

    schema_version: Literal["1"] = "1"
    id: RoleId
    description: NonBlankText
    prompt: NonBlankText
    model_profile: NonBlankText
    context: ContextSpec
    allowed_recipients: tuple[RoleId, ...] = Field(json_schema_extra={"uniqueItems": True})
    content_hash: ContentHash
    source: DefinitionSource | None = Field(default=None, exclude=True)

    _unique_recipients = field_validator("allowed_recipients")(_validate_recipients)


class ResolvedTeamSpec(_DeliveryTeamModel):
    """Portable semantic team snapshot; sources are diagnostic metadata only."""

    model_config = ConfigDict(frozen=True)

    schema_version: Literal["1"] = "1"
    id: RoleId
    entry_agent: RoleId
    collaboration: TeamCollaborationSpec
    runtime: RuntimeSpec
    agents: tuple[ResolvedAgentSpec, ...]
    content_hash: ContentHash
    source: DefinitionSource | None = Field(default=None, exclude=True)
