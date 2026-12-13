"""Required evidence, reservations and task events in short PostgreSQL transactions."""

from psycopg import sql
from psycopg.types.json import Jsonb

from .errors import StudioError
from .storage import event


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

    async def save_run(self, record):
        await self.lease.check()
        async with self.db.transaction() as conn:
            row = await self._run(conn, record.run_id)
            if row["semantic_hash"] != record.semantic_hash or row["mode"] != record.mode:
                raise StudioError(409, "snapshot_mismatch", "Run does not match its frozen source")
            if record.status == "completed":
                end = await (await conn.execute("SELECT payload FROM studio.node_executions WHERE run_id=%s AND node_type='end' AND status='completed'", (record.run_id,))).fetchone()
                if end is None or end["payload"]["output"] != record.output:
                    raise StudioError(409, "delivery_source_mismatch", "Final output does not match its completed end execution")
            if record.status != "running" and (row["model_attempts"] != record.model_attempts or row["tool_calls"] != record.tool_calls):
                raise StudioError(409, "counter_mismatch", "Final counters do not match persistent reservations")
            await conn.execute("UPDATE studio.runs SET status=%s,started_at=coalesce(started_at,%s),finished_at=%s,output=%s,error=%s,agent_steps=%s WHERE run_id=%s",
                               (record.status, record.started_at, record.finished_at, Jsonb(record.output) if record.status == "completed" else None,
                                Jsonb(record.error.model_dump(mode="json")) if record.error else None, record.agent_steps, record.run_id))
            await event(conn, record.run_id, "run." + record.status, record.status)

    async def save_execution(self, record):
        await self.lease.check()
        async with self.db.transaction() as conn:
            await self._run(conn, record.run_id)
            existing = await (await conn.execute("SELECT run_id,node_id,status FROM studio.node_executions WHERE execution_id=%s", (record.execution_id,))).fetchone()
            if existing is not None and (str(existing["run_id"]) != record.run_id or existing["node_id"] != record.node_id or existing["status"] != "running"):
                raise StudioError(409, "execution_source_mismatch", "Cannot replace execution ownership or a terminal result")
            await conn.execute("INSERT INTO studio.node_executions(execution_id,run_id,node_id,node_type,status,payload,started_at,finished_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(execution_id) DO UPDATE SET status=excluded.status,payload=excluded.payload,finished_at=excluded.finished_at",
                               (record.execution_id, record.run_id, record.node_id, record.node_type, record.status, Jsonb(record.model_dump(mode="json")), record.started_at, record.finished_at))
            await event(conn, record.run_id, "node." + record.status, record.status, execution_id=record.execution_id, node_id=record.node_id)

    async def save_model_attempt(self, record):
        await self._attempt(record, tool=False)

    async def save_tool_execution(self, record):
        await self._attempt(record, tool=True)

    async def _attempt(self, record, *, tool):
        await self.lease.check()
        table, id_column = ("tool_executions", "call_id") if tool else ("model_attempts", "attempt_id")
        count_column, limit_column = ("tool_calls", "max_tool_calls") if tool else ("model_attempts", "max_model_attempts")
        record_id = record.call_id if tool else record.attempt_id
        payload = record.model_dump(mode="json")
        async with self.db.transaction() as conn:
            await self._run(conn, record.run_id)
            statement = sql.SQL("SELECT run_id,execution_id,status,payload FROM studio.{} WHERE {}=%s").format(sql.Identifier(table), sql.Identifier(id_column))
            existing = await (await conn.execute(statement, (record_id,))).fetchone()
            if existing is not None:
                if str(existing["run_id"]) != record.run_id or str(existing["execution_id"]) != record.execution_id:
                    raise StudioError(409, "execution_source_mismatch", "Call belongs to a different execution")
                if record.status == "reserved" and existing["payload"] == payload:
                    return
                if existing["status"] != "reserved" or record.status == "reserved":
                    raise StudioError(409, "attempt_already_final", "Call cannot be overwritten")
                # Terminal updates cannot rewrite the actor, tool, arguments, ordinal or charge.
                identity = ("run_id", "execution_id", "ordinal", "charged", "tool_id", "version", "node_id", "role_id", "owner", "mode", "arguments") if tool else ("run_id", "execution_id", "ordinal", "charged", "model_profile")
                if any(existing["payload"][key] != payload[key] for key in identity):
                    raise StudioError(409, "attempt_source_mismatch", "Call identity changed after reservation")
            elif record.status not in {"reserved", "rejected"}:
                raise StudioError(409, "missing_reservation", "Call has no saved reservation")
            if existing is None and (record.status == "reserved") != record.charged:
                raise StudioError(409, "invalid_reservation", "Reserved calls must be charged; rejected calls cannot be charged")
            if existing is None and record.charged:
                statement = sql.SQL("UPDATE studio.runs SET {count}={count}+1 WHERE run_id=%s AND status='running' AND {count}<{limit} AND {count}+1=%s RETURNING run_id").format(count=sql.Identifier(count_column), limit=sql.Identifier(limit_column))
                charged = await (await conn.execute(statement, (record.run_id, record.ordinal))).fetchone()
                if charged is None:
                    raise StudioError(429, "reservation_denied", "Persistent task budget reservation was refused")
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
