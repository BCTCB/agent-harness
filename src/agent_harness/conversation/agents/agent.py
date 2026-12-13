"""A registered Agent performs one isolated model call; it never schedules peers."""

import asyncio
import json
import time
from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

from agent_harness.providers.base import LLMClient
from agent_harness.errors import AIProviderError, AIUnavailable
from agent_harness.observability.diagnostics import ModelFailure
from agent_harness.conversation.errors import AgentCallTimedOut, AgentLifecycleError, AgentRegistryError
from agent_harness.conversation.execution.messages import AgentAction, AgentCallInput, parse_action
from agent_harness.conversation.definitions.specs import ResolvedAgentSpec
from agent_harness.conversation.agents.context import ContextBuilder
from agent_harness.conversation.events import agent_event_fields, current_emitter, current_event_fields
from agent_harness.conversation.delivery import prepare_review, parse_review

if TYPE_CHECKING:
    from agent_harness.conversation.agents.registry import AgentRegistry


class AgentRunner:
    def __init__(self, spec: ResolvedAgentSpec, client: LLMClient, *, instance_id: str,
                 resources: AsyncExitStack):
        if not isinstance(instance_id, str) or not instance_id.strip():
            raise ValueError("instance_id must be nonblank")
        self._spec = spec
        self._client = client
        self._instance_id = instance_id
        self._resources = resources
        self._registry: "AgentRegistry | None" = None
        self._closed = False
        self._active_tasks: dict[asyncio.Task, asyncio.Event] = {}
        self._close_task: asyncio.Task | None = None
        self._events = current_emitter()
        self._event_fields = {**current_event_fields(), **agent_event_fields(spec), "instance_id": instance_id}
        self._created_at = time.monotonic()
        self._events.emit("agent_created", **self._event_fields, status="created")

    @property
    def spec(self) -> ResolvedAgentSpec:
        return self._spec

    @property
    def agent_id(self) -> str:
        return self._spec.id

    @property
    def instance_id(self) -> str:
        return self._instance_id

    @property
    def session_id(self) -> str | None:
        return self._registry.session_id if self._registry is not None else None

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def supports_delivery_review(self) -> bool:
        return getattr(self._client, "supports_delivery_review", True) is not False

    def _bind(self, registry: "AgentRegistry") -> None:
        if self._registry is not None:
            raise AgentRegistryError("already_registered")
        self._registry = registry

    async def run(self, request: AgentCallInput, *, before_model_call: Callable[[], None] | None = None) -> AgentAction:
        if self._closed:
            raise AgentRegistryError("agent_closed")
        if self._registry is None:
            raise AgentRegistryError("not_registered")
        if self._registry.get(self.agent_id) is not self:
            raise AgentRegistryError("registration_mismatch")
        if not isinstance(request, AgentCallInput):
            raise TypeError("request must be an AgentCallInput")
        if any(message.recipient != self.agent_id for message in request.messages):
            raise ValueError("Explicit messages must be addressed to this Agent")
        recipients = self._registry.recipient_catalog(self.agent_id) if request.budget.can_delegate and not request.reply_only else ()
        ids = tuple(recipient.id for recipient in recipients)
        context = ContextBuilder().build(self.spec, request, recipients=recipients)
        raw = await self._invoke(context.instruction, context.data, context.schema,
                                 request.budget.remaining_seconds, before_model_call)
        return parse_action(raw, allowed_recipients=ids)

    async def review(self, request: AgentCallInput, *, policy, candidate_id, candidate, checks,
                     before_model_call: Callable[[], None] | None = None):
        if self._closed or self._registry is None or self._registry.get(self.agent_id) is not self:
            raise AgentRegistryError("reviewer_unavailable")
        instruction, data, schema = prepare_review(self.spec, policy, request, candidate_id, candidate, checks)
        authoritative = json.dumps(data, ensure_ascii=False, allow_nan=False)
        raw = await self._invoke(instruction, json.loads(authoritative), schema, request.budget.remaining_seconds, before_model_call)
        return parse_review(raw, json.loads(authoritative))

    async def _invoke(self, instruction, data, schema, remaining_seconds, before_model_call):
        task = asyncio.current_task()
        finished = asyncio.Event()
        self._active_tasks[task] = finished
        async def generate():
            if before_model_call is not None:
                before_model_call()
            return await self._client.generate(instruction, data, schema=schema)
        try:
            try:
                return await asyncio.wait_for(
                    generate(),
                    timeout=remaining_seconds,
                )
            except asyncio.TimeoutError:
                raise AgentCallTimedOut from None
            except (AIProviderError, AIUnavailable):
                raise
            except Exception:
                raise AIProviderError(failure=ModelFailure(stage="client", reason="unexpected_client_error")) from None
        finally:
            self._active_tasks.pop(task, None)
            finished.set()

    async def aclose(self) -> None:
        if self._close_task is None:
            self._closed = True
            self._close_task = asyncio.create_task(self._close())
        await asyncio.shield(self._close_task)

    async def _close(self) -> None:
        active = tuple(self._active_tasks.items())
        for task, _ in active:
            task.cancel()
        if active:
            await asyncio.gather(*(finished.wait() for _, finished in active))
        try:
            await self._resources.aclose()
        except (Exception, asyncio.CancelledError):
            self._events.emit("agent_disposed", **{**self._event_fields, "session_id": self.session_id},
                              status="failed", error_code="agent_lifecycle_error",
                              elapsed_seconds=max(0.0, time.monotonic() - self._created_at))
            raise AgentLifecycleError from None
        self._events.emit("agent_disposed", **{**self._event_fields, "session_id": self.session_id}, status="disposed",
                          elapsed_seconds=max(0.0, time.monotonic() - self._created_at))
