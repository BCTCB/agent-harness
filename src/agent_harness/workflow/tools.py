"""Versioned public Tool adapters and the shared workflow execution boundary."""

import asyncio
from copy import deepcopy
from types import MappingProxyType
from typing import Annotated

from pydantic import Field

from agent_harness.tools import Tool, ToolModel
from .catalog import builtin_tool_catalog, parse_tool_catalog
from .compiler import canonical_json
from .errors import WorkflowIssue, WorkflowValidationError
from .models import (ToolExecution, WorkflowExecutionError, WorkflowPersistenceError, WorkflowReservationRejected,
                     execution_error, new_id, persist, timestamp)
from .schema_types import validate_instance


def _schema_shape(document):
    """Resolve trusted ToolModel local definitions to compare catalog contracts."""
    definitions = document.get("$defs", {})

    def walk(schema):
        if "$ref" in schema:
            ref = schema["$ref"]
            if not ref.startswith("#/$defs/"):
                raise ValueError("Tool metadata requires local ToolModel definitions")
            return walk(definitions[ref.removeprefix("#/$defs/")])
        result = {key: deepcopy(value) for key, value in schema.items() if key not in {"title", "description", "$defs"}}
        if "properties" in result:
            result["properties"] = {key: walk(value) for key, value in result["properties"].items()}
        if "items" in result:
            result["items"] = walk(result["items"])
        if "required" in result:
            result["required"].sort()
        return result

    return canonical_json(walk(document))


class WorkflowToolRegistry:
    def __init__(self, catalog):
        self._catalog = parse_tool_catalog(catalog.model_dump(mode="json"))
        self._definitions = {(tool.tool_id, tool.version): tool for tool in self._catalog.tools}
        self._handlers = {}

    @property
    def catalog(self):
        return self._catalog.model_copy(deep=True)

    def register(self, tool: Tool, *, version: str):
        if not isinstance(tool, Tool):
            raise TypeError("Only public Tool instances can be registered")
        key = (tool.name, version)
        definition = self._definitions[key]
        if key in self._handlers:
            raise ValueError("Tool/version already registered")
        if (_schema_shape(tool.parameters_schema) != _schema_shape(definition.parameters_schema.model_dump())
                or _schema_shape(tool.result_schema) != _schema_shape(definition.result_schema.model_dump())):
            raise ValueError("ToolModel schemas must match the versioned catalog")
        self._handlers[key] = tool

    def snapshot(self, catalog, enabled_ids):
        handlers = {}
        for entry in catalog.tools:
            key = (entry.tool_id, entry.version)
            if entry.tool_id in enabled_ids:
                if key not in self._handlers or self._definitions[key] != entry:
                    raise execution_error("tool_unavailable", "Compiled tool/version handler is unavailable")
                handlers[key] = self._handlers[key]
        return MappingProxyType(handlers)


