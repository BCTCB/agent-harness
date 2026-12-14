"""Execution evidence and the required host persistence boundary."""

import asyncio
from datetime import datetime, timezone
from typing import Literal, Protocol
from uuid import uuid4

from pydantic import Field, JsonValue

from agent_harness.observability.diagnostics import ModelFailure
from ._base import Spec
from .errors import WorkflowIssue
from agent_harness.conversation.delivery import ReviewVerdict


def new_id():
    return str(uuid4())


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class NodeExecution(Spec):
    run_id: str
    execution_id: str
    node_id: str
    node_type: str
    status: Literal["running", "completed", "failed", "cancelled", "interrupted"]
    started_at: str
    finished_at: str | None = None
    inputs: dict[str, JsonValue] = Field(default_factory=dict)
    output: JsonValue = None
    error: WorkflowIssue | None = None
    tool_call_ids: list[str] = Field(default_factory=list)


class ModelAttempt(Spec):
    run_id: str
    execution_id: str
    attempt_id: str
    model_profile: str
    ordinal: int
    charged: bool
    status: Literal["reserved", "completed", "failed", "rejected", "cancelled", "interrupted"]
    started_at: str
    finished_at: str | None = None
    response_text: str | None = None
    error: WorkflowIssue | None = None
    failure: ModelFailure | None = None
    usage: dict[str, int] | None = None
    purpose: Literal["generate", "review"] = "generate"
    node_id: str | None = None
    role_id: str | None = None
    outcome_unknown: bool = False


class CandidateRecord(Spec):
    candidate_id: str
    run_id: str
    region_id: str
    execution_id: str
    revision: int
    previous_candidate_id: str | None
    data: dict[str, JsonValue]
    candidate_hash: str
    tool_call_ids: list[str]
    created_at: str


class CheckRecord(Spec):
    check_id: str
    run_id: str
    candidate_id: str
    candidate_hash: str
    rules_hash: str
    rule_id: str
    rule_version: Literal["sum_lte-1"] = "sum_lte-1"
    required: bool
    status: Literal["passed", "failed", "unknown"]
    reason: str
    actual_sum: int | None = None
    reported_total: JsonValue = None
    limit: int | None = None
    created_at: str


class ReviewRecord(Spec):
    review_id: str
    run_id: str
    candidate_id: str
    execution_id: str
    rules_hash: str
    check_ids: list[str]
    attempt_id: str | None
    verdict: Literal["pass", "revise", "reject"]
    feedback: str
    review: ReviewVerdict | None
    tool_citations: list[dict[str, JsonValue]] = Field(default_factory=list)
    created_at: str


class ApprovalRecord(Spec):
    approval_id: str
    run_id: str
    snapshot_id: str
    semantic_hash: str
    region_id: str
    candidate_id: str
    candidate_execution_id: str
    candidate_hash: str
    rules_hash: str
    check_ids: list[str]
    review_id: str
    review_execution_id: str
    review_attempt_id: str
    created_at: str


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
    status: Literal["reserved", "completed", "failed", "rejected", "cancelled", "interrupted"]
    started_at: str
    finished_at: str | None = None
    outcome_unknown: bool = False
    output: dict[str, JsonValue] | None = None
    error: WorkflowIssue | None = None


class RunRecord(Spec):
    run_id: str
    semantic_hash: str
    mode: Literal["simulate", "live"]
    status: Literal["running", "completed", "failed", "cancelled", "interrupted"]
    started_at: str
    finished_at: str | None = None
    output: JsonValue = None
    error: WorkflowIssue | None = None
    model_attempts: int = 0
    tool_calls: int = 0
    agent_steps: int = 0
    approval_id: str | None = None


class RunResult(Spec):
    run: RunRecord
    executions: list[NodeExecution]
    model_attempts: list[ModelAttempt]
    tool_executions: list[ToolExecution]
    candidates: list[CandidateRecord] = Field(default_factory=list)
    checks: list[CheckRecord] = Field(default_factory=list)
    reviews: list[ReviewRecord] = Field(default_factory=list)
    approvals: list[ApprovalRecord] = Field(default_factory=list)


class WorkflowExecutionError(Exception):
    def __init__(self, issue: WorkflowIssue):
        self.issue = issue
        super().__init__(issue.message)


class WorkflowReservationRejected(WorkflowExecutionError):
    """The host committed a rejection before accepting a billable operation."""
    def __init__(self, record):
        self.record = record
        super().__init__(record.error)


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
    async def save_candidate(self, record: CandidateRecord) -> None: ...
    async def save_check(self, record: CheckRecord) -> None: ...
    async def save_review(self, record: ReviewRecord) -> None: ...
    async def save_approval(self, record: ApprovalRecord) -> None: ...


class MemoryResultStore:
    """Explicit offline sink; never used as a fallback for a failed host store."""
    def __init__(self):
        self.runs: dict[str, RunRecord] = {}
        self.executions: dict[str, NodeExecution] = {}
        self.model_attempts: dict[str, ModelAttempt] = {}
        self.tool_executions: dict[str, ToolExecution] = {}
        self.candidates: dict[str, CandidateRecord] = {}
        self.checks: dict[str, CheckRecord] = {}
        self.reviews: dict[str, ReviewRecord] = {}
        self.approvals: dict[str, ApprovalRecord] = {}

    async def save_run(self, record):
        self.runs[record.run_id] = record.model_copy(deep=True)

    async def save_execution(self, record):
        self.executions[record.execution_id] = record.model_copy(deep=True)

    async def save_model_attempt(self, record):
        self.model_attempts[record.attempt_id] = record.model_copy(deep=True)

    async def save_tool_execution(self, record):
        self.tool_executions[record.call_id] = record.model_copy(deep=True)

    async def save_candidate(self, record):
        self.candidates[record.candidate_id] = record.model_copy(deep=True)

    async def save_check(self, record):
        self.checks[record.check_id] = record.model_copy(deep=True)

    async def save_review(self, record):
        self.reviews[record.review_id] = record.model_copy(deep=True)

    async def save_approval(self, record):
        self.approvals[record.approval_id] = record.model_copy(deep=True)


async def persist(method, record):
    try:
        await method(record.model_copy(deep=True))
    except WorkflowReservationRejected:
        raise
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

    def reject_reservation(self, kind, ordinal):
        """Undo only a host rejection that was never charged in storage."""
        field = "model_attempts" if kind == "model" else "tool_calls"
        if getattr(self, field) != ordinal:
            raise RuntimeError("Rejected reservation is not the current locked reservation")
        setattr(self, field, ordinal - 1)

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
