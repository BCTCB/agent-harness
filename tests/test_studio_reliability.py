"""P5 uses real PostgreSQL connections and HTTP; providers use local transports."""

import asyncio
from copy import deepcopy
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_studio_service as harness

if harness.HAS_STUDIO:
    import httpx
    import psycopg
    from agent_harness.studio.profiles import ModelProfiles
    from agent_harness.studio.settings import StudioSettings
    from agent_harness.studio.result_store import PostgresResultStore
    from agent_harness.workflow import WorkflowRuntime
    from agent_harness.workflow.tools import ToolRunner
    from agent_harness.workflow.models import ToolExecution


@unittest.skipUnless(harness.HAS_STUDIO and harness.DATABASE_URL, "Independent PostgreSQL Studio test database required")
class StudioReliabilityTests(harness.StudioHTTPHarness, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.limits("simulate", 1000, 1000)
        self.observed_http = []

    async def asyncTearDown(self):
        if not self.server_task.done():
            await self.limits("simulate", 1000, 1000)
            await self.limits("live", 0, 0)
        await super().asyncTearDown()

    async def account(self, mode="simulate"):
        response = await self.client.get("/api/v1/budget-accounts")
        self.assertEqual(response.status_code, 200, response.text)
        return next(item for item in response.json() if item["id"] == mode)

    async def limits(self, mode, extra_models, extra_tools):
        account = await self.account(mode)
        response = await self.client.put("/api/v1/budget-accounts/" + mode + "/limit", json={"edit_version": account["edit_version"],
            "model_limit": account["model_used"] + extra_models, "tool_limit": account["tool_used"] + extra_tools,
            "authorization": "explicit-independent-offline-test"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def live_server(self, handler, *, enabled=True):
        await self.stop_server()
        self.settings = StudioSettings(harness.DATABASE_URL, live_enabled=enabled, live_authorization="offline-mock-transport-only" if enabled else "")
        async def observed(request):
            self.observed_http.append(request)
            return await handler(request)
        def factory(db, lease, settings):
            return ModelProfiles(db, lease, settings, http_transport=httpx.MockTransport(observed))
        # These are synthetic test credentials and never leave MockTransport.
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "offline-fake-key", "DEEPSEEK_MODEL": "offline-test-model"}):
            await self.start_server(profile_factory=factory)
        await self.limits("live", 20, 20)

    async def live_app(self, *, retries=0, timeout=30):
        data = harness.application()
        data["config"]["roles"][0]["model_profile"] = "deepseek"
        data["config"]["execution"].update(protocol_retries=retries, timeout_seconds=timeout)
        response = await self.client.post("/api/v1/applications", json=data)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"], data

    async def live_submit(self, app_id, *, key=None):
        return await self.client.post("/api/v1/runs", headers={"Idempotency-Key": key or str(uuid4())}, json={
            "application_id": app_id, "source": {"kind": "draft", "edit_version": 1}, "mode": "live", "inputs": {"message": "offline request"}})

    @staticmethod
    def response(content='{"text":"observed offline output"}', usage=None, status=200):
        body = {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        if usage is not None: body["usage"] = usage
        return httpx.Response(status, json=body)

    async def test_local_live_transport_has_distinct_attempt_http_and_unknown_usage(self):
        async def handler(request): return self.response()
        await self.live_server(handler)
        app_id, _ = await self.live_app()
        before = await self.account("live")
        response = await self.live_submit(app_id)
        self.assertEqual(response.status_code, 202, response.text)
        final = await self.finished(response.json()["run_id"])
        self.assertEqual(final["status"], "completed", final)
        attempts = (await self.client.get("/api/v1/runs/" + final["run_id"] + "/model-attempts")).json()
        records = (await self.client.get("/api/v1/runs/" + final["run_id"] + "/http-requests")).json()
        self.assertEqual(len(self.observed_http), 1)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["attempt_id"], attempts[0]["attempt_id"])
        self.assertIsNone(attempts[0]["usage"])
        self.assertEqual(records[0]["http_status"], 200)
        self.assertNotIn("offline-fake-key", json.dumps(records))
        after = await self.account("live")
        self.assertEqual((after["model_used"] - before["model_used"], after["tool_used"] - before["tool_used"]), (1, 1))

    async def test_cancel_confirms_terminal_and_preserves_unknown_transport_charge(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def handler(request):
            entered.set(); await release.wait(); return self.response()
        await self.live_server(handler)
        app_id, _ = await self.live_app()
        before = await self.account("live")
        response = await self.live_submit(app_id); self.assertEqual(response.status_code, 202, response.text)
        run_id = response.json()["run_id"]; await asyncio.wait_for(entered.wait(), 3)
        response = await self.client.post("/api/v1/runs/" + run_id + "/cancel")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "cancelled")
        self.assertIsNone(response.json()["output"])
        attempt = (await self.client.get("/api/v1/runs/" + run_id + "/model-attempts")).json()[0]
        request = (await self.client.get("/api/v1/runs/" + run_id + "/http-requests")).json()[0]
        self.assertTrue(attempt["charged"]); self.assertTrue(attempt["outcome_unknown"])
        self.assertEqual(request["status"], "unknown")
        self.assertEqual((await self.client.get("/api/v1/runs/" + run_id + "/tool-executions")).json(), [])
        self.assertEqual((await self.account("live"))["model_used"], before["model_used"] + 1)
        again = await self.client.post("/api/v1/runs/" + run_id + "/cancel")
        self.assertEqual(again.json()["status"], "cancelled")
        self.assertEqual(len(self.observed_http), 1)

    async def test_overall_deadline_keeps_http_outcome_unknown_without_refund(self):
        async def handler(request): await asyncio.Event().wait()
        await self.live_server(handler)
        app_id, _ = await self.live_app(timeout=1)
        before = await self.account("live")
        response = await self.live_submit(app_id); self.assertEqual(response.status_code, 202, response.text)
        final = await self.finished(response.json()["run_id"])
        self.assertEqual((final["status"], final["error"]["code"]), ("failed", "deadline_exceeded"))
        self.assertIsNone(final["output"])
        self.assertEqual((await self.account("live"))["model_used"], before["model_used"] + 1)
        request = (await self.client.get("/api/v1/runs/" + final["run_id"] + "/http-requests")).json()[0]
        self.assertEqual(request["status"], "unknown")

    async def test_preflight_rejects_stop_mode_changed_profile_and_no_quota(self):
        async def handler(request): return self.response()
        await self.live_server(handler, enabled=False)
        app_id, _ = await self.live_app()
        response = await self.live_submit(app_id)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "live_not_authorized")
        self.assertFalse(self.observed_http)
        response = await self.client.post("/api/v1/applications/" + app_id + "/revisions", json={"edit_version": 1, "mode": "live"})
        self.assertEqual(response.status_code, 201, response.text)
        revision = response.json()
        response = await self.client.post("/api/v1/runs", headers={"Idempotency-Key": str(uuid4())}, json={"application_id":app_id,"source":{"kind":"revision","revision_id":revision["id"]},"mode":"simulate","fixture_id":"schema_v1","inputs":{"message":"x"}})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "snapshot_mode_mismatch")
        await self.stop_server(); self.settings = StudioSettings(harness.DATABASE_URL)
        await self.start_server()
        response = await self.client.post("/api/v1/applications/" + app_id + "/preflight", json={"source":{"kind":"revision","revision_id":revision["id"]},"mode":"live"})
        self.assertEqual(response.status_code, 422)
        self.assertFalse(self.observed_http)
        normal, _ = await self.create()
        await self.limits("simulate", 0, 20)
        response = await self.client.post("/api/v1/runs", headers={"Idempotency-Key":str(uuid4())},json={"application_id":normal,"source":{"kind":"draft","edit_version":1},"mode":"simulate","fixture_id":"schema_v1","inputs":{"message":"x"}})
        self.assertEqual(response.status_code, 429)

    async def test_protocol_recovery_charges_each_actual_http_request(self):
        async def handler(request):
            return self.response('{"wrong":"schema"}' if len(self.observed_http) == 1 else '{"text":"recovered"}', {"prompt_tokens":7,"completion_tokens":2,"total_tokens":9})
        await self.live_server(handler)
        app_id, _ = await self.live_app(retries=1)
        before = await self.account("live")
        response = await self.live_submit(app_id); final = await self.finished(response.json()["run_id"])
        self.assertEqual(final["status"], "completed", final)
        self.assertEqual(final["model_attempts"], 2)
        self.assertEqual(len(self.observed_http), 2)
        attempts = (await self.client.get("/api/v1/runs/"+final["run_id"]+"/model-attempts")).json()
        self.assertEqual([a["status"] for a in attempts], ["failed","completed"])
        self.assertEqual(attempts[0]["usage"]["total_tokens"], 9)
        self.assertEqual((await self.account("live"))["model_used"], before["model_used"] + 2)

    async def test_sse_disconnect_reconnect_replays_only_committed_metadata(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def handler(request): entered.set(); await release.wait(); return self.response()
        await self.live_server(handler)
        app_id, _ = await self.live_app()
        response = await self.live_submit(app_id); run_id = response.json()["run_id"]
        await asyncio.wait_for(entered.wait(), 3)
        cursor = 0
        async with self.client.stream("GET", "/api/v1/runs/"+run_id+"/events", headers={"Accept":"text/event-stream"}) as stream:
            async for line in stream.aiter_lines():
                if line.startswith("id: "): cursor = int(line[4:]); break
        self.assertGreater(cursor, 0)
        self.assertEqual((await self.client.get("/api/v1/runs/"+run_id)).json()["status"], "running")
        release.set(); final = await self.finished(run_id)
        replay = await self.client.get("/api/v1/runs/"+run_id+"/events",headers={"Accept":"text/event-stream","Last-Event-ID":str(cursor)})
        ids = [int(line[4:]) for line in replay.text.splitlines() if line.startswith("id: ")]
        self.assertTrue(ids);self.assertEqual(ids,sorted(set(ids)));self.assertGreater(min(ids),cursor)
        self.assertIn("event: end",replay.text)
        self.assertNotIn("offline-fake-key",replay.text)
        self.assertEqual(len(self.observed_http),1)
        self.assertEqual(final["status"],"completed")
        future = await self.client.get("/api/v1/runs/"+run_id+"/events?after=999999",headers={"Accept":"text/event-stream"})
        self.assertEqual(future.status_code,409)

    async def test_retry_preserves_frozen_source_and_increases_cumulative_usage(self):
        app_id, source = await self.create()
        before = await self.account()
        original = await self.submit(app_id); await self.finished(original["run_id"])
        source["config"]["roles"][0]["prompt"] = "later unrelated draft"
        changed = await self.client.put("/api/v1/applications/"+app_id+"/draft",json={"config":source["config"],"edit_version":1})
        self.assertEqual(changed.status_code,200)
        key = str(uuid4())
        retry = await self.client.post("/api/v1/runs/"+original["run_id"]+"/retry",headers={"Idempotency-Key":key})
        self.assertEqual(retry.status_code,202,retry.text)
        new = await self.finished(retry.json()["run_id"])
        again = await self.client.post("/api/v1/runs/"+original["run_id"]+"/retry",headers={"Idempotency-Key":key})
        self.assertEqual(again.json()["run_id"],new["run_id"])
        self.assertEqual(new["retry_of"],original["run_id"])
        self.assertEqual(new["preview_id"],original["preview_id"])
        self.assertEqual(new["semantic_hash"],original["semantic_hash"])
        self.assertEqual(new["inputs"],original["inputs"])
        after = await self.account();self.assertEqual(after["model_used"],before["model_used"]+2)
        await self.stop_server();await self.start_server()
        self.assertEqual((await self.account())["model_used"],after["model_used"])
        self.assertEqual((await self.client.get("/api/v1/runs/"+new["run_id"])).json()["status"],"completed")

    async def test_concurrent_cumulative_model_and_tool_reservations_use_distinct_connections(self):
        for kind in ("model","tool"):
            await self.limits("simulate", 1 if kind=="model" else 20, 1 if kind=="tool" else 20)
            gate, both = asyncio.Event(), asyncio.Event(); entered = 0
            target, method = (WorkflowRuntime,"run") if kind=="model" else (ToolRunner,"execute")
            original = getattr(target,method)
            async def paused(instance,*args,**kwargs):
                nonlocal entered
                entered += 1
                if entered==2: both.set()
                await gate.wait()
                return await original(instance,*args,**kwargs)
            first,_=await self.create();second,_=await self.create()
            with patch.object(target,method,paused):
                requests=await asyncio.gather(self.submit(first),self.submit(second))
                await asyncio.wait_for(both.wait(),3)
                async with await psycopg.AsyncConnection.connect(harness.DATABASE_URL) as a, await psycopg.AsyncConnection.connect(harness.DATABASE_URL) as b:
                    self.assertNotEqual(a.info.backend_pid,b.info.backend_pid)
                    await a.execute("SELECT id FROM studio.budget_accounts WHERE id='simulate' FOR UPDATE")
                    gate.set();await asyncio.sleep(.08)
                    await b.execute("SELECT model_used,tool_used FROM studio.budget_accounts WHERE id='simulate'")
                    await a.commit()
                finals=await asyncio.gather(*(self.finished(item["run_id"]) for item in requests))
            self.assertEqual(sorted(item["status"] for item in finals),["completed","failed"])
            failed=next(item for item in finals if item["status"]=="failed")
            self.assertEqual(failed["error"]["code"],"cumulative_"+kind+"_budget_exceeded")
            endpoint="model-attempts" if kind=="model" else "tool-executions"
            records=(await self.client.get("/api/v1/runs/"+failed["run_id"]+"/"+endpoint)).json()
            self.assertEqual(records[-1]["status"],"rejected");self.assertFalse(records[-1]["charged"])
            self.assertEqual(failed["model_attempts"] if kind=="model" else failed["tool_calls"],0)
            await self.limits("simulate",1000,1000)

    async def test_cancel_completion_race_returns_one_confirmed_terminal(self):
        app_id,_=await self.create();before,release=asyncio.Event(),asyncio.Event()
        original=PostgresResultStore.save_run
        async def paused(store,record):
            if record.status=="completed":before.set();await release.wait()
            return await original(store,record)
        with patch.object(PostgresResultStore,"save_run",paused):
            accepted=await self.submit(app_id);run_id=accepted["run_id"];await asyncio.wait_for(before.wait(),3)
            async with await psycopg.AsyncConnection.connect(harness.DATABASE_URL) as connection:
                await connection.execute("SELECT run_id FROM studio.runs WHERE run_id=%s FOR UPDATE",(run_id,))
                cancel=asyncio.create_task(self.client.post("/api/v1/runs/"+run_id+"/cancel"));release.set()
                await asyncio.sleep(.05);await connection.commit()
            response=await cancel;final=await self.finished(run_id)
        self.assertEqual(response.json()["status"],final["status"])
        self.assertIn(final["status"],{"completed","cancelled"})
        if final["status"]=="cancelled":self.assertIsNone(final["output"])
        events=(await self.client.get("/api/v1/runs/"+run_id+"/events")).json()
        terminal=[item for item in events if item["kind"] in {"run.completed","run.cancelled"}]
        self.assertEqual(len(terminal),1)

    async def test_budget_changes_are_versioned_and_never_reset_usage(self):
        app_id,_=await self.create();r=await self.submit(app_id);await self.finished(r["run_id"])
        account=await self.account()
        response=await self.client.put("/api/v1/budget-accounts/simulate/limit",json={"edit_version":account["edit_version"],"model_limit":account["model_used"]-1,"tool_limit":account["tool_limit"],"authorization":"explicit-test"})
        self.assertEqual(response.status_code,409)
        await self.limits("simulate",10,10)
        stale=await self.client.put("/api/v1/budget-accounts/simulate/limit",json={"edit_version":account["edit_version"],"model_limit":account["model_limit"],"tool_limit":account["tool_limit"],"authorization":"stale-test"})
        self.assertEqual(stale.status_code,409)
        self.assertEqual((await self.account())["model_used"],account["model_used"])
        changes=(await self.client.get("/api/v1/budget-accounts/simulate/changes")).json()
        self.assertTrue(changes);self.assertIn("authorization_ref",changes[-1])

    async def test_tool_timeout_cancel_and_lease_loss_never_replay_or_refund(self):
        from agent_harness.tools import Tool
        original = Tool.execute
        for scenario in ("timeout", "cancel", "lease"):
            entered = asyncio.Event(); calls = []
            async def blocked(tool, arguments):
                if tool.name == "text_stats":
                    calls.append(deepcopy(arguments)); entered.set(); await asyncio.Future()
                return await original(tool, arguments)
            app_id, data = await self.create()
            data["config"]["execution"]["tool_timeout_seconds"] = 1
            updated = await self.client.put("/api/v1/applications/"+app_id+"/draft",json={"config":data["config"],"edit_version":1})
            self.assertEqual(updated.status_code,200)
            before = await self.account()
            with patch.object(Tool,"execute",blocked):
                accepted = await self.submit(app_id,source={"kind":"draft","edit_version":2})
                await asyncio.wait_for(entered.wait(),3)
                if scenario == "cancel":
                    cancelled = await self.client.post("/api/v1/runs/"+accepted["run_id"]+"/cancel")
                    self.assertEqual(cancelled.json()["status"],"cancelled")
                elif scenario == "lease":
                    await self.sql("SELECT pg_terminate_backend(%s)",(self.app.state.lease.connection.info.backend_pid,))
                    await asyncio.sleep(.4)
                    self.assertFalse(self.app.state.jobs.accepting)
                    # This host must not silently reacquire ownership.
                    denied = await self.client.post("/api/v1/runs/"+accepted["run_id"]+"/retry",headers={"Idempotency-Key":str(uuid4())})
                    self.assertEqual(denied.status_code,503)
                    await self.stop_server(); await self.start_server()
                final = await self.finished(accepted["run_id"])
                self.assertEqual(final["status"],{"timeout":"failed","cancel":"cancelled","lease":"interrupted"}[scenario],final)
                records = (await self.client.get("/api/v1/runs/"+accepted["run_id"]+"/tool-executions")).json()
                self.assertEqual(len(records),1); ToolExecution.model_validate(records[0]); self.assertTrue(records[0]["charged"]); self.assertTrue(records[0]["outcome_unknown"])
                self.assertEqual(len(calls),1)
                after = await self.account()
                self.assertEqual(after["tool_used"],before["tool_used"]+1)
                if scenario != "lease":
                    await self.stop_server();await self.start_server()
                self.assertEqual((await self.account())["tool_used"],after["tool_used"])
                self.assertEqual(len(calls),1)

    async def test_transport_failure_or_http_error_is_charged_without_hidden_retry(self):
        for scenario in ("disconnect","http_error","invalid_json"):
            async def handler(request):
                if scenario == "disconnect": raise httpx.ReadError("controlled offline disconnect",request=request)
                if scenario == "http_error": return httpx.Response(503,json={"error":{"message":"offline failure"}})
                return self.response("controlled invalid JSON")
            await self.live_server(handler)
            app_id,_ = await self.live_app()
            before = await self.account("live"); observed = len(self.observed_http)
            accepted = await self.live_submit(app_id); self.assertEqual(accepted.status_code,202,accepted.text)
            final = await self.finished(accepted.json()["run_id"])
            self.assertEqual(final["status"],"failed",final)
            self.assertEqual(final["model_attempts"],1); self.assertEqual(len(self.observed_http),observed+1)
            self.assertEqual((await self.account("live"))["model_used"],before["model_used"]+1)
            record = (await self.client.get("/api/v1/runs/"+final["run_id"]+"/http-requests")).json()[0]
            self.assertEqual(record["status"],"unknown" if scenario == "disconnect" else "completed")
            attempt = (await self.client.get("/api/v1/runs/"+final["run_id"]+"/model-attempts")).json()[0]
            self.assertIsNone(attempt["usage"])

    async def test_live_reservation_failure_rolls_back_both_ledgers_before_http(self):
        async def handler(request): return self.response()
        await self.live_server(handler)
        app_id,_ = await self.live_app();before = await self.account("live")
        await self.sql("CREATE FUNCTION studio.test_deny_p5() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'controlled reservation failure'; END; $$")
        await self.sql("CREATE TRIGGER test_deny_p5 BEFORE INSERT ON studio.model_attempts FOR EACH ROW EXECUTE FUNCTION studio.test_deny_p5()")
        try:
            accepted = await self.live_submit(app_id);self.assertEqual(accepted.status_code,202,accepted.text)
            final = await self.finished(accepted.json()["run_id"])
            self.assertEqual(final["status"],"failed");self.assertEqual(final["model_attempts"],0)
            self.assertFalse(self.observed_http)
            self.assertEqual((await self.account("live"))["model_used"],before["model_used"])
            self.assertEqual((await self.client.get("/api/v1/runs/"+final["run_id"]+"/http-requests")).json(),[])
        finally:
            await self.sql("DROP TRIGGER test_deny_p5 ON studio.model_attempts")
            await self.sql("DROP FUNCTION studio.test_deny_p5()")

    async def test_incompatible_client_and_tool_mode_fail_preflight_without_http(self):
        from agent_harness.workflow import ModelProfileBinding
        async def handler(request): return self.response()
        await self.live_server(handler)
        app_id,_=await self.live_app()
        endpoint="/api/v1/applications/"+app_id+"/preflight"
        payload={"source":{"kind":"draft","edit_version":1},"mode":"live"}
        client=self.app.state.profiles.live_clients.pop("deepseek")
        denied=await self.client.post(endpoint,json=payload)
        self.assertEqual(denied.status_code,422,denied.text)
        self.assertEqual(denied.json()["error"]["code"],"unsupported_model_client")
        self.app.state.profiles.live_clients["deepseek"]=client
        saved=await self.client.post("/api/v1/applications/"+app_id+"/revisions",json={"edit_version":1,"mode":"live"})
        self.assertEqual(saved.status_code,201,saved.text)
        profile=self.app.state.profiles.live["deepseek"]
        self.app.state.profiles.live["deepseek"]=ModelProfileBinding("deepseek","changed-offline-model",profile.parameters_json,profile.output_capability)
        denied=await self.client.post(endpoint,json={"source":{"kind":"revision","revision_id":saved.json()["id"]},"mode":"live"})
        self.assertEqual(denied.status_code,409,denied.text)
        self.assertEqual(denied.json()["error"]["code"],"model_binding_mismatch")
        self.app.state.profiles.live["deepseek"]=profile
        data=harness.application("tool-node")
        for role in data["config"]["roles"]: role["model_profile"]="deepseek"
        created=await self.client.post("/api/v1/applications",json=data);self.assertEqual(created.status_code,201,created.text)
        denied=await self.client.post("/api/v1/applications/"+created.json()["id"]+"/preflight",json=payload)
        self.assertEqual(denied.status_code,422,denied.text)
        self.assertFalse(self.observed_http)

    async def test_retry_learning_snapshot_keeps_exact_approval_source(self):
        data=harness.application("learning")
        created=await self.client.post("/api/v1/applications",json=data);self.assertEqual(created.status_code,201,created.text)
        accepted=await self.client.post("/api/v1/runs",headers={"Idempotency-Key":str(uuid4())},json={"application_id":created.json()["id"],"source":{"kind":"draft","edit_version":1},"mode":"simulate","fixture_id":"learning_revise_v1","inputs":{"topic":"分数","level":"小学","duration":15}})
        self.assertEqual(accepted.status_code,202,accepted.text)
        original=await self.finished(accepted.json()["run_id"]);self.assertEqual(original["status"],"completed",original)
        retry=await self.client.post("/api/v1/runs/"+original["run_id"]+"/retry",headers={"Idempotency-Key":str(uuid4())})
        self.assertEqual(retry.status_code,202,retry.text)
        final=await self.finished(retry.json()["run_id"]);self.assertEqual(final["status"],"completed",final)
        approval=(await self.client.get("/api/v1/runs/"+final["run_id"]+"/approvals")).json()[0]
        self.assertEqual(approval["snapshot_id"],original["preview_id"])
        self.assertEqual(final["model_attempts"],6);self.assertEqual(final["tool_calls"],4)

    async def test_blank_needs_no_model_quota(self):
        await self.limits("simulate",0,0)
        templates=(await self.client.get("/api/v1/templates")).json()
        data=next(item["application"] for item in templates if item["id"]=="blank")
        created=await self.client.post("/api/v1/applications",json=data);self.assertEqual(created.status_code,201,created.text)
        accepted=await self.client.post("/api/v1/runs",headers={"Idempotency-Key":str(uuid4())},json={"application_id":created.json()["id"],"source":{"kind":"draft","edit_version":1},"mode":"simulate","fixture_id":"schema_v1","inputs":{"message":"no model needed"}})
        self.assertEqual(accepted.status_code,202,accepted.text)
        final=await self.finished(accepted.json()["run_id"])
        self.assertEqual(final["status"],"completed",final);self.assertEqual(final["model_attempts"],0)

    async def test_database_admission_serializes_independent_duplicate_connections(self):
        app_id,_=await self.create();key=str(uuid4())
        body={"application_id":app_id,"source":{"kind":"draft","edit_version":1},"mode":"simulate","fixture_id":"schema_v1","inputs":{"message":"same frozen request"}}
        async with await psycopg.AsyncConnection.connect(harness.DATABASE_URL) as blocker, await psycopg.AsyncConnection.connect(harness.DATABASE_URL) as observer:
            self.assertNotEqual(blocker.info.backend_pid,observer.info.backend_pid)
            await blocker.execute("SELECT id FROM studio.admission_state WHERE id=1 FOR UPDATE")
            first=asyncio.create_task(self.client.post('/api/v1/runs',headers={'Idempotency-Key':key},json=body))
            second=asyncio.create_task(self.client.post('/api/v1/runs',headers={'Idempotency-Key':key},json=body))
            waiting=[]
            for _ in range(60):
                waiting=await (await observer.execute("SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND cardinality(pg_blocking_pids(pid))>0")).fetchall()
                await observer.commit()
                if len(waiting)>=2:break
                await asyncio.sleep(.01)
            self.assertGreaterEqual(len(waiting),2,"Two separate server connections must actually wait on database admission")
            await blocker.commit()
            a,b=await asyncio.gather(first,second)
        self.assertEqual((a.status_code,b.status_code),(202,202))
        self.assertEqual(a.json()['run_id'],b.json()['run_id'])
        final=await self.finished(a.json()['run_id']);self.assertEqual(final['model_attempts'],1)
        # A response-lost resend after terminal must return the same run, not replay it.
        resend=await self.client.post('/api/v1/runs',headers={'Idempotency-Key':key},json=body)
        self.assertEqual(resend.json()['run_id'],final['run_id'])
        body['inputs']['message']='different request'
        conflict=await self.client.post('/api/v1/runs',headers={'Idempotency-Key':key},json=body)
        self.assertEqual(conflict.status_code,409)

    async def test_lease_lost_while_waiting_on_admission_does_not_accept_a_task(self):
        app_id,_=await self.create()
        key=str(uuid4())
        async with await psycopg.AsyncConnection.connect(harness.DATABASE_URL) as blocker:
            await blocker.execute("SELECT id FROM studio.admission_state WHERE id=1 FOR UPDATE")
            pending=asyncio.create_task(self.client.post('/api/v1/runs',headers={'Idempotency-Key':key},json={"application_id":app_id,"source":{"kind":"draft","edit_version":1},"mode":"simulate","fixture_id":"schema_v1","inputs":{"message":"waiting for admission"}}))
            for _ in range(60):
                blocked=await self.sql("SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))",(blocker.info.backend_pid,))
                if blocked:break
                await asyncio.sleep(.01)
            self.assertTrue(blocked)
            await self.sql("SELECT pg_terminate_backend(%s)",(self.app.state.lease.connection.info.backend_pid,))
            await asyncio.sleep(.3)
            await blocker.commit()
            denied=await pending
        self.assertEqual(denied.status_code,503,denied.text)
        rows=await self.sql("SELECT run_id FROM studio.runs WHERE application_id=%s AND idempotency_key=%s",(app_id,key))
        self.assertEqual(rows,[])
