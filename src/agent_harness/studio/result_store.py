"""Required evidence, reservations and task events in short PostgreSQL transactions."""

from datetime import datetime, timezone

from psycopg import sql
from psycopg.types.json import Jsonb

from .errors import StudioError
from .storage import event
from agent_harness.workflow.compiler import canonical_json
from agent_harness.workflow.models import CandidateRecord, CheckRecord, ReviewRecord, ApprovalRecord, ModelAttempt, NodeExecution, ToolExecution, WorkflowExecutionError, WorkflowReservationRejected, timestamp
from agent_harness.workflow.review import validate_approval
from agent_harness.workflow.specs import EndNodeSpec
from agent_harness.workflow.errors import WorkflowIssue


async def interrupt_records(conn, run_id, *, status="interrupted"):
    for table, pending in (("node_executions", "running"), ("model_attempts", "reserved"), ("tool_executions", "reserved")):
        unknown = {} if table == "node_executions" else {"outcome_unknown": True}
        payload = {"status": status, **unknown}
        await conn.execute(sql.SQL("UPDATE studio.{} SET status=%s,finished_at=now(),payload=payload || %s || jsonb_build_object('finished_at',now()) WHERE run_id=%s AND status=%s").format(sql.Identifier(table)), (status, Jsonb(payload), run_id, pending))
    await conn.execute("UPDATE studio.http_requests SET status='unknown',error_code='host_interrupted',finished_at=now() WHERE run_id=%s AND status='started'", (run_id,))


