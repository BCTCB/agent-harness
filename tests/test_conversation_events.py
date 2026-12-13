"""Lifecycle correlation, optional consumers and mandatory storage failures."""

import asyncio
from contextlib import asynccontextmanager, closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import AsyncMock
import unittest

from pydantic import ValidationError
from agent_harness.conversation import (AgentInitializationError, ConversationEvent, ConversationRuntime,
    EventEmitter, InMemorySessionStore, RuntimeServices, SessionStoreError, SQLiteSessionStore,
    Turn, event_context, load_definition)
from agent_harness.conversation.events import current_event_fields
from agent_harness.cli.commands import async_main


SECRET = "PRIVATE_EVENT_CREDENTIAL_8631"


def reply(text="FINAL_VISIBLE"):
    return {"action": "reply", "content": text}


def delegate(role, text="PRIVATE_REQUEST"):
    return {"action": "delegate", "recipient": role, "content": text}


class Client:
    def __init__(self, responses=()):
        self.responses, self.requests, self.api_key = list(responses), [], SECRET

    async def generate(self, instruction, data, *, schema=None):
        self.requests.append((instruction, data))
        value = self.responses.pop(0) if self.responses else reply()
        if callable(value):
            return await value(instruction, data, schema=schema)
        if isinstance(value, BaseException):
            raise value
        return json.dumps(value)


class EventTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.definition = self.root / "team.json"
        (self.root / "agents").mkdir()
        self.definition.write_text(json.dumps({"id": "generic_team", "entry_agent": "lead"}))
        for role in ("lead", "peer", "reviewer"):
            (self.root / "agents" / (role + ".agent.json")).write_text(json.dumps({"id": role, "description": role,
                "prompt": {"text": "PRIVATE_PROMPT_" + role}, "collaboration": {"allowed_recipients":
                    ["peer", "reviewer"] if role == "lead" else ["reviewer"] if role == "peer" else []}}))
        self.events = []
        self.emitter = EventEmitter([self.events.append], trace=False)

    async def make(self, responses=(), *, emitter=None, store=None, services=None, team=None):
        emitter = emitter if emitter is not None else self.emitter
        team = team if team is not None else load_definition(self.definition, model_profiles={"default"}, events=emitter)
        client = Client(responses)
        runtime = ConversationRuntime(services if services is not None else RuntimeServices({"default": client}), store=store, events=emitter)
        self.addAsyncCleanup(runtime.aclose)
        return runtime, await runtime.create_session(team), client

    async def test_definition_events_have_versions_sources_and_actual_prompt_hashes(self):
        team = load_definition(self.definition, model_profiles={"default"}, events=self.emitter)
        self.assertEqual(len(self.events), 4)
        self.assertEqual(len({event.event_id for event in self.events}), 4)
        for event in self.events:
            self.assertEqual((event.kind, event.definition_version, event.event_version, event.definition_hash),
                             ("definition_loaded", "1", "1", team.content_hash))
            self.assertIsNotNone(event.source)
            if event.agent_id:
                spec = next(agent for agent in team.agents if agent.id == event.agent_id)
                self.assertEqual(event.prompt_hash, hashlib.sha256(spec.prompt.encode()).hexdigest())
        self.assertNotIn("PRIVATE_PROMPT", str([event.model_dump() for event in self.events]))

    async def test_real_instances_are_created_and_disposed_once_without_turn_identity(self):
        runtime, session, _ = await self.make()
        actual = {runner.agent_id: runner.instance_id for runner in runtime._registries[session.session_id].agents}
        created = [event for event in self.events if event.kind == "agent_created"]
        self.assertEqual({event.agent_id: event.instance_id for event in created}, actual)
        self.assertTrue(all(event.session_id == session.session_id and event.turn_id is None for event in created))
        await runtime.aclose()
        await runtime.aclose()
        disposed = [event for event in self.events if event.kind == "agent_disposed"]
        self.assertEqual(len(disposed), 3)
        self.assertEqual({event.agent_id: event.instance_id for event in disposed}, actual)
        self.assertTrue(all(event.turn_id is None and event.status == "disposed" and event.elapsed_seconds >= 0 for event in disposed))

    async def test_nested_events_match_call_tree_continuations_and_actual_saved_completion(self):
        runtime, session, _ = await self.make([delegate("peer"), delegate("reviewer"), reply("PRIVATE_DEEP_REPLY"),
                                             reply("PRIVATE_PEER_REPLY"), reply()])
        result = await runtime.respond(session.session_id, "PRIVATE_TASK")
        turn = await runtime.store.get_turn(result.turn_id)
        events = [event for event in self.events if event.turn_id == result.turn_id]
        self.assertEqual((events[0].kind, events[-1].kind), ("turn_started", "turn_completed"))
        starts = [event for event in events if event.kind == "agent_started"]
        ends = [event for event in events if event.kind in {"agent_delegated", "agent_replied"}]
        self.assertEqual([event.call_id for event in starts], [call.call_id for call in turn.calls])
        self.assertEqual([event.call_id for event in ends], [call.call_id for call in turn.calls])
        for event, call in zip(starts, turn.calls):
            self.assertEqual((event.agent_id, event.parent_call_id, event.previous_call_id, event.frame_id),
                             (call.agent_id, call.parent_call_id, call.previous_call_id, call.frame_id))
            self.assertTrue(event.instance_id)
        self.assertTrue(all(event.usage is None and event.elapsed_seconds >= 0 for event in ends))
        self.assertEqual((events[-1].persisted, events[-1].model_calls), (True, 5))
        raw = str([event.model_dump() for event in events])
        for private in ("PRIVATE_TASK", "PRIVATE_PROMPT", "PRIVATE_REQUEST", "PRIVATE_DEEP_REPLY", "PRIVATE_PEER_REPLY", "FINAL_VISIBLE", SECRET):
            self.assertNotIn(private, raw)

    async def test_child_failure_identifies_actual_role_and_call_without_exception_text(self):
        runtime, session, _ = await self.make([delegate("peer"), RuntimeError(SECRET)])
        result = await runtime.respond(session.session_id, "Task")
        turn = await runtime.store.get_turn(result.turn_id)
        self.assertEqual((result.status, result.error_agent_id, result.error_call_id), ("failed", "peer", turn.calls[1].call_id))
        self.assertEqual(self.events[-2].kind, "agent_failed")
        final = self.events[-1]
        self.assertEqual((final.kind, final.agent_id, final.call_id, final.error_code, final.persisted),
                         ("turn_failed", "peer", turn.calls[1].call_id, "model_error", True))
        self.assertFalse(any(event.kind == "turn_completed" for event in self.events))
        self.assertNotIn(SECRET, str([event.model_dump() for event in self.events]))
        with self.assertRaises(ValidationError):
            Turn.model_validate({**turn.model_dump(), "error_call_id": turn.calls[0].call_id})

    async def test_forbidden_target_has_failure_terminal_and_no_dispatch_event(self):
        runtime, session, client = await self.make([delegate("absent")])
        result = await runtime.respond(session.session_id, "Task")
        self.assertEqual((result.error_code, result.error_agent_id), ("forbidden_recipient", "lead"))
        self.assertFalse(any(event.kind == "agent_delegated" for event in self.events))
        self.assertEqual((len(client.requests), self.events[-2].kind), (1, "agent_failed"))

    async def test_budget_failure_has_role_without_fabricating_a_call_that_never_started(self):
        raw = json.loads(self.definition.read_text())
        raw["runtime"] = {"max_model_calls_per_turn": 2}
        self.definition.write_text(json.dumps(raw))
        runtime, session, _ = await self.make([delegate("peer"), reply("Peer reply")])
        result = await runtime.respond(session.session_id, "Task")
        self.assertEqual((result.error_code, result.error_agent_id, result.error_call_id), ("model_call_budget_exceeded", "lead", None))
        self.assertEqual(sum(event.kind == "agent_started" for event in self.events), 2)
        self.assertEqual(self.events[-1].kind, "turn_failed")

    async def test_cancellation_has_child_and_turn_terminal_then_new_turn_is_isolated(self):
        started = asyncio.Event()
        async def block(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
        runtime, session, _ = await self.make([delegate("peer"), block, reply("NEW_FINAL")])
        task = asyncio.create_task(runtime.respond(session.session_id, "Cancelled task"))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        cancelled = self.events[-1]
        self.assertEqual((self.events[-2].kind, cancelled.kind, cancelled.agent_id, cancelled.persisted),
                         ("agent_cancelled", "turn_cancelled", "peer", True))
        result = await runtime.respond(session.session_id, "New task")
        starts = [event for event in self.events if event.kind == "agent_started" and event.turn_id == result.turn_id]
        self.assertEqual((result.status, len(starts)), ("completed", 1))
        self.assertIsNone(starts[0].parent_call_id)
        self.assertNotEqual(starts[0].call_id, cancelled.call_id)

    async def test_timeout_and_context_preflight_emit_safe_failures_and_exact_attempt_flags(self):
        for failure in ("timeout", "context_budget_exceeded"):
            self.events.clear()
            team = load_definition(self.definition, model_profiles={"default"}, events=self.emitter)
            if failure == "timeout":
                team = team.model_copy(update={"runtime": team.runtime.model_copy(update={"timeout_seconds": 0.01})})
            else:
                lead = team.agents[0].model_copy(update={"context": team.agents[0].context.model_copy(update={"max_chars": 1})})
                team = team.model_copy(update={"agents": (lead, *team.agents[1:])})
            async def block(*args, **kwargs):
                await asyncio.Event().wait()
            runtime, session, client = await self.make([block], team=team)
            result = await runtime.respond(session.session_id, "Task")
            self.assertEqual(result.error_code, failure)
            failed = self.events[-2]
            self.assertEqual((failed.kind, failed.error_code, self.events[-1].kind), ("agent_failed", failure, "turn_failed"))
            self.assertEqual(failed.model_called, failure == "timeout")
            if failure == "context_budget_exceeded":
                self.assertEqual(client.requests, [])

    async def test_parallel_sessions_do_not_share_event_identity_or_leave_context_on_disposal(self):
        async def generate(_, data, **kwargs):
            await asyncio.sleep(0)
            return json.dumps(reply("Reply to " + data["task"]))
        runtime, first, _ = await self.make([generate, generate])
        second = await runtime.create_session(first.team)
        results = await asyncio.gather(runtime.respond(first.session_id, "A"), runtime.respond(second.session_id, "B"))
        turns = {result.turn_id: result.session_id for result in results}
        for event in self.events:
            if event.turn_id in turns:
                self.assertEqual(event.session_id, turns[event.turn_id])
        sets = [{event.call_id for event in self.events if event.session_id == result.session_id and event.call_id} for result in results]
        self.assertTrue(sets[0].isdisjoint(sets[1]))
        await runtime.aclose()
        self.assertTrue(all(event.turn_id is None for event in self.events if event.kind == "agent_disposed"))
        self.assertEqual(current_event_fields(), {})

    async def test_faulting_mutating_and_cancelled_consumers_do_not_change_reply_or_leak_errors(self):
        def fail(event):
            raise RuntimeError(SECRET)
        def cancel(event):
            raise asyncio.CancelledError(SECRET)
        def mutate(event):
            event.agent_id = "forged"
        emitter = EventEmitter([fail, cancel, mutate, self.events.append], trace=False)
        with self.assertLogs("agent_harness.conversation.events", level="WARNING") as logs:
            runtime, session, _ = await self.make(emitter=emitter)
            result = await runtime.respond(session.session_id, "Task")
            await runtime.aclose()
        self.assertEqual((result.status, result.reply), ("completed", "FINAL_VISIBLE"))
        self.assertNotIn(SECRET, " ".join(logs.output))
        self.assertTrue(any(event.kind == "turn_completed" for event in self.events))
        self.assertFalse(any(event.agent_id == "forged" for event in self.events))

    async def test_async_consumers_are_rejected_and_accidental_coroutines_closed(self):
        async def consumer(event):
            return None
        with self.assertRaises(TypeError):
            EventEmitter([consumer])
        emitter = EventEmitter([lambda event: consumer(event), self.events.append], trace=False)
        with self.assertLogs("agent_harness.conversation.events", level="WARNING"):
            event = emitter.emit("definition_loaded", status="loaded")
        self.assertEqual(self.events, [event])

    async def test_reentrant_consumer_is_bounded_and_context_restores(self):
        emitter = None
        def nested(event):
            emitter.emit("definition_loaded", status="loaded")
        emitter = EventEmitter([nested, self.events.append], trace=False)
        with event_context(emitter, session_id="one"):
            emitter.emit("definition_loaded", status="loaded")
        emitter.emit("definition_loaded", status="loaded")
        self.assertEqual([event.session_id for event in self.events], ["one", None])
        self.assertEqual(current_event_fields(), {})

    async def test_partial_factory_failure_disposes_every_created_instance(self):
        count, released = 0, []
        @asynccontextmanager
        async def owned():
            nonlocal count
            count += 1
            if count == 2:
                raise RuntimeError(SECRET)
            try:
                yield Client()
            finally:
                released.append(True)
        runtime = ConversationRuntime(RuntimeServices(owned_profiles={"default": owned}), events=self.emitter)
        self.addAsyncCleanup(runtime.aclose)
        with self.assertRaises(AgentInitializationError):
            await runtime.create_session(load_definition(self.definition, model_profiles={"default"}, events=self.emitter))
        self.assertEqual([event.kind for event in self.events if event.kind.startswith("agent_")], ["agent_created", "agent_disposed"])
        self.assertEqual(released, [True])
        self.assertEqual(runtime._registries, {})

    async def test_required_store_failure_is_never_reported_as_saved_completion(self):
        store = InMemorySessionStore()
        runtime, session, _ = await self.make(store=store)
        original = store.finish_turn
        store.finish_turn = AsyncMock(side_effect=SessionStoreError(SECRET))
        with self.assertRaises(SessionStoreError):
            await runtime.respond(session.session_id, "Task")
        terminal = self.events[-1]
        self.assertEqual((terminal.kind, terminal.error_code, terminal.persisted), ("turn_failed", "storage_error", False))
        self.assertFalse(any(event.kind == "turn_completed" for event in self.events))
        store.finish_turn = original
        running = (await store.list_turns(session.session_id))[0]
        await original(Turn.model_validate({**running.model_dump(), "status": "failed", "finished_at": running.started_at,
                                          "error_code": "storage_error", "error_message": "Could not save."}))

    async def test_cancelled_execution_with_failed_required_save_is_not_a_saved_cancellation(self):
        started = asyncio.Event()
        async def block(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
        store = InMemorySessionStore()
        runtime, session, _ = await self.make([block], store=store)
        original = store.finish_turn
        store.finish_turn = AsyncMock(side_effect=SessionStoreError(SECRET))
        task = asyncio.create_task(runtime.respond(session.session_id, "Task"))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(SessionStoreError):
            await task
        self.assertEqual((self.events[-1].kind, self.events[-1].error_code, self.events[-1].persisted),
                         ("turn_failed", "storage_error", False))
        self.assertFalse(any(event.kind == "turn_cancelled" for event in self.events))
        store.finish_turn = original
        running = (await store.list_turns(session.session_id))[0]
        await original(Turn.model_validate({**running.model_dump(), "status": "failed", "finished_at": running.started_at,
                                          "error_code": "storage_error", "error_message": "Could not save."}))

    async def test_sqlite_rollback_persists_failure_locator_and_no_completed_event(self):
        store = SQLiteSessionStore(self.root / "data.sqlite3")
        self.addAsyncCleanup(store.aclose)
        runtime, session, _ = await self.make(store=store)
        with closing(sqlite3.connect(store.path)) as db, db:
            db.execute("CREATE TRIGGER reject_completed BEFORE INSERT ON events WHEN NEW.kind='turn_completed' BEGIN SELECT RAISE(ABORT,'reject'); END")
        result = await runtime.respond(session.session_id, "Task")
        self.assertEqual((result.status, result.error_agent_id, self.events[-1].kind, self.events[-1].persisted),
                         ("failed", "lead", "turn_failed", True))
        self.assertEqual((await store.get_turn(result.turn_id)).error_call_id, result.error_call_id)
        self.assertFalse(any(event.kind == "turn_completed" for event in self.events))

    async def test_snapshot_restore_reports_loaded_definitions_without_replaying_model_or_faking_sources(self):
        store = SQLiteSessionStore(self.root / "restore.sqlite3")
        self.addAsyncCleanup(store.aclose)
        runtime, session, _ = await self.make(store=store)
        await runtime.respond(session.session_id, "First")
        await runtime.aclose()
        self.events.clear()
        client = Client()
        restored_runtime = ConversationRuntime(RuntimeServices({"default": client}), store=store, events=self.emitter)
        self.addAsyncCleanup(restored_runtime.aclose)
        await restored_runtime.restore_session(session.session_id)
        loaded = [event for event in self.events if event.kind == "definition_loaded"]
        self.assertEqual(len(loaded), 4)
        self.assertTrue(all(event.session_id == session.session_id and event.source is None for event in loaded))
        self.assertEqual(client.requests, [])
        self.assertTrue(all(event.prompt_hash for event in loaded if event.agent_id is not None))

    async def test_reviewer_name_does_not_claim_review_approval_or_force_extra_calls(self):
        raw = json.loads(self.definition.read_text())
        raw["entry_agent"] = "reviewer"
        self.definition.write_text(json.dumps(raw))
        runtime, session, client = await self.make([reply("DIRECT_VISIBLE")])
        result = await runtime.respond(session.session_id, "Task")
        self.assertEqual((result.status, result.reply, len(client.requests)), ("completed", "DIRECT_VISIBLE", 1))
        self.assertEqual([event.agent_id for event in self.events if event.kind == "agent_started"], ["reviewer"])
        self.assertTrue(all("approved" not in event.model_dump() for event in self.events))

    async def test_cli_metadata_events_keep_stdout_single_json_and_no_content_in_stderr(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        status = await async_main(["run", "--definition", str(self.definition), "--message", "PRIVATE_TASK", "--json", "--events",
            "--data-dir", str(self.root / "cli")], stdout=stdout, stderr=stderr, runtime_services=RuntimeServices({"default": Client()}))
        self.assertEqual(status, 0)
        self.assertTrue(json.loads(stdout.getvalue())["ok"])
        events = [json.loads(line) for line in stderr.getvalue().splitlines() if line.startswith("{")]
        self.assertTrue({"definition_loaded", "agent_created", "agent_started", "turn_completed", "agent_disposed"}.issubset({event["kind"] for event in events}))
        for private in ("PRIVATE_TASK", "PRIVATE_PROMPT", "FINAL_VISIBLE", SECRET):
            self.assertNotIn(private, stderr.getvalue())

    async def test_cli_failure_identifies_role_in_text_and_json_without_raw_provider_response(self):
        for json_mode in (False, True):
            stdout, stderr = io.StringIO(), io.StringIO()
            args = ["run", "--definition", str(self.definition), "--message", "Task", "--data-dir", str(self.root / "errors")]
            status = await async_main(args + (["--json"] if json_mode else []), stdout=stdout, stderr=stderr,
                runtime_services=RuntimeServices({"default": Client([delegate("peer"), RuntimeError(SECRET)])}))
            self.assertEqual(status, 5)
            if json_mode:
                result = json.loads(stdout.getvalue())["result"]
                self.assertEqual(result["error_agent_id"], "peer")
                self.assertTrue(result["error_call_id"])
            else:
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn("Agent: peer; call:", stderr.getvalue())
            self.assertNotIn(SECRET, stdout.getvalue() + stderr.getvalue())

    async def test_event_records_are_strict_immutable_and_round_trip_without_payload_fields(self):
        event = self.emitter.emit("definition_loaded", status="loaded")
        self.assertEqual(ConversationEvent.model_validate_json(event.model_dump_json()), event)
        for field in ("prompt", "task", "content", "api_key", "reasoning"):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                ConversationEvent.model_validate({**event.model_dump(), field: SECRET})
