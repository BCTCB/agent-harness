"""Frozen sources, database-backed idempotent admission and P1 task execution."""

import asyncio
from dataclasses import asdict
import hashlib
import json
import logging

from psycopg import sql
from psycopg.types.json import Jsonb

from agent_harness.workflow import CompiledWorkflow, ModelProfileBinding, WorkflowModelBinding, WorkflowRuntime, WorkflowPersistenceError, compile_workflow
from agent_harness.workflow.compiler import COMPILER_VERSION, REVIEW_COMPILER_VERSION, canonical_json
from agent_harness.workflow.models import new_id
from agent_harness.workflow.schema_types import validate_instance
from .errors import StudioError
from .fixtures import fixture_client
from .result_store import PostgresResultStore
from .storage import event, visible_application

logger = logging.getLogger(__name__)


async def interrupt_records(conn, run_id):
    for table, status in (("node_executions", "running"), ("model_attempts", "reserved"), ("tool_executions", "reserved")):
        await conn.execute(sql.SQL("UPDATE studio.{} SET status='interrupted',finished_at=now(),payload=payload || jsonb_build_object('status','interrupted','finished_at',now()) WHERE run_id=%s AND status=%s").format(sql.Identifier(table)), (run_id, status))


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
        self.tasks = set()
        self.admission_lock = asyncio.Lock()
        self.accepting = False
        self.watcher = None

    async def start(self):
        await self.lease.check()
        async with self.db.transaction() as conn:
            rows = await (await conn.execute("UPDATE studio.runs SET status='interrupted',finished_at=now(),error=%s WHERE status IN ('accepted','running') RETURNING run_id", (Jsonb({"code": "service_restarted", "message": "Previous execution was interrupted; no call was replayed", "node_id": None, "edge_id": None, "field_path": "", "retryable": False}),))).fetchall()
            for row in rows:
                run_id = row["run_id"]
                await interrupt_records(conn, run_id)
                await event(conn, run_id, "run.interrupted", "interrupted")
        self.accepting = True
        self.watcher = asyncio.create_task(self._watch())

    async def _watch(self):
        try:
            while True:
                await asyncio.sleep(0.25)
                await self.lease.check()
        except StudioError:
            self.accepting = False
            for task in tuple(self.tasks):
                task.cancel()

    async def close(self):
        self.accepting = False
        if self.watcher is not None:
            self.watcher.cancel()
            await asyncio.gather(self.watcher, return_exceptions=True)
        for task in tuple(self.tasks):
            task.cancel()
        await asyncio.gather(*tuple(self.tasks), return_exceptions=True)

    async def submit(self, request, idempotency_key):
        digest = hashlib.sha256(canonical_json(request.model_dump(mode="json")).encode()).hexdigest()
        async with self.admission_lock:
            await self.lease.check()
            if not self.accepting:
                raise StudioError(503, "scheduler_unavailable", "Scheduler is not accepting tasks")
            async with self.db.transaction() as conn:
                # The existing accepted request wins, even after its draft has changed.
                existing = await (await conn.execute("SELECT * FROM studio.runs WHERE application_id=%s AND idempotency_key=%s", (request.application_id, idempotency_key))).fetchone()
                if existing is not None:
                    if existing["request_hash"] != digest:
                        raise StudioError(409, "idempotency_conflict", "Idempotency key was used with a different request")
                    return existing
                if request.mode != "simulate":
                    raise StudioError(503, "live_not_enabled", "Studio serves simulation; live admission requires persistent cumulative budgets")
                fixture_client(request.fixture_id)
                await visible_application(conn, request.application_id, lock=True)
                active = await (await conn.execute("SELECT count(*) AS count FROM studio.runs WHERE status IN ('accepted','running')")).fetchone()
                if active["count"] >= self.settings.max_active_runs:
                    raise StudioError(429, "capacity_exceeded", "Active task capacity is full")
                revision_id = preview_id = None
                if request.source.kind == "revision":
                    revision = await self.apps.revision_in(conn, request.application_id, request.source.revision_id)
                    plan = restored_plan(revision["plan"])
                    if plan.semantic_hash != revision["semantic_hash"] or plan.config.model_dump(mode="json") != revision["config"]:
                        raise StudioError(409, "snapshot_integrity_error", "Revision configuration does not match its plan")
                    revision_id = request.source.revision_id
                else:
                    plan = await self.apps.freeze_draft(conn, request.application_id, request.source.edit_version)
                entry = next(node for node in plan.config.workflow.nodes if node.id == plan.config.workflow.entry_node)
                validate_instance(plan.config.schemas[entry.input_schema_id], request.inputs, field_path=("inputs",))
                if revision_id is None:
                    preview_id = new_id()
                    await conn.execute("INSERT INTO studio.preview_snapshots(id,application_id,edit_version,config,plan,semantic_hash) VALUES (%s,%s,%s,%s,%s,%s)",
                                       (preview_id, request.application_id, request.source.edit_version, Jsonb(plan.config.model_dump(mode="json")), Jsonb(asdict(plan)), plan.semantic_hash))
                run_id = new_id()
                policy = plan.config.execution
                inserted = await (await conn.execute("INSERT INTO studio.runs(run_id,application_id,revision_id,preview_id,idempotency_key,request_hash,semantic_hash,mode,fixture_id,inputs,status,max_model_attempts,max_tool_calls) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'accepted',%s,%s) ON CONFLICT(application_id,idempotency_key) DO NOTHING RETURNING *",
                    (run_id, request.application_id, revision_id, preview_id, idempotency_key, digest, plan.semantic_hash, request.mode, request.fixture_id, Jsonb(request.inputs), policy.max_model_attempts, policy.max_tool_calls))).fetchone()
                if inserted is None:
                    # ON CONFLICT is the final arbiter, including callers outside this process lock.
                    existing = await (await conn.execute("SELECT * FROM studio.runs WHERE application_id=%s AND idempotency_key=%s", (request.application_id, idempotency_key))).fetchone()
                    if existing["request_hash"] != digest:
                        raise StudioError(409, "idempotency_conflict", "Idempotency key was used with a different request")
                    return existing
                await event(conn, run_id, "run.accepted", "accepted")
            task = asyncio.create_task(self._execute(run_id, plan, request.inputs, request.fixture_id, revision_id or preview_id))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            return inserted

    async def _execute(self, run_id, plan, inputs, fixture_id, snapshot_id):
        from agent_harness.observability import tracing_disabled
        client = fixture_client(fixture_id)
        bindings = {key: WorkflowModelBinding(self.profiles.simulated[key], client) for key in json.loads(plan.model_bindings_json)}
        runtime = WorkflowRuntime(model_bindings=bindings, tool_registry=self.registry, store=PostgresResultStore(self.db, self.lease, run_id))
        try:
            with tracing_disabled():
                await runtime.run(plan, inputs, run_id=run_id, snapshot_id=snapshot_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Task host boundary: preserve failure, never replay a client or report completion.
            failure_type = type(exc).__name__
            code = "execution_persistence_failed" if isinstance(exc, WorkflowPersistenceError) else "execution_failed"
            logger.error("Studio task failed (%s); no call was replayed", failure_type)
            try:
                await self.lease.check()
                async with self.db.transaction() as conn:
                    updated = await (await conn.execute("UPDATE studio.runs SET status='failed',output=NULL,finished_at=now(),error=%s WHERE run_id=%s AND status IN ('accepted','running') RETURNING run_id", (Jsonb({"code": code, "message": "Execution could not confirm a successful terminal state", "node_id": None, "edge_id": None, "field_path": "", "retryable": False}), run_id))).fetchone()
                    if updated:
                        await interrupt_records(conn, run_id)
                        await event(conn, run_id, "run.failed", "failed", metadata={"failure_type": failure_type})
            except Exception as save_error:
                # Failed storage/ownership remains visible as the last committed active state.
                # A new owner will mark it interrupted; there is no fallback success/store.
                logger.error("Studio failure state could not be persisted (%s); recovery is required", type(save_error).__name__)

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
                 "candidates": "candidates", "checks": "checks", "reviews": "reviews", "approvals": "approvals"}[kind]
        await self.get(run_id)
        async with self.db.transaction() as conn:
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
