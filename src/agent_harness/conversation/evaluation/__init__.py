"""Synthetic, bounded experiments using the existing Factory/Runtime and stores."""

import asyncio
from collections.abc import Iterable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass
import json
import inspect
from pathlib import Path
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_harness.errors import AIProviderError
from agent_harness.observability.diagnostics import ModelFailure
from agent_harness.observability import tracing_disabled
from agent_harness.conversation.definitions.compiler import SpecCompiler
from agent_harness.conversation.events import TokenUsage, current_emitter
from agent_harness.conversation.agents.factory import RuntimeServices
from agent_harness.conversation.definitions.loader import DefinitionLoader
from agent_harness.conversation.execution.messages import AgentAction
from agent_harness.conversation.errors import ModelCallBudgetExceeded
from agent_harness.conversation.execution.runtime import ConversationRuntime
from agent_harness.conversation.storage.sessions import InMemorySessionStore, SessionStore, TurnResult
from agent_harness.conversation.definitions.specs import ContentHash, NonBlankText, ResolvedTeamSpec, RoleId
from agent_harness.conversation.delivery.quality import ContentCheck, ContentCheckResult, check_content
from agent_harness.conversation.delivery import DeliveryRecord, ReviewVerdict


class EvaluationError(ValueError):
    def __init__(self, code="invalid_samples"):
        self.code = code
        super().__init__("Synthetic evaluation data or selection is invalid.")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, validate_default=True, hide_input_in_errors=True)


class Route(_Model):
    sender: RoleId
    recipient: RoleId


class ScriptStep(_Model):
    agent_id: RoleId
    action: AgentAction | None = None
    review: ReviewVerdict | None = None
    history_turns: int | None = Field(default=None, ge=0)
    expected_task: NonBlankText | None = None

    @model_validator(mode="after")
    def one_result(self):
        if (self.action is None) == (self.review is None):
            raise ValueError("A script step supplies exactly one action or review")
        return self


class EvaluationTurn(_Model):
    message: NonBlankText
    expected_status: Literal["completed", "failed"] = "completed"
    expected_error: NonBlankText | None = None
    expected_agents: tuple[RoleId, ...] | None = None
    allowed_routes: tuple[Route, ...] | None = None
    required_routes: tuple[Route, ...] = ()
    routing_legal: bool = True
    max_model_calls: int | None = Field(default=None, gt=0)
    entry_history_turns: int | None = Field(default=None, ge=0)
    reply_contains: tuple[NonBlankText, ...] = ()
    content_checks: tuple[ContentCheck, ...] = ()

    @model_validator(mode="after")
    def state(self):
        if (self.expected_status == "completed") == (self.expected_error is not None):
            raise ValueError("Expected failures require an error; completed turns must not have one")
        if len({check.id for check in self.content_checks}) != len(self.content_checks):
            raise ValueError("Content check IDs must be unique within a turn")
        return self


class EvaluationCase(_Model):
    id: RoleId
    description: NonBlankText
    live_eligible: bool = False
    execution: Literal["scripted", "live_only"] = "scripted"
    turns: tuple[EvaluationTurn, ...] = Field(min_length=1, max_length=100)
    script: tuple[ScriptStep, ...] = Field(default=(), max_length=1000)
    semantic_criteria: tuple[NonBlankText, ...] = ()

    @model_validator(mode="after")
    def execution_contract(self):
        if self.execution == "scripted" and not self.script:
            raise ValueError("Scripted cases require a script")
        if self.execution == "live_only" and (self.script or not self.live_eligible):
            raise ValueError("Live-only cases require explicit eligibility and no script")
        return self


class EvaluationSuite(_Model):
    schema_version: Literal["1"] = "1"
    id: RoleId
    sample_version: NonBlankText = "1"
    data_origin: Literal["synthetic"]
    cases: tuple[EvaluationCase, ...] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def unique_cases(self):
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Case IDs must be unique")
        return self


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError


def load_evaluation_suite(path: str | Path) -> EvaluationSuite:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False)
        raw.encode("utf-8")
        return EvaluationSuite.model_validate_json(raw)
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError):
        raise EvaluationError from None


def load_experiment_definition(path: str | Path, *, model_profiles: Iterable[str] | None = None) -> ResolvedTeamSpec:
    with nullcontext() if model_profiles is not None else tracing_disabled():
        loaded = DefinitionLoader().load(path)
        # Explicit scripted mode supplies a fake profile for each declared name.
        profiles = model_profiles if model_profiles is not None else {agent.spec.model_profile for agent in loaded.agents}
        return SpecCompiler().compile(loaded, model_profiles=profiles)


