"""Offline behavior tests of compiled graphs, injected models and public Tools."""

import asyncio
from copy import deepcopy
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import unittest

from agent_harness.errors import AIUnavailable
from agent_harness.observability import record_model_usage, tracing_disabled
from agent_harness.tools import Tool, ToolModel
from agent_harness.workflow import (
    MemoryResultStore, ModelProfileBinding, WorkflowModelBinding, WorkflowPersistenceError,
    WorkflowRuntime, WorkflowToolRegistry, WorkflowValidationError, builtin_tool_registry,
    compile_workflow, load_workflow_app,
)
from agent_harness.workflow.references import resolve_reference
from agent_harness.workflow.specs import NodeReference

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ModelProfileBinding("fixture", "controlled", '{"temperature":0}', "json_schema")
TEXT = {"type": "object", "properties": {"text": {"type": "string", "minLength": 1}}, "required": ["text"]}


class ScriptedClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    async def generate(self, instruction, data, *, schema=None):
        self.calls.append((instruction, deepcopy(data), deepcopy(schema)))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            response = await response(instruction, data, schema)
        return json.dumps(response, ensure_ascii=False) if isinstance(response, dict) else response


def config():
    return {"app_schema_version": "1", "roles": [{"id": "writer", "name": "自定义角色", "model_profile": "model", "prompt": "Process mapped data.", "allowed_tools": []}],
            "schemas": {"input": {"type": "object", "properties": {"message": {"type": "string", "minLength": 1}}, "required": ["message"]}, "output": deepcopy(TEXT)},
            "tools_schema_version": "1", "tool_bindings": [],
            "workflow": {"workflow_schema_version": "1", "entry_node": "s", "nodes": [
                {"id": "s", "name": "开始", "type": "start", "input_schema_id": "input"},
                {"id": "g", "name": "生成", "type": "agent", "role_id": "writer", "task": "Return text.", "operation": "generate",
                 "output_schema_id": "output", "inputs": {"request": {"source": "input", "path": ["message"]}}, "tool_mode": "off"},
                {"id": "e", "name": "结束", "type": "end", "outcome": "success", "result_ref": {"source": "node", "node_id": "g", "path": []}}],
                "edges": [{"id": "sg", "source": "s", "target": "g", "branch": "next"}, {"id": "ge", "source": "g", "target": "e", "branch": "next"}], "revision_regions": []},
            "execution": {"require_approval": False, "max_model_attempts": 8, "max_tool_calls": 8, "timeout_seconds": 3, "tool_timeout_seconds": 1, "protocol_retries": 0}}


def internal_tools(raw, *, enabled=True):
    raw["tool_bindings"] = [{"tool_id": "text_stats", "version": "1", "enabled": enabled}]
    raw["roles"][0]["allowed_tools"] = ["text_stats"]
    raw["workflow"]["nodes"][1]["tool_mode"] = "auto"


def request(tool="text_stats", **args):
    return {"kind": "tool_calls", "calls": [{"tool_id": tool, "arguments": args}]}


def final(text="done"):
    return {"kind": "final", "output": {"text": text}}


def branch_config():
    raw = config()
    raw["schemas"]["input"]["properties"]["route"] = {"type": "string", "enum": ["pass", "revise", "reject"]}
    raw["schemas"]["input"]["required"].append("route")
    raw["roles"] = []
    raw["workflow"]["nodes"] = [raw["workflow"]["nodes"][0],
        {"id": "c", "name": "条件", "type": "condition", "value_ref": {"source": "input", "path": ["route"]}, "operator": "eq", "expected": "pass"},
        *[{"id": key, "name": key, "type": "end", "outcome": "failure" if key == "reject" else "success",
           "result_ref": {"source": "input", "path": ["message"]}} for key in ("pass", "revise", "reject")]]
    raw["workflow"]["edges"] = [{"id": "sc", "source": "s", "target": "c", "branch": "next"},
        *[{"id": "c_" + key, "source": "c", "target": key, "branch": key} for key in ("pass", "revise", "reject")]]
    return raw