class ToolRunner:
    def __init__(self, *, run_id, mode, config, catalog, handlers, budget, store, records):
        self.run_id, self.mode, self.config = run_id, mode, config
        self.definitions = {(t.tool_id, t.version): t for t in catalog.tools}
        self.bindings = {b.tool_id: b for b in config.tool_bindings}
        self.roles = {r.id: r for r in config.roles}
        self.handlers, self.budget, self.store, self.records = handlers, budget, store, records

    def visible_tools(self, node):
        if node.tool_mode == "off":
            return []
        role = self.roles[node.role_id]
        return [self.definitions[(key, self.bindings[key].version)].model_dump(mode="json")
                for key in sorted(role.allowed_tools) if self.bindings[key].enabled
                and self.mode in self.definitions[(key, self.bindings[key].version)].supported_modes]

    async def execute(self, *, node, execution_id, tool_id, arguments, owner):
        binding = self.bindings.get(tool_id)
        record = ToolExecution(run_id=self.run_id, execution_id=execution_id, call_id=new_id(),
                               tool_id=tool_id, version=binding.version if binding else None,
                               node_id=node.id, role_id=node.role_id if owner == "agent" else None,
                               owner=owner, mode=self.mode, arguments=deepcopy(arguments), ordinal=0,
                               charged=False, status="reserved", started_at=timestamp())
        self.records.append(record)
        async with self.budget.lock:
            try:
                record.charged, record.ordinal = self.budget.reserve("tool")
            except WorkflowExecutionError as exc:
                record.error = exc.issue
            if not record.charged:
                record.status = "rejected"
                if record.error is None:
                    record.error = WorkflowIssue(code="tool_budget_exceeded", message="Tool call budget exhausted", node_id=node.id, field_path="")
                record.finished_at = timestamp()
            try:
                await persist(self.store.save_tool_execution, record)
            except WorkflowReservationRejected as rejected:
                self.budget.reject_reservation("tool", record.ordinal)
                record = rejected.record
                self.records[-1] = record
        if not record.charged:
            return record
        try:
            if binding is None or not binding.enabled:
                raise execution_error("permission_denied", "Tool is not enabled for this application", node.id)
            definition = self.definitions[(tool_id, binding.version)]
            if self.mode not in definition.supported_modes:
                raise execution_error("permission_denied", "Tool does not support this mode", node.id)
            if owner == "agent" and (node.tool_mode != "auto" or tool_id not in self.roles[node.role_id].allowed_tools):
                raise execution_error("permission_denied", "Current role/node is not authorized for this tool", node.id)
            try:
                validate_instance(definition.parameters_schema, arguments)
            except WorkflowValidationError as exc:
                raise execution_error("invalid_arguments", str(exc), node.id) from exc
            timeout = min(self.config.execution.tool_timeout_seconds, self.budget.remaining())
            deadline = asyncio.get_running_loop().time() + timeout
            try:
                result = await asyncio.wait_for(self.handlers[(tool_id, binding.version)].execute(deepcopy(arguments)), timeout=timeout)
            except asyncio.TimeoutError:
                raise
            except Exception as exc:
                raise execution_error("tool_client_error", "Registered tool adapter failed: " + type(exc).__name__, node.id) from exc
            if asyncio.get_running_loop().time() >= deadline:
                code = "deadline_exceeded" if asyncio.get_running_loop().time() >= self.budget.deadline else "tool_timeout"
                raise execution_error(code, "Tool returned after its deadline", node.id)
            if not result.success:
                raise execution_error(result.error.code, result.error.message, node.id)
            output = result.data.model_dump(mode="json", by_alias=True)
            try:
                validate_instance(definition.result_schema, output)
            except WorkflowValidationError as exc:
                raise execution_error("invalid_result", str(exc), node.id) from exc
            record.output = output
            record.status = "completed"
        except asyncio.TimeoutError:
            record.status = "failed"
            record.outcome_unknown = True
            code = "deadline_exceeded" if asyncio.get_running_loop().time() >= self.budget.deadline else "tool_timeout"
            record.error = WorkflowIssue(code=code, message="Tool execution exceeded its deadline", node_id=node.id, field_path="")
        except asyncio.CancelledError as cancelled:
            record.status = "cancelled"
            record.outcome_unknown = True
            record.finished_at = timestamp()
            try:
                await persist(self.store.save_tool_execution, record)
            except WorkflowPersistenceError as exc:
                raise cancelled from exc
            raise
        except WorkflowExecutionError as exc:
            record.status = "failed"
            record.error = exc.issue.model_copy(update={"node_id": node.id})
        record.finished_at = timestamp()
        await persist(self.store.save_tool_execution, record)
        return record


class _QuestionParams(ToolModel):
    topic: str = Field(min_length=1)
    limit: int = Field(ge=1, le=5)


class _Question(ToolModel):
    id: str
    prompt: str
    answer: str


class _QuestionResult(ToolModel):
    topic: str
    source: str
    questions: list[_Question] = Field(max_length=5)


class _MinutesParams(ToolModel):
    minutes: list[Annotated[int, Field(ge=0, le=300)]] = Field(min_length=1, max_length=32)


class _MinutesResult(ToolModel):
    total: int = Field(ge=0)
    count: int = Field(ge=1)


class _TextParams(ToolModel):
    text: str = Field(min_length=1)


class _TextResult(ToolModel):
    characters: int = Field(ge=0)
    lines: int = Field(ge=0)


def _question_bank(params):
    questions = [
        {"id": "fraction_01", "prompt": "1/2 + 1/3 = ?", "answer": "5/6"},
        {"id": "fraction_02", "prompt": "3/4 - 1/8 = ?", "answer": "5/8"},
        {"id": "fraction_03", "prompt": "2/3 + 1/6 = ?", "answer": "5/6"},
        {"id": "fraction_04", "prompt": "5/6 - 1/3 = ?", "answer": "1/2"},
        {"id": "fraction_05", "prompt": "1/4 + 1/2 = ?", "answer": "3/4"},
    ]
    return {"topic": params.topic, "source": "本地固定分数题库 · 模拟数据",
            "questions": questions[:params.limit] if "分数" in params.topic else []}


def builtin_tool_registry():
    catalog = builtin_tool_catalog()
    registry = WorkflowToolRegistry(catalog)
    handlers = {"question_bank": (_QuestionParams, _QuestionResult, _question_bank),
                "sum_minutes": (_MinutesParams, _MinutesResult, lambda p: {"total": sum(p.minutes), "count": len(p.minutes)}),
                "text_stats": (_TextParams, _TextResult, lambda p: {"characters": len(p.text), "lines": sum(bool(line.strip()) for line in p.text.splitlines())})}
    for entry in catalog.tools:
        params, result, handler = handlers[entry.tool_id]
        registry.register(Tool(name=entry.tool_id, description=entry.description, parameters_model=params,
                               result_model=result, handler=handler), version=entry.version)
    return registry