class ScriptedClient:
    supports_streaming = False

    def __init__(self, steps: tuple[ScriptStep, ...]):
        self.steps, self.position, self.mismatch = steps, 0, False

    async def generate(self, instruction, data, *, schema=None) -> str:
        if self.position >= len(self.steps):
            self.mismatch = True
            raise AIProviderError("Scripted response sequence does not match this call.")
        step = self.steps[self.position]
        if (data.get("agent_id") != step.agent_id or
                step.history_turns is not None and len(data.get("history", ())) != step.history_turns or
                step.expected_task is not None and data.get("task") != step.expected_task):
            self.mismatch = True
            raise AIProviderError("Scripted response sequence does not match this call.")
        self.position += 1
        if step.review is not None:
            if data.get("stage") != "delivery_review":
                self.mismatch = True
                raise AIProviderError("Review fixture used outside delivery review.")
            return step.review.model_copy(update={"candidate_id": data["candidate_id"]}).model_dump_json()
        if data.get("stage") == "delivery_review":
            self.mismatch = True
            raise AIProviderError("An action fixture cannot approve delivery.")
        return step.action.model_dump_json()


@dataclass
class _Budget:
    maximum: int
    calls: int = 0
    blocked: bool = False


class _BoundedClient:
    supports_streaming = False

    def __init__(self, client, budget, observations):
        self.client, self.budget, self.observations = client, budget, observations
        self.supports_delivery_review = getattr(client, "supports_delivery_review", True)

    async def generate(self, instruction, data, *, schema=None):
        accepted = self.budget.calls < self.budget.maximum
        self.observations.append((data["agent_id"], len(data.get("history", ())), accepted))
        if not accepted:
            self.budget.blocked = True
            raise ModelCallBudgetExceeded
        self.budget.calls += 1
        return await self.client.generate(instruction, data, schema=schema)


def _bounded_services(services, budget, observations):
    @asynccontextmanager
    async def owned(opener):
        async with opener() as client:
            yield _BoundedClient(client, budget, observations)
    return RuntimeServices({name: _BoundedClient(client, budget, observations) for name, client in services._shared.items()},
        owned_profiles={name: (lambda opener=opener: owned(opener)) for name, opener in services._owned.items()})


class CheckResult(_Model):
    name: NonBlankText
    passed: bool


class CallReport(_Model):
    call_id: NonBlankText
    agent_id: RoleId
    parent_call_id: NonBlankText | None
    previous_call_id: NonBlankText | None
    status: NonBlankText
    model_called: bool
    history_turns: int | None
    request_started: bool
    usage: TokenUsage | None
    error_code: NonBlankText | None = None
    elapsed_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    failure: ModelFailure | None = None
    purpose: Literal["conversation", "delivery_review"] = "conversation"
    candidate_call_id: NonBlankText | None = None
    review: ReviewVerdict | None = None


class EvaluationTurnReport(_Model):
    result: TurnResult
    routing_legal: bool
    model_calls: int
    elapsed_seconds: float
    calls: tuple[CallReport, ...]
    routes: tuple[Route, ...]
    checks: tuple[CheckResult, ...]
    passed: bool
    content_checks: tuple[ContentCheckResult, ...] = ()
    delivery_checks: tuple[DeliveryRecord, ...] = ()


class EvaluationCaseReport(_Model):
    id: RoleId
    session_id: NonBlankText
    expected_turns: int
    turns: tuple[EvaluationTurnReport, ...]
    script_matched: bool | None
    semantic_status: Literal["not_evaluated"] = "not_evaluated"
    semantic_criteria: tuple[NonBlankText, ...]
    passed: bool
    blocked_turns: tuple[int, ...] = ()
    blocked_reason: Literal["previous_turn_failed", "cancelled"] | None = None


class SkippedCase(_Model):
    id: RoleId
    reason: Literal["not_selected", "offline_only", "sample_limit", "call_budget"]


class EvaluationReport(_Model):
    schema_version: Literal["1"] = "1"
    suite_id: RoleId
    team_id: RoleId
    definition_hash: ContentHash
    data_origin: Literal["synthetic"] = "synthetic"
    mode: Literal["scripted", "live"]
    max_model_calls: int
    model_calls: int
    runtime_model_calls: int
    budget_blocked: bool
    elapsed_seconds: float
    cases: tuple[EvaluationCaseReport, ...]
    skipped: tuple[SkippedCase, ...]
    passed: bool