class PostgresResultStore:
    def __init__(self, database, lease, run_id):
        self.db, self.lease, self.run_id = database, lease, run_id

    async def _run(self, conn, run_id):
        if run_id != self.run_id:
            raise StudioError(409, "execution_source_mismatch", "Evidence belongs to a different run")
        row = await (await conn.execute("SELECT * FROM studio.runs WHERE run_id=%s FOR UPDATE", (run_id,))).fetchone()
        if row is None or row["status"] not in {"accepted", "running"}:
            raise StudioError(409, "run_not_active", "Run is not active")
        return row

    def refusal(self, row):
        if row["cancel_requested"]:
            return WorkflowIssue(code="task_cancel_requested", message="Cancellation prevents new calls", field_path="")
        if row["deadline_at"] <= datetime.now(timezone.utc):
            return WorkflowIssue(code="deadline_exceeded", message="Task deadline prevents new calls", field_path="")
        return None

    async def save_run(self, record):
        await self.lease.check()
        async with self.db.transaction() as conn:
            row = await self._run(conn, record.run_id)
            if row["semantic_hash"] != record.semantic_hash or row["mode"] != record.mode:
                raise StudioError(409, "snapshot_mismatch", "Run does not match its frozen source")
            status, error = record.status, record.error
            reason = self.refusal(row)
            if reason is not None:
                if status == "running":
                    raise StudioError(409, reason.code, reason.message)
                status = "cancelled" if row["cancel_requested"] else "failed"
                error = WorkflowIssue(code="task_cancelled", message="Task cancellation was confirmed; in-flight results may be unknown", field_path="") if row["cancel_requested"] else reason
            elif status == "cancelled":
                status = "interrupted"
                error = WorkflowIssue(code="service_stopped", message="Host stopped without resuming calls", field_path="")
            if status == "completed":
                end = await (await conn.execute("SELECT payload FROM studio.node_executions WHERE run_id=%s AND node_type='end' AND status='completed'", (record.run_id,))).fetchone()
                if end is None or end["payload"]["output"] != record.output:
                    raise StudioError(409, "delivery_source_mismatch", "Final output does not match its completed end execution")
                await self._audit(conn, row, record.approval_id, record.output, end_node_id=end["payload"]["node_id"])
            if record.status != "running" and (row["model_attempts"] != record.model_attempts or row["tool_calls"] != record.tool_calls or row["agent_steps"] != record.agent_steps):
                raise StudioError(409, "counter_mismatch", "Final counters do not match persistent reservations")
            await conn.execute("UPDATE studio.runs SET status=%s,started_at=coalesce(started_at,%s),finished_at=%s,output=%s,error=%s,agent_steps=%s,approval_id=%s WHERE run_id=%s",
                               (status, record.started_at, record.finished_at, Jsonb(record.output) if status == "completed" else None,
                                Jsonb(error.model_dump(mode="json")) if error else None, record.agent_steps, record.approval_id if status == "completed" else None, record.run_id))
            if status not in {"running", "completed"}:
                await interrupt_records(conn, record.run_id, status="cancelled" if status == "cancelled" else "interrupted")
            await event(conn, record.run_id, "run." + status, status)

    async def save_execution(self, record):
        await self.lease.check()
        async with self.db.transaction() as conn:
            row = await self._run(conn, record.run_id)
            existing = await (await conn.execute("SELECT run_id,node_id,status FROM studio.node_executions WHERE execution_id=%s", (record.execution_id,))).fetchone()
            if existing is None and self.refusal(row) is not None:
                reason = self.refusal(row)
                raise StudioError(409, reason.code, reason.message)
            if existing is not None and (str(existing["run_id"]) != record.run_id or existing["node_id"] != record.node_id or existing["status"] != "running"):
                raise StudioError(409, "execution_source_mismatch", "Cannot replace execution ownership or a terminal result")
            await conn.execute("INSERT INTO studio.node_executions(execution_id,run_id,node_id,node_type,status,payload,started_at,finished_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(execution_id) DO UPDATE SET status=excluded.status,payload=excluded.payload,finished_at=excluded.finished_at",
                               (record.execution_id, record.run_id, record.node_id, record.node_type, record.status, Jsonb(record.model_dump(mode="json")), record.started_at, record.finished_at))
            if existing is None and record.node_type == "agent":
                await conn.execute("UPDATE studio.runs SET agent_steps=agent_steps+1 WHERE run_id=%s", (record.run_id,))
            await event(conn, record.run_id, "node." + record.status, record.status, execution_id=record.execution_id, node_id=record.node_id)

    async def save_model_attempt(self, record):
        await self._attempt(record, tool=False)

    async def save_tool_execution(self, record):
        await self._attempt(record, tool=True)

    async def save_candidate(self, record):
        await self._evidence("candidates", record, {"candidate_id": record.candidate_id, "execution_id": record.execution_id,
            "region_id": record.region_id, "revision": record.revision, "previous_candidate_id": record.previous_candidate_id,
            "candidate_hash": record.candidate_hash})

    async def save_check(self, record):
        await self._evidence("checks", record, {"check_id": record.check_id, "candidate_id": record.candidate_id, "status": record.status})

    async def save_review(self, record):
        await self._evidence("reviews", record, {"review_id": record.review_id, "candidate_id": record.candidate_id,
            "execution_id": record.execution_id, "attempt_id": record.attempt_id, "verdict": record.verdict})

    async def save_approval(self, record):
        await self._evidence("approvals", record, {"approval_id": record.approval_id, "candidate_id": record.candidate_id,
            "review_id": record.review_id, "review_attempt_id": record.review_attempt_id})

    async def _evidence(self, table, record, columns):
        await self.lease.check()
        async with self.db.transaction() as conn:
            row = await self._run(conn, record.run_id)
            if table == "approvals" and self.refusal(row) is not None:
                reason = self.refusal(row)
                raise StudioError(409, reason.code, reason.message)
            if table == "approvals":
                candidate = await (await conn.execute("SELECT payload FROM studio.candidates WHERE run_id=%s AND candidate_id=%s", (record.run_id, record.candidate_id))).fetchone()
                if candidate is None:
                    raise StudioError(409, "invalid_approval", "Approval candidate is missing")
                await self._audit(conn, row, record.approval_id, candidate["payload"]["data"], approval=record)
            values = {**columns, "run_id": record.run_id, "payload": Jsonb(record.model_dump(mode="json")), "created_at": record.created_at}
            await conn.execute(sql.SQL("INSERT INTO studio.{} ({}) VALUES ({})").format(sql.Identifier(table),
                sql.SQL(",").join(map(sql.Identifier, values)), sql.SQL(",").join(sql.Placeholder() for _ in values)), tuple(values.values()))
            execution_id = record.execution_id if table in {"candidates", "reviews"} else None
            await event(conn, record.run_id, table + ".saved", "saved", execution_id=execution_id,
                        metadata={"candidate_id": record.candidate_id})

    async def _audit(self, conn, row, approval_id, output, *, approval=None, end_node_id=None):
        from .jobs import restored_plan
        table, source_id = ("revisions", row["revision_id"]) if row["revision_id"] is not None else ("preview_snapshots", row["preview_id"])
        source = await (await conn.execute(sql.SQL("SELECT plan FROM studio.{} WHERE id=%s").format(sql.Identifier(table)), (source_id,))).fetchone()
        plan = restored_plan(source["plan"])
        if approval_id is None:
            if plan.config.workflow.revision_regions or plan.config.execution.require_approval:
                raise StudioError(409, "approval_required", "Completed delivery requires its exact approval")
            return
        async def records(table, model):
            saved = await (await conn.execute(sql.SQL("SELECT payload FROM studio.{} WHERE run_id=%s ORDER BY {}").format(
                sql.Identifier(table), sql.Identifier("started_at" if table in {"node_executions", "model_attempts", "tool_executions"} else "created_at")), (row["run_id"],))).fetchall()
            return [model.model_validate_json(canonical_json(item["payload"])) for item in saved]
        if approval is None:
            saved = await (await conn.execute("SELECT payload FROM studio.approvals WHERE run_id=%s AND approval_id=%s", (row["run_id"], approval_id))).fetchone()
            if saved is None:
                raise StudioError(409, "invalid_approval", "Approval record is missing")
            approval = ApprovalRecord.model_validate_json(canonical_json(saved["payload"]))
        if end_node_id is not None:
            end_node = next(node for node in plan.config.workflow.nodes if node.id == end_node_id)
            if not isinstance(end_node, EndNodeSpec) or end_node.delivery_region_id != approval.region_id:
                raise StudioError(409, "invalid_approval", "Final end does not belong to this approval region")
        candidates = await records("candidates", CandidateRecord)
        candidate = next((item for item in candidates if item.candidate_id == approval.candidate_id), None)
        reviews = await records("reviews", ReviewRecord)
        review = next((item for item in reviews if item.review_id == approval.review_id), None)
        if candidate is None or review is None or max((item for item in candidates if item.region_id == candidate.region_id), key=lambda item: item.revision).candidate_id != candidate.candidate_id:
            raise StudioError(409, "invalid_approval", "Approval does not reference the current saved candidate")
        checks = [item for item in await records("checks", CheckRecord) if item.candidate_id == candidate.candidate_id]
        by_id = {item.check_id: item for item in checks}
        if len(checks) != len(approval.check_ids) or set(by_id) != set(approval.check_ids):
            raise StudioError(409, "invalid_checks", "Approval check identities do not match saved records")
        checks = [by_id[key] for key in approval.check_ids]
        executions = await records("node_executions", NodeExecution)
        attempts = await records("model_attempts", ModelAttempt)
        tools = await records("tool_executions", ToolExecution)
        try:
            validate_approval(plan=plan, snapshot_id=str(source_id), approval=approval, candidate=candidate, checks=checks,
                review=review, attempts=attempts, executions=executions, tools=tools, inputs=row["inputs"], output=output)
        except WorkflowExecutionError as exc:
            raise StudioError(409, exc.issue.code, exc.issue.message) from exc

    async def _attempt(self, record, *, tool):
        await self.lease.check()
        table, id_column = ("tool_executions", "call_id") if tool else ("model_attempts", "attempt_id")
        count_column, limit_column = ("tool_calls", "max_tool_calls") if tool else ("model_attempts", "max_model_attempts")
        used_column, account_limit = ("tool_used", "tool_limit") if tool else ("model_used", "model_limit")
        record_id = record.call_id if tool else record.attempt_id
        rejected = None
        async with self.db.transaction() as conn:
            row = await self._run(conn, record.run_id)
            statement = sql.SQL("SELECT run_id,execution_id,status,payload FROM studio.{} WHERE {}=%s").format(sql.Identifier(table), sql.Identifier(id_column))
            existing = await (await conn.execute(statement, (record_id,))).fetchone()
            payload = record.model_dump(mode="json")
            if existing is not None:
                if str(existing["run_id"]) != record.run_id or str(existing["execution_id"]) != record.execution_id:
                    raise StudioError(409, "execution_source_mismatch", "Call belongs to a different execution")
                if record.status == "reserved" and existing["payload"] == payload:
                    return
                if existing["status"] != "reserved" or record.status == "reserved":
                    raise StudioError(409, "attempt_already_final", "Call cannot be overwritten")
                identity = ("run_id", "execution_id", "ordinal", "charged", "tool_id", "version", "node_id", "role_id", "owner", "mode", "arguments") if tool else ("run_id", "execution_id", "ordinal", "charged", "model_profile", "purpose", "node_id", "role_id")
                if any(existing["payload"][key] != payload[key] for key in identity):
                    raise StudioError(409, "attempt_source_mismatch", "Call identity changed after reservation")
            elif record.status not in {"reserved", "rejected"}:
                raise StudioError(409, "missing_reservation", "Call has no saved reservation")
            if existing is None and (record.status == "reserved") != record.charged:
                raise StudioError(409, "invalid_reservation", "Reserved calls must be charged; rejected calls cannot be charged")
            if existing is None and record.charged:
                # Global lock order: task row, then its mode's cumulative account.
                account = await (await conn.execute("SELECT * FROM studio.budget_accounts WHERE id=%s FOR UPDATE", (row["budget_account_id"],))).fetchone()
                await self.lease.check()
                if account is None:
                    raise StudioError(503, "budget_account_missing", "Persistent account is missing; it was not recreated")
                reason = self.refusal(row)
                if reason is None and account[used_column] >= account[account_limit]:
                    reason = WorkflowIssue(code="cumulative_tool_budget_exceeded" if tool else "cumulative_model_budget_exceeded", message="Cumulative account quota is exhausted", field_path="")
                if reason is not None:
                    rejected = record.model_copy(update={"charged": False, "ordinal": 0, "status": "rejected", "error": reason, "finished_at": timestamp()})
                    record = rejected
                else:
                    statement = sql.SQL("UPDATE studio.runs SET {count}={count}+1 WHERE run_id=%s AND status='running' AND {count}<{limit} AND {count}+1=%s RETURNING run_id").format(count=sql.Identifier(count_column), limit=sql.Identifier(limit_column))
                    charged = await (await conn.execute(statement, (record.run_id, record.ordinal))).fetchone()
                    if charged is None:
                        raise StudioError(429, "reservation_denied", "Persistent task budget reservation was refused")
                    await conn.execute(sql.SQL("UPDATE studio.budget_accounts SET {used}={used}+1,updated_at=now() WHERE id=%s").format(used=sql.Identifier(used_column)), (account["id"],))
            payload = record.model_dump(mode="json")
            if tool:
                await conn.execute("INSERT INTO studio.tool_executions(call_id,run_id,execution_id,node_id,role_id,owner,tool_id,version,mode,ordinal,charged,status,arguments,output,error,payload,started_at,finished_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(call_id) DO UPDATE SET status=excluded.status,output=excluded.output,error=excluded.error,payload=excluded.payload,finished_at=excluded.finished_at",
                    (record.call_id, record.run_id, record.execution_id, record.node_id, record.role_id, record.owner, record.tool_id, record.version, record.mode, record.ordinal, record.charged,
                     record.status, Jsonb(record.arguments), Jsonb(record.output) if record.output is not None else None,
                     Jsonb(record.error.model_dump(mode="json")) if record.error else None, Jsonb(payload), record.started_at, record.finished_at))
            else:
                await conn.execute("INSERT INTO studio.model_attempts(attempt_id,run_id,execution_id,ordinal,charged,status,payload,started_at,finished_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(attempt_id) DO UPDATE SET status=excluded.status,payload=excluded.payload,finished_at=excluded.finished_at",
                    (record.attempt_id, record.run_id, record.execution_id, record.ordinal, record.charged, record.status, Jsonb(payload), record.started_at, record.finished_at))
            await event(conn, record.run_id, ("tool." if tool else "model.") + record.status, record.status,
                execution_id=record.execution_id, node_id=record.node_id if tool else None,
                metadata={"call_id" if tool else "attempt_id": record_id, "charged": record.charged})
        if rejected is not None:
            raise WorkflowReservationRejected(rejected)
