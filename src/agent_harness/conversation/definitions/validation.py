"""Structural and cross-file validation, without model configuration or I/O."""

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from agent_harness.conversation.errors import DefinitionError, DefinitionIssue
from agent_harness.conversation.definitions.specs import AgentSpec, TeamSpec

if TYPE_CHECKING:
    from agent_harness.conversation.definitions.loader import LoadedTeamDefinition


class SchemaValidator:
    """Use the same strict types that generate the public JSON Schemas."""

    def validate_agent(self, data: object, *, path: str | Path) -> AgentSpec:
        return self._validate(AgentSpec, data, path)

    def validate_team(self, data: object, *, path: str | Path) -> TeamSpec:
        return self._validate(TeamSpec, data, path)

    @staticmethod
    def _validate(model, data: object, path: str | Path):
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            issues = []
            for error in exc.errors(include_input=False, include_context=False, include_url=False):
                field = tuple(error["loc"])
                if len(field) >= 2 and field[0] == "prompt" and field[1] in {"InlinePrompt", "FilePrompt"}:
                    field = ("prompt", *field[2:])
                issues.append(DefinitionIssue(str(path), field, "schema_validation", f"Invalid field ({error['type']})."))
            raise DefinitionError(tuple(issues)) from None


class TeamValidator:
    """Host supplies profile names only; mapping values and credentials are unused."""

    def __init__(self, model_profiles: Iterable[str]):
        if isinstance(model_profiles, (str, bytes)):
            raise TypeError("model_profiles must be an iterable of nonblank profile names")
        profiles = tuple(model_profiles)
        if any(not isinstance(name, str) or not name.strip() for name in profiles):
            raise TypeError("model_profiles must contain only nonblank profile names")
        self.model_profiles = frozenset(profiles)

    def validate(self, definition: "LoadedTeamDefinition") -> None:
        team = definition.spec
        agents = [(agent, agent.spec) for agent in definition.agents]
        ids: dict[str, list[str]] = {}
        for agent, spec in agents:
            ids.setdefault(spec.id, []).append(agent.source.definition_path)

        issues = []
        if not agents:
            issues.append(DefinitionIssue(definition.source.definition_path, ("agents_dir",),
                                          "empty_agents_dir", "No Agent definitions were found."))
        for agent, spec in agents:
            path = agent.source.definition_path
            if len(ids[spec.id]) > 1:
                other = next((item for item in ids[spec.id] if item != path), path)
                issues.append(DefinitionIssue(path, ("id",), "duplicate_agent_id",
                                              "Agent ID occurs in multiple definition files.", related_path=other))
            if spec.model_profile not in self.model_profiles:
                issues.append(DefinitionIssue(path, ("model_profile",), "unknown_model_profile",
                                              "Model profile is not provided by the host."))
            for index, recipient in enumerate(spec.collaboration.allowed_recipients):
                if recipient not in ids:
                    issues.append(DefinitionIssue(path, ("collaboration", "allowed_recipients", index),
                                                  "unknown_recipient", "Recipient ID is not defined by this team."))
        if team.entry_agent not in ids:
            issues.append(DefinitionIssue(definition.source.definition_path, ("entry_agent",),
                                          "missing_entry_agent", "Entry Agent is not defined by this team."))
        if team.delivery is not None:
            if team.delivery.reviewer_agent not in ids or team.delivery.reviewer_agent == team.entry_agent:
                issues.append(DefinitionIssue(definition.source.definition_path, ("delivery", "reviewer_agent"),
                                              "invalid_delivery_reviewer", "Delivery review requires a distinct registered Agent."))
            elif next(spec for _, spec in agents if spec.id == team.delivery.reviewer_agent).context.history != "user_visible":
                issues.append(DefinitionIssue(definition.source.definition_path, ("delivery", "reviewer_agent"),
                                              "invalid_delivery_context", "Delivery review requires user-visible history access."))
        if issues:
            raise DefinitionError(tuple(issues))
