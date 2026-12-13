"""Versioned, portable data only: no file access, credentials or live clients."""

from importlib.metadata import version
import json
from typing import Literal, TypeVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agent_harness.conversation.definitions.compiler import _content_hash
from agent_harness.conversation.errors import SessionStoreError
from agent_harness.conversation.storage.sessions import Turn
from agent_harness.conversation.definitions.specs import NonBlankText, ResolvedTeamSpec


class _SnapshotModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, validate_default=True,
                              hide_input_in_errors=True)


def validate_team_snapshot(team: ResolvedTeamSpec) -> None:
    """Recompute compiler hashes and check references, independently of disk files."""
    if team.schema_version != "1" or any(agent.schema_version != "1" for agent in team.agents):
        raise SessionStoreError("unsupported_definition_version")
    ids = tuple(agent.id for agent in team.agents)
    if (not ids or len(set(ids)) != len(ids) or ids != tuple(sorted(ids)) or team.entry_agent not in ids or
            team.delivery is not None and (team.delivery.reviewer_agent not in ids or team.delivery.reviewer_agent == team.entry_agent) or
            any(not set(agent.allowed_recipients).issubset(ids) for agent in team.agents)):
        raise SessionStoreError("invalid_snapshot_references")
    for agent in team.agents:
        content = agent.model_dump(mode="json", exclude={"content_hash"})
        if agent.content_hash != _content_hash(content):
            raise SessionStoreError("snapshot_hash_mismatch")
    if team.delivery is not None and next(a for a in team.agents if a.id == team.delivery.reviewer_agent).context.history != "user_visible":
        raise SessionStoreError("invalid_delivery_context")
    content = team.model_dump(mode="json", exclude={"content_hash"})
    if team.content_hash != _content_hash(content):
        raise SessionStoreError("snapshot_hash_mismatch")


class DefinitionSnapshot(_SnapshotModel):
    snapshot_version: Literal["1"] = "1"
    definition_version: Literal["1"] = "1"
    runtime_version: NonBlankText
    team: ResolvedTeamSpec

    @classmethod
    def capture(cls, team: ResolvedTeamSpec) -> "DefinitionSnapshot":
        # Round-trip intentionally removes local source paths as well as services.
        portable = ResolvedTeamSpec.model_validate_json(team.model_dump_json())
        validate_team_snapshot(portable)
        return cls(runtime_version=version("agent-harness"), team=portable)


class SessionEvent(_SnapshotModel):
    event_id: int = Field(gt=0)
    session_id: NonBlankText
    turn_id: NonBlankText | None = None
    kind: Literal["session_created", "session_reopened", "session_closed", "turn_started",
                  "turn_completed", "turn_failed", "turn_cancelled", "turn_interrupted"]
    created_at: AwareDatetime


class SessionExport(_SnapshotModel):
    export_version: Literal["1"] = "1"
    session_id: NonBlankText
    created_at: AwareDatetime
    closed: bool
    snapshot: DefinitionSnapshot
    turns: tuple[Turn, ...]
    events: tuple[SessionEvent, ...]


_Record = TypeVar("_Record", bound=BaseModel)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError


def decode_record(model: type[_Record], raw: str) -> _Record:
    """Strict JSON with safe errors; never echo damaged stored content."""
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        if model is DefinitionSnapshot:
            if data.get("snapshot_version") != "1":
                raise SessionStoreError("unsupported_snapshot_version")
            if (data.get("definition_version") != "1" or data.get("team", {}).get("schema_version") != "1" or
                    any(agent.get("schema_version") != "1" for agent in data.get("team", {}).get("agents", []))):
                raise SessionStoreError("unsupported_definition_version")
        canonical = json.dumps(data, ensure_ascii=False, allow_nan=False)
        canonical.encode("utf-8")
        return model.model_validate_json(canonical)
    except (ValueError, TypeError, AttributeError, RecursionError, UnicodeError):
        raise SessionStoreError("invalid_stored_data") from None
