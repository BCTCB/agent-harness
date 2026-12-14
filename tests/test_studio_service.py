"""Real PostgreSQL 17 + real HTTP checks, opt-in against an independent test DB."""

import asyncio
from copy import deepcopy
import importlib.util
import json
import os
from pathlib import Path
import socket
import unittest
from unittest.mock import patch
from uuid import uuid4

HAS_STUDIO = all(importlib.util.find_spec(name) is not None for name in ("psycopg", "psycopg_pool", "fastapi", "uvicorn"))
DATABASE_URL = os.environ.get("AGENT_HARNESS_STUDIO_TEST_DATABASE_URL")
ROOT = Path(__file__).resolve().parents[1]
if HAS_STUDIO:
    import httpx
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb
    import uvicorn
    from agent_harness.studio.app import create_app
    from agent_harness.studio.errors import StudioStartupError
    from agent_harness.studio.settings import StudioSettings
    from agent_harness.studio.storage import Database, migrate


def application(name="custom-role"):
    data = json.loads((ROOT / f"docs/studio/examples/{name}.workflow.json").read_text())["application"]
    for role in data["config"]["roles"]:
        role["model_profile"] = "default"
    return data


@unittest.skipUnless(HAS_STUDIO, "Install .[studio] for service contracts")
class StudioContractTests(unittest.TestCase):
    def test_formal_web_and_templates_are_installed_same_origin(self):
        from agent_harness.workflow import builtin_tool_registry, parse_config

        async def inspect_resources():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://127.0.0.1") as client:
                index = await client.get("/")
                self.assertEqual(index.status_code, 200)
                self.assertIn('type="module" src="src/app.js"', index.text)
                self.assertNotIn("core.js", index.text)
                for resource in ("/styles.css", "/src/app.js", "/src/api/studio-api.js", "/src/state/store.js", "/src/features/model.js"):
                    response = await client.get(resource)
                    self.assertEqual(response.status_code, 200, resource)
                templates = (await client.get("/api/v1/templates")).json()
                self.assertEqual({item["id"] for item in templates}, {"blank", "custom-role", "tool-node", "learning"})
                registry = builtin_tool_registry()
                for item in templates:
                    parse_config(item["application"]["config"], catalog=registry.catalog)
                learning = next(item for item in templates if item["id"] == "learning")
                self.assertTrue(learning["executable"])
                self.assertEqual(learning["fixture_id"], "learning_revise_v1")
                self.assertEqual(len(learning["application"]["config"]["workflow"]["revision_regions"]), 1)
                self.assertEqual((await client.get("/templates/blank.json")).status_code, 404)
        asyncio.run(inspect_resources())

    def test_openapi_and_original_workflow_schemas_remain_valid(self):
        from agent_harness.workflow.export_schemas import export_schemas
        schema = create_app().openapi()
        self.assertIn("/api/v1/runs", schema["paths"])
        self.assertIn("APIWorkflowSpec", schema["components"]["schemas"])
        export_schemas(ROOT / "schemas", check=True)

    def test_live_fixture_and_unknown_fields_are_rejected(self):
        from agent_harness.studio.contracts import RunCreate
        from pydantic import ValidationError
        data = {"application_id": str(uuid4()), "source": {"kind": "draft", "edit_version": 1}, "inputs": {}}
        for mode, fixture in (("live", "schema_v1"), ("simulate", None)):
            with self.assertRaises(ValidationError):
                RunCreate.model_validate({**data, "mode": mode, "fixture_id": fixture})
        async def malformed_ids():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://127.0.0.1") as client:
                for invalid in (123, None, {"bad": "id"}):
                    body = application()
                    body["config"]["workflow"]["nodes"][0]["id"] = invalid
                    response = await client.post("/api/v1/applications", json=body)
                    self.assertEqual(response.status_code, 422)
                    self.assertTrue(any(issue["field_path"].endswith("/id") for issue in response.json()["issues"]))
        asyncio.run(malformed_ids())

    def test_settings_do_not_print_database_credentials(self):
        settings = StudioSettings("postgresql://user:private-value@localhost/database")
        self.assertNotIn("private-value", repr(settings))

    def test_restored_plan_rejects_changed_hash(self):
        from dataclasses import asdict
        from agent_harness.workflow import builtin_tool_registry, compile_workflow
        from agent_harness.studio.jobs import restored_plan
        from agent_harness.studio.profiles import ModelProfiles
        from agent_harness.studio.errors import StudioError
        from agent_harness.workflow import ModelProfileBinding
        registry = builtin_tool_registry()
        profile = ModelProfileBinding("fixture", "studio-controlled-v1", "{}", "json_schema")
        data = asdict(compile_workflow(application()["config"], catalog=registry.catalog, model_profiles={"default": profile}))
        data["semantic_hash"] = "0" * 64
        with self.assertRaises(StudioError):
            restored_plan(data)


