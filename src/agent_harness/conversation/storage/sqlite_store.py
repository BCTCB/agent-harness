"""Thread-bound SQLite storage with short, non-awaiting transactions.

One store owns a database file at a time (also across processes). A sidecar
advisory lock makes startup interruption recovery safe for active runtimes.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading

from agent_harness.conversation.errors import SessionBusyError, SessionStoreError
from agent_harness.conversation.execution.messages import AgentCall, ConversationMessage
from agent_harness.conversation.storage.sessions import Session, Turn, TurnResult
from agent_harness.conversation.storage.snapshots import (
    DefinitionSnapshot,
    SessionEvent,
    SessionExport,
    decode_record,
    validate_team_snapshot,
)
from agent_harness.conversation.definitions.specs import NonBlankText
from agent_harness.conversation.delivery import DeliveryRecord, validate_delivery_audit
from agent_harness.conversation.delivery.quality import ContentCheck


class _StoredTurn(TurnResult):
    """The same turn fields, with traces stored in their relational tables."""
    user_message: NonBlankText
    content_requirements: tuple[ContentCheck, ...] = ()
    delivery_checks: tuple[DeliveryRecord, ...] = ()


_MIGRATION_1 = (
    """CREATE TABLE definition_snapshots (
        session_id TEXT PRIMARY KEY, snapshot_version TEXT NOT NULL,
        definition_version TEXT NOT NULL, runtime_version TEXT NOT NULL,
        content_hash TEXT NOT NULL, data TEXT NOT NULL)""",
    """CREATE TABLE sessions (
        session_id TEXT PRIMARY KEY REFERENCES definition_snapshots(session_id),
        created_at TEXT NOT NULL, closed INTEGER NOT NULL CHECK(closed IN (0,1)))""",
    """CREATE TABLE agent_specs (
        session_id TEXT NOT NULL REFERENCES sessions(session_id), agent_id TEXT NOT NULL,
        data TEXT NOT NULL, PRIMARY KEY(session_id, agent_id))""",
    """CREATE TABLE turns (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, turn_id TEXT NOT NULL UNIQUE,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        status TEXT NOT NULL CHECK(status IN ('running','completed','failed','cancelled','interrupted')),
        data TEXT NOT NULL)""",
    "CREATE UNIQUE INDEX one_running_turn ON turns(session_id) WHERE status = 'running'",
    "CREATE INDEX turns_by_session ON turns(session_id, sequence)",
    """CREATE TABLE agent_calls (
        call_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        position INTEGER NOT NULL, data TEXT NOT NULL, UNIQUE(turn_id, position))""",
    """CREATE TABLE messages (
        message_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL REFERENCES turns(turn_id),
        call_id TEXT NOT NULL REFERENCES agent_calls(call_id),
        position INTEGER NOT NULL, data TEXT NOT NULL, UNIQUE(turn_id, position))""",
    """CREATE TABLE events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL REFERENCES sessions(session_id),
        turn_id TEXT REFERENCES turns(turn_id), kind TEXT NOT NULL, created_at TEXT NOT NULL)""",
)


class SQLiteSessionStore:
    schema_version = 1

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self._thread = threading.get_ident()
        self._connection = None
        self._lock_file = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._lock_file = self.path.with_name(self.path.name + ".lock").open("a+b")
            self._lock_database()
            # No busy wait on the event loop. Foreign locks fail safely and can be
            # retried by the host; they never trigger model request retries.
            self._connection = sqlite3.connect(str(self.path), isolation_level=None, timeout=0)
            self._connection.row_factory = sqlite3.Row
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._connection.execute("PRAGMA synchronous = FULL")
            self._migrate()
            self._recover_interrupted()
        except BaseException as error:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
            if self._lock_file is not None:
                self._lock_file.close()
                self._lock_file = None
            if isinstance(error, (sqlite3.Error, OSError)):
                raise SessionStoreError("storage_unavailable") from None
            raise

    def _lock_database(self):
        try:
            if os.name == "nt":
                import msvcrt
                self._lock_file.write(b"\0")
                self._lock_file.flush()
                self._lock_file.seek(0)
                msvcrt.locking(self._lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SessionStoreError("database_in_use") from None

    def _check_open(self):
        if threading.get_ident() != self._thread:
            raise SessionStoreError("store_wrong_thread")
        if self._connection is None:
            raise SessionStoreError("store_closed")

    @contextmanager
    def _transaction(self, *, write=False):
        self._check_open()
        connection = self._connection
        try:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.execute("COMMIT")
        except BaseException as error:
            if connection.in_transaction:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    raise SessionStoreError("storage_unavailable") from None
            if isinstance(error, sqlite3.Error):
                raise SessionStoreError("storage_unavailable") from None
            raise

    def _migrate(self):
        with self._transaction(write=True) as db:
            current = db.execute("PRAGMA user_version").fetchone()[0]
            if current not in (0, self.schema_version):
                raise SessionStoreError("unsupported_database_version")
            if current == 0:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                    raise SessionStoreError("unversioned_database")
                for statement in _MIGRATION_1:
                    db.execute(statement)
                db.execute("PRAGMA user_version = 1")
            required = {"sessions", "definition_snapshots", "agent_specs", "turns", "messages", "agent_calls", "events"}
            present = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not required.issubset(present):
                raise SessionStoreError("invalid_database_schema")

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    def _event(self, db, session_id, kind, *, turn_id=None, created_at=None):
        db.execute("INSERT INTO events(session_id,turn_id,kind,created_at) VALUES (?,?,?,?)",
                   (session_id, turn_id, kind, created_at or self._now()))

    @staticmethod
    def _turn_data(turn):
        return turn.model_dump_json(exclude={"calls", "messages"})

    def _read_session(self, db, session_id):
        row = db.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if row is None:
            raise SessionStoreError("session_not_found")
        stored = db.execute("SELECT * FROM definition_snapshots WHERE session_id=?", (session_id,)).fetchone()
        if stored is None:
            raise SessionStoreError("invalid_stored_data")
        snapshot = decode_record(DefinitionSnapshot, stored["data"])
        validate_team_snapshot(snapshot.team)
        if (snapshot.team.source is not None or any(agent.source is not None for agent in snapshot.team.agents) or
                (stored["snapshot_version"], stored["definition_version"], stored["runtime_version"], stored["content_hash"]) !=
                (snapshot.snapshot_version, snapshot.definition_version, snapshot.runtime_version, snapshot.team.content_hash)):
            raise SessionStoreError("invalid_stored_data")
        agents = db.execute("SELECT agent_id,data FROM agent_specs WHERE session_id=? ORDER BY agent_id", (session_id,)).fetchall()
        if [(item["agent_id"], item["data"]) for item in agents] != [(agent.id, agent.model_dump_json()) for agent in snapshot.team.agents]:
            raise SessionStoreError("snapshot_hash_mismatch")
        session = decode_record(Session, json.dumps({"session_id": row["session_id"], "created_at": row["created_at"],
            "closed": bool(row["closed"]), "team": snapshot.team.model_dump(mode="json")}))
        return session, snapshot

    def _read_turn(self, db, turn_id):
        row = db.execute("SELECT * FROM turns WHERE turn_id=?", (turn_id,)).fetchone()
        if row is None:
            raise SessionStoreError("turn_not_found")
        base = decode_record(_StoredTurn, row["data"])
        calls = tuple(decode_record(AgentCall, item["data"]) for item in
                      db.execute("SELECT data FROM agent_calls WHERE turn_id=? ORDER BY position", (turn_id,)))
        messages = tuple(decode_record(ConversationMessage, item["data"]) for item in
                         db.execute("SELECT data FROM messages WHERE turn_id=? ORDER BY position", (turn_id,)))
        # Decode with traces in one validation pass (the count includes calls).
        data = base.model_dump(mode="json")
        data.update(calls=[call.model_dump(mode="json") for call in calls],
                    messages=[message.model_dump(mode="json") for message in messages])
        turn = decode_record(Turn, json.dumps(data))
        if (turn.turn_id, turn.session_id, turn.status) != (row["turn_id"], row["session_id"], row["status"]):
            raise SessionStoreError("invalid_stored_data")
        try:
            session, _ = self._read_session(db, turn.session_id)
            validate_delivery_audit(turn, session.team.delivery)
        except ValueError:
            raise SessionStoreError("invalid_delivery_audit") from None
        return turn

    def _recover_interrupted(self):
        with self._transaction(write=True) as db:
            for row in db.execute("SELECT turn_id FROM turns WHERE status='running'").fetchall():
                turn = self._read_turn(db, row[0])
                self._read_session(db, turn.session_id)
                terminal = Turn.model_validate({**turn.model_dump(), "status": "interrupted", "finished_at": datetime.now(timezone.utc),
                    "error_code": "interrupted", "error_message": "The process stopped before the turn was committed."})
                db.execute("UPDATE turns SET status=?,data=? WHERE turn_id=?", (terminal.status, self._turn_data(terminal), turn.turn_id))
                self._event(db, turn.session_id, "turn_interrupted", turn_id=turn.turn_id)

    async def create_session(self, session: Session) -> None:
        snapshot = DefinitionSnapshot.capture(session.team)
        with self._transaction(write=True) as db:
            if db.execute("SELECT 1 FROM sessions WHERE session_id=?", (session.session_id,)).fetchone():
                raise SessionStoreError("duplicate_session_id")
            db.execute("INSERT INTO definition_snapshots VALUES (?,?,?,?,?,?)", (session.session_id, snapshot.snapshot_version,
                snapshot.definition_version, snapshot.runtime_version, snapshot.team.content_hash, snapshot.model_dump_json()))
            db.execute("INSERT INTO sessions VALUES (?,?,?)", (session.session_id, session.created_at.isoformat(), int(session.closed)))
            db.executemany("INSERT INTO agent_specs VALUES (?,?,?)", [(session.session_id, agent.id, agent.model_dump_json()) for agent in snapshot.team.agents])
            self._event(db, session.session_id, "session_created", created_at=session.created_at.isoformat())

    async def get_session(self, session_id: str) -> Session:
        with self._transaction() as db:
            return self._read_session(db, session_id)[0]

    async def list_sessions(self) -> tuple[Session, ...]:
        with self._transaction() as db:
            return tuple(self._read_session(db, row[0])[0] for row in db.execute("SELECT session_id FROM sessions ORDER BY rowid").fetchall())

    async def close_session(self, session_id: str) -> None:
        with self._transaction(write=True) as db:
            session, _ = self._read_session(db, session_id)
            if db.execute("SELECT 1 FROM turns WHERE session_id=? AND status='running'", (session_id,)).fetchone():
                raise SessionBusyError
            if not session.closed:
                db.execute("UPDATE sessions SET closed=1 WHERE session_id=?", (session_id,))
                self._event(db, session_id, "session_closed")

    async def reopen_session(self, session_id: str) -> Session:
        with self._transaction(write=True) as db:
            session, _ = self._read_session(db, session_id)
            if db.execute("SELECT 1 FROM turns WHERE session_id=? AND status='running'", (session_id,)).fetchone():
                raise SessionBusyError
            db.execute("UPDATE sessions SET closed=0 WHERE session_id=?", (session_id,))
            self._event(db, session_id, "session_reopened")
            return session.model_copy(update={"closed": False})

    async def begin_turn(self, turn: Turn) -> None:
        with self._transaction(write=True) as db:
            session, _ = self._read_session(db, turn.session_id)
            if session.closed:
                raise SessionStoreError("session_closed")
            if db.execute("SELECT 1 FROM turns WHERE session_id=? AND status='running'", (turn.session_id,)).fetchone():
                raise SessionBusyError
            if db.execute("SELECT 1 FROM turns WHERE turn_id=?", (turn.turn_id,)).fetchone():
                raise SessionStoreError("duplicate_turn_id")
            if turn.status != "running" or turn.calls or turn.messages or turn.model_calls:
                raise SessionStoreError("invalid_turn_state")
            db.execute("INSERT INTO turns(turn_id,session_id,status,data) VALUES (?,?,?,?)",
                       (turn.turn_id, turn.session_id, turn.status, self._turn_data(turn)))
            self._event(db, turn.session_id, "turn_started", turn_id=turn.turn_id, created_at=turn.started_at.isoformat())

    async def finish_turn(self, turn: Turn) -> None:
        with self._transaction(write=True) as db:
            previous = self._read_turn(db, turn.turn_id)
            if previous.status != "running":
                raise SessionStoreError("turn_already_finished")
            if (turn.status == "running" or turn.session_id != previous.session_id or
                    turn.user_message != previous.user_message or turn.started_at != previous.started_at or
                    turn.content_requirements != previous.content_requirements):
                raise SessionStoreError("invalid_turn_transition")
            try:
                session, _ = self._read_session(db, turn.session_id)
                validate_delivery_audit(turn, session.team.delivery)
            except ValueError:
                raise SessionStoreError("invalid_delivery_audit") from None
            for position, call in enumerate(turn.calls):
                db.execute("INSERT INTO agent_calls VALUES (?,?,?,?)", (call.call_id, turn.turn_id, position, call.model_dump_json()))
            for position, message in enumerate(turn.messages):
                db.execute("INSERT INTO messages VALUES (?,?,?,?,?)", (message.message_id, turn.turn_id, message.call_id,
                                                                       position, message.model_dump_json()))
            db.execute("UPDATE turns SET status=?,data=? WHERE turn_id=?", (turn.status, self._turn_data(turn), turn.turn_id))
            self._event(db, turn.session_id, "turn_" + turn.status, turn_id=turn.turn_id, created_at=turn.finished_at.isoformat())

    async def get_turn(self, turn_id: str) -> Turn:
        with self._transaction() as db:
            return self._read_turn(db, turn_id)

    async def list_turns(self, session_id: str) -> tuple[Turn, ...]:
        with self._transaction() as db:
            self._read_session(db, session_id)
            return tuple(self._read_turn(db, row[0]) for row in db.execute(
                "SELECT turn_id FROM turns WHERE session_id=? ORDER BY sequence", (session_id,)).fetchall())

    async def export_session(self, session_id: str) -> SessionExport:
        with self._transaction() as db:
            session, snapshot = self._read_session(db, session_id)
            turns = tuple(self._read_turn(db, row[0]) for row in db.execute(
                "SELECT turn_id FROM turns WHERE session_id=? ORDER BY sequence", (session_id,)).fetchall())
            events = tuple(decode_record(SessionEvent, json.dumps(dict(row))) for row in db.execute(
                "SELECT * FROM events WHERE session_id=? ORDER BY event_id", (session_id,)))
            return SessionExport(session_id=session.session_id, created_at=session.created_at, closed=session.closed,
                                 snapshot=snapshot, turns=turns, events=events)

    async def aclose(self) -> None:
        if threading.get_ident() != self._thread:
            raise SessionStoreError("store_wrong_thread")
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        if self._lock_file is not None:
            self._lock_file.close()
            self._lock_file = None

    async def __aenter__(self):
        self._check_open()
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        await self.aclose()
