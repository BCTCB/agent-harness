"""Frozen sources, database-backed idempotent admission and P1 task execution."""

import asyncio
from dataclasses import asdict
import hashlib
import json
import logging
from datetime import datetime, timezone

from psycopg import sql
from psycopg.types.json import Jsonb

from agent_harness.workflow import CompiledWorkflow, ModelProfileBinding, WorkflowModelBinding, WorkflowRuntime, WorkflowPersistenceError, compile_workflow
from agent_harness.workflow.compiler import COMPILER_VERSION, REVIEW_COMPILER_VERSION, canonical_json
from agent_harness.workflow.models import WorkflowExecutionError, new_id
from agent_harness.workflow.errors import WorkflowIssue
from agent_harness.workflow.schema_types import validate_instance
from .errors import StudioError
from .fixtures import fixture_client
from .result_store import PostgresResultStore, interrupt_records
from .storage import event, visible_application

logger = logging.getLogger(__name__)



def restored_plan(data):
    if data["compiler_version"] not in {COMPILER_VERSION, REVIEW_COMPILER_VERSION}:
        raise StudioError(409, "compiler_version_mismatch", "Saved plan requires its original compiler version")
    saved = CompiledWorkflow(**{**data, "topological_order": tuple(data["topological_order"])})
    profiles = {key: ModelProfileBinding(provider=value["provider"], model=value["model"],
                parameters_json=canonical_json(value["parameters"]), output_capability=value["output_capability"])
                for key, value in json.loads(saved.model_bindings_json).items()}
    rebuilt = compile_workflow(saved.config, catalog=saved.catalog, model_profiles=profiles, mode=saved.mode)
    if rebuilt != saved:
        raise StudioError(409, "snapshot_integrity_error", "Frozen plan does not match its configuration and hash")
    return saved


