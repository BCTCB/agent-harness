"""Replay committed per-task metadata; disconnecting never cancels a job."""

import asyncio
import json
import time

from fastapi.encoders import jsonable_encoder
import psycopg
from psycopg_pool import PoolTimeout
from starlette.responses import StreamingResponse

from .errors import StudioError


async def event_stream(request, jobs, run_id, after, last_event_id):
    if last_event_id is not None:
        try:
            parsed = int(last_event_id)
        except ValueError:
            raise StudioError(422, "invalid_event_cursor", "Last-Event-ID must be a nonnegative integer") from None
        if parsed < 0:
            raise StudioError(422, "invalid_event_cursor", "Last-Event-ID must be a nonnegative integer")
        after = max(after, parsed)
    run = await jobs.get(run_id)
    if after > run["sequence"]:
        raise StudioError(409, "invalid_event_cursor", "Event cursor is ahead of this task's committed sequence")

    async def generate():
        cursor, heartbeat = after, time.monotonic()
        yield ": connected\n\n"
        try:
            while not await request.is_disconnected():
                rows = await jobs.events(run_id, cursor)
                for row in rows:
                    cursor = row["sequence"]
                    yield "id: " + str(cursor) + "\nevent: update\ndata: " + json.dumps(jsonable_encoder(row), separators=(",", ":"), ensure_ascii=False) + "\n\n"
                current = await jobs.get(run_id)
                if current["status"] not in {"accepted", "running"} and cursor >= current["sequence"]:
                    yield "event: end\ndata: " + json.dumps({"run_id": run_id, "sequence": cursor, "status": current["status"]}) + "\n\n"
                    return
                if time.monotonic() - heartbeat >= 10:
                    yield ": heartbeat\n\n"
                    heartbeat = time.monotonic()
                await asyncio.sleep(0.2)
        except (psycopg.Error, PoolTimeout):
            yield 'event: stream-error\ndata: {"code":"storage_unavailable","message":"Event storage is unavailable"}\n\n'
    return StreamingResponse(generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
