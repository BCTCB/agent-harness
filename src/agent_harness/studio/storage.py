"""PostgreSQL 17 connections, explicit checksummed migrations and scheduler lease."""

import asyncio
from contextlib import asynccontextmanager
import hashlib
from importlib.resources import files

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .errors import StudioError, StudioStartupError

LOCK_NAMESPACE = 1095258963
MIGRATION_LOCK = 1
SCHEDULER_LOCK = 2


def migrations():
    directory = files("agent_harness.studio").joinpath("migrations")
    return [(item.name, item.read_text(encoding="utf-8"))
            for item in sorted(directory.iterdir(), key=lambda p: p.name) if item.name.endswith(".sql")]


async def require_postgres17(conn):
    if not 170000 <= conn.info.server_version < 180000:
        raise StudioStartupError("Studio requires PostgreSQL 17; no alternate storage is used")


async def migrate(database_url):
    async with await psycopg.AsyncConnection.connect(database_url, autocommit=True, row_factory=dict_row, connect_timeout=3) as conn:
        await require_postgres17(conn)
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_NAMESPACE, MIGRATION_LOCK))
            await conn.execute("CREATE SCHEMA IF NOT EXISTS studio")
            await conn.execute("CREATE TABLE IF NOT EXISTS studio.schema_migrations (version TEXT PRIMARY KEY, checksum CHAR(64) NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
            applied = {r["version"]: r["checksum"] for r in await (await conn.execute("SELECT version, checksum FROM studio.schema_migrations")).fetchall()}
            expected = dict(migrations())
            if applied.keys() - expected.keys():
                raise StudioStartupError("Database has unsupported migration versions")
            for version, sql in expected.items():
                digest = hashlib.sha256(sql.encode()).hexdigest()
                if version in applied:
                    if applied[version] != digest:
                        raise StudioStartupError("Applied migration checksum does not match the package")
                else:
                    await conn.execute(sql, prepare=False)
                    await conn.execute("INSERT INTO studio.schema_migrations(version, checksum) VALUES (%s, %s)", (version, digest))


class Database:
    def __init__(self, settings):
        self.pool = AsyncConnectionPool(settings.database_url, min_size=1, max_size=settings.pool_size,
                                        timeout=3, open=False, kwargs={"autocommit": True, "row_factory": dict_row, "connect_timeout": 3})

    async def open(self):
        try:
            await self.pool.open(wait=True, timeout=4)
            async with self.transaction() as conn:
                await require_postgres17(conn)
                exists = await (await conn.execute("SELECT to_regclass('studio.schema_migrations') AS table_name")).fetchone()
                if exists["table_name"] is None:
                    raise StudioStartupError("Studio migrations are required; run agent-harness-studio migrate")
                actual = {r["version"]: r["checksum"] for r in await (await conn.execute("SELECT version, checksum FROM studio.schema_migrations")).fetchall()}
                expected = {name: hashlib.sha256(sql.encode()).hexdigest() for name, sql in migrations()}
                if actual != expected:
                    raise StudioStartupError("Studio migration versions/checksums do not match; run the explicit migration command")
        except BaseException:
            await self.pool.close()
            raise

    async def close(self):
        await self.pool.close()

    @asynccontextmanager
    async def transaction(self):
        async with self.pool.connection() as conn:
            async with conn.transaction():
                yield conn


class SchedulerLease:
    """A dedicated session connection, never borrowed from the business pool."""
    def __init__(self, database_url):
        self.database_url = database_url
        self.connection = None
        self.held = False
        self._lock = asyncio.Lock()

    async def acquire(self):
        conn = await psycopg.AsyncConnection.connect(self.database_url, autocommit=True, row_factory=dict_row, connect_timeout=3)
        try:
            row = await (await conn.execute("SELECT pg_try_advisory_lock(%s, %s) AS acquired", (LOCK_NAMESPACE, SCHEDULER_LOCK))).fetchone()
            if not row["acquired"]:
                raise StudioStartupError("Another scheduler owns this database's studio schema")
        except BaseException:
            await conn.close()
            raise
        self.connection, self.held = conn, True

    async def check(self):
        async with self._lock:
            if not self.held:
                raise StudioError(503, "scheduler_lock_lost", "Studio scheduler ownership is unavailable")
            try:
                await self.connection.execute("SELECT 1")
            except psycopg.Error:
                self.held = False
                raise StudioError(503, "scheduler_lock_lost", "Studio scheduler connection was lost") from None

    async def close(self):
        self.held = False
        if self.connection is not None:
            await self.connection.close()


async def event(conn, run_id, kind, status, *, execution_id=None, node_id=None, metadata=None):
    from psycopg.types.json import Jsonb
    row = await (await conn.execute("UPDATE studio.runs SET sequence=sequence+1 WHERE run_id=%s RETURNING sequence", (run_id,))).fetchone()
    await conn.execute("INSERT INTO studio.run_events(run_id, sequence, kind, execution_id, node_id, status, metadata) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                       (run_id, row["sequence"], kind, execution_id, node_id, status, Jsonb({} if metadata is None else metadata)))


async def visible_application(conn, application_id, *, lock=False):
    sql = "SELECT * FROM studio.applications WHERE id=%s AND deleted_at IS NULL" + (" FOR UPDATE" if lock else "")
    row = await (await conn.execute(sql, (application_id,))).fetchone()
    if row is None:
        raise StudioError(404, "application_not_found", "Application does not exist")
    return row
