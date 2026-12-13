"""Named tool dispatch with explicit Agent permissions and validated execution."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import Field, TypeAdapter

from agent_harness.tools import Tool, ToolDefinition, ToolError, ToolResult
from agent_harness.observability import observation

_AGENT_NAME = TypeAdapter(Annotated[str, Field(strict=True, pattern=r"^[a-z][a-z0-9_]{0,63}$")])


@dataclass(frozen=True)
class _RegisteredTool:
    tool: Tool[Any, Any]
    allowed_agents: frozenset[str]


class ToolRegistry:
    """Host-owned catalogue; omitted permissions deny access to every Agent."""

    def __init__(self):
        self._tools: dict[str, _RegisteredTool] = {}

    def register(self, tool: Tool[Any, Any], *, allowed_agents: Collection[str] = ()) -> None:
        """Register once and snapshot the host's explicit Agent allowlist."""
        if not isinstance(tool, Tool):
            raise TypeError("Only validated Tool instances can be registered")
        if tool.name in self._tools:
            raise ValueError("A tool with that name is already registered")
        if not isinstance(allowed_agents, Collection) or isinstance(allowed_agents, (str, bytes, Mapping)):
            raise TypeError("Allowed agents must be a collection of Agent names")
        permissions = frozenset(_AGENT_NAME.validate_python(name, strict=True) for name in allowed_agents)
        self._tools[tool.name] = _RegisteredTool(tool, permissions)

    def get(self, name: str, *, agent_name: str) -> Tool[Any, Any]:
        """Resolve an authorized callable; lookup never returns a forbidden Tool."""
        if not isinstance(name, str) or name not in self._tools:
            raise KeyError("Tool was not found")
        entry = self._tools[name]
        if not isinstance(agent_name, str) or agent_name not in entry.allowed_agents:
            raise PermissionError("Agent is not allowed to call this tool")
        return entry.tool

    def definitions(self, *, agent_name: str) -> list[ToolDefinition]:
        """Expose only permitted metadata, sorted by name for stable model input."""
        if not isinstance(agent_name, str):
            return []
        return [
            entry.tool.definition()
            for name, entry in sorted(self._tools.items())
            if agent_name in entry.allowed_agents
        ]

    async def execute(self, name: str, arguments: object, *, agent_name: str) -> ToolResult[Any]:
        """Authorize before Tool.execute validates arguments or invokes the handler."""
        with observation(f"tool.{name}" if isinstance(name, str) else "tool.unknown", as_type="tool",
                         input=arguments, metadata={"agent": agent_name}) as span:
            result = await self._execute(name, arguments, agent_name=agent_name)
            span.update(output=result.model_dump(mode="json", by_alias=True))
            if not result.success:
                span.update(level="ERROR", status_message=result.error.code)
            return result

    async def _execute(self, name: str, arguments: object, *, agent_name: str) -> ToolResult[Any]:
        try:
            tool = self.get(name, agent_name=agent_name)
        except KeyError:
            return ToolResult[Any](
                tool_name=name if isinstance(name, str) else "", success=False,
                error=ToolError(code="tool_not_found", message="Tool was not found."),
            )
        except PermissionError:
            return ToolResult[Any](
                tool_name=name, success=False,
                error=ToolError(code="permission_denied", message="Agent is not allowed to call this tool."),
            )
        return await tool.execute(arguments)

    def for_agent(self, agent_name: str) -> "AgentTools":
        """Bind trusted runtime identity outside the model-controlled arguments."""
        return AgentTools(self, agent_name)


class AgentTools:
    """Agent-bound view with no registration or per-call identity override."""

    def __init__(self, registry: ToolRegistry, agent_name: str):
        self._registry = registry
        self._agent_name = _AGENT_NAME.validate_python(agent_name, strict=True)

    @property
    def agent_name(self) -> str:
        return self._agent_name

    def get(self, name: str) -> Tool[Any, Any]:
        return self._registry.get(name, agent_name=self.agent_name)

    def definitions(self) -> list[ToolDefinition]:
        return self._registry.definitions(agent_name=self.agent_name)

    async def execute(self, name: str, arguments: object) -> ToolResult[Any]:
        return await self._registry.execute(name, arguments, agent_name=self.agent_name)
