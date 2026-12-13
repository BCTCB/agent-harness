"""Provider construction and lifecycle owned by the agent package."""

from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx

from agent_harness.review.dialogue import DialogueAgent
from agent_harness.providers.base import ProviderSettings
from agent_harness.review.pipeline import AgentPair
from agent_harness.providers import create_provider
from agent_harness.react import ReActLimits
from agent_harness.review.reviewer import ReviewAgent
from agent_harness.review.config import HarnessConfig
from agent_harness.tools.registry import ToolRegistry


@asynccontextmanager
async def open_agents(
    settings: ProviderSettings | None = None, *,
    registry: ToolRegistry | None = None, limits: ReActLimits | None = None,
    config: HarnessConfig | None = None,
) -> AsyncIterator[AgentPair]:
    """Create agents; missing configuration is rejected only when sending."""
    config = config or HarnessConfig()
    registry = registry if registry is not None else ToolRegistry()
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5)) as client:
        provider, check_configuration = create_provider(client, settings)
        yield AgentPair(
            DialogueAgent(provider, registry.for_agent("dialogue"), limits, config=config),
            ReviewAgent(provider, config), check_configuration, config,
        )