def _select(team, suite, case_ids, max_samples, live):
    roles = {agent.id for agent in team.agents}
    if (not isinstance(max_samples, int) or isinstance(max_samples, bool) or max_samples <= 0 or
            len(set(case_ids)) != len(case_ids) or not set(case_ids).issubset({case.id for case in suite.cases})):
        raise EvaluationError("invalid_selection")
    for case in suite.cases:
        referenced = {step.agent_id for step in case.script}
        for turn in case.turns:
            referenced.update(turn.expected_agents or ())
            for route in (*(turn.allowed_routes or ()), *turn.required_routes):
                referenced.update((route.sender, route.recipient))
        if not referenced.issubset(roles):
            raise EvaluationError("unknown_sample_role")
    selected, skipped = [], []
    for case in suite.cases:
        reason = None
        if case_ids and case.id not in case_ids:
            reason = "not_selected"
        elif live and not case.live_eligible:
            if case_ids:
                raise EvaluationError("case_not_live_eligible")
            reason = "offline_only"
        elif not live and case.execution == "live_only":
            raise EvaluationError("case_requires_live")
        elif len(selected) >= max_samples:
            reason = "sample_limit"
        if reason:
            skipped.append(SkippedCase(id=case.id, reason=reason))
        else:
            selected.append(case)
    if not selected:
        raise EvaluationError("no_selected_cases")
    return selected, skipped


def validate_evaluation(team: ResolvedTeamSpec, suite: EvaluationSuite, *, case_ids: tuple[str, ...] = (),
                        max_samples: int = 20, live: bool = False) -> tuple[str, ...]:
    selected, _ = _select(team, suite, case_ids, max_samples, live)
    return tuple(case.id for case in selected)


