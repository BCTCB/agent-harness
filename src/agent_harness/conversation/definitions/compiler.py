"""Compile validated definitions into portable, immutable semantic snapshots."""

from collections.abc import Iterable
import hashlib
import json
from pathlib import Path

from agent_harness.conversation.definitions.loader import DefinitionLoader, LoadedTeamDefinition
from agent_harness.conversation.definitions.specs import ResolvedAgentSpec, ResolvedTeamSpec
from agent_harness.conversation.definitions.validation import TeamValidator
from agent_harness.conversation.events import EventEmitter, emit_definition_events


def _content_hash(content: dict) -> str:
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SpecCompiler:
    def compile(self, definition: LoadedTeamDefinition, *, model_profiles: Iterable[str],
                events: EventEmitter | None = None) -> ResolvedTeamSpec:
        # This check is mandatory even when callers skip an explicit Validator.
        TeamValidator(model_profiles).validate(definition)
        team = definition.spec
        agents = []
        for agent in definition.agents:
            spec = agent.spec
            content = {
                "schema_version": spec.schema_version, "id": spec.id, "description": spec.description,
                "prompt": agent.prompt, "model_profile": spec.model_profile,
                "context": spec.context.model_dump(mode="json"),
                "allowed_recipients": tuple(spec.collaboration.allowed_recipients),
            }
            agents.append(ResolvedAgentSpec(**content, content_hash=_content_hash(content), source=agent.source))
        # File names and directory traversal order are diagnostic, not semantics.
        agents.sort(key=lambda agent: agent.id)
        content = {
            "schema_version": team.schema_version, "id": team.id, "entry_agent": team.entry_agent,
            "collaboration": team.collaboration.model_dump(mode="json"), "runtime": team.runtime.model_dump(mode="json"),
            "agents": [agent.model_dump(mode="json") for agent in agents],
        }
        if team.delivery is not None:
            content["delivery"] = team.delivery.model_dump(mode="json")
        resolved = ResolvedTeamSpec(
            schema_version=team.schema_version, id=team.id, entry_agent=team.entry_agent,
            collaboration=team.collaboration, runtime=team.runtime, agents=tuple(agents),
            delivery=team.delivery,
            content_hash=_content_hash(content), source=definition.source,
        )
        emit_definition_events(resolved, events=events)
        return resolved


def load_definition(team_path: str | Path, *, model_profiles: Iterable[str],
                    events: EventEmitter | None = None) -> ResolvedTeamSpec:
    """Read, structurally validate, check references and compile, without model calls."""
    return SpecCompiler().compile(DefinitionLoader().load(team_path), model_profiles=model_profiles, events=events)