class CompilerTests(unittest.TestCase):
    def setUp(self):
        self.registry = builtin_tool_registry()

    def compile(self, raw, profiles=None):
        return compile_workflow(raw, catalog=self.registry.catalog, model_profiles={"model": PROFILE} if profiles is None else profiles)

    def assert_code(self, raw, code):
        with self.assertRaises(WorkflowValidationError) as caught:
            self.compile(raw)
        self.assertIn(code, [i.code for i in caught.exception.issues])

    def test_compiled_plan_is_detached_immutable_and_hashes_bindings(self):
        raw = config()
        plan = self.compile(raw)
        raw["roles"][0]["prompt"] = "changed"
        self.assertNotEqual(plan.semantic_hash, self.compile(raw).semantic_hash)
        detached = plan.config
        detached.roles[0].prompt = "mutated"
        self.assertNotEqual(plan.config.roles[0].prompt, "mutated")
        schema = plan.node_schemas["g"]
        schema.properties.clear()
        self.assertIn("text", plan.node_schemas["g"].properties)
        with self.assertRaises(FrozenInstanceError):
            plan.semantic_hash = "changed"
        profiles = {"model": ModelProfileBinding("fixture", "other", "{}", "json_schema")}
        self.assertNotEqual(plan.semantic_hash, self.compile(config(), profiles).semantic_hash)

    def test_declaration_order_and_layout_do_not_change_semantics(self):
        raw = config()
        first = self.compile(raw)
        raw["workflow"]["nodes"].reverse()
        raw["workflow"]["edges"].reverse()
        self.assertEqual(first.semantic_hash, self.compile(raw).semantic_hash)
        app = json.loads((ROOT / "docs/studio/examples/custom-role.workflow.json").read_text())
        profiles = {"copywriter": PROFILE}
        before = self.compile(app["application"]["config"], profiles)
        app["application"]["editor_layout"]["viewport"]["zoom"] = 2
        self.assertEqual(before.semantic_hash, self.compile(app["application"]["config"], profiles).semantic_hash)

    def test_cycle_missing_branch_bad_entry_and_unreachable(self):
        raw = config()
        raw["workflow"]["edges"][1]["target"] = "g"
        self.assert_code(raw, "ordinary_cycle")
        raw = branch_config()
        raw["workflow"]["edges"].pop()
        self.assert_code(raw, "invalid_branches")
        raw = config()
        raw["workflow"]["entry_node"] = "g"
        self.assert_code(raw, "invalid_entry")
        raw = config()
        raw["workflow"]["nodes"].append({"id": "stray", "name": "stray", "type": "end", "outcome": "success", "result_ref": {"source": "input", "path": []}})
        self.assert_code(raw, "unreachable_node")

    def test_future_self_optional_and_array_index_references(self):
        for ref in ({"source": "node", "node_id": "e", "path": []}, {"source": "node", "node_id": "g", "path": []}):
            raw = config()
            raw["workflow"]["nodes"][1]["inputs"]["request"] = ref
            self.assert_code(raw, "unavailable_reference")
        raw = config()
        raw["schemas"]["input"]["required"] = []
        self.assert_code(raw, "unavailable_reference")
        raw = config()
        raw["schemas"]["input"]["properties"]["values"] = {"type": "array", "items": {"type": "string"}, "maxItems": 3, "minItems": 1}
        raw["schemas"]["input"]["required"].append("values")
        raw["workflow"]["nodes"][1]["inputs"]["request"]["path"] = ["values", 1]
        self.assert_code(raw, "unavailable_reference")

    def test_branch_only_output_cannot_be_used_after_merge(self):
        raw = branch_config()
        agent = config()["workflow"]["nodes"][1]
        raw["roles"] = config()["roles"]
        raw["workflow"]["nodes"].append(agent)
        raw["workflow"]["edges"][1]["target"] = "g"
        raw["workflow"]["edges"].append({"id": "gp", "source": "g", "target": "pass", "branch": "next"})
        raw["workflow"]["edges"][2]["target"] = "pass"
        raw["workflow"]["nodes"] = [n for n in raw["workflow"]["nodes"] if n["id"] != "revise"]
        end = next(n for n in raw["workflow"]["nodes"] if n["id"] == "pass")
        end["result_ref"] = {"source": "node", "node_id": "g", "path": []}
        self.assert_code(raw, "unavailable_reference")

    def test_nested_tool_type_containment(self):
        raw = config()
        raw["schemas"]["input"]["properties"]["minutes"] = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 20}
        raw["schemas"]["input"]["required"].append("minutes")
        raw["workflow"]["nodes"][1] = {"id": "g", "name": "sum", "type": "tool", "tool_id": "sum_minutes", "arguments": {"minutes": {"source": "input", "path": ["minutes"]}}}
        raw["tool_bindings"] = [{"tool_id": "sum_minutes", "version": "1", "enabled": True}]
        self.assert_code(raw, "reference_type_mismatch")

    def test_declared_revision_compiles_but_approval_cannot_be_bypassed(self):
        app = load_workflow_app((ROOT / "docs/studio/examples/learning.workflow.json").read_text(), catalog=self.registry.catalog)
        plan = self.compile(app.application.config, profiles={"default": PROFILE})
        self.assertEqual(plan.compiler_version, "workflow-1.1")
        raw = config()
        raw["execution"]["require_approval"] = True
        self.assert_code(raw, "approval_required")


