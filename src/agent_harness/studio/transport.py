"""Observed HTTP acceptance is separate from logical attempts and vendor bills."""

import asyncio
from datetime import datetime, timezone

import httpx

from agent_harness.workflow.calls import current_model_attempt
from agent_harness.workflow.models import new_id
from .errors import StudioError
from .storage import event


class RecordedTransport(httpx.AsyncBaseTransport):
    def __init__(self, database, lease, settings, inner):
        self.db, self.lease, self.settings, self.inner = database, lease, settings, inner

    async def handle_async_request(self, request):
        context = current_model_attempt.get()
        if context is None or self.db is None or not self.settings.live_enabled or not self.settings.live_authorization:
            raise StudioError(503, "live_not_authorized", "No authorized, reserved live attempt exists")
        if request.url.scheme != "https" or request.method != "POST" or request.url.host not in {"api.deepseek.com", "generativelanguage.googleapis.com"}:
            raise StudioError(422, "provider_endpoint_mismatch", "Transport endpoint is not a registered provider")
        run_id, attempt_id = context
        request_id = new_id()
        await self.lease.check()
        async with self.db.transaction() as conn:
            run = await (await conn.execute("SELECT * FROM studio.runs WHERE run_id=%s FOR UPDATE", (run_id,))).fetchone()
            if run is None or run["status"] != "running" or run["mode"] != "live" or run["cancel_requested"] or run["deadline_at"] <= datetime.now(timezone.utc):
                raise StudioError(409, "http_admission_denied", "Task no longer permits an HTTP request")
            attempt = await (await conn.execute("SELECT * FROM studio.model_attempts WHERE run_id=%s AND attempt_id=%s", (run_id, attempt_id))).fetchone()
            if attempt is None or not attempt["charged"] or attempt["status"] != "reserved":
                raise StudioError(409, "http_without_reservation", "HTTP requires a committed model reservation")
            existing = await (await conn.execute("SELECT request_id FROM studio.http_requests WHERE attempt_id=%s", (attempt_id,))).fetchone()
            if existing is not None:
                raise StudioError(409, "http_attempt_reused", "One model attempt cannot issue hidden additional HTTP requests")
            await self.lease.check()
            provider = "deepseek" if request.url.host == "api.deepseek.com" else "gemini"
            await conn.execute("INSERT INTO studio.http_requests(request_id,run_id,attempt_id,provider,method,endpoint,status) VALUES (%s,%s,%s,%s,%s,%s,'started')",
                (request_id, run_id, attempt_id, provider, request.method, request.url.host + request.url.path))
            await event(conn, run_id, "http.started", "started", execution_id=attempt["execution_id"], metadata={"request_id": request_id, "provider": provider})
        try:
            response = await self.inner.handle_async_request(request)
            await response.aread()
        except asyncio.CancelledError as cancelled:
            try:
                await self.finish(run_id, request_id, "unknown", None, "cancelled_outcome_unknown")
            except Exception as storage_error:
                raise cancelled from storage_error
            raise
        except httpx.TransportError:
            await self.finish(run_id, request_id, "unknown", None, "transport_outcome_unknown")
            raise
        await self.finish(run_id, request_id, "completed", response.status_code, None)
        return response

    async def finish(self, run_id, request_id, status, http_status, error_code):
        await self.lease.check()
        async with self.db.transaction() as conn:
            await conn.execute("SELECT run_id FROM studio.runs WHERE run_id=%s FOR UPDATE", (run_id,))
            changed = await (await conn.execute("UPDATE studio.http_requests SET status=%s,http_status=%s,error_code=%s,finished_at=now() WHERE request_id=%s AND status='started' RETURNING run_id", (status, http_status, error_code, request_id))).fetchone()
            if changed is not None:
                await event(conn, run_id, "http." + status, status, metadata={"request_id": request_id, "http_status": http_status})

    async def aclose(self):
        await self.inner.aclose()