class JobService:
    def __init__(self, database, lease, applications, profiles, registry, settings):
        self.db, self.lease, self.apps, self.profiles = database, lease, applications, profiles
        self.registry, self.settings = registry, settings
        self.tasks = {}
        self.cancelling = set()
        self.accepting = False
        self.watcher = None

    async def start(self):
        await self.lease.check()
        async with self.db.transaction() as conn:
            rows = await (await conn.execute("UPDATE studio.runs SET status='interrupted',finished_at=now(),output=NULL,approval_id=NULL,error=%s WHERE status IN ('accepted','running') RETURNING run_id", (Jsonb(self.issue("service_restarted", "Previous host stopped; no request or tool was replayed")),))).fetchall()
            for row in rows:
                await interrupt_records(conn, row["run_id"])
                await event(conn, row["run_id"], "run.interrupted", "interrupted")
        self.accepting = True
        self.watcher = asyncio.create_task(self._watch())

    @staticmethod
    def issue(code, message):
        return WorkflowIssue(code=code, message=message, field_path="").model_dump(mode="json")

    async def _watch(self):
        try:
            while True:
                await asyncio.sleep(0.25)
                await self.lease.check()
        except StudioError:
            self.accepting = False
            for task in tuple(self.tasks.values()):
                self._cancel(task)

    def _cancel(self, task):
        # A second cancel could interrupt the first cancellation's record commit.
        # Track host signals explicitly; Task.cancelling() needs Python 3.11.
        if not task.done() and task not in self.cancelling:
            self.cancelling.add(task)
            task.cancel()

    def _done(self, run_id, task):
        self.tasks.pop(run_id, None)
        self.cancelling.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("Task ended without confirming storage (%s); recovery is required", type(task.exception()).__name__)

    async def close(self):
        self.accepting = False
        if self.watcher is not None:
            self.watcher.cancel()
            await asyncio.gather(self.watcher, return_exceptions=True)
        tasks = tuple(self.tasks.values())
        for task in tasks:
            self._cancel(task)
        await asyncio.gather(*tasks, return_exceptions=True)

    async def source(self, conn, app_id, source, mode):
        if source.kind == "revision":
            snapshot = await self.apps.revision_in(conn, app_id, source.revision_id)
            plan = self.checked_snapshot(snapshot)
            if plan.mode != mode:
                raise StudioError(409, "snapshot_mode_mismatch", "Run mode must match the saved version's mode")
            return plan, source.revision_id, None
        return await self.apps.freeze_draft(conn, app_id, source.edit_version, mode), None, None

    @staticmethod
    def checked_snapshot(snapshot):
        plan = restored_plan(snapshot["plan"])
        if plan.semantic_hash != snapshot["semantic_hash"] or plan.config.model_dump(mode="json") != snapshot["config"]:
            raise StudioError(409, "snapshot_integrity_error", "Frozen source does not match its plan")
        return plan

    async def check_account(self, conn, mode, plan):
        account = await (await conn.execute("SELECT * FROM studio.budget_accounts WHERE id=%s", (mode,))).fetchone()
        if account is None:
            raise StudioError(503, "budget_account_missing", "Persistent account is missing; it was not recreated")
        if any(node.type == "agent" for node in plan.config.workflow.nodes) and account["model_used"] >= account["model_limit"]:
            raise StudioError(429, "cumulative_model_budget_exceeded", "Cumulative model budget is exhausted")
        return account

    def check_plan(self, plan, fixture_id):
        self.profiles.preflight(plan)
        self.check_tools(plan)
        if plan.mode == "simulate": fixture_client(fixture_id)

    def check_tools(self, plan):
        try:
            self.registry.snapshot(plan.catalog, {binding.tool_id for binding in plan.config.tool_bindings if binding.enabled})
        except WorkflowExecutionError as error:
            raise StudioError(422, error.issue.code, error.issue.message) from error

    async def preflight(self, app_id, payload):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id)
            plan, revision_id, _ = await self.source(conn, app_id, payload.source, payload.mode)
            self.profiles.preflight(plan)
            self.check_tools(plan)
            account = await self.check_account(conn, payload.mode, plan)
        return {"ready": True, "mode": plan.mode, "semantic_hash": plan.semantic_hash,
                "revision_id": revision_id, "model_bindings": json.loads(plan.model_bindings_json), "budget_account": account}

    async def submit(self, request, idempotency_key):
        digest = hashlib.sha256(canonical_json(request.model_dump(mode="json")).encode()).hexdigest()
        return await self._admit(request.application_id, idempotency_key, digest, request=request)

    async def retry(self, run_id, idempotency_key):
        original = await self.get(run_id)
        digest = hashlib.sha256(canonical_json({"retry_of": run_id}).encode()).hexdigest()
        return await self._admit(str(original["application_id"]), idempotency_key, digest, original=original)

    async def _admit(self, app_id, key, digest, *, request=None, original=None):
        await self.lease.check()
        if not self.accepting:
            raise StudioError(503, "scheduler_unavailable", "Scheduler is not accepting tasks")
        async with self.db.transaction() as conn:
            # This database row serializes admission across independent callers.
            await conn.execute("SELECT id FROM studio.admission_state WHERE id=1 FOR UPDATE")
            await self.lease.check()
            if not self.accepting:
                raise StudioError(503, "scheduler_unavailable", "Scheduler stopped while admission was waiting")
            existing = await (await conn.execute("SELECT * FROM studio.runs WHERE application_id=%s AND idempotency_key=%s", (app_id, key))).fetchone()
            if existing is not None:
                if existing["request_hash"] != digest:
                    raise StudioError(409, "idempotency_conflict", "Idempotency key was used with a different request")
                return existing
            await visible_application(conn, app_id, lock=True)
            count = (await (await conn.execute("SELECT count(*) AS count FROM studio.runs WHERE status IN ('accepted','running')")).fetchone())["count"]
            if count >= self.settings.max_active_runs:
                raise StudioError(429, "capacity_exceeded", "Active task capacity is full")
            if original is None:
                plan, revision_id, preview_id = await self.source(conn, app_id, request.source, request.mode)
                inputs, fixture_id, retry_of = request.inputs, request.fixture_id, None
            else:
                if original["status"] in {"accepted", "running"}:
                    raise StudioError(409, "retry_requires_terminal", "Only a confirmed terminal task can be retried")
                revision_id, preview_id = original["revision_id"], original["preview_id"]
                if revision_id is not None:
                    snapshot = await self.apps.revision_in(conn, app_id, revision_id)
                else:
                    snapshot = await (await conn.execute("SELECT * FROM studio.preview_snapshots WHERE application_id=%s AND id=%s", (app_id, preview_id))).fetchone()
                plan = self.checked_snapshot(snapshot)
                inputs, fixture_id, retry_of = original["inputs"], original["fixture_id"], original["run_id"]
            self.check_plan(plan, fixture_id)
            await self.check_account(conn, plan.mode, plan)
            entry = next(node for node in plan.config.workflow.nodes if node.id == plan.config.workflow.entry_node)
            validate_instance(plan.config.schemas[entry.input_schema_id], inputs, field_path=("inputs",))
            if revision_id is None and preview_id is None:
                preview_id = new_id()
                await conn.execute("INSERT INTO studio.preview_snapshots(id,application_id,edit_version,config,plan,semantic_hash) VALUES (%s,%s,%s,%s,%s,%s)",
                    (preview_id, app_id, request.source.edit_version, Jsonb(plan.config.model_dump(mode="json")), Jsonb(asdict(plan)), plan.semantic_hash))
            run_id = new_id()
            policy = plan.config.execution
            inserted = await (await conn.execute("INSERT INTO studio.runs(run_id,application_id,revision_id,preview_id,idempotency_key,request_hash,semantic_hash,mode,fixture_id,inputs,status,max_model_attempts,max_tool_calls,budget_account_id,retry_of,deadline_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'accepted',%s,%s,%s,%s,clock_timestamp()+make_interval(secs=>%s)) ON CONFLICT(application_id,idempotency_key) DO NOTHING RETURNING *",
                (run_id, app_id, revision_id, preview_id, key, digest, plan.semantic_hash, plan.mode, fixture_id, Jsonb(inputs), policy.max_model_attempts, policy.max_tool_calls, plan.mode, retry_of, policy.timeout_seconds))).fetchone()
            if inserted is None:
                existing = await (await conn.execute("SELECT * FROM studio.runs WHERE application_id=%s AND idempotency_key=%s", (app_id, key))).fetchone()
                if existing["request_hash"] != digest: raise StudioError(409, "idempotency_conflict", "Concurrent request has different content")
                return existing
            await event(conn, run_id, "run.accepted", "accepted", metadata={"retry_of": str(retry_of) if retry_of is not None else None})
        task = asyncio.create_task(self._execute(run_id, plan, inputs, fixture_id, revision_id or preview_id))
        self.tasks[run_id] = task
        task.add_done_callback(lambda completed: self._done(run_id, completed))
        return inserted

    async def _finish(self, run_id, status, code, message):
        await self.lease.check()
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT * FROM studio.runs WHERE run_id=%s FOR UPDATE", (run_id,))).fetchone()
            if row["status"] not in {"accepted", "running"}: return row
            if row["cancel_requested"]:
                status, code, message = "cancelled", "task_cancelled", "Task cancellation was confirmed; in-flight results may be unknown"
            elif row["deadline_at"] <= datetime.now(timezone.utc):
                status, code, message = "failed", "deadline_exceeded", "Overall task deadline exceeded"
            updated = await (await conn.execute("UPDATE studio.runs SET status=%s,output=NULL,approval_id=NULL,finished_at=now(),error=%s WHERE run_id=%s AND status IN ('accepted','running') RETURNING *", (status, Jsonb(self.issue(code, message)), run_id))).fetchone()
            await interrupt_records(conn, run_id, status="cancelled" if status == "cancelled" else "interrupted")
            await event(conn, run_id, "run." + status, status)
            return updated

    async def cancel(self, run_id):
        await self.lease.check()
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT * FROM studio.runs WHERE run_id=%s FOR UPDATE", (run_id,))).fetchone()
            if row is None: raise StudioError(404, "run_not_found", "Run does not exist")
            if row["status"] not in {"accepted", "running"}: return row
            if not row["cancel_requested"]:
                await conn.execute("UPDATE studio.runs SET cancel_requested=true WHERE run_id=%s", (run_id,))
                await event(conn, run_id, "run.cancel_requested", row["status"])
        task = self.tasks.get(str(run_id))
        if task is not None:
            self._cancel(task)
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))
        await self._finish(run_id, "cancelled", "task_cancelled", "Cancellation confirmed")
        return await self.get(run_id)

    async def _execute(self, run_id, plan, inputs, fixture_id, snapshot_id):
        from agent_harness.observability import tracing_disabled
        try:
            await self.lease.check()
            row = await self.get(run_id)
            if row["status"] not in {"accepted", "running"}: return
            if row["cancel_requested"]:
                await self._finish(run_id, "cancelled", "task_cancelled", "Cancelled before execution")
                return
            remaining = (row["deadline_at"] - datetime.now(timezone.utc)).total_seconds()
            if remaining <= 0:
                await self._finish(run_id, "failed", "deadline_exceeded", "Deadline expired before execution")
                return
            if plan.mode == "simulate":
                client = fixture_client(fixture_id)
                bindings = {key: WorkflowModelBinding(self.profiles.simulated[key], client) for key in json.loads(plan.model_bindings_json)}
            else:
                bindings = {key: WorkflowModelBinding(self.profiles.live[key], self.profiles.live_clients[key]) for key in json.loads(plan.model_bindings_json)}
            runtime = WorkflowRuntime(model_bindings=bindings, tool_registry=self.registry, store=PostgresResultStore(self.db, self.lease, run_id))
            with tracing_disabled():
                await asyncio.wait_for(runtime.run(plan, inputs, run_id=run_id, snapshot_id=str(snapshot_id), deadline_seconds=remaining), timeout=remaining)
        except asyncio.TimeoutError:
            await self._finish(run_id, "failed", "deadline_exceeded", "Overall task deadline exceeded")
        except asyncio.CancelledError as cancelled:
            try:
                await self._finish(run_id, "interrupted", "service_stopped", "Host stopped; no call was replayed")
            except Exception as storage_error:
                logger.error("Cancelled task could not confirm storage (%s)", type(storage_error).__name__)
                raise cancelled from storage_error
            raise
        except Exception as exc:
            code = "execution_persistence_failed" if isinstance(exc, WorkflowPersistenceError) else "execution_failed"
            logger.error("Studio task failed (%s); no call was replayed", type(exc).__name__)
            try:
                await self._finish(run_id, "failed", code, "Execution could not confirm a successful terminal state")
            except Exception as storage_error:
                logger.error("Failure state not confirmed (%s); recovery is required", type(storage_error).__name__)

    async def list(self, application_id=None):
        async with self.db.transaction() as conn:
            return await (await conn.execute("SELECT * FROM studio.runs WHERE (%s::uuid IS NULL OR application_id=%s) ORDER BY created_at DESC LIMIT 100", (application_id, application_id))).fetchall()

    async def get(self, run_id):
        async with self.db.transaction() as conn:
            row = await (await conn.execute("SELECT * FROM studio.runs WHERE run_id=%s", (run_id,))).fetchone()
            if row is None:
                raise StudioError(404, "run_not_found", "Run does not exist")
            return row

    async def records(self, run_id, kind):
        # kind is chosen by routes, never an arbitrary request SQL fragment.
        table = {"executions": "node_executions", "model-attempts": "model_attempts", "tool-executions": "tool_executions",
                 "candidates": "candidates", "checks": "checks", "reviews": "reviews", "approvals": "approvals", "http-requests": "http_requests"}[kind]
        await self.get(run_id)
        async with self.db.transaction() as conn:
            if kind == "http-requests":
                return await (await conn.execute("SELECT * FROM studio.http_requests WHERE run_id=%s ORDER BY started_at", (run_id,))).fetchall()
            order = "started_at" if kind in {"executions", "model-attempts", "tool-executions"} else "created_at"
            return [row["payload"] for row in await (await conn.execute(sql.SQL("SELECT payload FROM studio.{} WHERE run_id=%s ORDER BY {}").format(sql.Identifier(table), sql.Identifier(order)), (run_id,))).fetchall()]

    async def events(self, run_id, after):
        await self.get(run_id)
        async with self.db.transaction() as conn:
            return await (await conn.execute("SELECT * FROM studio.run_events WHERE run_id=%s AND sequence>%s ORDER BY sequence", (run_id, after))).fetchall()

    async def snapshot(self, run_id):
        run = await self.get(run_id)
        async with self.db.transaction() as conn:
            if run["revision_id"] is not None:
                return await self.apps.revision_in(conn, run["application_id"], run["revision_id"])
            return await (await conn.execute("SELECT * FROM studio.preview_snapshots WHERE id=%s", (run["preview_id"],))).fetchone()