class RuntimeHarness(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.registry = builtin_tool_registry()
        self.store = MemoryResultStore()
        self.trace = tracing_disabled()
        self.trace.__enter__()

    def tearDown(self):
        self.trace.__exit__(None, None, None)

    async def run_config(self, raw, client=None, inputs=None, registry=None, store=None, profile_name="model"):
        registry = self.registry if registry is None else registry
        profiles = {profile_name: PROFILE}
        plan = compile_workflow(raw, catalog=registry.catalog, model_profiles=profiles)
        bindings = {} if client is None else {profile_name: WorkflowModelBinding(PROFILE, client)}
        return await WorkflowRuntime(model_bindings=bindings, tool_registry=registry, store=self.store if store is None else store).run(
            plan, {"message": "hello"} if inputs is None else inputs)


class RuntimeTests(RuntimeHarness):
    async def test_straight_text_mapping_and_persisted_execution_ids(self):
        async def echo(_, data, schema):
            self.assertIn("text", schema["properties"])
            return {"text": data["inputs"]["request"]}
        result = await self.run_config(config(), ScriptedClient(echo))
        self.assertEqual(result.run.output, {"text": "hello"})
        self.assertEqual((result.run.model_attempts, result.run.agent_steps, result.run.tool_calls), (1, 1, 0))
        self.assertEqual([e.node_id for e in result.executions], ["s", "g", "e"])
        self.assertEqual(result.model_attempts[0].execution_id, result.executions[1].execution_id)
        self.assertIsNone(result.model_attempts[0].usage)
        self.assertEqual(self.store.runs[result.run.run_id].status, "completed")

    async def test_three_outlets_and_rewiring_changes_execution(self):
        raw = branch_config()
        for value in ("pass", "revise", "reject"):
            result = await self.run_config(raw, inputs={"message": "x", "route": value})
            self.assertEqual(result.executions[-1].node_id, value)
            self.assertEqual(result.run.status, "failed" if value == "reject" else "completed")
            if value == "reject":
                self.assertIsNone(result.run.output)
        raw["workflow"]["edges"][1]["target"], raw["workflow"]["edges"][2]["target"] = "revise", "pass"
        result = await self.run_config(raw, inputs={"message": "x", "route": "pass"})
        self.assertEqual(result.executions[-1].node_id, "revise")

    async def test_mapping_change_changes_output(self):
        raw = config()
        raw["schemas"]["input"]["properties"]["other"] = {"type": "string", "minLength": 1}
        raw["schemas"]["input"]["required"].append("other")
        async def echo(_, data, __):
            return {"text": data["inputs"]["request"]}
        first = await self.run_config(raw, ScriptedClient(echo), inputs={"message": "first", "other": "second"})
        raw["workflow"]["nodes"][1]["inputs"]["request"]["path"] = ["other"]
        second = await self.run_config(raw, ScriptedClient(echo), inputs={"message": "first", "other": "second"})
        self.assertNotEqual(first.run.output, second.run.output)

    async def test_custom_role_example_uses_actual_text_stats(self):
        app = load_workflow_app((ROOT / "docs/studio/examples/custom-role.workflow.json").read_text(), catalog=self.registry.catalog)
        result = await self.run_config(app.application.config, ScriptedClient({"text": "中文\n\nabc"}), profile_name="copywriter")
        self.assertEqual(result.tool_executions[0].output, {"characters": 7, "lines": 2})
        self.assertEqual(result.tool_executions[0].owner, "node")

    async def test_tool_node_then_agent_uses_bank_and_actual_sum(self):
        app = load_workflow_app((ROOT / "docs/studio/examples/tool-node.workflow.json").read_text(), catalog=self.registry.catalog)
        async def ask(_, data, __):
            self.assertEqual(len(data["inputs"]["questionBank"]["questions"]), 3)
            return request("sum_minutes", minutes=[5, 8, 2])
        async def answer(_, data, __):
            evidence = data["tool_observations"][0]
            self.assertEqual(evidence["data"], {"total": 15, "count": 3})
            return {"kind": "final", "output": {"topic": "分数", "sections": [{"name": "练习", "minutes": 15, "content": "使用题库练习"}], "total": evidence["data"]["total"]}}
        result = await self.run_config(app.application.config, ScriptedClient(ask, answer), profile_name="default",
                                       inputs={"topic": "分数加减法", "level": "基础", "duration": 15})
        self.assertEqual(result.run.status, "completed")
        self.assertEqual(result.run.output["total"], 15)
        self.assertEqual([r.owner for r in result.tool_executions], ["node", "agent"])
        self.assertEqual((result.run.model_attempts, result.run.tool_calls), (2, 2))

    async def test_internal_only_and_permissions_are_host_bound(self):
        raw = config()
        internal_tools(raw)
        result = await self.run_config(raw, ScriptedClient(request(text="abc"), final()))
        tool = result.tool_executions[0]
        self.assertEqual((tool.owner, tool.role_id, tool.node_id), ("agent", "writer", "g"))
        self.assertEqual(tool.output, {"characters": 3, "lines": 1})
        for payload, expected in ((request(text="abc", agent_id="admin"), "invalid_arguments"),
                                  (request("sum_minutes", minutes=[1]), "permission_denied"),
                                  (request(text=123), "invalid_arguments")):
            result = await self.run_config(raw, ScriptedClient(payload, final()))
            tool = result.tool_executions[0]
            self.assertEqual(tool.error.code, expected)
            self.assertTrue(tool.charged)
            self.assertEqual(tool.role_id, "writer")
            self.assertIsNone(tool.output)

    async def test_disabled_binding_and_empty_grant_filter_model_catalog(self):
        for enabled, grant in ((False, ["text_stats"]), (True, [])):
            raw = config()
            internal_tools(raw, enabled=enabled)
            raw["roles"][0]["allowed_tools"] = grant
            client = ScriptedClient(request(text="abc"), final())
            result = await self.run_config(raw, client)
            self.assertEqual(client.calls[0][1]["tools"], [])
            self.assertEqual(result.tool_executions[0].error.code, "permission_denied")

    async def test_node_off_cannot_submit_tool_protocol(self):
        result = await self.run_config(config(), ScriptedClient(request(text="abc")))
        self.assertEqual(result.run.error.code, "invalid_output_schema")
        self.assertEqual(result.run.tool_calls, 0)

    async def test_bad_json_schema_and_unrequested_retries(self):
        for response in ('```json\n{}\n```', '{"text":"a","text":"b"}', '{"text":NaN}', '{"text":"ok"} trailing', {"text": 5}, [1]):
            client = ScriptedClient(response)
            result = await self.run_config(config(), client)
            self.assertEqual(result.run.status, "failed")
            self.assertIsNone(result.run.output)
            self.assertEqual(len(client.calls), 1)

    async def test_explicit_protocol_repair_shares_budget(self):
        raw = config()
        raw["execution"]["protocol_retries"] = 1
        result = await self.run_config(raw, ScriptedClient("bad json", {"text": "fixed"}))
        self.assertEqual(result.run.status, "completed")
        self.assertEqual([a.status for a in result.model_attempts], ["failed", "completed"])
        raw["execution"]["max_model_attempts"] = 1
        result = await self.run_config(raw, ScriptedClient("bad json"))
        self.assertEqual(result.run.error.code, "model_budget_exceeded")
        self.assertEqual([a.charged for a in result.model_attempts], [True, False])

    async def test_model_and_tool_budgets_are_independent_and_shared_across_nodes(self):
        raw = config()
        internal_tools(raw)
        raw["execution"]["max_tool_calls"] = 1
        result = await self.run_config(raw, ScriptedClient(request(text="a"), request(text="b")))
        self.assertEqual(result.run.error.code, "tool_budget_exceeded")
        self.assertEqual([r.charged for r in result.tool_executions], [True, False])
        self.assertEqual((result.run.model_attempts, result.run.tool_calls), (2, 1))
        app = load_workflow_app((ROOT / "docs/studio/examples/tool-node.workflow.json").read_text(), catalog=self.registry.catalog)
        app.application.config.execution.max_tool_calls = 1
        result = await self.run_config(app.application.config, ScriptedClient(request("sum_minutes", minutes=[1])), profile_name="default",
                                       inputs={"topic": "分数", "level": "基础", "duration": 15})
        self.assertEqual([r.owner for r in result.tool_executions], ["node", "agent"])
        self.assertEqual([r.charged for r in result.tool_executions], [True, False])
        self.assertEqual(result.run.error.code, "tool_budget_exceeded")

    async def test_each_exhausted_request_in_one_batch_is_recorded(self):
        raw = config()
        internal_tools(raw)
        raw["execution"]["max_tool_calls"] = 1
        batch = {"kind": "tool_calls", "calls": [request(text=str(i))["calls"][0] for i in range(3)]}
        result = await self.run_config(raw, ScriptedClient(batch))
        self.assertEqual([call.charged for call in result.tool_executions], [True, False, False])
        self.assertEqual([call.status for call in result.tool_executions], ["completed", "rejected", "rejected"])
        self.assertEqual(len(self.store.tool_executions), 3)

    async def test_projection_executes_actual_sum_without_model(self):
        raw = config()
        raw["schemas"]["input"] = {"type": "object", "properties": {"sections": {"type": "array", "minItems": 1, "maxItems": 20,
            "items": {"type": "object", "properties": {"minutes": {"type": "integer", "minimum": 0, "maximum": 300}}, "required": ["minutes"]}}}, "required": ["sections"]}
        raw["workflow"]["nodes"][1] = {"id": "g", "name": "sum", "type": "tool", "tool_id": "sum_minutes", "arguments": {
            "minutes": {"source": "input", "path": ["sections"], "projection": {"kind": "array_field", "path": ["minutes"]}}}}
        raw["tool_bindings"] = [{"tool_id": "sum_minutes", "version": "1", "enabled": True}]
        result = await self.run_config(raw, inputs={"sections": [{"minutes": 5}, {"minutes": 8}, {"minutes": 2}]})
        self.assertEqual(result.run.output, {"total": 15, "count": 3})
        self.assertEqual(result.run.model_attempts, 0)

    async def test_input_validation_and_condition_output_references(self):
        for inputs in ({}, {"message": 1}, {"message": "x", "hidden": True}, {"message": float("nan")}):
            result = await self.run_config(config(), ScriptedClient(), inputs=inputs)
            self.assertEqual(result.run.status, "failed")
            self.assertEqual(result.run.model_attempts, 0)
        raw = branch_config()
        raw["workflow"]["nodes"][2]["result_ref"] = {"source": "node", "node_id": "c", "path": ["branch"]}
        result = await self.run_config(raw, inputs={"message": "x", "route": "pass"})
        self.assertEqual(result.run.output, "pass")

    async def test_bound_but_ungranted_tool_is_denied_and_charged(self):
        raw = config()
        internal_tools(raw)
        raw["tool_bindings"].append({"tool_id": "sum_minutes", "version": "1", "enabled": True})
        result = await self.run_config(raw, ScriptedClient(request("sum_minutes", minutes=[1]), final()))
        call = result.tool_executions[0]
        self.assertEqual((call.version, call.error.code, call.charged), ("1", "permission_denied", True))

    async def test_context_deadline_provider_failure_and_usage(self):
        raw = config()
        raw["roles"][0]["max_context_chars"] = 10
        client = ScriptedClient()
        result = await self.run_config(raw, client)
        self.assertEqual(result.run.error.code, "context_budget_exceeded")
        self.assertEqual(len(client.calls), 0)
        async def slow(*_):
            try:
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                return {"text": "ignored cancellation"}
            return {"text": "late"}
        raw = config()
        raw["execution"]["timeout_seconds"] = 1
        result = await self.run_config(raw, ScriptedClient(slow))
        self.assertEqual(result.run.error.code, "deadline_exceeded")
        result = await self.run_config(config(), ScriptedClient(AIUnavailable("private")))
        self.assertEqual(result.run.error.code, "model_unavailable")
        self.assertNotIn("private", result.model_dump_json())
        async def measured(*_):
            record_model_usage(input_tokens=4, output_tokens=2, total_tokens=6)
            return {"text": "measured"}
        result = await self.run_config(config(), ScriptedClient(measured))
        self.assertEqual(result.model_attempts[0].usage["total_tokens"], 6)

    async def test_unavailable_or_changed_binding_fails_before_model_call(self):
        result = await self.run_config(config())
        self.assertEqual(result.run.error.code, "model_binding_mismatch")
        self.assertEqual(result.run.model_attempts, 0)
        from agent_harness.conversation.execution.deepseek_actions import StrictDeepSeekActionClient
        result = await self.run_config(config(), StrictDeepSeekActionClient(None, None))
        self.assertEqual(result.run.error.code, "unsupported_model_client")
        self.assertEqual(result.run.model_attempts, 0)

    async def test_expired_persistence_reservation_does_not_start_model(self):
        class SlowReservation(MemoryResultStore):
            async def save_model_attempt(self, record):
                if record.status == "reserved":
                    await asyncio.sleep(1.1)
                await super().save_model_attempt(record)
        raw = config()
        raw["execution"]["timeout_seconds"] = 1
        client = ScriptedClient({"text": "late"})
        result = await self.run_config(raw, client, store=SlowReservation())
        self.assertEqual(result.run.error.code, "deadline_exceeded")
        self.assertEqual(len(client.calls), 0)
        self.assertTrue(result.model_attempts[0].charged)

    async def test_client_payload_mutation_cannot_change_input_snapshot(self):
        raw = config()
        raw["workflow"]["nodes"][2]["result_ref"] = {"source": "input", "path": ["message"]}
        async def mutating(_, data, schema):
            data["inputs"]["request"] = "forged"
            schema["properties"]["text"]["type"] = "integer"
            return {"text": "ok"}
        result = await self.run_config(raw, ScriptedClient(mutating))
        self.assertEqual(result.run.output, "hello")
        self.assertEqual(result.executions[1].inputs, {"request": "hello"})

    async def test_result_store_failure_never_returns_completed(self):
        class BrokenStore(MemoryResultStore):
            async def save_run(self, record):
                if record.status == "completed":
                    raise OSError("database unavailable")
                await super().save_run(record)
        with self.assertRaises(WorkflowPersistenceError):
            await self.run_config(config(), ScriptedClient({"text": "ok"}), store=BrokenStore())
        class RejectReservation(MemoryResultStore):
            async def save_model_attempt(self, record):
                raise OSError("reservation failed")
        client = ScriptedClient({"text": "ok"})
        with self.assertRaises(WorkflowPersistenceError):
            await self.run_config(config(), client, store=RejectReservation())
        self.assertEqual(len(client.calls), 0)

    async def test_run_isolation_and_concurrent_budget_scope(self):
        async def echo(_, data, __):
            await asyncio.sleep(0)
            return {"text": data["inputs"]["request"]}
        results = await asyncio.gather(*[self.run_config(config(), ScriptedClient(echo), inputs={"message": message}) for message in ("one", "two")])
        self.assertNotEqual(results[0].run.run_id, results[1].run.run_id)
        self.assertEqual([r.run.output["text"] for r in results], ["one", "two"])
        execution = results[0].executions[1]
        with self.assertRaises(WorkflowValidationError):
            resolve_reference(NodeReference(source="node", node_id="g", path=[]), run_id=results[1].run.run_id,
                              inputs={}, executions={"g": execution})

    async def test_cancel_saves_evidence_and_propagates_cancellation(self):
        started = asyncio.Event()
        async def slow(*_):
            started.set()
            await asyncio.Future()
        task = asyncio.create_task(self.run_config(config(), ScriptedClient(slow)))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(next(iter(self.store.runs.values())).status, "cancelled")
        self.assertEqual(next(iter(self.store.model_attempts.values())).status, "cancelled")


class _Params(ToolModel):
    text: str


class _Result(ToolModel):
    text: str


class ToolFailureTests(RuntimeHarness):
    def registry_for(self, handler):
        from agent_harness.workflow import parse_tool_catalog
        schema = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
        catalog = parse_tool_catalog({"catalog_schema_version": "1", "tools": [{"tool_id": "custom", "version": "1", "name": "custom", "description": "read-only test",
            "parameters_schema": schema, "result_schema": schema, "read_only": True, "supported_modes": ["simulate"]}]})
        registry = WorkflowToolRegistry(catalog)
        registry.register(Tool(name="custom", description="test", parameters_model=_Params, result_model=_Result, handler=handler), version="1")
        return registry

    async def test_tool_errors_are_observations_and_not_retried(self):
        for handler, code in ((lambda p: {"text": 1}, "invalid_result"), (lambda p: 1 / 0, "execution_failed")):
            registry = self.registry_for(handler)
            raw = config()
            internal_tools(raw)
            raw["tool_bindings"][0]["tool_id"] = "custom"
            raw["roles"][0]["allowed_tools"] = ["custom"]
            client = ScriptedClient(request("custom", text="hello"), final())
            result = await self.run_config(raw, client, registry=registry)
            self.assertEqual(result.tool_executions[0].error.code, code)
            self.assertFalse(client.calls[1][1]["tool_observations"][0]["success"])
            self.assertEqual(result.run.tool_calls, 1)

    async def test_explicit_tool_failure_and_timeout_stop_graph(self):
        async def slow(p):
            try:
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                return {"text": "ignored cancellation"}
            return {"text": "late"}
        for handler, code in ((lambda p: 1 / 0, "execution_failed"), (slow, "tool_timeout")):
            raw = config()
            raw["tool_bindings"] = [{"tool_id": "custom", "version": "1", "enabled": True}]
            raw["workflow"]["nodes"][1] = {"id": "g", "name": "tool", "type": "tool", "tool_id": "custom", "arguments": {"text": {"source": "input", "path": ["message"]}}}
            result = await self.run_config(raw, registry=self.registry_for(handler))
            self.assertEqual(result.run.error.code, code)
            self.assertEqual([e.node_id for e in result.executions], ["s", "g"])
            self.assertIsNone(result.run.output)
            self.assertEqual(result.run.model_attempts, 0)

    async def test_reservation_failure_prevents_tool_side_effect(self):
        calls = []
        def handler(params):
            calls.append(params.text)
            return {"text": params.text}
        class BrokenStore(MemoryResultStore):
            async def save_tool_execution(self, record):
                raise OSError("cannot reserve")
        raw = config()
        raw["tool_bindings"] = [{"tool_id": "custom", "version": "1", "enabled": True}]
        raw["workflow"]["nodes"][1] = {"id": "g", "name": "tool", "type": "tool", "tool_id": "custom", "arguments": {"text": {"source": "input", "path": ["message"]}}}
        with self.assertRaises(WorkflowPersistenceError):
            await self.run_config(raw, registry=self.registry_for(handler), store=BrokenStore())
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