class StudioHTTPHarness:
    async def asyncSetUp(self):
        self.settings = StudioSettings(DATABASE_URL)
        await migrate(DATABASE_URL)
        self.app = None
        await self.start_server()

    async def start_server(self, registry=None, profile_factory=None):
        options = {} if profile_factory is None else {"model_profiles_factory": profile_factory}
        self.app = create_app(self.settings, tool_registry=registry, **options)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(32)
        sock.setblocking(False)
        port = sock.getsockname()[1]
        self.server = uvicorn.Server(uvicorn.Config(self.app, log_level="error", access_log=False, lifespan="on"))
        self.server_task = asyncio.create_task(self.server.serve(sockets=[sock]))
        for _ in range(200):
            if self.server.started:
                break
            if self.server_task.done():
                await self.server_task
                self.fail("HTTP service did not start")
            await asyncio.sleep(0.01)
        else:
            self.fail("HTTP startup deadline exceeded")
        self.client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10, trust_env=False)

    async def stop_server(self):
        await self.client.aclose()
        self.server.should_exit = True
        await asyncio.wait_for(self.server_task, 8)

    async def asyncTearDown(self):
        if not self.server_task.done():
            await self.stop_server()

    async def sql(self, query, params=()):
        async with await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True, row_factory=dict_row) as conn:
            cursor = await conn.execute(query, params)
            return await cursor.fetchall() if cursor.description is not None else []

    async def create(self, name="custom-role"):
        source = application(name)
        response = await self.client.post("/api/v1/applications", json=source)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"], source

    async def submit(self, app_id, *, source=None, fixture="schema_v1", inputs=None, key=None):
        response = await self.client.post("/api/v1/runs", headers={"Idempotency-Key": str(uuid4()) if key is None else key}, json={
            "application_id": app_id, "source": {"kind": "draft", "edit_version": 1} if source is None else source,
            "mode": "simulate", "fixture_id": fixture, "inputs": {"message": "真实 HTTP 输入"} if inputs is None else inputs})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    async def finished(self, run_id):
        for _ in range(200):
            response = await self.client.get("/api/v1/runs/" + run_id)
            self.assertEqual(response.status_code, 200, response.text)
            if response.json()["status"] not in {"accepted", "running"}:
                return response.json()
            await asyncio.sleep(0.01)
        self.fail("Run did not reach terminal state")

