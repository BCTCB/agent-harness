"""Serial delegation using explicit frames, session-local runners and turn budgets."""

import asyncio
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timezone
import time
from uuid import uuid4

from agent_harness.errors import AINotConfigured, AIProviderError, AIUnavailable
from agent_harness.observability.diagnostics import exception_failure
from agent_harness.conversation.errors import (
    ActionPermissionError,
    ActionValidationError,
    AgentCallTimedOut,
    AgentLifecycleError,
    AgentRegistryError,
    ContextBudgetExceeded,
    DelegationCycleError,
    DelegationDepthExceeded,
    ModelCallBudgetExceeded,
    SessionBusyError,
    SessionStoreError,
)
from agent_harness.conversation.errors import DeliveryRejected
from agent_harness.conversation.delivery import (
    DeliveryRecord,
    DeliveryRequirements,
    ReviewVerdict,
    RevisionFeedback,
    candidate_hash,
    delivery_checks,
    prepare_review,
    parse_review,
)
from agent_harness.conversation.agents.factory import AgentFactory, RuntimeServices
from agent_harness.conversation.execution.messages import (
    AgentCall,
    AgentCallInput,
    CallBudget,
    CollaborationMessage,
    ConversationMessage,
    DelegateAction,
    DelegationResult,
    HistoryTurn,
    ReplyAction,
)
from agent_harness.conversation.agents.registry import AgentRegistry
from agent_harness.conversation.storage.sessions import (
    InMemorySessionStore,
    Session,
    SessionStore,
    Turn,
    TurnResult,
)
from agent_harness.conversation.definitions.specs import ResolvedTeamSpec
from agent_harness.conversation.storage.snapshots import validate_team_snapshot
from agent_harness.observability import capture_model_usage, observation
from agent_harness.conversation.events import (
    EventEmitter,
    agent_event_fields,
    current_emitter,
    current_event_fields,
    emit_definition_events,
    event_context,
    team_event_fields,
)


_ERROR_MESSAGES = {
    "context_budget_exceeded": "Required context exceeds the Agent's character budget.",
    "timeout": "The turn exceeded its deadline.",
    "invalid_action": "The model returned an invalid conversation action.",
    "forbidden_recipient": "The model requested an unavailable recipient.",
    "not_configured": "The model profile is not configured for a request.",
    "model_unavailable": "The model service is unavailable.",
    "model_error": "The model request failed.",
    "agent_registry_error": "The session's Agent registry is unavailable.",
    "internal_error": "The turn could not be completed.",
    "invalid_input": "The turn input is invalid.",
    "cancelled": "The turn was cancelled.",
    "model_call_budget_exceeded": "The turn's model call budget is exhausted.",
    "delegation_depth_exceeded": "Delegation exceeds the team's maximum depth.",
    "delegation_cycle": "Delegation would re-enter an active Agent frame.",
    "storage_error": "The turn could not be saved.",
    "delivery_rejected": "The candidate did not pass the configured delivery checks.",
}


@dataclass(frozen=True)
class _Operation:
    task: asyncio.Task
    finished: asyncio.Event


@dataclass
class _CallFrame:
    frame_id: str
    agent_id: str
    task: str
    sender: str | None = None
    parent_call_id: str | None = None
    previous_call_id: str | None = None
    messages: tuple[CollaborationMessage, ...] = ()
    results: list[DelegationResult] = field(default_factory=list)
    protocol_retries_used: int = 0
    protocol_feedback: str | None = None
    delivery_revisions: int = 0
    delivery_feedback: RevisionFeedback | None = None


@dataclass
class _TurnExecution:
    remaining_calls: int
    max_depth: int
    deadline: float
    ids: set[str]
    model_calls: int = 0
    calls: list[AgentCall] = field(default_factory=list)
    messages: list[ConversationMessage] = field(default_factory=list)
    stack: list[_CallFrame] = field(default_factory=list)
    history: tuple[HistoryTurn, ...] | None = None
    active_call: int | None = None
    current_agent_id: str | None = None
    current_call_index: int | None = None
    event_ended_calls: set[str] = field(default_factory=set)
    call_starts: dict[str, float] = field(default_factory=dict)
    call_instances: dict[str, str] = field(default_factory=dict)
    call_usage: dict[str, dict | None] = field(default_factory=dict)
    event_started_at: float = field(default_factory=time.monotonic)
    delivery_checks: list[DeliveryRecord] = field(default_factory=list)


