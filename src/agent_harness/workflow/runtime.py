"""Serial execution of a compiled P1 workflow; all model clients are injected."""

import asyncio
from copy import deepcopy
import json

from agent_harness.conversation.execution.deepseek_actions import StrictDeepSeekActionClient
from .compiler import CompiledWorkflow
from .errors import WorkflowIssue, WorkflowValidationError
from .executor import WorkflowNodeExecutor
from .models import (NodeExecution, RunBudget, RunRecord, RunResult, WorkflowExecutionError,
                     WorkflowPersistenceError, execution_error, new_id, persist, timestamp)
from .references import resolve_reference
from .schema_types import validate_instance
from .specs import ConditionNodeSpec, EndNodeSpec, GenerateNodeSpec, LiteralArgument, StartNodeSpec, ToolNodeSpec
from .tools import ToolRunner


def _equal(left, right):
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    return left == right


class WorkflowRuntime:
    def __init__(self, *, model_bindings, tool_registry, store):
        self.model_bindings = dict(model_bindings)
        self.tool_registry, self.store = tool_registry, store

    async def run(self, plan: CompiledWorkflow, inputs: dict, *, run_id: str | None = None) -> RunResult:
        config, catalog = plan.config, plan.catalog
        nodes = {node.id: node for node in config.workflow.nodes}
        outgoing = {key: {} for key in nodes}
        for edge in config.workflow.edges:
            outgoing[edge.source][edge.branch] = edge.target
        record = RunRecord(run_id=new_id() if run_id is None else run_id, semantic_hash=plan.semantic_hash, mode=plan.mode,
                           status="running", started_at=timestamp())
        executions, attempts, tool_records = [], [], []
        budget = RunBudget(config.execution)
        completed = {}
        current = None
        await persist(self.store.save_run, record)
        try:
            expected_profiles = json.loads(plan.model_bindings_json)
            clients = {}
            for key, description in expected_profiles.items():
                if key not in self.model_bindings or self.model_bindings[key].profile.description() != description:
                    raise execution_error("model_binding_mismatch", "Runtime model binding differs from the compiled snapshot")
                client = self.model_bindings[key].client
                if isinstance(client, StrictDeepSeekActionClient):
                    raise execution_error("unsupported_model_client", "Legacy action clients cannot execute workflow nodes")
                clients[key] = client
            enabled = {binding.tool_id for binding in config.tool_bindings if binding.enabled}
            handlers = self.tool_registry.snapshot(catalog, enabled)
            tools = ToolRunner(run_id=record.run_id, mode=plan.mode, config=config, catalog=catalog,
                               handlers=handlers, budget=budget, store=self.store, records=tool_records)
            executor = WorkflowNodeExecutor(run_id=record.run_id, config=config, clients=clients, tools=tools,
                                            budget=budget, store=self.store, attempts=attempts)
            validate_instance(config.schemas[nodes[config.workflow.entry_node].input_schema_id], inputs)
            # A detached input snapshot protects references from caller/client mutation.
            inputs = deepcopy(inputs)

            def resolve(ref):
                return resolve_reference(ref, run_id=record.run_id, inputs=inputs, executions=completed)

            cursor = config.workflow.entry_node
            while True:
                budget.remaining()
                node = nodes[cursor]
                current = NodeExecution(run_id=record.run_id, execution_id=new_id(), node_id=node.id,
                                        node_type=node.type, status="running", started_at=timestamp())
                executions.append(current)
                await persist(self.store.save_execution, current)
                branch = "next"
                if isinstance(node, StartNodeSpec):
                    current.inputs = deepcopy(inputs)
                    current.output = deepcopy(inputs)
                elif isinstance(node, GenerateNodeSpec):
                    budget.agent_steps += 1
                    current.inputs = {key: resolve(ref) for key, ref in node.inputs.items()}
                    await persist(self.store.save_execution, current)
                    current.output = await executor.generate(node, current)
                elif isinstance(node, ToolNodeSpec):
                    current.inputs = {key: deepcopy(arg.value) if isinstance(arg, LiteralArgument) else resolve(arg)
                                      for key, arg in node.arguments.items()}
                    await persist(self.store.save_execution, current)
                    tool = await tools.execute(node=node, execution_id=current.execution_id, tool_id=node.tool_id,
                                               arguments=current.inputs, owner="node")
                    if tool.status != "completed":
                        raise WorkflowExecutionError(tool.error)
                    current.output = deepcopy(tool.output)
                elif isinstance(node, ConditionNodeSpec):
                    value = resolve(node.value_ref)
                    branch = "pass" if _equal(value, node.expected) else "reject" if value == "reject" else "revise"
                    current.inputs = {"value": value, "expected": node.expected}
                    current.output = {"value": value, "branch": branch}
                elif isinstance(node, EndNodeSpec):
                    current.output = resolve(node.result_ref)
                    if node.outcome == "failure":
                        raise execution_error("workflow_rejected", "Workflow reached a failure end", node.id)
                budget.remaining()
                current.status, current.finished_at = "completed", timestamp()
                await persist(self.store.save_execution, current)
                completed[node.id] = current.model_copy(deep=True)
                if isinstance(node, EndNodeSpec):
                    record.output = deepcopy(current.output)
                    record.status = "completed"
                    break
                cursor = outgoing[node.id][branch]
        except WorkflowPersistenceError:
            # Never return completed after unconfirmed persistence, or switch stores.
            raise
        except asyncio.CancelledError as cancelled:
            record.status = "cancelled"
            if current is not None and current.status == "running":
                current.status, current.finished_at = "cancelled", timestamp()
                try:
                    await persist(self.store.save_execution, current)
                except WorkflowPersistenceError as exc:
                    raise cancelled from exc
            record.model_attempts, record.tool_calls, record.agent_steps = budget.model_attempts, budget.tool_calls, budget.agent_steps
            record.finished_at = timestamp()
            try:
                await persist(self.store.save_run, record)
            except WorkflowPersistenceError as exc:
                raise cancelled from exc
            raise
        except (WorkflowExecutionError, WorkflowValidationError) as exc:
            record.status = "failed"
            record.error = exc.issue if isinstance(exc, WorkflowExecutionError) else exc.issues[0]
            record.output = None
            if current is not None and current.status == "running":
                current.status, current.error, current.finished_at = "failed", record.error, timestamp()
                await persist(self.store.save_execution, current)
        record.model_attempts, record.tool_calls, record.agent_steps = budget.model_attempts, budget.tool_calls, budget.agent_steps
        record.finished_at = timestamp()
        await persist(self.store.save_run, record)
        return RunResult(run=record, executions=executions, model_attempts=attempts, tool_executions=tool_records)
