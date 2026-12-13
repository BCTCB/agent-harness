"""Execution evidence and the required host persistence boundary."""

import asyncio
from datetime import datetime, timezone
from typing import Literal, Protocol
from uuid import uuid4

from pydantic import Field, JsonValue

from agent_harness.observability.diagnostics import ModelFailure
from ._base import Spec
from .errors import WorkflowIssue


def new_id():
    return str(uuid4())


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class NodeExecution(Spec):
    run_id: str
    execution_id: str
    node_id: str
    node_type: str
    status: Literal["running", "completed", "failed", "cancelled"]
    started_at: str
    finished_at: str | None = None
    inputs: dict[str, JsonValue] = Field(default_factory=dict)
    output: JsonValue = None
    error: WorkflowIssue | None = None


class ModelAttempt(Spec):
    run_id: str
    execution_id: str
    attempt_id: str
    model_profile: str
    ordinal: int
    charged: bool
    status: Literal["reserved", "completed", "failed", "rejected", "cancelled"]
    started_at: str
    finished_at: str | None = None
    response_text: str | None = None
    error: WorkflowIssue | None = None
    failure: ModelFailure | None = None
    usage: dict[str, int] | None = None


class ToolExecution(Spec):
    run_id: str
    execution_id: str
    call_id: str
    tool_id: str
    version: str | None
    node_id: str
    role_id: str | None
    owner: Literal["agent", "node"]
    mode: Literal["simulate", "live"]
    arguments: dict[str, JsonValue]
    ordinal: int
    charged: bool
    status: Literal["reserved", "completed", "failed", "rejected", "cancelled"]
    started_at: str
    finished_at: str | None = None
    output: dict[str, JsonValue] | None = None
    error: WorkflowIssue | None = None


class RunRecord(Spec):
    run_id: str
    semantic_hash: str
    mode: Literal["simulate", "live"]
    status: Literal["running", "completed", "failed", "cancelled"]
    started_at: str
    finished_at: str | None = None
    output: JsonValue = None
    error: WorkflowIssue | None = None
    model_attempts: int = 0
    tool_calls: int = 0
    agent_steps: int = 0


class RunResult(Spec):
    run: RunRecord
    executions: list[NodeExecution]
    model_attempts: list[ModelAttempt]
    tool_executions: list[ToolExecution]


class WorkflowExecutionError(Exception):
    def __init__(self, issue: WorkflowIssue):
        self.issue = issue
        super().__init__(issue.message)


class WorkflowPersistenceError(RuntimeError):
    """A required record was not confirmed; callers must not report success."""


class ResultStore(Protocol):
    """Each save confirms the state before execution or publication proceeds.

    P2 adapters can commit reservations/counters and terminal evidence together.
    This interface does not implement SQL or cumulative billing accounts.
    """
    async def save_run(self, record: RunRecord) -> None: ...
    async def save_execution(self, record: NodeExecution) -> None: ...
    async def save_model_attempt(self, record: ModelAttempt) -> None: ...
    async def save_tool_execution(self, record: ToolExecution) -> None: ...


class MemoryResultStore:
    """Explicit offline sink; never used as a fallback for a failed host store."""
    def __init__(self):
        self.runs: dict[str, RunRecord] = {}
        self.executions: dict[str, NodeExecution] = {}
        self.model_attempts: dict[str, ModelAttempt] = {}
        self.tool_executions: dict[str, ToolExecution] = {}

    async def save_run(self, record):
        self.runs[record.run_id] = record.model_copy(deep=True)

    async def save_execution(self, record):
        self.executions[record.execution_id] = record.model_copy(deep=True)

    async def save_model_attempt(self, record):
        self.model_attempts[record.attempt_id] = record.model_copy(deep=True)

    async def save_tool_execution(self, record):
        self.tool_executions[record.call_id] = record.model_copy(deep=True)


async def persist(method, record):
    try:
        await method(record.model_copy(deep=True))
    except Exception as exc:
        raise WorkflowPersistenceError("Required workflow evidence could not be saved") from exc


def execution_error(code, message, node_id=None, field_path=""):
    return WorkflowExecutionError(WorkflowIssue(code=code, message=message, node_id=node_id, field_path=field_path))


class RunBudget:
    def __init__(self, policy):
        self.model_limit = policy.max_model_attempts
        self.tool_limit = policy.max_tool_calls
        self.deadline = asyncio.get_running_loop().time() + policy.timeout_seconds
        self.model_attempts = 0
        self.tool_calls = 0
        self.agent_steps = 0
        self.lock = asyncio.Lock()

    def remaining(self):
        seconds = self.deadline - asyncio.get_running_loop().time()
        if seconds <= 0:
            raise execution_error("deadline_exceeded", "Workflow deadline exceeded")
        return seconds

    def reserve(self, kind):
        self.remaining()
        if kind == "model":
            if self.model_attempts >= self.model_limit:
                return False, self.model_attempts
            self.model_attempts += 1
            return True, self.model_attempts
        if self.tool_calls >= self.tool_limit:
            return False, self.tool_calls
        self.tool_calls += 1
        return True, self.tool_calls