def _error_code(error: Exception) -> str:
    for kind, code in ((ContextBudgetExceeded, "context_budget_exceeded"), (AgentCallTimedOut, "timeout"),
                       (DeliveryRejected, "delivery_rejected"),
                       (ModelCallBudgetExceeded, "model_call_budget_exceeded"),
                       (DelegationDepthExceeded, "delegation_depth_exceeded"), (DelegationCycleError, "delegation_cycle"),
                       (ActionValidationError, "invalid_action"), (ActionPermissionError, "forbidden_recipient"),
                       (AINotConfigured, "not_configured"), (AIUnavailable, "model_unavailable"),
                       (AIProviderError, "model_error"), (AgentRegistryError, "agent_registry_error"),
                       (SessionStoreError, "storage_error"),
                       (ValueError, "invalid_input")):
        if isinstance(error, kind):
            return code
    return "internal_error"


class ConversationRuntime:
    def __init__(self, runtime_services: RuntimeServices, *, store: SessionStore | None = None,
                 factory: AgentFactory | None = None, clock: Callable[[], datetime] | None = None,
                 monotonic: Callable[[], float] | None = None, id_factory: Callable[[], str] | None = None,
                 events: EventEmitter | None = None, protocol_retries: int = 0):
        if type(protocol_retries) is not int or not 0 <= protocol_retries <= 3:
            raise ValueError("protocol_retries must be an integer from 0 to 3")
        self.protocol_retries = protocol_retries
        self.services = runtime_services
        self.store = store if store is not None else InMemorySessionStore()
        self.factory = factory if factory is not None else AgentFactory()
        self.events = events if events is not None else current_emitter()
        self._clock = clock if clock is not None else (lambda: datetime.now(timezone.utc))
        self._monotonic = monotonic if monotonic is not None else time.monotonic
        self._id_factory = id_factory if id_factory is not None else (lambda: str(uuid4()))
        self._registries: dict[str, AgentRegistry] = {}
        self._active: dict[str, _Operation] = {}
        self._creating: dict[asyncio.Task, asyncio.Event] = {}
        self._restoring: set[str] = set()
        self._session_close_tasks: dict[str, asyncio.Task] = {}
        self._closed = False
        self._close_task: asyncio.Task | None = None

    def _now(self) -> datetime:
        now = self._clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return now.astimezone(timezone.utc)

    async def create_session(self, team: ResolvedTeamSpec) -> Session:
        if self._closed:
            raise SessionStoreError("runtime_closed")
        task = asyncio.current_task()
        finished = asyncio.Event()
        self._creating[task] = finished
        registry, stored = None, False
        try:
            session = Session(session_id=self._id_factory(), team=team, created_at=self._now())
            with event_context(self.events, **team_event_fields(team), session_id=session.session_id,
                               turn_id=None, call_id=None, parent_call_id=None, agent_id=None, instance_id=None):
                registry = await self.factory.create_registry(team, self.services, session_id=session.session_id)
            if self._closed:
                raise SessionStoreError("runtime_closed")
            await self.store.create_session(session)
            stored = True
            self._registries[session.session_id] = registry
            return session
        except BaseException:
            if registry is not None:
                await registry.aclose()
            if stored:
                await self.store.close_session(session.session_id)
            raise
        finally:
            self._creating.pop(task, None)
            finished.set()

    async def restore_session(self, session_id: str) -> Session:
        """Rebuild runners from a saved snapshot; never replay model requests."""
        if self._closed:
            raise SessionStoreError("runtime_closed")
        if session_id in self._registries:
            raise SessionStoreError("session_already_initialized")
        if session_id in self._restoring:
            raise SessionBusyError
        task, finished = asyncio.current_task(), asyncio.Event()
        self._creating[task] = finished
        self._restoring.add(session_id)
        registry, reopened = None, False
        try:
            session = await self.store.get_session(session_id)
            validate_team_snapshot(session.team)
            with event_context(self.events, **team_event_fields(session.team), session_id=session_id,
                               turn_id=None, call_id=None, parent_call_id=None, agent_id=None, instance_id=None):
                emit_definition_events(session.team)
                registry = await self.factory.create_registry(session.team, self.services, session_id=session_id)
            if self._closed:
                raise SessionStoreError("runtime_closed")
            session = await self.store.reopen_session(session_id)
            reopened = True
            self._registries[session_id] = registry
            return session
        except BaseException:
            if registry is not None:
                await registry.aclose()
            if reopened:
                await self.store.close_session(session_id)
            raise
        finally:
            self._restoring.discard(session_id)
            self._creating.pop(task, None)
            finished.set()

    def _terminal(self, turn: Turn, execution: _TurnExecution, *, reply: str | None = None,
                  code: str | None = None) -> Turn:
        failed_call = execution.calls[execution.current_call_index] if execution.current_call_index is not None else None
        return Turn.model_validate({
            **turn.model_dump(), "status": "completed" if code is None else "cancelled" if code == "cancelled" else "failed",
            "finished_at": self._now(), "reply": reply, "error_code": code,
            "error_message": _ERROR_MESSAGES[code] if code is not None else None,
            "model_calls": execution.model_calls, "calls": tuple(execution.calls),
            "delivery_checks": tuple(execution.delivery_checks),
            "error_agent_id": execution.current_agent_id if code is not None else None,
            "error_call_id": failed_call.call_id if code is not None and failed_call is not None else None,
            "messages": tuple(item for item in execution.messages
                              if code is None or item.kind != "reply" or item.recipient is not None),
        })

    def _call_fields(self, session: Session, execution: _TurnExecution, call: AgentCall) -> dict:
        spec = next(agent for agent in session.team.agents if agent.id == call.agent_id)
        return {**agent_event_fields(spec), "instance_id": execution.call_instances.get(call.call_id),
                "session_id": session.session_id, "turn_id": call.turn_id, "call_id": call.call_id,
                "parent_call_id": call.parent_call_id, "previous_call_id": call.previous_call_id, "frame_id": call.frame_id,
                "purpose": call.purpose, "candidate_call_id": call.candidate_call_id}

    def _end_call_event(self, session, execution, kind, *, status, code=None, recipient=None):
        if execution.current_call_index is None:
            return
        call = execution.calls[execution.current_call_index]
        if call.call_id in execution.event_ended_calls:
            return
        execution.event_ended_calls.add(call.call_id)
        self.events.emit(kind, **self._call_fields(session, execution, call), status=status, error_code=code,
                         recipient=recipient, model_called=call.model_called,
                         elapsed_seconds=max(0.0, time.monotonic() - execution.call_starts[call.call_id]),
                         usage=execution.call_usage.get(call.call_id), failure=call.failure)

    def _turn_event(self, terminal, execution, *, persisted, storage_failed=False):
        status = "failed" if storage_failed else terminal.status
        code = "storage_error" if storage_failed else terminal.error_code
        call = execution.calls[execution.current_call_index] if execution.current_call_index is not None else None
        self.events.emit("turn_" + status, status=status, error_code=code, persisted=persisted,
                         agent_id=terminal.error_agent_id, call_id=terminal.error_call_id,
                         instance_id=execution.call_instances.get(call.call_id) if code is not None and call is not None else None,
                         parent_call_id=call.parent_call_id if code is not None and call is not None else None,
                         model_calls=terminal.model_calls,
                         failure=call.failure if not storage_failed and call is not None else None,
                         elapsed_seconds=max(0.0, time.monotonic() - execution.event_started_at))

    def _trace_id(self, execution: _TurnExecution) -> str:
        value = self._id_factory()
        if not isinstance(value, str) or not value.strip() or value in execution.ids:
            raise ValueError("Generated trace IDs must be unique nonblank strings")
        execution.ids.add(value)
        return value

    def _remaining(self, execution: _TurnExecution) -> float:
        remaining = execution.deadline - self._monotonic()
        if remaining <= 0:
            raise AgentCallTimedOut
        return remaining

    def _check_call(self, execution: _TurnExecution, depth: int) -> float:
        remaining = self._remaining(execution)
        if execution.remaining_calls <= 0:
            raise ModelCallBudgetExceeded
        if depth > execution.max_depth:
            raise DelegationDepthExceeded
        return remaining

    def _finish_active(self, execution: _TurnExecution, code: str, *, cancelled: bool = False, failure=None) -> None:
        if execution.active_call is not None:
            index = execution.active_call
            execution.calls[index] = execution.calls[index].model_copy(update={
                "status": "cancelled" if cancelled else "failed", "finished_at": self._now(), "error_code": code,
                "failure": failure,
            })
            execution.active_call = None

    def _record_message(self, execution: _TurnExecution, call: AgentCall, *, kind: str,
                        sender: str | None, recipient: str | None, content: str) -> None:
        execution.messages.append(ConversationMessage(
            message_id=self._trace_id(execution), session_id=call.session_id, turn_id=call.turn_id,
            call_id=call.call_id, parent_call_id=call.parent_call_id,
            sender=sender, recipient=recipient, kind=kind, content=content, created_at=self._now(),
        ))

    async def _review_candidate(self, session, turn, execution, frame, candidate, checks):
        policy = session.team.delivery
        registry = self._registries[session.session_id]
        runner = registry.get(policy.reviewer_agent)
        if execution.history is None:
            turns = await self.store.list_turns(session.session_id)
            execution.history = tuple(HistoryTurn(user=t.user_message, assistant=t.reply) for t in turns if t.status == "completed")
        frame_id, previous_id, feedback = self._trace_id(execution), None, None
        for attempt in range(self.protocol_retries + 1):
            execution.current_agent_id = policy.reviewer_agent
            request = AgentCallInput(task=turn.user_message, history=execution.history,
                delegation_results=tuple(frame.results), reply_only=True, protocol_feedback=feedback,
                budget=CallBudget(remaining_model_calls=execution.remaining_calls,
                    remaining_seconds=self._check_call(execution, 0), depth=0, max_depth=execution.max_depth))
            call = AgentCall(session_id=session.session_id, turn_id=turn.turn_id, frame_id=frame_id,
                call_id=self._trace_id(execution), previous_call_id=previous_id, agent_id=policy.reviewer_agent,
                depth=0, status="running", started_at=self._now(), purpose="delivery_review", candidate_call_id=candidate.call_id)
            index = len(execution.calls)
            execution.calls.append(call)
            execution.active_call = execution.current_call_index = index
            execution.call_starts[call.call_id] = time.monotonic()
            execution.call_instances[call.call_id] = runner.instance_id
            def charge():
                self._check_call(execution, 0)
                if registry.get(policy.reviewer_agent) is not runner:
                    raise AgentRegistryError("reviewer_unavailable")
                execution.remaining_calls -= 1
                execution.model_calls += 1
                execution.calls[index] = execution.calls[index].model_copy(update={"model_called": True})
            try:
                fields = self._call_fields(session, execution, call)
                with event_context(self.events, **fields), observation("conversation.delivery_review", metadata=fields):
                    self.events.emit("agent_started", status="running", model_called=False)
                    with capture_model_usage() as captured:
                        try:
                            verdict = await runner.review(request, policy=policy, candidate_id=candidate.call_id,
                                candidate=candidate.action.content, checks=checks, before_model_call=charge)
                        finally:
                            execution.call_usage[call.call_id] = captured.usage
                self._remaining(execution)
                if not isinstance(verdict, ReviewVerdict):
                    raise ActionValidationError
                _, authoritative, _ = prepare_review(runner.spec, policy, request, candidate.call_id, candidate.action.content, checks)
                verdict = parse_review(verdict.model_dump_json(), authoritative)
            except AIProviderError as error:
                failure = exception_failure(error)
                if (failure is None or failure.stage not in {"content_json", "action_schema"} or
                        not execution.calls[index].model_called or attempt >= self.protocol_retries or
                        execution.remaining_calls <= 0 or self._monotonic() >= execution.deadline):
                    raise
                code = _error_code(error)
                self._finish_active(execution, code, failure=failure)
                self._end_call_event(session, execution, "agent_failed", status="failed", code=code)
                previous_id, feedback = call.call_id, "invalid_action"
                continue
            call = execution.calls[index].model_copy(update={"status": "completed", "review": verdict, "finished_at": self._now()})
            execution.calls[index] = call
            execution.active_call = None
            self._end_call_event(session, execution, "delivery_reviewed", status="completed")
            return call
        raise DeliveryRejected

    async def _check_candidate(self, session, turn, execution, frame, candidate):
        policy = session.team.delivery
        candidate_index = execution.current_call_index
        self._end_call_event(session, execution, "agent_candidate", status="completed")
        checks = delivery_checks(candidate.action.content, turn.content_requirements, policy)
        reviewed = None
        if all(c.status == "passed" for c in checks):
            reviewed = await self._review_candidate(session, turn, execution, frame, candidate, checks)
            decision = reviewed.review.decision
        else:
            decision = "revise" if frame.delivery_revisions < policy.max_revisions else "refuse"
        execution.delivery_checks.append(DeliveryRecord(candidate_call_id=candidate.call_id,
            candidate_sha256=candidate_hash(candidate.action.content), checks=checks,
            review_call_id=reviewed.call_id if reviewed else None, decision=decision))
        self.events.emit("delivery_checked", **self._call_fields(session, execution, candidate),
                         status="completed", delivery_decision=decision)
        if decision == "allow":
            execution.current_agent_id = frame.agent_id
            execution.current_call_index = candidate_index
            return True
        if decision == "refuse" or frame.delivery_revisions >= policy.max_revisions:
            raise DeliveryRejected
        if execution.remaining_calls < 2:
            raise ModelCallBudgetExceeded
        frame.delivery_revisions += 1
        frame.delivery_feedback = RevisionFeedback(candidate=candidate.action.content, checks=checks,
                                                    review=reviewed.review if reviewed else None)
        return False

    async def _generate(self, session: Session, turn: Turn, messages: tuple[CollaborationMessage, ...],
                        execution: _TurnExecution) -> ReplyAction:
        registry = self._registries[session.session_id]
        execution.stack.append(_CallFrame(frame_id=self._trace_id(execution), agent_id=session.team.entry_agent,
                                          task=turn.user_message, messages=messages))
        while execution.stack:
            frame = execution.stack[-1]
            execution.current_agent_id = frame.agent_id
            execution.current_call_index = None
            depth = len(execution.stack) - 1
            self._check_call(execution, depth)
            if session.team.delivery is not None and execution.remaining_calls < depth + 2:
                raise ModelCallBudgetExceeded
            runner = registry.get(frame.agent_id)
            history = ()
            if runner.spec.context.history == "user_visible":
                if execution.history is None:
                    turns = await self.store.list_turns(session.session_id)
                    execution.history = tuple(HistoryTurn(user=item.user_message, assistant=item.reply)
                                              for item in turns if item.status == "completed")
                history = execution.history
            request = AgentCallInput(task=frame.task, messages=frame.messages, history=history,
                                     delegation_results=tuple(frame.results), protocol_feedback=frame.protocol_feedback,
                                     delivery_feedback=frame.delivery_feedback,
                                     reply_only=frame.delivery_feedback is not None or
                                         (self.protocol_retries > 0 or session.team.delivery is not None) and
                                         execution.remaining_calls < depth + 3 + int(session.team.delivery is not None),
                                     budget=CallBudget(
                remaining_model_calls=execution.remaining_calls, remaining_seconds=self._check_call(execution, depth),
                depth=depth, max_depth=execution.max_depth,
            ))
            index = len(execution.calls)
            call = AgentCall(session_id=session.session_id, turn_id=turn.turn_id, frame_id=frame.frame_id,
                             call_id=self._trace_id(execution), parent_call_id=frame.parent_call_id,
                             previous_call_id=frame.previous_call_id, sender=frame.sender, agent_id=frame.agent_id,
                             depth=depth, status="running", started_at=self._now())
            execution.calls.append(call)
            execution.active_call = index
            execution.current_call_index = index
            execution.call_starts[call.call_id] = time.monotonic()
            execution.call_instances[call.call_id] = runner.instance_id
            if depth == 0 and frame.previous_call_id is None:
                self._record_message(execution, call, kind="request", sender=None,
                                     recipient=frame.agent_id, content=frame.task)

            def charge_call():
                self._check_call(execution, depth)
                try:
                    if registry.get(frame.agent_id) is not runner:
                        raise ActionPermissionError
                except AgentRegistryError:
                    raise ActionPermissionError from None
                execution.remaining_calls -= 1
                execution.model_calls += 1
                execution.calls[index] = execution.calls[index].model_copy(update={"model_called": True})

            try:
                fields = self._call_fields(session, execution, call)
                with event_context(self.events, **fields), observation("conversation.agent", as_type="agent",
                                                                       metadata=fields):
                    self.events.emit("agent_started", status="running", model_called=False)
                    with capture_model_usage() as captured:
                        try:
                            action = await runner.run(request, before_model_call=charge_call)
                        finally:
                            execution.call_usage[call.call_id] = captured.usage
            except ActionPermissionError as error:
                if isinstance(error, (ModelCallBudgetExceeded, DelegationDepthExceeded, DelegationCycleError)):
                    raise
                if request.budget.remaining_model_calls <= 1 or request.reply_only:
                    raise ModelCallBudgetExceeded from None
                if depth >= execution.max_depth:
                    raise DelegationDepthExceeded from None
                raise
            except AIProviderError as error:
                failure = exception_failure(error)
                # Only rejected, unexecuted protocol output is eligible. HTTP,
                # transport, permission and lifecycle failures never enter here.
                if (failure is None or failure.stage not in {"content_json", "action_schema"} or
                        not execution.calls[index].model_called or
                        frame.protocol_retries_used >= self.protocol_retries or execution.remaining_calls <= 0 or
                        self._monotonic() >= execution.deadline):
                    raise
                code = _error_code(error)
                self._finish_active(execution, code, failure=failure)
                self._end_call_event(session, execution, "agent_failed", status="failed", code=code)
                frame.previous_call_id = call.call_id
                frame.protocol_retries_used += 1
                frame.protocol_feedback = "invalid_json" if failure.stage == "content_json" else "invalid_action"
                continue
            self._remaining(execution)
            if not isinstance(action, (ReplyAction, DelegateAction)) or not execution.calls[index].model_called:
                raise ActionValidationError
            call = execution.calls[index].model_copy(update={"status": "completed", "action": action, "finished_at": self._now()})
            execution.calls[index] = call
            execution.active_call = None
            frame.previous_call_id = call.call_id
            frame.protocol_retries_used = 0
            frame.protocol_feedback = None

            if isinstance(action, DelegateAction):
                # Recheck at dispatch, after the model and independently of its schema/parser.
                try:
                    caller = registry.get(frame.agent_id)
                    if action.recipient not in caller.spec.allowed_recipients:
                        raise ActionPermissionError
                    registry.get(action.recipient)
                except AgentRegistryError:
                    raise ActionPermissionError from None
                self._check_call(execution, depth + 1)
                if any(item.agent_id == action.recipient for item in execution.stack):
                    raise DelegationCycleError
                self._record_message(execution, call, kind="delegate", sender=frame.agent_id,
                                     recipient=action.recipient, content=action.content)
                execution.stack.append(_CallFrame(
                    frame_id=self._trace_id(execution), agent_id=action.recipient, task=action.content,
                    sender=frame.agent_id, parent_call_id=call.call_id,
                    messages=(CollaborationMessage(sender=frame.agent_id, recipient=action.recipient, content=action.content),),
                ))
                self._end_call_event(session, execution, "agent_delegated", status="completed", recipient=action.recipient)
            else:
                if depth == 0 and session.team.delivery is not None:
                    if not await self._check_candidate(session, turn, execution, frame, call):
                        continue
                self._record_message(execution, call, kind="reply", sender=frame.agent_id,
                                     recipient=frame.sender, content=action.content)
                execution.stack.pop()
                self._end_call_event(session, execution, "agent_replied", status="completed", recipient=frame.sender)
                if not execution.stack:
                    return action
                caller = execution.stack[-1]
                caller.results.append(DelegationResult(sender=frame.agent_id, recipient=caller.agent_id,
                                                        request=frame.task, content=action.content))
        raise ActionValidationError

    async def respond(self, session_id: str, message: str, *,
                      messages: tuple[CollaborationMessage, ...] = (), content_checks=()) -> TurnResult:
        if self._closed:
            raise SessionStoreError("runtime_closed")
        if session_id in self._session_close_tasks:
            raise SessionStoreError("session_closed")
        if session_id not in self._registries:
            raise SessionStoreError("session_not_initialized")
        if session_id in self._active:
            raise SessionBusyError
        operation = _Operation(asyncio.current_task(), asyncio.Event())
        self._active[session_id] = operation
        begun, turn, execution = False, None, None
        contexts = ExitStack()
        span = None
        try:
            session = await self.store.get_session(session_id)
            requirements = DeliveryRequirements(checks=content_checks).checks
            if requirements and session.team.delivery is None:
                raise ValueError("Content requirements need an enabled delivery policy")
            started = self._monotonic()
            turn = Turn(session_id=session_id, turn_id=self._id_factory(), user_message=message,
                        status="running", started_at=self._now(), content_requirements=requirements)
            execution = _TurnExecution(remaining_calls=session.team.runtime.max_model_calls_per_turn,
                                       max_depth=session.team.collaboration.max_depth,
                                       deadline=started + session.team.runtime.timeout_seconds,
                                       ids={session_id, turn.turn_id})
            execution.current_agent_id = session.team.entry_agent
            contexts.enter_context(event_context(self.events, **team_event_fields(session.team), session_id=session_id,
                                                 turn_id=turn.turn_id, agent_id=None, instance_id=None,
                                                 call_id=None, parent_call_id=None, previous_call_id=None, frame_id=None))
            span = contexts.enter_context(observation("conversation.turn", metadata=current_event_fields()))
            await self.store.begin_turn(turn)
            begun = True
            self.events.emit("turn_started", status="running", model_calls=0, persisted=True)
            remaining = session.team.runtime.timeout_seconds - (self._monotonic() - started)
            if remaining <= 0:
                raise AgentCallTimedOut
            try:
                action = await asyncio.wait_for(self._generate(session, turn, messages, execution),
                                                timeout=remaining)
            except asyncio.TimeoutError:
                raise AgentCallTimedOut from None
            if self._monotonic() - started >= session.team.runtime.timeout_seconds:
                raise AgentCallTimedOut
            terminal = self._terminal(turn, execution, reply=action.content)
            await self.store.finish_turn(terminal)
            self._turn_event(terminal, execution, persisted=True)
            span.update(metadata={"status": "completed", "model_calls": terminal.model_calls, "persisted": True})
            return terminal.result()
        except asyncio.CancelledError:
            if begun:
                self._finish_active(execution, "cancelled", cancelled=True)
                self._end_call_event(session, execution, "agent_cancelled", status="cancelled", code="cancelled")
                terminal = self._terminal(turn, execution, code="cancelled")
                try:
                    await asyncio.shield(self.store.finish_turn(terminal))
                except BaseException:
                    self._turn_event(terminal, execution, persisted=False, storage_failed=True)
                    span.update(level="ERROR", status_message="storage_error")
                    raise
                self._turn_event(terminal, execution, persisted=True)
                span.update(level="WARNING", status_message="cancelled")
            if span is not None:
                span.update(level="WARNING", status_message="cancelled")
            raise
        except Exception as error:
            if not begun:
                if span is not None:
                    span.update(level="ERROR", status_message=_error_code(error))
                raise
            code = _error_code(error)
            self._finish_active(execution, code, failure=exception_failure(error))
            self._end_call_event(session, execution, "agent_failed", status="failed", code=code)
            terminal = self._terminal(turn, execution, code=code)
            try:
                await self.store.finish_turn(terminal)
            except BaseException:
                self._turn_event(terminal, execution, persisted=False, storage_failed=True)
                span.update(level="ERROR", status_message="storage_error")
                raise
            self._turn_event(terminal, execution, persisted=True)
            span.update(level="ERROR", status_message=code)
            return terminal.result()
        finally:
            if execution is not None:
                execution.stack.clear()
            self._active.pop(session_id, None)
            operation.finished.set()
            contexts.close()

    async def close_session(self, session_id: str) -> None:
        if session_id not in self._registries:
            raise SessionStoreError("session_not_initialized")
        if session_id not in self._session_close_tasks:
            self._session_close_tasks[session_id] = asyncio.create_task(self._close_session(session_id))
        await asyncio.shield(self._session_close_tasks[session_id])

    async def _close_session(self, session_id: str) -> None:
        active = self._active.get(session_id)
        if active is not None:
            active.task.cancel()
            await active.finished.wait()
        try:
            await self._registries[session_id].aclose()
        finally:
            await self.store.close_session(session_id)

    async def aclose(self) -> None:
        if self._close_task is None:
            self._closed = True
            self._close_task = asyncio.create_task(self._close())
        await asyncio.shield(self._close_task)

    async def _close(self) -> None:
        creating = tuple(self._creating.items())
        for task, _ in creating:
            task.cancel()
        if creating:
            await asyncio.gather(*(finished.wait() for _, finished in creating))
        active = tuple(self._active.values())
        for operation in active:
            operation.task.cancel()
        if active:
            await asyncio.gather(*(operation.finished.wait() for operation in active))
        failed = False
        for session_id in tuple(self._registries):
            try:
                await self.close_session(session_id)
            except Exception:
                failed = True
        if failed:
            raise AgentLifecycleError

    async def __aenter__(self):
        if self._closed:
            raise SessionStoreError("runtime_closed")
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        await self.aclose()
