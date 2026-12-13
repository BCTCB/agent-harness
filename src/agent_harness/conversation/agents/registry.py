"""Session-local registration, recipient metadata and deterministic cleanup."""

import asyncio
from uuid import uuid4

from agent_harness.conversation.agents.agent import AgentRunner
from agent_harness.conversation.errors import AgentLifecycleError, AgentRegistryError
from agent_harness.conversation.execution.messages import RecipientInfo


class AgentRegistry:
    def __init__(self, session_id: str | None = None):
        session_id = str(uuid4()) if session_id is None else session_id
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be nonblank")
        self._session_id = session_id
        self._agents: dict[str, AgentRunner] = {}
        self._closed = False
        self._close_task: asyncio.Task | None = None

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def agents(self) -> tuple[AgentRunner, ...]:
        return tuple(self._agents.values())

    @property
    def closed(self) -> bool:
        return self._closed

    def register(self, agent: AgentRunner) -> None:
        if self._closed:
            raise AgentRegistryError("registry_closed")
        if agent.closed:
            raise AgentRegistryError("agent_closed")
        if agent.agent_id in self._agents:
            raise AgentRegistryError("duplicate_agent_id")
        if any(item.instance_id == agent.instance_id for item in self._agents.values()):
            raise AgentRegistryError("duplicate_instance_id")
        agent._bind(self)
        self._agents[agent.agent_id] = agent

    def get(self, agent_id: str) -> AgentRunner:
        if self._closed:
            raise AgentRegistryError("registry_closed")
        if agent_id not in self._agents:
            raise AgentRegistryError("agent_not_found")
        agent = self._agents[agent_id]
        if agent.closed:
            raise AgentRegistryError("agent_closed")
        return agent

    def recipient_catalog(self, agent_id: str) -> tuple[RecipientInfo, ...]:
        agent = self.get(agent_id)
        return tuple(RecipientInfo(id=recipient.agent_id, description=recipient.spec.description)
                     for recipient in (self.get(role) for role in agent.spec.allowed_recipients))

    async def aclose(self) -> None:
        if self._close_task is None:
            self._closed = True
            self._close_task = asyncio.create_task(self._close())
        await asyncio.shield(self._close_task)

    async def _close(self) -> None:
        failed = False
        for agent in reversed(self.agents):
            try:
                await agent.aclose()
            except Exception:
                failed = True
        if failed:
            raise AgentLifecycleError

    async def __aenter__(self):
        if self._closed:
            raise AgentRegistryError("registry_closed")
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        await self.aclose()