@unittest.skipUnless(HAS_STUDIO and DATABASE_URL, "Set AGENT_HARNESS_STUDIO_TEST_DATABASE_URL to an independent PostgreSQL 17 database")
class StudioPostgresHTTPTests(StudioHTTPHarness, unittest.IsolatedAsyncioTestCase):
    async def test_application_metadata_and_server_list_summaries(self):
        app_id, source = await self.create()
        base = "/api/v1/applications/" + app_id
        draft = (await self.client.get(base + "/draft")).json()
        metadata = {"name": "P3 重命名", "description": "用于正式应用卡片"}
        renamed = await self.client.patch(base, json=metadata)
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual(renamed.json()["name"], metadata["name"])
        self.assertEqual((await self.client.get(base + "/draft")).json(), draft)
        revision = (await self.client.post(base + "/revisions", json={"edit_version": 1, "notes": "P3"})).json()
        run = await self.submit(app_id)
        await self.finished(run["run_id"])
        listed = (await self.client.get("/api/v1/applications")).json()
        row = next(item for item in listed if item["id"] == app_id)
        self.assertEqual(row["node_count"], len(source["config"]["workflow"]["nodes"]))
        self.assertEqual(row["run_count"], 1)
        self.assertEqual(row["current_version"], revision["version"])
        self.assertEqual((await self.client.patch(base, json={"name": "", "description": ""})).status_code, 422)
        self.assertEqual((await self.client.patch(base, json={**metadata, "credentials": "forbidden"})).status_code, 422)
        self.assertEqual((await self.client.delete(base)).status_code, 204)
        self.assertEqual((await self.client.patch(base, json=metadata)).status_code, 404)

    async def test_p4_all_four_review_paths_persist_exact_approval_and_survive_restart(self):
        app_id, _ = await self.create("learning")
        base = "/api/v1/applications/" + app_id
        version = (await self.client.post(base + "/revisions", json={"edit_version": 1})).json()
        inputs = {"topic": "分数加减法", "level": "初学", "duration": 15}
        for scenario, status in (("pass", "completed"), ("revise", "completed"), ("exhaust", "failed"), ("reject", "failed")):
            run = await self.submit(app_id, source={"kind": "revision", "revision_id": version["id"]}, fixture="learning_" + scenario + "_v1", inputs=inputs)
            final = await self.finished(run["run_id"])
            self.assertEqual(final["status"], status, final)
            route = "/api/v1/runs/" + run["run_id"]
            evidence = {kind: (await self.client.get(route + "/" + kind)).json() for kind in ("candidates", "checks", "reviews", "approvals")}
            self.assertTrue(evidence["candidates"])
            if scenario == "revise":
                self.assertEqual([c["data"]["total"] for c in evidence["candidates"]], [18, 15])
                self.assertEqual([c["status"] for c in evidence["checks"]], ["failed", "passed"])
                self.assertIsNone(evidence["reviews"][0]["attempt_id"])
                self.assertEqual((final["model_attempts"], final["tool_calls"], final["agent_steps"]), (6, 4, 5))
            if status == "completed":
                approval = evidence["approvals"][0]
                self.assertEqual(final["approval_id"], approval["approval_id"])
                self.assertEqual(approval["snapshot_id"], version["id"])
                self.assertEqual(approval["candidate_id"], evidence["candidates"][-1]["candidate_id"])
                self.assertEqual(final["output"], evidence["candidates"][-1]["data"])
                with self.assertRaises(psycopg.IntegrityError):
                    await self.sql("UPDATE studio.approvals SET payload=payload WHERE approval_id=%s", (approval["approval_id"],))
            else:
                self.assertIsNone(final["output"])
                self.assertIsNone(final["approval_id"])
                self.assertFalse(evidence["approvals"])
        await self.stop_server()
        await self.start_server()
        self.assertEqual((await self.client.get(route)).json(), final)
        for kind, records in evidence.items():
            self.assertEqual((await self.client.get(route + "/" + kind)).json(), records)

    async def test_p4_storage_rechecks_approval_at_terminal_commit(self):
        from agent_harness.studio.result_store import PostgresResultStore
        original = PostgresResultStore.save_run
        for corruption in ("approval", "end_source"):
            async def wrong_source(store, record):
                if record.status == "completed":
                    if corruption == "approval":
                        record.approval_id = str(uuid4())
                    else:
                        async with store.db.transaction() as conn:
                            await conn.execute("UPDATE studio.node_executions SET payload=jsonb_set(payload,'{node_id}',%s) WHERE run_id=%s AND node_type='end' AND status='completed'", (Jsonb("failure"), record.run_id))
                return await original(store, record)
            app_id, _ = await self.create("learning")
            with patch.object(PostgresResultStore, "save_run", wrong_source):
                accepted = await self.submit(app_id, fixture="learning_pass_v1", inputs={"topic": "分数", "level": "初学", "duration": 15})
                final = await self.finished(accepted["run_id"])
            self.assertEqual(final["status"], "failed")
            self.assertEqual(final["error"]["code"], "execution_persistence_failed")
            self.assertIsNone(final["output"])
            self.assertIsNone(final["approval_id"])
            self.assertEqual(final["agent_steps"], 3)
            self.assertEqual(len((await self.client.get("/api/v1/runs/" + final["run_id"] + "/approvals")).json()), 1)

    async def test_p4_approval_insert_failure_preserves_evidence_without_success(self):
        await self.sql("CREATE FUNCTION studio.test_deny_approval() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'controlled approval failure'; END; $$")
        await self.sql("CREATE TRIGGER test_deny_approval BEFORE INSERT ON studio.approvals FOR EACH ROW EXECUTE FUNCTION studio.test_deny_approval()")
        try:
            app_id, _ = await self.create("learning")
            accepted = await self.submit(app_id, fixture="learning_pass_v1", inputs={"topic": "分数", "level": "初学", "duration": 15})
            final = await self.finished(accepted["run_id"])
            self.assertEqual(final["status"], "failed")
            self.assertIsNone(final["output"])
            self.assertEqual((final["agent_steps"], final["model_attempts"], final["tool_calls"]), (3, 4, 2))
            base = "/api/v1/runs/" + final["run_id"]
            self.assertEqual(len((await self.client.get(base + "/reviews")).json()), 1)
            self.assertEqual((await self.client.get(base + "/approvals")).json(), [])
        finally:
            await self.sql("DROP TRIGGER test_deny_approval ON studio.approvals")
            await self.sql("DROP FUNCTION studio.test_deny_approval()")

    async def test_http_versions_draft_and_layout_concurrency(self):
        app_id, source = await self.create()
        base = "/api/v1/applications/" + app_id
        revision = await self.client.post(base + "/revisions", json={"edit_version": 1, "notes": "原始版本"})
        self.assertEqual(revision.status_code, 201, revision.text)
        frozen = revision.json()
        config = deepcopy(source["config"])
        config["roles"][0]["prompt"] = "修改后的提示词"
        saved = await self.client.put(base + "/draft", json={"edit_version": 1, "config": config})
        self.assertEqual(saved.json()["edit_version"], 2)
        conflict = await self.client.put(base + "/draft", json={"edit_version": 1, "config": config})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["error"]["code"], "edit_conflict")
        old = await self.client.get(base + "/revisions/" + frozen["id"])
        self.assertEqual(old.json()["config"], frozen["config"])
        layout = deepcopy(source["editor_layout"])
        layout["viewport"]["x"] = 200
        self.assertEqual((await self.client.put(base + "/layout", json={"edit_version": 1, "editor_layout": layout})).status_code, 200)
        self.assertEqual((await self.client.get(base + "/draft")).json()["edit_version"], 2)
        self.assertEqual((await self.client.put(base + "/layout", json={"edit_version": 1, "editor_layout": layout})).status_code, 409)
        copied = await self.client.post(base + "/copy", json={"name": "复制应用"})
        self.assertEqual(copied.status_code, 201)
        self.assertEqual((await self.client.get("/api/v1/applications/" + copied.json()["id"] + "/revisions")).json(), [])
        await self.client.put(base + "/current-revision", json={"revision_id": frozen["id"]})
        self.assertEqual((await self.client.post(base + "/draft/restore", json={"revision_id": frozen["id"], "edit_version": 1})).status_code, 409)
        restored = await self.client.post(base + "/draft/restore", json={"revision_id": frozen["id"], "edit_version": 2})
        self.assertEqual(restored.json()["config"], frozen["config"])
        self.assertEqual(restored.json()["edit_version"], 3)

    async def test_http_p1_runtime_and_both_real_tool_sources(self):
        app_id, _ = await self.create("tool-node")
        tools = (await self.client.get("/api/v1/tools")).json()["tools"]
        self.assertEqual(next(t for t in tools if t["tool_id"] == "question_bank")["supported_modes"], ["simulate"])
        accepted = await self.submit(app_id, fixture="tools_learning_v1", inputs={"topic": "分数加减法", "level": "基础", "duration": 15})
        run_id = accepted["run_id"]
        run = await self.finished(run_id)
        self.assertEqual(run["status"], "completed", run)
        self.assertEqual(run["output"]["total"], 15)
        self.assertEqual((run["model_attempts"], run["tool_calls"], run["agent_steps"]), (2, 2, 1))
        calls = (await self.client.get(f"/api/v1/runs/{run_id}/tool-executions")).json()
        self.assertEqual([call["owner"] for call in calls], ["node", "agent"])
        self.assertEqual(calls[1]["output"], {"total": 15, "count": 3})
        self.assertEqual(calls[1]["role_id"], "planner")
        self.assertNotEqual(calls[0]["execution_id"], calls[1]["execution_id"])
        events = (await self.client.get(f"/api/v1/runs/{run_id}/events")).json()
        self.assertEqual([e["sequence"] for e in events], list(range(1, len(events) + 1)))
        self.assertEqual(events[-1]["kind"], "run.completed")
        self.assertTrue(all("output" not in e["metadata"] for e in events))
        snapshot = (await self.client.get(f"/api/v1/runs/{run_id}/snapshot")).json()
        self.assertEqual(snapshot["id"], accepted["preview_id"])

    async def test_shared_tool_budget_rejection_is_persisted(self):
        app_id, source = await self.create("tool-node")
        source["config"]["execution"]["max_tool_calls"] = 1
        await self.client.put(f"/api/v1/applications/{app_id}/draft", json={"edit_version": 1, "config": source["config"]})
        accepted = await self.submit(app_id, source={"kind": "draft", "edit_version": 2}, fixture="tools_learning_v1", inputs={"topic": "分数", "level": "基础", "duration": 15})
        run = await self.finished(accepted["run_id"])
        self.assertEqual((run["status"], run["tool_calls"]), ("failed", 1))
        self.assertIsNone(run["output"])
        calls = (await self.client.get(f"/api/v1/runs/{accepted['run_id']}/tool-executions")).json()
        self.assertEqual([call["charged"] for call in calls], [True, False])
        self.assertEqual(calls[1]["error"]["code"], "tool_budget_exceeded")

    async def test_capacity_and_busy_delete_with_real_active_task(self):
        started = asyncio.Event()
        class Blocked:
            async def generate(self, instruction, data, *, schema=None):
                started.set()
                await asyncio.Future()
        app_id, _ = await self.create()
        with patch("agent_harness.studio.jobs.fixture_client", return_value=Blocked()):
            await self.submit(app_id)
            await asyncio.wait_for(started.wait(), 3)
            await self.submit(app_id)
            response = await self.client.post("/api/v1/runs", headers={"Idempotency-Key": str(uuid4())}, json={"application_id": app_id,
                "source": {"kind": "draft", "edit_version": 1}, "mode": "simulate", "fixture_id": "schema_v1", "inputs": {"message": "third"}})
            self.assertEqual(response.status_code, 429)
            self.assertEqual((await self.client.delete(f"/api/v1/applications/{app_id}")).status_code, 409)

    async def test_failed_model_reservation_rolls_back_counter_and_blocks_client(self):
        app_id, _ = await self.create()
        calls = []
        class Spy:
            async def generate(self, instruction, data, *, schema=None):
                calls.append(True)
                return '{"text":"should not be called"}'
        await self.sql("CREATE FUNCTION studio.test_deny_model() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'controlled model reservation failure'; END; $$")
        await self.sql("CREATE TRIGGER test_deny_model BEFORE INSERT ON studio.model_attempts FOR EACH ROW EXECUTE FUNCTION studio.test_deny_model()")
        try:
            with patch("agent_harness.studio.jobs.fixture_client", return_value=Spy()):
                accepted = await self.submit(app_id)
                run = await self.finished(accepted["run_id"])
            self.assertEqual((run["status"], run["model_attempts"]), ("failed", 0))
            self.assertEqual(calls, [])
            events = (await self.client.get(f"/api/v1/runs/{accepted['run_id']}/events")).json()
            self.assertEqual([e["sequence"] for e in events], list(range(1, len(events) + 1)))
            self.assertFalse(any(e["kind"] == "model.reserved" for e in events))
        finally:
            await self.sql("DROP TRIGGER test_deny_model ON studio.model_attempts")
            await self.sql("DROP FUNCTION studio.test_deny_model()")

    async def test_missing_migration_never_creates_tables_on_startup(self):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        info = conninfo_to_dict(DATABASE_URL)
        info["dbname"] = "postgres"
        settings = StudioSettings(make_conninfo(**info))
        database = Database(settings)
        with self.assertRaises(StudioStartupError):
            await database.open()

    async def test_idempotency_survives_draft_changes_and_conflicts(self):
        app_id, source = await self.create()
        key = str(uuid4())
        original = await self.submit(app_id, key=key)
        await self.finished(original["run_id"])
        source["config"]["roles"][0]["prompt"] = "new draft"
        response = await self.client.put(f"/api/v1/applications/{app_id}/draft", json={"edit_version": 1, "config": source["config"]})
        self.assertEqual(response.status_code, 200)
        repeated = await self.submit(app_id, key=key)
        self.assertEqual(original["run_id"], repeated["run_id"])
        response = await self.client.post("/api/v1/runs", headers={"Idempotency-Key": key}, json={"application_id": app_id,
            "source": {"kind": "draft", "edit_version": 1}, "mode": "simulate", "fixture_id": "schema_v1", "inputs": {"message": "changed"}})
        self.assertEqual(response.status_code, 409)
        row = (await self.sql("SELECT count(*) AS n FROM studio.runs WHERE application_id=%s", (app_id,)))[0]
        self.assertEqual(row["n"], 1)
        snapshot = (await self.client.get(f"/api/v1/runs/{original['run_id']}/snapshot")).json()
        self.assertNotEqual(snapshot["config"]["roles"][0]["prompt"], "new draft")

    async def test_parallel_duplicate_requests_produce_one_task(self):
        app_id, _ = await self.create()
        key = str(uuid4())
        first, second = await asyncio.gather(self.submit(app_id, key=key), self.submit(app_id, key=key))
        self.assertEqual(first["run_id"], second["run_id"])
        result = await self.finished(first["run_id"])
        self.assertEqual(result["model_attempts"], 1)
        previews = await self.sql("SELECT count(*) AS n FROM studio.preview_snapshots WHERE application_id=%s", (app_id,))
        self.assertEqual(previews[0]["n"], 1)

    async def test_version_and_completed_records_survive_restart(self):
        app_id, _ = await self.create()
        revision = (await self.client.post(f"/api/v1/applications/{app_id}/revisions", json={"edit_version": 1})).json()
        accepted = await self.submit(app_id, source={"kind": "revision", "revision_id": revision["id"]})
        before = await self.finished(accepted["run_id"])
        self.assertEqual(before["status"], "completed")
        await self.stop_server()
        await self.start_server()
        after = (await self.client.get(f"/api/v1/runs/{accepted['run_id']}")).json()
        self.assertEqual(before, after)
        self.assertEqual((await self.client.get(f"/api/v1/applications/{app_id}/revisions/{revision['id']}")).status_code, 200)

    async def test_real_jsonb_rollback_and_immutable_constraints(self):
        app_id, _ = await self.create()
        revision = (await self.client.post(f"/api/v1/applications/{app_id}/revisions", json={"edit_version": 1})).json()
        with self.assertRaises(psycopg.errors.IntegrityConstraintViolation):
            await self.sql("UPDATE studio.revisions SET notes='tampered' WHERE id=%s", (revision["id"],))
        name = (await self.client.get(f"/api/v1/applications/{app_id}")).json()["name"]
        with self.assertRaises(RuntimeError):
            async with self.app.state.database.transaction() as conn:
                await conn.execute("UPDATE studio.applications SET name='rolled-back' WHERE id=%s", (app_id,))
                raise RuntimeError("force rollback")
        self.assertEqual((await self.client.get(f"/api/v1/applications/{app_id}")).json()["name"], name)
        self.assertIsInstance(revision["config"], dict)
        self.assertEqual(revision["config"]["app_schema_version"], "1")

    async def test_tool_failure_is_persisted_and_no_handler_on_reservation_failure(self):
        from agent_harness.workflow import WorkflowToolRegistry
        from agent_harness.tools import Tool, ToolModel
        from agent_harness.workflow import parse_tool_catalog
        class Params(ToolModel):
            text: str
        class Result(ToolModel):
            text: str
        schema = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
        catalog = parse_tool_catalog({"catalog_schema_version": "1", "tools": [{"tool_id": "failure", "version": "1", "name": "failure", "description": "test handler", "parameters_schema": schema, "result_schema": schema, "read_only": True, "supported_modes": ["simulate"]}]})
        calls = []
        def failure(params):
            calls.append(params.text)
            raise RuntimeError("controlled handler failure")
        registry = WorkflowToolRegistry(catalog)
        registry.register(Tool(name="failure", description="failure", parameters_model=Params, result_model=Result, handler=failure), version="1")
        await self.stop_server()
        await self.start_server(registry)
        source = application()
        cfg = source["config"]
        cfg["tool_bindings"] = [{"tool_id": "failure", "version": "1", "enabled": True}]
        cfg["workflow"]["nodes"] = [cfg["workflow"]["nodes"][0], {"id": "measure", "name": "failure", "type": "tool", "tool_id": "failure", "arguments": {"text": {"source": "input", "path": ["message"]}}}, cfg["workflow"]["nodes"][-1]]
        cfg["workflow"]["nodes"][-1]["result_ref"] = {"source": "node", "node_id": "measure", "path": []}
        cfg["workflow"]["edges"] = [{"id": "a", "source": "begin", "target": "measure", "branch": "next"}, {"id": "b", "source": "measure", "target": "finish", "branch": "next"}]
        response = await self.client.post("/api/v1/applications", json=source)
        self.assertEqual(response.status_code, 201, response.text)
        app_id = response.json()["id"]
        accepted = await self.submit(app_id)
        result = await self.finished(accepted["run_id"])
        self.assertEqual(result["status"], "failed")
        records = (await self.client.get(f"/api/v1/runs/{accepted['run_id']}/tool-executions")).json()
        self.assertEqual(records[0]["error"]["code"], "execution_failed")
        self.assertEqual(len(calls), 1)
        # Force the actual transaction containing a tool reservation to roll back.
        await self.sql("CREATE FUNCTION studio.test_deny_tool() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'controlled reservation failure'; END; $$")
        await self.sql("CREATE TRIGGER test_deny_tool BEFORE INSERT ON studio.tool_executions FOR EACH ROW EXECUTE FUNCTION studio.test_deny_tool()")
        try:
            rejected = await self.submit(app_id)
            failed = await self.finished(rejected["run_id"])
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(failed["tool_calls"], 0)
            self.assertEqual(len(calls), 1)
        finally:
            await self.sql("DROP TRIGGER test_deny_tool ON studio.tool_executions")
            await self.sql("DROP FUNCTION studio.test_deny_tool()")

    async def test_scheduler_lock_prevents_other_instance_recovery(self):
        started = asyncio.Event()
        class Blocked:
            async def generate(self, instruction, data, *, schema=None):
                started.set()
                await asyncio.Future()
        app_id, _ = await self.create()
        with patch("agent_harness.studio.jobs.fixture_client", return_value=Blocked()):
            accepted = await self.submit(app_id)
            await asyncio.wait_for(started.wait(), 3)
            transactions = await self.sql("SELECT count(*) AS n FROM pg_stat_activity WHERE datname=current_database() AND state='idle in transaction'")
            self.assertEqual(transactions[0]["n"], 0)
            other = create_app(self.settings)
            with self.assertRaises(StudioStartupError):
                async with other.router.lifespan_context(other):
                    self.fail("Second scheduler unexpectedly started")
            row = (await self.client.get(f"/api/v1/runs/{accepted['run_id']}")).json()
            self.assertEqual(row["status"], "running")

    async def test_startup_marks_orphans_interrupted_without_replay(self):
        app_id, _ = await self.create()
        accepted = await self.submit(app_id)
        await self.finished(accepted["run_id"])
        # Only the isolated test DB is modified to represent a process crash.
        await self.sql("UPDATE studio.runs SET status='running',output=NULL,finished_at=NULL WHERE run_id=%s", (accepted["run_id"],))
        await self.stop_server()
        await self.start_server()
        row = (await self.client.get(f"/api/v1/runs/{accepted['run_id']}")).json()
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(row["model_attempts"], 1)
        self.assertIsNone(row["output"])

    async def test_lock_connection_loss_stops_admission(self):
        pid = self.app.state.lease.connection.info.backend_pid
        await self.sql("SELECT pg_terminate_backend(%s)", (pid,))
        await asyncio.sleep(0.4)
        response = await self.client.get("/api/v1/health")
        self.assertEqual(response.status_code, 503)
        self.assertFalse(self.app.state.jobs.accepting)

    async def test_migration_checksum_mismatch_and_no_auto_repair(self):
        original = (await self.sql("SELECT checksum FROM studio.schema_migrations WHERE version='001_platform.sql'"))[0]["checksum"]
        await self.sql("UPDATE studio.schema_migrations SET checksum=%s WHERE version='001_platform.sql'", ("0" * 64,))
        try:
            database = Database(self.settings)
            with self.assertRaises(StudioStartupError):
                await database.open()
            with self.assertRaises(StudioStartupError):
                await migrate(DATABASE_URL)
        finally:
            await self.sql("UPDATE studio.schema_migrations SET checksum=%s WHERE version='001_platform.sql'", (original,))

    async def test_http_origin_invalid_input_and_declared_revision(self):
        self.assertEqual((await self.client.get("/api/v1/health", headers={"Origin": "https://untrusted.example"})).status_code, 403)
        app_id, _ = await self.create()
        response = await self.client.post("/api/v1/runs", headers={"Idempotency-Key": str(uuid4())}, json={"application_id": app_id,
            "source": {"kind": "draft", "edit_version": 1}, "mode": "simulate", "fixture_id": "schema_v1", "inputs": {"message": 1}})
        self.assertEqual(response.status_code, 422)
        app_id, _ = await self.create("learning")
        response = await self.client.post(f"/api/v1/applications/{app_id}/validate")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["valid"])
        malformed = application()
        malformed["config"]["workflow"]["nodes"][0]["type"] = "python"
        response = await self.client.post("/api/v1/applications", json=malformed)
        self.assertEqual(response.status_code, 422)
        self.assertTrue(all("Spec" not in issue["field_path"] for issue in response.json()["issues"]))
        self.assertTrue(any(issue["node_id"] == "begin" for issue in response.json()["issues"]))


if __name__ == "__main__":
    unittest.main()