async def evaluate_conversation(team: ResolvedTeamSpec, suite: EvaluationSuite, *, live: bool = False,
        services: RuntimeServices | None = None, store: SessionStore | None = None,
        case_ids: tuple[str, ...] = (), max_samples: int = 20, max_model_calls: int = 20,
        on_progress=None, stop_on_failure: bool = False, protocol_retries: int = 0) -> EvaluationReport:
    if (not isinstance(live, bool) or not isinstance(max_model_calls, int) or isinstance(max_model_calls, bool) or
            max_model_calls <= 0 or live and services is None or not live and services is not None or
            type(stop_on_failure) is not bool or on_progress is not None and not callable(on_progress) or
            type(protocol_retries) is not int or not 0 <= protocol_retries <= 3):
        raise EvaluationError("invalid_execution_mode")
    selected, skipped = _select(team, suite, case_ids, max_samples, live)
    budget, reports = _Budget(max_model_calls), []
    actual_store = store if store is not None else InMemorySessionStore()
    usage = {}
    def collect(event):
        if event.call_id is not None and event.usage is not None:
            usage[(event.turn_id, event.call_id)] = event.usage
    emitter = current_emitter().with_consumer(collect, trace=None if live else False)
    started = time.monotonic()

    def snapshot(current=None):
        cases = (*reports, current) if current is not None else tuple(reports)
        return EvaluationReport(suite_id=suite.id, team_id=team.id, definition_hash=team.content_hash, mode="live" if live else "scripted",
            max_model_calls=max_model_calls, model_calls=budget.calls,
            runtime_model_calls=sum(turn.result.model_calls for case in cases for turn in case.turns),
            budget_blocked=budget.blocked, elapsed_seconds=time.monotonic()-started, cases=cases, skipped=tuple(skipped),
            passed=bool(cases) and len(cases) == len(selected) and all(case.passed for case in cases)
                   and not any(case.reason == "call_budget" for case in skipped))

    async def notify(report):
        if on_progress is not None:
            pending = on_progress(report)
            if inspect.isawaitable(pending):
                task = asyncio.ensure_future(pending)
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    await task
                    raise

    async def checkpoint(current):
        await notify(snapshot(current))

    with nullcontext() if live else tracing_disabled():
        for case in selected:
            if budget.calls >= budget.maximum:
                budget.blocked = True
                skipped.append(SkippedCase(id=case.id, reason="call_budget"))
                continue
            scripted = ScriptedClient(case.script) if not live else None
            base = services if live else RuntimeServices({name: scripted for name in {agent.model_profile for agent in team.agents}})
            observations, turns, blocked_turns, blocked_reason = [], [], (), None
            async with ConversationRuntime(_bounded_services(base, budget, observations), store=actual_store, events=emitter,
                                           protocol_retries=protocol_retries) as runtime:
                session = await runtime.create_session(team)

                def case_snapshot(final=False):
                    matched = None if live or not final else not scripted.mismatch and scripted.position == len(scripted.steps)
                    return EvaluationCaseReport(id=case.id, session_id=session.session_id, expected_turns=len(case.turns),
                        turns=tuple(turns), script_matched=matched, semantic_criteria=case.semantic_criteria,
                        passed=len(turns) == len(case.turns) and all(turn.passed for turn in turns) and matched is not False,
                        blocked_turns=blocked_turns, blocked_reason=blocked_reason)

                await checkpoint(case_snapshot())
                for index, expectation in enumerate(case.turns):
                    if budget.calls >= budget.maximum:
                        budget.blocked = True
                        break
                    before_calls, before_observed, turn_started = budget.calls, len(observations), time.monotonic()
                    cancelled = False
                    try:
                        result = await runtime.respond(session.session_id, expectation.message,
                            content_checks=expectation.content_checks if team.delivery is not None else ())
                    except asyncio.CancelledError:
                        cancelled = True
                        saved = await actual_store.list_turns(session.session_id)
                        blocked_turns, blocked_reason = tuple(range(index+2, len(case.turns)+1)), "cancelled"
                        if len(saved) <= len(turns) or saved[-1].status == "running":
                            await checkpoint(case_snapshot())
                            raise
                        result = saved[-1].result()
                    turn = await actual_store.get_turn(result.turn_id)
                    observed = iter(observations[before_observed:])
                    calls = []
                    for call in turn.calls:
                        data = next(observed, None) if call.model_called else None
                        calls.append(CallReport(call_id=call.call_id, agent_id=call.agent_id, parent_call_id=call.parent_call_id,
                            previous_call_id=call.previous_call_id, status=call.status, model_called=call.model_called,
                            history_turns=data[1] if data is not None else None, request_started=data[2] if data is not None else False,
                            usage=usage.pop((turn.turn_id, call.call_id), None), error_code=call.error_code, failure=call.failure,
                            purpose=call.purpose, candidate_call_id=call.candidate_call_id, review=call.review,
                            elapsed_seconds=(call.finished_at-call.started_at).total_seconds() if call.finished_at else None))
                    routes = tuple(Route(sender=message.sender, recipient=message.recipient) for message in turn.messages if message.kind == "delegate")
                    graph = {agent.id: set(agent.allowed_recipients) for agent in team.agents}
                    legal = result.error_code != "forbidden_recipient" and all(route.recipient in graph[route.sender] for route in routes)
                    agents = tuple(call.agent_id for call in turn.calls)
                    count = budget.calls - before_calls
                    allowed = {(route.sender, route.recipient) for route in expectation.allowed_routes or ()}
                    root_calls = [call for call in calls if call.agent_id == team.entry_agent]
                    checks = {
                        "status": result.status == expectation.expected_status,
                        "error": result.error_code == expectation.expected_error,
                        "routing_legal": legal == expectation.routing_legal,
                        "expected_agents": expectation.expected_agents is None or agents == expectation.expected_agents,
                        "allowed_routes": expectation.allowed_routes is None or all((route.sender, route.recipient) in allowed for route in routes),
                        "required_routes": all(route in routes for route in expectation.required_routes),
                        "max_model_calls": expectation.max_model_calls is None or count <= expectation.max_model_calls,
                        "entry_history": expectation.entry_history_turns is None or bool(root_calls) and root_calls[0].history_turns == expectation.entry_history_turns,
                        "reply_contains": all(fragment in (result.reply or "") for fragment in expectation.reply_contains),
                    }
                    turns.append(EvaluationTurnReport(result=result, routing_legal=legal, model_calls=count,
                        elapsed_seconds=time.monotonic()-turn_started, calls=tuple(calls), routes=routes,
                        checks=tuple(CheckResult(name=name, passed=passed) for name, passed in checks.items()), passed=all(checks.values()),
                        content_checks=check_content(result.reply, expectation.content_checks), delivery_checks=turn.delivery_checks))
                    if stop_on_failure and expectation.expected_status == "completed" and result.status != "completed":
                        blocked_turns = tuple(range(index+2, len(case.turns)+1))
                        blocked_reason = "cancelled" if cancelled else "previous_turn_failed"
                    await checkpoint(case_snapshot())
                    if cancelled:
                        raise asyncio.CancelledError
                    if blocked_reason is not None:
                        break
            reports.append(case_snapshot(final=True))
            # Replace the provisional case with its final script-consumption verdict.
            await notify(snapshot())
    return snapshot()
