"""Assemble runners from frozen definitions and separately injected services."""

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from types import MappingProxyType
from typing import AsyncContextManager
from uuid import uuid4

import httpx

from agent_harness.providers.base import LLMClient, ProviderSettings
from agent_harness.providers import create_provider
from agent_harness.providers.deepseek import DeepSeekClient
from agent_harness.conversation.agents.agent import AgentRunner
from agent_harness.conversation.errors import AgentInitializationError
from agent_harness.conversation.agents.registry import AgentRegistry
from agent_harness.conversation.definitions.specs import ResolvedAgentSpec, ResolvedTeamSpec
from agent_harness.conversation.events import event_context, team_event_fields


@asynccontextmanager
async def open_provider(settings: ProviderSettings | None = None, *,
                        transport: httpx.AsyncBaseTransport | None = None,
                        action_output: str = "json_object") -> AsyncIterator[LLMClient]:
    """Own one HTTP client and reuse the existing provider selection/configuration."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5), transport=transport) as client:
        provider, _ = create_provider(client, settings)
        if action_output == "strict_tools":
            if not isinstance(provider, DeepSeekClient):
                raise ValueError("strict_tools requires DeepSeek")
            from agent_harness.conversation.execution.deepseek_actions import StrictDeepSeekActionClient
            provider = StrictDeepSeekActionClient(provider.settings, client)
        elif action_output != "json_object":
            raise ValueError("Unsupported action output mode")
        yield provider


class RuntimeServices:
    def __init__(self, model_profiles: Mapping[str, LLMClient] | None = None, *,
                 owned_profiles: Mapping[str, Callable[[], AsyncContextManager[LLMClient]]] | None = None):
        self._shared = MappingProxyType(dict(model_profiles) if model_profiles is not None else {})
        self._owned = MappingProxyType(dict(owned_profiles) if owned_profiles is not None else {})
        names = (*self._shared, *self._owned)
        if (set(self._shared) & set(self._owned) or
                any(not isinstance(name, str) or not name.strip() for name in names) or
                any(not callable(opener) for opener in self._owned.values())):
            raise AgentInitializationError

    @property
    def profile_names(self) -> frozenset[str]:
        return frozenset((*self._shared, *self._owned))


class AgentFactory:
    def __init__(self, *, instance_id_factory: Callable[[], str] | None = None):
        if instance_id_factory is not None and not callable(instance_id_factory):
            raise TypeError("instance_id_factory must be callable")
        self._instance_id_factory = instance_id_factory if instance_id_factory is not None else (lambda: str(uuid4()))

    async def create(self, resolved_spec: ResolvedAgentSpec, runtime_services: RuntimeServices) -> AgentRunner:
        if not isinstance(resolved_spec, ResolvedAgentSpec) or not isinstance(runtime_services, RuntimeServices):
            raise AgentInitializationError
        resources = AsyncExitStack()
        try:
            if resolved_spec.model_profile in runtime_services._shared:
                client = runtime_services._shared[resolved_spec.model_profile]
            elif resolved_spec.model_profile in runtime_services._owned:
                client = await resources.enter_async_context(runtime_services._owned[resolved_spec.model_profile]())
            else:
                raise AgentInitializationError
            if not callable(getattr(client, "generate", None)):
                raise AgentInitializationError
            return AgentRunner(resolved_spec, client, instance_id=self._instance_id_factory(), resources=resources)
        except BaseException as error:
            try:
                await resources.aclose()
            except Exception:
                raise AgentInitializationError from None
            if isinstance(error, Exception):
                raise AgentInitializationError from None
            raise

    async def create_registry(self, team_spec: ResolvedTeamSpec, runtime_services: RuntimeServices, *,
                              session_id: str | None = None) -> AgentRegistry:
        if not isinstance(team_spec, ResolvedTeamSpec) or not isinstance(runtime_services, RuntimeServices):
            raise AgentInitializationError
        ids = {agent.id for agent in team_spec.agents}
        if (not ids or len(ids) != len(team_spec.agents) or team_spec.entry_agent not in ids or
                team_spec.delivery is not None and (team_spec.delivery.reviewer_agent not in ids or team_spec.delivery.reviewer_agent == team_spec.entry_agent) or
                any(agent.model_profile not in runtime_services.profile_names or
                    not set(agent.allowed_recipients).issubset(ids) for agent in team_spec.agents)):
            raise AgentInitializationError
        if team_spec.delivery is not None and next(a for a in team_spec.agents if a.id == team_spec.delivery.reviewer_agent).context.history != "user_visible":
            raise AgentInitializationError
        registry = AgentRegistry(session_id)
        try:
            with event_context(**team_event_fields(team_spec), session_id=registry.session_id,
                               turn_id=None, call_id=None, parent_call_id=None, previous_call_id=None, frame_id=None,
                               agent_id=None, instance_id=None, recipient=None):
                for spec in team_spec.agents:
                    runner = await self.create(spec, runtime_services)
                    try:
                        registry.register(runner)
                    except BaseException:
                        await runner.aclose()
                        raise
                if team_spec.delivery is not None and not registry.get(team_spec.delivery.reviewer_agent).supports_delivery_review:
                    raise AgentInitializationError
            return registry
        except BaseException as error:
            try:
                await registry.aclose()
            except Exception:
                raise AgentInitializationError from None
            if isinstance(error, Exception):
                raise AgentInitializationError from None
            raise
