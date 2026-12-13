"""Durable snapshots, transaction boundaries and real process restart recovery."""

import asyncio
from contextlib import asynccontextmanager, closing
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import patch
import unittest

from agent_harness.conversation import (AgentFactory, AgentInitializationError, AgentLifecycleError, ConversationRuntime,
    RuntimeServices, Session, SessionBusyError, SessionExport, SessionStoreError, SQLiteSessionStore,
    Turn, load_definition)
from agent_harness.conversation.storage import sqlite_store


NOW = datetime(2026, 11, 19, tzinfo=timezone.utc)
SECRET = "TEST_ONLY_PRIVATE_RUNTIME_CREDENTIAL_7291"


class Client:
    def __init__(self):
        self.api_key = SECRET
        self.requests = []
        self.handler = None

    async def generate(self, instruction, data, *, schema=None):
        self.requests.append((instruction, deepcopy(data)))
        if self.handler is not None:
            return await self.handler(instruction, data, schema=schema)
        await asyncio.sleep(0)
        return json.dumps({"action": "reply", "content": "Reply to " + data["task"]})


class PersistenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db_path = self.root / "data" / "conversation.sqlite3"
        self.definition_path = self.root / "definitions" / "team.json"
        self.write_package()

    def write_package(self, *, prompt="ORIGINAL_ROLE_PROMPT", history="user_visible"):
        folder = self.definition_path.parent
        (folder / "agents").mkdir(parents=True, exist_ok=True)
        (folder / "prompts").mkdir(exist_ok=True)
        (folder / "prompts" / "entry.md").write_text(prompt, encoding="utf-8")
        self.definition_path.write_text(json.dumps({"id": "portable_team", "entry_agent": "cedar"}), encoding="utf-8")
        for role in ("cedar", "otter"):
            spec = {"id": role, "description": "Role " + role,
                    "prompt": {"file": "../prompts/entry.md"} if role == "cedar" else {"text": "PEER_PROMPT"},
                    "context": {"history": history},
                    "collaboration": {"allowed_recipients": ["otter"] if role == "cedar" else []}}
            (folder / "agents" / (role + ".agent.json")).write_text(json.dumps(spec), encoding="utf-8")

    def definition(self):
        return load_definition(self.definition_path, model_profiles={"default"})

    def store(self):
        store = SQLiteSessionStore(self.db_path)
        self.addAsyncCleanup(store.aclose)
        return store

    async def runtime(self, *, store=None, client=None, services=None, factory=None):
        store = store if store is not None else self.store()
        client = client if client is not None else Client()
        runtime = ConversationRuntime(services if services is not None else RuntimeServices({"default": client}),
                                      store=store, factory=factory)
        self.addAsyncCleanup(runtime.aclose)
        return runtime, store, client

    def running(self, session_id, turn_id="turn"):
        return Turn(session_id=session_id, turn_id=turn_id, status="running", started_at=NOW, user_message="Question")

    def completed(self, running):
        return Turn.model_validate({**running.model_dump(), "status": "completed", "finished_at": NOW, "reply": "Answer"})

    def sql(self, statement, parameters=()):
        with closing(sqlite3.connect(self.db_path)) as db, db:
            return db.execute(statement, parameters).fetchall()

    async def restart(self, runtime, store):
        await runtime.aclose()
        await store.aclose()
        return await self.runtime()

    async def test_restart_recreates_instances_and_continues_only_completed_history(self):
        runtime, store, _ = await self.runtime()
        session = await runtime.create_session(self.definition())
        old_ids = [agent.instance_id for agent in runtime._registries[session.session_id].agents]
        first = await runtime.respond(session.session_id, "First")
        runtime, store, client = await self.restart(runtime, store)
        restored = await runtime.restore_session(session.session_id)
        self.assertEqual((restored.session_id, restored.created_at, restored.team.content_hash),
                         (session.session_id, session.created_at, session.team.content_hash))
        self.assertFalse(restored.closed)
        self.assertEqual([agent.agent_id for agent in runtime._registries[session.session_id].agents], ["cedar", "otter"])
        self.assertTrue(set(old_ids).isdisjoint(agent.instance_id for agent in runtime._registries[session.session_id].agents))
        self.assertEqual(client.requests, [])
        second = await runtime.respond(session.session_id, "Second")
        self.assertEqual(second.status, "completed")
        self.assertEqual(client.requests[0][1]["history"], [{"user": "First", "assistant": first.reply}])
        self.assertEqual([turn.status for turn in await store.list_turns(session.session_id)], ["completed", "completed"])

    async def test_modified_and_deleted_external_files_do_not_change_old_snapshot(self):
        runtime, store, _ = await self.runtime()
        old = await runtime.create_session(self.definition())
        self.write_package(prompt="NEW_ROLE_PROMPT")
        new_team = self.definition()
        runtime, store, client = await self.restart(runtime, store)
        await runtime.restore_session(old.session_id)
        new = await runtime.create_session(new_team)
        for path in self.definition_path.parent.rglob("*"):
            if path.is_file():
                path.unlink()
        await runtime.respond(old.session_id, "Old")
        await runtime.respond(new.session_id, "New")
        self.assertTrue(client.requests[0][0].startswith("ORIGINAL_ROLE_PROMPT\n"))
        self.assertTrue(client.requests[1][0].startswith("NEW_ROLE_PROMPT\n"))
        self.assertNotEqual(old.team.content_hash, new.team.content_hash)
        self.assertIsNone((await store.get_session(old.session_id)).team.source)

    async def test_start_is_durable_and_no_write_transaction_is_held_during_model_wait(self):
        runtime, store, client = await self.runtime()
        session = await runtime.create_session(self.definition())
        async def inspect(*args, **kwargs):
            self.assertEqual(self.sql("SELECT status FROM turns"), [("running",)])
            self.assertFalse(store._connection.in_transaction)
            with closing(sqlite3.connect(self.db_path, timeout=0)) as other:
                other.execute("BEGIN IMMEDIATE")
                other.rollback()
            return '{"action":"reply","content":"Durable answer"}'
        client.handler = inspect
        result = await runtime.respond(session.session_id, "Question")
        self.assertEqual(result.status, "completed")
        self.assertEqual(self.sql("SELECT status FROM turns"), [("completed",)])
        self.assertEqual(len((await store.export_session(session.session_id)).turns), 1)

    async def test_delegation_calls_messages_and_direct_return_relations_survive_restart(self):
        runtime, store, client = await self.runtime()
        session = await runtime.create_session(self.definition())
        async def delegate(_, data, **kwargs):
            if data["agent_id"] == "otter":
                return '{"action":"reply","content":"PRIVATE_PEER_REPLY"}'
            if not data.get("delegation_results"):
                return '{"action":"delegate","recipient":"otter","content":"Peer question"}'
            return '{"action":"reply","content":"ENTRY_FINAL"}'
        client.handler = delegate
        result = await runtime.respond(session.session_id, "Question")
        before = await store.get_turn(result.turn_id)
        self.assertEqual((result.model_calls, result.reply), (3, "ENTRY_FINAL"))
        runtime, store, client = await self.restart(runtime, store)
        await runtime.restore_session(session.session_id)
        after = await store.get_turn(result.turn_id)
        self.assertEqual(before, after)
        self.assertEqual(after.calls[1].parent_call_id, after.calls[0].call_id)
        self.assertEqual(after.calls[2].previous_call_id, after.calls[0].call_id)
        self.assertEqual([item.recipient for item in after.messages], ["cedar", "otter", "cedar", None])
        await runtime.respond(session.session_id, "Next")
        self.assertEqual(client.requests[0][1]["history"], [{"user": "Question", "assistant": "ENTRY_FINAL"}])
        self.assertNotIn("PRIVATE_PEER_REPLY", json.dumps(client.requests))

    async def test_failure_has_no_final_reply_and_is_not_replayed_or_added_to_history(self):
        runtime, store, client = await self.runtime()
        session = await runtime.create_session(self.definition())
        async def fail(*args, **kwargs):
            raise RuntimeError(SECRET)
        client.handler = fail
        failed = await runtime.respond(session.session_id, "Failed input")
        self.assertEqual((failed.status, failed.reply), ("failed", None))
        runtime, store, client = await self.restart(runtime, store)
        await runtime.restore_session(session.session_id)
        self.assertEqual(client.requests, [])
        await runtime.respond(session.session_id, "Next")
        self.assertNotIn("history", client.requests[0][1])
        trace = await store.get_turn(failed.turn_id)
        self.assertFalse(any(message.kind == "reply" and message.recipient is None for message in trace.messages))
        self.assertNotIn(SECRET, (await store.export_session(session.session_id)).model_dump_json())

    async def test_cancellation_is_saved_without_reply_and_not_replayed(self):
        started = asyncio.Event()
        runtime, store, client = await self.runtime()
        session = await runtime.create_session(self.definition())
        async def blocked(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
        client.handler = blocked
        pending = asyncio.create_task(runtime.respond(session.session_id, "Cancelled input"))
        await asyncio.wait_for(started.wait(), 1)
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        runtime, store, client = await self.restart(runtime, store)
        await runtime.restore_session(session.session_id)
        turns = await store.list_turns(session.session_id)
        self.assertEqual((turns[0].status, turns[0].reply, turns[0].calls[0].status), ("cancelled", None, "cancelled"))
        self.assertEqual(client.requests, [])
        await runtime.respond(session.session_id, "New input")
        self.assertNotIn("history", client.requests[0][1])

    async def test_actual_process_crash_is_interrupted_exactly_once_without_model_replay(self):
        state = self.root / "crashed-session.json"
        script = '''
import asyncio, json, os, sqlite3, sys
from contextlib import closing
from pathlib import Path
from agent_harness.conversation import ConversationRuntime, RuntimeServices, SQLiteSessionStore, load_definition
class CrashClient:
    async def generate(self, *args, **kwargs):
        with closing(sqlite3.connect(sys.argv[1])) as db:
            assert db.execute("SELECT status FROM turns").fetchall() == [("running",)]
        os._exit(23)
async def main():
    store = SQLiteSessionStore(sys.argv[1])
    runtime = ConversationRuntime(RuntimeServices({"default": CrashClient()}), store=store)
    session = await runtime.create_session(load_definition(sys.argv[2], model_profiles={"default"}))
    Path(sys.argv[3]).write_text(json.dumps({"session_id": session.session_id}))
    await runtime.respond(session.session_id, "Crashed input")
asyncio.run(main())
'''
        result = await asyncio.to_thread(subprocess.run,
            [sys.executable, "-I", "-c", script, str(self.db_path), str(self.definition_path), str(state)],
            env={**os.environ, "LANGFUSE_TRACING_ENABLED": "false"}, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 23, result.stderr)
        session_id = json.loads(state.read_text())["session_id"]
        runtime, store, client = await self.runtime()
        interrupted = (await store.list_turns(session_id))[0]
        self.assertEqual((interrupted.status, interrupted.error_code, interrupted.reply), ("interrupted", "interrupted", None))
        await runtime.restore_session(session_id)
        self.assertEqual(client.requests, [])
        await runtime.respond(session_id, "Continue")
        self.assertNotIn("history", client.requests[0][1])
        runtime, store, client = await self.restart(runtime, store)
        await runtime.restore_session(session_id)
        export = await store.export_session(session_id)
        self.assertEqual([turn.status for turn in export.turns], ["interrupted", "completed"])
        self.assertEqual(sum(event.kind == "turn_interrupted" for event in export.events), 1)
        self.assertEqual(sum(message.kind == "reply" and message.recipient is None for turn in export.turns for message in turn.messages), 1)

    async def test_completed_session_from_another_process_restores_without_replaying_reply(self):
        script = '''
import asyncio, json, sys
from agent_harness.conversation import ConversationRuntime, RuntimeServices, SQLiteSessionStore, load_definition
class Client:
    async def generate(self, *args, **kwargs):
        return '{"action":"reply","content":"Saved process reply"}'
async def main():
    async with SQLiteSessionStore(sys.argv[1]) as store:
        async with ConversationRuntime(RuntimeServices({"default": Client()}), store=store) as runtime:
            session = await runtime.create_session(load_definition(sys.argv[2], model_profiles={"default"}))
            await runtime.respond(session.session_id, "Previous process question")
            print(json.dumps({"session_id": session.session_id}))
asyncio.run(main())
'''
        result = await asyncio.to_thread(subprocess.run,
            [sys.executable, "-I", "-c", script, str(self.db_path), str(self.definition_path)],
            env={**os.environ, "LANGFUSE_TRACING_ENABLED": "false"}, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        session_id = json.loads(result.stdout)["session_id"]
        runtime, store, client = await self.runtime()
        await runtime.restore_session(session_id)
        self.assertEqual(client.requests, [])
        await runtime.respond(session_id, "Continue here")
        self.assertEqual(client.requests[0][1]["history"],
                         [{"user": "Previous process question", "assistant": "Saved process reply"}])
        self.assertEqual(len(await store.list_turns(session_id)), 2)

    async def test_two_concurrent_sessions_sharing_client_remain_isolated_after_restart(self):
        runtime, store, _ = await self.runtime()
        first, second = await asyncio.gather(runtime.create_session(self.definition()), runtime.create_session(self.definition()))
        await asyncio.gather(runtime.respond(first.session_id, "PRIVATE_A"), runtime.respond(second.session_id, "PRIVATE_B"))
        runtime, store, client = await self.restart(runtime, store)
        await asyncio.gather(runtime.restore_session(first.session_id), runtime.restore_session(second.session_id))
        await asyncio.gather(runtime.respond(first.session_id, "FOLLOW_A"), runtime.respond(second.session_id, "FOLLOW_B"))
        for _, data in client.requests:
            private = "PRIVATE_A" if data["task"] == "FOLLOW_A" else "PRIVATE_B"
            self.assertEqual(data["history"], [{"user": private, "assistant": "Reply to " + private}])
        self.assertEqual(len(await store.list_sessions()), 2)

    async def test_same_session_busy_is_enforced_by_database_without_second_request(self):
        store = self.store()
        session = Session(session_id="session", team=self.definition(), created_at=NOW)
        await store.create_session(session)
        await store.begin_turn(self.running(session.session_id))
        for action in (store.begin_turn(self.running(session.session_id, "second")),
                       store.close_session(session.session_id), store.reopen_session(session.session_id)):
            with self.assertRaises(SessionBusyError):
                await action
        self.assertEqual(len(await store.list_turns(session.session_id)), 1)

    async def test_failed_completed_transaction_rolls_back_state_reply_and_event(self):
        store = self.store()
        await store.create_session(Session(session_id="session", team=self.definition(), created_at=NOW))
        running = self.running("session")
        await store.begin_turn(running)
        self.sql("CREATE TRIGGER reject_completed BEFORE INSERT ON events WHEN NEW.kind='turn_completed' BEGIN SELECT RAISE(ABORT,'PRIVATE_DATABASE_DETAIL'); END")
        with self.assertRaises(SessionStoreError) as error:
            await store.finish_turn(self.completed(running))
        self.assertNotIn("PRIVATE_DATABASE_DETAIL", str(error.exception))
        unchanged = await store.get_turn(running.turn_id)
        self.assertEqual((unchanged.status, unchanged.reply), ("running", None))
        self.assertEqual(self.sql("SELECT count(*) FROM events WHERE kind='turn_completed'"), [(0,)])
        self.sql("DROP TRIGGER reject_completed")
        await store.finish_turn(self.completed(running))
        with self.assertRaises(SessionStoreError):
            await store.finish_turn(self.completed(running))
        self.assertEqual(self.sql("SELECT count(*) FROM events WHERE kind='turn_completed'"), [(1,)])

    async def test_runtime_commit_failure_rolls_back_trace_then_saves_failure_without_final_message(self):
        runtime, store, _ = await self.runtime()
        session = await runtime.create_session(self.definition())
        self.sql("CREATE TRIGGER reject_completed BEFORE INSERT ON events WHEN NEW.kind='turn_completed' BEGIN SELECT RAISE(ABORT,'reject'); END")
        result = await runtime.respond(session.session_id, "Question")
        self.assertEqual((result.status, result.reply, result.error_code), ("failed", None, "storage_error"))
        turn = await store.get_turn(result.turn_id)
        self.assertEqual((len(turn.calls), len(turn.messages)), (1, 1))
        self.assertEqual(turn.messages[0].kind, "request")
        self.assertEqual([row[0] for row in self.sql("SELECT kind FROM events WHERE turn_id=? ORDER BY event_id", (result.turn_id,))],
                         ["turn_started", "turn_failed"])

    async def test_total_write_failure_keeps_running_until_next_startup_and_never_reports_success(self):
        store = self.store()
        runtime = ConversationRuntime(RuntimeServices({"default": Client()}), store=store)
        session = await runtime.create_session(self.definition())
        self.sql("CREATE TRIGGER reject_finish BEFORE UPDATE ON turns BEGIN SELECT RAISE(ABORT,'reject'); END")
        with self.assertRaises(SessionStoreError):
            await runtime.respond(session.session_id, "Question")
        self.assertEqual(self.sql("SELECT status FROM turns"), [("running",)])
        self.assertEqual(self.sql("SELECT count(*) FROM messages"), [(0,)])
        self.sql("DROP TRIGGER reject_finish")
        # Cleanup releases the Registry, but cannot close the saved session while
        # its failed write remains running. The record is recovered next startup.
        with self.assertRaises(AgentLifecycleError):
            await runtime.aclose()
        await store.aclose()
        store = self.store()
        self.assertEqual((await store.list_turns(session.session_id))[0].status, "interrupted")

    async def test_migration_is_repeatable_and_unknown_database_version_is_preserved(self):
        store = self.store()
        self.assertEqual(self.sql("PRAGMA user_version"), [(1,)])
        await store.aclose()
        store = self.store()
        self.assertEqual(self.sql("PRAGMA user_version"), [(1,)])
        await store.aclose()
        self.sql("PRAGMA user_version=99")
        with self.assertRaises(SessionStoreError) as error:
            SQLiteSessionStore(self.db_path)
        self.assertEqual(error.exception.code, "unsupported_database_version")
        self.assertEqual(self.sql("PRAGMA user_version"), [(99,)])

    async def test_failed_migration_rolls_back_ddl_and_releases_connection_and_lock(self):
        with patch.object(sqlite_store, "_MIGRATION_1", (*sqlite_store._MIGRATION_1, "INVALID SQL")):
            with self.assertRaises(SessionStoreError):
                SQLiteSessionStore(self.db_path)
        self.assertEqual(self.sql("PRAGMA user_version"), [(0,)])
        self.assertEqual(self.sql("SELECT name FROM sqlite_master WHERE type='table'"), [])
        self.store()

    async def test_unversioned_existing_database_is_rejected_without_overwriting_tables(self):
        self.db_path.parent.mkdir(parents=True)
        self.sql("CREATE TABLE unrelated (value TEXT)")
        with self.assertRaises(SessionStoreError) as error:
            SQLiteSessionStore(self.db_path)
        self.assertEqual(error.exception.code, "unversioned_database")
        self.assertEqual(self.sql("SELECT name FROM sqlite_master WHERE type='table'"), [("unrelated",)])

    async def test_opening_second_store_cannot_interrupt_live_owner(self):
        store = self.store()
        await store.create_session(Session(session_id="session", team=self.definition(), created_at=NOW))
        await store.begin_turn(self.running("session"))
        with self.assertRaises(SessionStoreError) as error:
            SQLiteSessionStore(self.db_path)
        self.assertEqual(error.exception.code, "database_in_use")
        self.assertEqual((await store.get_turn("turn")).status, "running")

    async def test_connection_is_thread_bound_and_close_is_idempotent(self):
        store = self.store()
        with self.assertRaises(SessionStoreError) as error:
            await asyncio.to_thread(lambda: asyncio.run(store.list_sessions()))
        self.assertEqual(error.exception.code, "store_wrong_thread")
        await store.aclose()
        await store.aclose()
        with self.assertRaises(SessionStoreError) as error:
            await store.list_sessions()
        self.assertEqual(error.exception.code, "store_closed")

    async def test_missing_profiles_fail_restore_before_reopen_or_model_request(self):
        runtime, store, _ = await self.runtime()
        session = await runtime.create_session(self.definition())
        await runtime.aclose()
        missing, _, _ = await self.runtime(store=store, services=RuntimeServices())
        with self.assertRaises(AgentInitializationError):
            await missing.restore_session(session.session_id)
        self.assertTrue((await store.get_session(session.session_id)).closed)
        self.assertNotIn(session.session_id, missing._registries)
        valid, _, client = await self.runtime(store=store)
        await valid.restore_session(session.session_id)
        self.assertEqual(client.requests, [])

    async def test_partial_factory_restore_failure_releases_owned_resources(self):
        store = self.store()
        await store.create_session(Session(session_id="session", team=self.definition(), created_at=NOW, closed=True))
        released = []
        @asynccontextmanager
        async def owned():
            try:
                yield Client()
            finally:
                released.append(True)
        class FailingFactory(AgentFactory):
            async def create(self, spec, services):
                if spec.id == "otter":
                    raise RuntimeError(SECRET)
                return await super().create(spec, services)
        runtime, _, _ = await self.runtime(store=store, services=RuntimeServices(owned_profiles={"default": owned}), factory=FailingFactory())
        with self.assertRaises(AgentInitializationError) as error:
            await runtime.restore_session("session")
        self.assertNotIn(SECRET, str(error.exception))
        self.assertEqual(released, [True])
        self.assertTrue((await store.get_session("session")).closed)

    async def test_duplicate_restore_is_rejected_without_recreating_registry(self):
        runtime, store, _ = await self.runtime()
        session = await runtime.create_session(self.definition())
        with self.assertRaises(SessionStoreError) as error:
            await runtime.restore_session(session.session_id)
        self.assertEqual(error.exception.code, "session_already_initialized")

    async def test_concurrent_restore_rejects_second_and_runtime_close_cancels_factory(self):
        store = self.store()
        await store.create_session(Session(session_id="session", team=self.definition(), created_at=NOW, closed=True))
        started, released = asyncio.Event(), []
        @asynccontextmanager
        async def blocked():
            try:
                started.set()
                await asyncio.Event().wait()
                yield Client()
            finally:
                released.append(True)
        runtime, _, _ = await self.runtime(store=store, services=RuntimeServices(owned_profiles={"default": blocked}))
        pending = asyncio.create_task(runtime.restore_session("session"))
        await asyncio.wait_for(started.wait(), 1)
        with self.assertRaises(SessionBusyError):
            await runtime.restore_session("session")
        await asyncio.wait_for(runtime.aclose(), 1)
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assertEqual(released, [True])
        self.assertTrue((await store.get_session("session")).closed)
        self.assertNotIn("session", runtime._registries)

    async def test_storage_busy_at_turn_start_does_not_issue_model_request(self):
        runtime, store, client = await self.runtime()
        session = await runtime.create_session(self.definition())
        with closing(sqlite3.connect(self.db_path, timeout=0)) as other:
            other.execute("BEGIN IMMEDIATE")
            with self.assertRaises(SessionStoreError):
                await runtime.respond(session.session_id, "Rejected")
            other.rollback()
        self.assertEqual(client.requests, [])
        self.assertEqual(await store.list_turns(session.session_id), ())

    async def test_create_transaction_failure_does_not_leave_partial_session_or_snapshot(self):
        runtime, store, client = await self.runtime()
        self.sql("CREATE TRIGGER reject_agent BEFORE INSERT ON agent_specs WHEN NEW.agent_id='otter' BEGIN SELECT RAISE(ABORT,'reject'); END")
        with self.assertRaises(SessionStoreError):
            await runtime.create_session(self.definition())
        for table in ("sessions", "definition_snapshots", "agent_specs", "events"):
            self.assertEqual(self.sql("SELECT count(*) FROM " + table), [(0,)])
        self.assertEqual(client.requests, [])
        self.assertEqual(runtime._registries, {})

    async def test_recomputed_hash_does_not_bypass_missing_recipient_or_entry_validation(self):
        from agent_harness.conversation.definitions.compiler import _content_hash
        store = self.store()
        team = self.definition()
        for field, value in (("entry_agent", "missing"), ("agents", ())):
            changed = team.model_copy(update={field: value})
            changed = changed.model_copy(update={"content_hash": _content_hash(changed.model_dump(mode="json", exclude={"content_hash"}))})
            with self.subTest(field=field), self.assertRaises(SessionStoreError) as error:
                await store.create_session(Session(session_id="session", team=changed, created_at=NOW))
            self.assertEqual(error.exception.code, "invalid_snapshot_references")
        agent = team.agents[0].model_copy(update={"allowed_recipients": ("missing",)})
        agent = agent.model_copy(update={"content_hash": _content_hash(agent.model_dump(mode="json", exclude={"content_hash"}))})
        changed = team.model_copy(update={"agents": (agent, team.agents[1])})
        changed = changed.model_copy(update={"content_hash": _content_hash(changed.model_dump(mode="json", exclude={"content_hash"}))})
        with self.assertRaises(SessionStoreError) as error:
            await store.create_session(Session(session_id="session", team=changed, created_at=NOW))
        self.assertEqual(error.exception.code, "invalid_snapshot_references")
        self.assertEqual(await store.list_sessions(), ())

    async def test_export_is_versioned_portable_data_without_credentials_or_source_paths(self):
        runtime, store, _ = await self.runtime()
        session = await runtime.create_session(self.definition())
        await runtime.respond(session.session_id, "Question")
        export = await store.export_session(session.session_id)
        raw = export.model_dump_json()
        self.assertEqual(SessionExport.model_validate_json(raw), export)
        self.assertEqual((export.export_version, export.snapshot.snapshot_version, export.snapshot.definition_version), ("1", "1", "1"))
        self.assertEqual(export.snapshot.runtime_version, "0.1.0")
        self.assertNotIn(SECRET, raw)
        self.assertNotIn(str(self.root), raw)
        self.assertNotIn("api_key", raw)
        self.assertNotIn("client", raw)
        self.assertNotIn(SECRET.encode(), self.db_path.read_bytes())
        copy = export.model_dump()
        copy["snapshot"]["team"]["agents"][0]["prompt"] = "changed"
        self.assertEqual((await store.export_session(session.session_id)).snapshot.team.agents[0].prompt, "ORIGINAL_ROLE_PROMPT")

    async def test_tampered_prompt_hash_is_rejected_before_factory_or_model(self):
        runtime, store, client = await self.runtime()
        session = await runtime.create_session(self.definition())
        await runtime.aclose()
        raw = json.loads(self.sql("SELECT data FROM definition_snapshots")[0][0])
        raw["team"]["agents"][0]["prompt"] = SECRET
        self.sql("UPDATE definition_snapshots SET data=?", (json.dumps(raw),))
        runtime, _, _ = await self.runtime(store=store, client=client)
        with self.assertRaises(SessionStoreError) as error:
            await runtime.restore_session(session.session_id)
        self.assertEqual(error.exception.code, "snapshot_hash_mismatch")
        self.assertNotIn(SECRET, str(error.exception))
        self.assertEqual(client.requests, [])

    async def test_unknown_snapshot_team_and_agent_versions_are_rejected(self):
        store = self.store()
        await store.create_session(Session(session_id="session", team=self.definition(), created_at=NOW))
        original = json.loads(self.sql("SELECT data FROM definition_snapshots")[0][0])
        for target, field in (((), "snapshot_version"), ((), "definition_version"), (("team",), "schema_version"),
                              (("team", "agents", 0), "schema_version")):
            with self.subTest(target=target, field=field):
                raw = deepcopy(original)
                node = raw
                for key in target:
                    node = node[key]
                node[field] = "99"
                self.sql("UPDATE definition_snapshots SET data=?", (json.dumps(raw),))
                with self.assertRaises(SessionStoreError) as error:
                    await store.get_session("session")
                self.assertIn(error.exception.code, {"unsupported_snapshot_version", "unsupported_definition_version"})

    async def test_agent_table_or_snapshot_metadata_mismatch_is_rejected(self):
        store = self.store()
        await store.create_session(Session(session_id="session", team=self.definition(), created_at=NOW))
        self.sql("UPDATE agent_specs SET data='{}' WHERE agent_id='otter'")
        with self.assertRaises(SessionStoreError):
            await store.get_session("session")
        self.sql("UPDATE definition_snapshots SET content_hash=?", ("0" * 64,))
        with self.assertRaises(SessionStoreError):
            await store.get_session("session")

    async def test_startup_does_not_reinterpret_running_turn_with_unknown_definition_version(self):
        store = self.store()
        await store.create_session(Session(session_id="session", team=self.definition(), created_at=NOW))
        await store.begin_turn(self.running("session"))
        await store.aclose()
        raw = json.loads(self.sql("SELECT data FROM definition_snapshots")[0][0])
        raw["definition_version"] = "99"
        self.sql("UPDATE definition_snapshots SET data=?", (json.dumps(raw),))
        with self.assertRaises(SessionStoreError) as error:
            SQLiteSessionStore(self.db_path)
        self.assertEqual(error.exception.code, "unsupported_definition_version")
        self.assertEqual(self.sql("SELECT status FROM turns"), [("running",)])
        self.assertEqual(self.sql("SELECT count(*) FROM events WHERE kind='turn_interrupted'"), [(0,)])

    async def test_invalid_json_unknown_fields_and_duplicate_fields_return_safe_errors(self):
        store = self.store()
        await store.create_session(Session(session_id="session", team=self.definition(), created_at=NOW))
        original = self.sql("SELECT data FROM definition_snapshots")[0][0]
        for raw in ("{", original[:-1] + ',"extra":"' + SECRET + '"}',
                    original[:-1] + ',"snapshot_version":"1"}', '[]'):
            with self.subTest(raw=raw[:1]):
                self.sql("UPDATE definition_snapshots SET data=?", (raw,))
                with self.assertRaises(SessionStoreError) as error:
                    await store.get_session("session")
                self.assertNotIn(SECRET, str(error.exception))

    async def test_duplicate_missing_ids_and_invalid_transitions_preserve_original_data(self):
        store = self.store()
        session = Session(session_id="session", team=self.definition(), created_at=NOW)
        await store.create_session(session)
        with self.assertRaises(SessionStoreError):
            await store.create_session(session)
        for action in (store.get_session("missing"), store.get_turn("missing"), store.export_session("missing")):
            with self.assertRaises(SessionStoreError):
                await action
        running = self.running("session")
        await store.begin_turn(running)
        invalid = self.completed(running).model_copy(update={"user_message": "Different"})
        with self.assertRaises(SessionStoreError):
            await store.finish_turn(invalid)
        self.assertEqual((await store.get_turn("turn")).status, "running")
        await store.finish_turn(self.completed(running))
        with self.assertRaises(SessionStoreError):
            await store.begin_turn(running)
        await store.close_session("session")
        with self.assertRaises(SessionStoreError):
            await store.begin_turn(self.running("session", "next"))

    async def test_history_none_is_preserved_across_restore(self):
        self.write_package(history="none")
        runtime, store, _ = await self.runtime()
        session = await runtime.create_session(self.definition())
        await runtime.respond(session.session_id, "First")
        runtime, store, client = await self.restart(runtime, store)
        await runtime.restore_session(session.session_id)
        await runtime.respond(session.session_id, "Second")
        self.assertNotIn("history", client.requests[0][1])
