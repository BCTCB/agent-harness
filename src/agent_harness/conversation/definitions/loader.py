"""Read JSON definitions and UTF-8 Prompts. This module creates no Agents."""

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any

from agent_harness.conversation.errors import DefinitionError, DefinitionIssue
from agent_harness.conversation.definitions.specs import AgentSpec, DefinitionSource, FilePrompt, TeamSpec
from agent_harness.conversation.definitions.validation import SchemaValidator


@dataclass(frozen=True)
class LoadedAgentDefinition:
    """Captured raw declaration and resolved Prompt; spec returns a fresh copy."""

    definition_json: str
    prompt: str
    source: DefinitionSource

    @property
    def spec(self) -> AgentSpec:
        return AgentSpec.model_validate_json(self.definition_json)


@dataclass(frozen=True)
class LoadedTeamDefinition:
    definition_json: str
    agents: tuple[LoadedAgentDefinition, ...]
    source: DefinitionSource

    @property
    def spec(self) -> TeamSpec:
        return TeamSpec.model_validate_json(self.definition_json)


class _ObjectPairs(list):
    """Keep duplicate object keys until their complete field location is known."""


class _InvalidNumber:
    pass


def _read_json(path: Path) -> Any:
    try:
        content = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeError, ValueError):
        raise DefinitionError((DefinitionIssue(str(path), (), "definition_read_error",
                                               "Definition must be a readable UTF-8 file."),)) from None
    try:
        raw = json.loads(content, object_pairs_hook=_ObjectPairs, parse_constant=lambda _: _InvalidNumber())
    except json.JSONDecodeError as exc:
        raise DefinitionError((DefinitionIssue(str(path), (), "invalid_json", "Malformed JSON document.",
                                               line=exc.lineno, column=exc.colno),)) from None
    except (ValueError, RecursionError):
        raise DefinitionError((DefinitionIssue(str(path), (), "invalid_json", "Malformed JSON document."),)) from None

    issues = []

    def decode(value, field):
        if isinstance(value, _ObjectPairs):
            result = {}
            for key, item in value:
                try:
                    key.encode("utf-8")
                except UnicodeError:
                    issues.append(DefinitionIssue(str(path), field, "invalid_unicode", "Invalid Unicode object key."))
                    continue
                if key in result:
                    issues.append(DefinitionIssue(str(path), (*field, key), "duplicate_json_field",
                                                  "JSON object declares this field more than once."))
                result[key] = decode(item, (*field, key))
            return result
        if isinstance(value, list):
            return [decode(item, (*field, index)) for index, item in enumerate(value)]
        if isinstance(value, _InvalidNumber) or isinstance(value, float) and not math.isfinite(value):
            issues.append(DefinitionIssue(str(path), field, "non_finite_number", "JSON numbers must be finite."))
            return None
        if isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeError:
                issues.append(DefinitionIssue(str(path), field, "invalid_unicode", "Invalid Unicode string."))
        return value

    try:
        result = decode(raw, ())
    except RecursionError:
        raise DefinitionError((DefinitionIssue(str(path), (), "invalid_json", "JSON nesting is too deep."),)) from None
    if issues:
        raise DefinitionError(tuple(issues))
    return result


def _resolve_path(value: str | Path, *, base: Path, source: Path, field: tuple[str | int, ...]) -> Path:
    try:
        path = Path(value)
        if "\x00" in str(path):
            raise ValueError
        candidate = base / path
        try:
            # Non-strict resolution may leave symlink loops unresolved on 3.13+.
            return candidate.resolve(strict=True)
        except FileNotFoundError:
            # Keep a normalized missing target for the subsequent read diagnostic.
            return candidate.resolve()
    except (OSError, ValueError, RuntimeError):
        raise DefinitionError((DefinitionIssue(str(source), field, "invalid_path", "Path cannot be resolved."),)) from None


class DefinitionLoader:
    def __init__(self, schema_validator: SchemaValidator | None = None):
        self.schema_validator = schema_validator or SchemaValidator()

    def load(self, team_path: str | Path) -> LoadedTeamDefinition:
        path = _resolve_path(team_path, base=Path.cwd(), source=Path(str(team_path)), field=())
        team = self.schema_validator.validate_team(_read_json(path), path=path)
        agents_dir = _resolve_path(team.agents_dir, base=path.parent, source=path, field=("agents_dir",))
        try:
            is_directory = agents_dir.is_dir()
        except OSError:
            raise DefinitionError((DefinitionIssue(str(path), ("agents_dir",), "directory_read_error",
                                                   "Agent directory cannot be inspected.", related_path=str(agents_dir)),)) from None
        if not is_directory:
            raise DefinitionError((DefinitionIssue(str(path), ("agents_dir",), "agents_dir_not_directory",
                                                   "Agent directory does not exist or is not a directory.",
                                                   related_path=str(agents_dir)),))
        try:
            files = sorted((item for item in agents_dir.iterdir() if item.name.endswith(".agent.json")
                            and (item.is_file() or item.is_symlink())), key=lambda item: item.name)
        except OSError:
            raise DefinitionError((DefinitionIssue(str(path), ("agents_dir",), "directory_read_error",
                                                   "Agent directory cannot be listed.", related_path=str(agents_dir)),)) from None
        if not files:
            raise DefinitionError((DefinitionIssue(str(path), ("agents_dir",), "empty_agents_dir",
                                                   "No top-level *.agent.json files were found.",
                                                   related_path=str(agents_dir)),))

        agents, issues = [], []
        for file in files:
            try:
                agent_path = _resolve_path(file, base=path.parent, source=file, field=())
                spec = self.schema_validator.validate_agent(_read_json(agent_path), path=agent_path)
                prompt_path = None
                if isinstance(spec.prompt, FilePrompt):
                    prompt_path = _resolve_path(spec.prompt.file, base=agent_path.parent,
                                                source=agent_path, field=("prompt", "file"))
                    try:
                        prompt = prompt_path.read_bytes().decode("utf-8")
                    except (OSError, UnicodeError, ValueError):
                        raise DefinitionError((DefinitionIssue(str(agent_path), ("prompt", "file"), "prompt_read_error",
                                                               "Prompt must be a readable UTF-8 file.",
                                                               related_path=str(prompt_path)),)) from None
                    if not prompt.strip():
                        raise DefinitionError((DefinitionIssue(str(agent_path), ("prompt", "file"), "empty_prompt",
                                                               "Prompt file must contain nonblank text.",
                                                               related_path=str(prompt_path)),))
                else:
                    prompt = spec.prompt.text
                agents.append(LoadedAgentDefinition(
                    definition_json=spec.model_dump_json(), prompt=prompt,
                    source=DefinitionSource(definition_path=str(agent_path),
                                            prompt_path=str(prompt_path) if prompt_path is not None else None),
                ))
            except DefinitionError as exc:
                issues.extend(exc.issues)
        if issues:
            raise DefinitionError(tuple(issues))
        return LoadedTeamDefinition(definition_json=team.model_dump_json(), agents=tuple(agents),
                                    source=DefinitionSource(definition_path=str(path)))
