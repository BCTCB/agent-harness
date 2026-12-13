"""Stable CLI result envelopes and separate user/diagnostic output."""

from dataclasses import asdict
import json
from typing import TextIO

from agent_harness.conversation import (
    AgentInitializationError,
    AgentLifecycleError,
    DefinitionError,
    SessionStoreError,
)
from agent_harness.errors import AINotConfigured
from agent_harness.conversation.evaluation import EvaluationError


class CLIError(Exception):
    def __init__(self, code: str, message: str, exit_code: int, *, details=None, result=None):
        super().__init__(message)
        self.code, self.message, self.exit_code = code, message, exit_code
        self.details, self.result = details, result


def safe_error(error: Exception) -> CLIError:
    if isinstance(error, CLIError):
        return error
    if isinstance(error, EvaluationError):
        known = {"invalid_samples", "invalid_selection", "unknown_sample_role", "case_not_live_eligible",
                 "no_selected_cases", "invalid_execution_mode"}
        return CLIError("invalid_samples", "Synthetic evaluation data or selection is invalid.", 3,
                        details={"reason": error.code if error.code in known else "invalid_samples"})
    if isinstance(error, DefinitionError):
        return CLIError("invalid_definition", "Definition validation failed.", 3,
                        details=[asdict(issue) for issue in error.issues])
    if isinstance(error, AINotConfigured):
        return CLIError("not_configured", "Model configuration is incomplete; run doctor for local checks.", 4)
    if isinstance(error, AgentInitializationError):
        return CLIError("agent_initialization_failed", "Agent initialization failed; check model profiles.", 4)
    if isinstance(error, SessionStoreError):
        # Host-provided exception codes are not trusted output either.
        known = {"session_not_found", "turn_not_found", "database_in_use", "unsupported_database_version",
                 "unsupported_snapshot_version", "unsupported_definition_version", "snapshot_hash_mismatch",
                 "invalid_snapshot_references", "invalid_stored_data", "storage_unavailable", "session_busy",
                 "invalid_database_schema", "unversioned_database", "store_closed", "store_wrong_thread"}
        return CLIError("storage_error", "Session storage operation failed.", 5,
                        details={"reason": error.code if error.code in known else "storage_unavailable"})
    if isinstance(error, AgentLifecycleError):
        return CLIError("cleanup_failed", "Resource cleanup failed.", 5)
    if isinstance(error, OSError):
        return CLIError("io_error", "A local input or output operation failed.", 5)
    return CLIError("internal_error", "The command could not be completed.", 5)


class Renderer:
    def __init__(self, stdout: TextIO, stderr: TextIO, *, json_mode: bool = False):
        self.stdout, self.stderr, self.json_mode = stdout, stderr, json_mode

    @staticmethod
    def data(value):
        return value.model_dump(mode="json") if hasattr(value, "model_dump") else value

    def text(self, content: str):
        self.stdout.write(content + "\n")
        self.stdout.flush()

    def progress(self, content: str, *, end="\n"):
        self.stderr.write(content + end)
        self.stderr.flush()

    def success(self, command: str, result, *, text: str | None = None, force_json=False):
        if self.json_mode or force_json:
            self.text(json.dumps({"output_version": "1", "ok": True, "command": command, "result": self.data(result)},
                                 ensure_ascii=False, allow_nan=False))
        else:
            self.text(text if text is not None else json.dumps(self.data(result), ensure_ascii=False,
                                                              indent=2, allow_nan=False))

    def failure(self, command: str | None, error: CLIError):
        payload = {"code": error.code, "message": error.message}
        if error.details is not None:
            payload["details"] = error.details
        if self.json_mode:
            envelope = {"output_version": "1", "ok": False, "command": command, "error": payload}
            if error.result is not None:
                envelope["result"] = self.data(error.result)
            self.text(json.dumps(envelope, ensure_ascii=False, allow_nan=False))
        else:
            self.progress(f"{error.code}: {error.message}")
            if error.result is not None and getattr(error.result, "error_agent_id", None) is not None:
                self.progress(f"Agent: {error.result.error_agent_id}; call: {error.result.error_call_id or '(not started)'}")
            if error.details is not None:
                self.progress(json.dumps(error.details, ensure_ascii=False, allow_nan=False))


def inspection(team) -> dict:
    result = {"schema_version": team.schema_version, "id": team.id, "entry_agent": team.entry_agent,
            "content_hash": team.content_hash, "collaboration": team.collaboration.model_dump(mode="json"),
            "runtime": team.runtime.model_dump(mode="json"),
            "agents": [{"id": agent.id, "description": agent.description, "model_profile": agent.model_profile,
                        "context": agent.context.model_dump(mode="json"),
                        "allowed_recipients": list(agent.allowed_recipients)} for agent in team.agents]}
    if team.delivery is not None:
        result["delivery"] = team.delivery.model_dump(mode="json")
    return result


def inspection_text(team) -> str:
    lines = [f"Team: {team.id}", f"Entry: {team.entry_agent}",
             f"Mode: {team.collaboration.mode}; max depth: {team.collaboration.max_depth}",
             f"Turn limits: {team.runtime.max_model_calls_per_turn} model calls; {team.runtime.timeout_seconds:g} seconds",
             f"Definition: {team.schema_version}; SHA-256: {team.content_hash}"]
    if team.delivery is not None:
        lines.append(f"Delivery review: {team.delivery.reviewer_agent}; max revisions: {team.delivery.max_revisions}")
    for agent in team.agents:
        recipients = ", ".join(agent.allowed_recipients) or "(none)"
        lines.extend([f"{agent.id}: {agent.description}",
            f"  profile={agent.model_profile}; history={agent.context.history}; max_chars={agent.context.max_chars}",
            f"  allowed recipients: {recipients}"])
    return "\n".join(lines)
