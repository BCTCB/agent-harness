"""CLI boundaries, controlled stdin, subprocesses and real SIGINT cancellation."""

import asyncio
from contextlib import asynccontextmanager, closing
from copy import deepcopy
from importlib.metadata import distribution
import io
import json
import os
from pathlib import Path
import selectors
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
import unittest

import httpx

from agent_harness.conversation import AgentFactory, RuntimeServices, SQLiteSessionStore
from agent_harness.cli.commands import async_main
from agent_harness.providers import create_provider


SECRET = "TEST_ONLY_CLI_RUNTIME_SECRET_8592"


class Client:
    def __init__(self):
        self.api_key = SECRET
        self.requests, self.closed = [], 0
        self.handler = None

    async def generate(self, instruction, data, *, schema=None):
        self.requests.append((instruction, deepcopy(data)))
        if self.handler is not None:
            return await self.handler(instruction, data, schema=schema)
        if data["task"] == "bad":
            return "UNFINISHED_PRIVATE_TEXT"
        if data["agent_id"] == "otter":
            return '{"action":"reply","content":"PRIVATE_PEER_REPLY"}'
        if data["task"] == "consult" and not data.get("delegation_results"):
            return '{"action":"delegate","recipient":"otter","content":"PRIVATE_PEER_REQUEST"}'
        return json.dumps({"action": "reply", "content": "Final: " + data["task"]})

    async def aclose(self):
        self.closed += 1


_DRIVER = '''
import asyncio, json, sys
from pathlib import Path
from agent_harness.cli.commands import main
from agent_harness.conversation import AgentFactory, RuntimeServices
metrics = {"created": 0, "requests": []}
path = Path(sys.argv[1])
def save():
    path.write_text(json.dumps(metrics))
original = AgentFactory.create
async def create(self, *args, **kwargs):
    metrics["created"] += 1
    save()
    return await original(self, *args, **kwargs)
AgentFactory.create = create
class Client:
    async def generate(self, instruction, data, *, schema=None):
        metrics["requests"].append({"instruction": instruction, "data": data})
        save()
        if data["task"] == "cancel-me":
            print("_BLOCKING_MODEL_", file=sys.stderr, flush=True)
            await asyncio.Event().wait()
        return json.dumps({"action":"reply", "content":"Final: " + data["task"]})
status = main(sys.argv[2:], runtime_services=RuntimeServices({"default": Client()}))
save()
raise SystemExit(status)
'''


class CLITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.definition = self.root / "definition" / "team.json"
        self.data_dir = self.root / "data"
        self.database = self.data_dir / "conversations.sqlite3"
        self.metrics = self.root / "metrics.json"
        self.write_package()
        self.client = Client()
        self.services = RuntimeServices({"default": self.client})
        self.environment = {key: value for key, value in os.environ.items()
                            if key not in {"LLM_PROVIDER", "GEMINI_API_KEY", "GEMINI_MODEL", "DEEPSEEK_API_KEY",
                                           "DEEPSEEK_MODEL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"}}
        self.environment["LANGFUSE_TRACING_ENABLED"] = "false"

    def write_package(self, *, profile="default", prompt="ENTRY_PROMPT", max_calls=8):
        self.definition.parent.mkdir(parents=True, exist_ok=True)
        agents = self.definition.parent / "agents"
        agents.mkdir(exist_ok=True)
        self.definition.write_text(json.dumps({"id": "arbitrary_team", "entry_agent": "cedar",
            "runtime": {"max_model_calls_per_turn": max_calls}}))
        for role in ("cedar", "otter"):
            (agents / (role + ".agent.json")).write_text(json.dumps({"id": role,
                "description": "Description " + role, "prompt": {"text": prompt if role == "cedar" else "PEER_PROMPT"},
                "model_profile": profile, "collaboration": {"allowed_recipients": ["otter"] if role == "cedar" else []}}))

    async def invoke(self, args, *, input="", injected=True, services=None, environment=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, self.environment if environment is None else environment, clear=True):
            status = await async_main(["--data-dir", str(self.data_dir), *args],
                stdin=input if hasattr(input, "readline") else io.StringIO(input), stdout=stdout, stderr=stderr,
                runtime_services=(services if services is not None else self.services) if injected else None)
        return status, stdout.getvalue(), stderr.getvalue()

    async def saved(self):
        async with SQLiteSessionStore(self.database) as store:
            sessions = await store.list_sessions()
            return [(session, await store.list_turns(session.session_id)) for session in sessions]

    async def run_process(self, args, *, input=None, injected=False, console=False):
        if injected:
            command = [sys.executable, "-I", "-c", _DRIVER, str(self.metrics), *args]
        elif console:
            command = [str(Path(sys.executable).with_name("agent-harness.exe" if os.name == "nt" else "agent-harness")), *args]
        else:
            command = [sys.executable, "-I", "-m", "agent_harness.cli", *args]
        return await asyncio.to_thread(subprocess.run, command, input=input, capture_output=True, text=True,
                                       env=self.environment, cwd=self.root, timeout=15)

    async def test_help_version_and_registered_console_entry_work_outside_source_tree(self):
        entry = next(item for item in distribution("agent-harness").entry_points if item.name == "agent-harness")
        self.assertEqual(entry.value, "agent_harness.cli.commands:main")
        for console in (False, True):
            result = await self.run_process(["--help"], console=console)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("validate", result.stdout)
            self.assertIn("chat", result.stdout)
            self.assertIn("demo", result.stdout)
            self.assertIn("evaluate", result.stdout)
            self.assertEqual(result.stderr, "")
        result = await self.run_process(["--version"])
        self.assertEqual(result.stdout.strip(), "0.1.0")
        result = await self.run_process(["validate", "--definition", str(self.definition), "--json"], console=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["ok"])
        self.assertFalse(self.data_dir.exists())

    async def test_validate_without_keys_never_constructs_model_or_database(self):
        with patch("agent_harness.cli.services.open_provider", side_effect=AssertionError("must not open")):
            status, stdout, stderr = await self.invoke(["validate", "--definition", str(self.definition), "--json"], injected=False)
        self.assertEqual(status, 0, stderr)
        envelope = json.loads(stdout)
        self.assertEqual((envelope["output_version"], envelope["ok"], envelope["result"]["agents"]), ("1", True, 2))
        self.assertFalse(self.data_dir.exists())

    async def test_inspect_reports_actual_graph_profiles_and_limits_without_prompt(self):
        self.write_package(max_calls=5)
        status, stdout, stderr = await self.invoke(["inspect", "--definition", str(self.definition), "--json"], injected=False)
        self.assertEqual(status, 0, stderr)
        result = json.loads(stdout)["result"]
        self.assertEqual(result["entry_agent"], "cedar")
        self.assertEqual(result["runtime"]["max_model_calls_per_turn"], 5)
        self.assertEqual(result["agents"][0]["allowed_recipients"], ["otter"])
        self.assertEqual(result["agents"][0]["model_profile"], "default")
        self.assertNotIn("ENTRY_PROMPT", stdout)
        status, text, _ = await self.invoke(["inspect", "--definition", str(self.definition)])
        self.assertEqual(status, 0)
        self.assertIn("Entry: cedar", text)
        self.assertIn("max_chars=24000", text)

    async def test_named_profiles_require_explicit_host_mapping_without_keys_for_validation(self):
        self.write_package(profile="analysis")
        arguments = ["validate", "--definition", str(self.definition), "--json"]
        status, stdout, _ = await self.invoke(arguments, injected=False)
        self.assertEqual(status, 3)
        self.assertEqual(json.loads(stdout)["error"]["details"][0]["code"], "unknown_model_profile")
        status, stdout, stderr = await self.invoke([*arguments, "--profile", "analysis=deepseek"], injected=False)
        self.assertEqual(status, 0, stderr)
        self.assertTrue(json.loads(stdout)["ok"])

    async def test_argument_errors_are_json_with_stable_code_and_never_echo_values(self):
        cases = [[], ["run"], ["run", "--definition", str(self.definition), "--message", " "],
                 ["run", "--definition", str(self.definition), "--message", "hello", "--api-key", SECRET],
                 ["chat", "--definition", str(self.definition), "--session", SECRET], ["demo"],
                 ["sessions", "export"], ["ins", "--definition", str(self.definition)]]
        for arguments in cases:
            with self.subTest(arguments=arguments[:1]):
                status, stdout, stderr = await self.invoke(["--json", *arguments])
                self.assertEqual(status, 2, stderr)
                self.assertEqual(json.loads(stdout)["error"]["code"], "invalid_arguments")
                self.assertNotIn(SECRET, stdout+stderr)
        self.assertEqual(self.client.requests, [])

    async def test_definition_errors_have_file_field_locations_and_separate_exit_code(self):
        self.definition.write_text('{"id":"arbitrary_team","entry_agent":"missing"}')
        status, stdout, stderr = await self.invoke(["validate", "--definition", str(self.definition), "--json"])
        self.assertEqual(status, 3)
        issue = json.loads(stdout)["error"]["details"][0]
        self.assertEqual(issue["field"], ["entry_agent"])
        self.assertEqual(Path(issue["path"]), self.definition.resolve())
        status, stdout, stderr = await self.invoke(["validate", "--definition", str(self.definition)])
        self.assertEqual((status, stdout), (3, ""))
        self.assertIn("invalid_definition", stderr)
        self.assertFalse(self.data_dir.exists())

    async def test_doctor_reports_missing_configuration_without_network_values_or_data_creation(self):
        with patch("agent_harness.cli.services.open_provider", side_effect=AssertionError("must not open")):
            status, stdout, stderr = await self.invoke(["doctor", "--definition", str(self.definition), "--json"], injected=False)
        self.assertEqual(status, 4, stderr)
        result = json.loads(stdout)["result"]
        self.assertFalse(result["ready"])
        self.assertEqual(result["model_requests"], 0)
        self.assertFalse(result["profiles"][0]["credential_present"])
        self.assertFalse(self.data_dir.exists())

    async def test_doctor_checks_both_providers_using_presence_flags_and_existing_settings_validation(self):
        for provider in ("gemini", "deepseek"):
            environment = {**self.environment, "LLM_PROVIDER": provider,
                           provider.upper()+"_API_KEY": SECRET, provider.upper()+"_MODEL": "test-model"}
            with self.subTest(provider=provider):
                status, stdout, stderr = await self.invoke(["doctor", "--definition", str(self.definition), "--json"],
                    injected=False, environment=environment)
                self.assertEqual(status, 0, stderr)
                check = json.loads(stdout)["result"]["profiles"][0]
                self.assertTrue(check["configured"])
                self.assertNotIn(SECRET, stdout+stderr)
                environment[provider.upper()+"_MODEL"] = "invalid/model"
                status, stdout, _ = await self.invoke(["doctor", "--definition", str(self.definition), "--json"],
                    injected=False, environment=environment)
                self.assertEqual(status, 4)
                self.assertTrue(json.loads(stdout)["result"]["profiles"][0]["credential_present"])

    async def test_unknown_provider_is_reported_without_echoing_environment_value(self):
        status, stdout, stderr = await self.invoke(["doctor", "--definition", str(self.definition), "--json"],
            injected=False, environment={**self.environment, "LLM_PROVIDER": SECRET})
        self.assertEqual(status, 4)
        self.assertEqual(json.loads(stdout)["result"]["profiles"][0]["provider"], "unsupported")
        self.assertNotIn(SECRET, stdout+stderr)

    async def test_missing_credentials_never_fall_back_to_simulation_or_create_session(self):
        status, stdout, stderr = await self.invoke(["run", "--definition", str(self.definition), "--message", "hello", "--json"], injected=False)
        self.assertEqual(status, 4)
        self.assertEqual(json.loads(stdout)["error"]["code"], "not_configured")
        self.assertEqual(self.client.requests, [])
        self.assertFalse(self.data_dir.exists())

    async def test_single_run_json_is_one_final_result_and_peer_content_stays_in_diagnostics(self):
        status, stdout, stderr = await self.invoke(["run", "--definition", str(self.definition), "--message", "consult", "--json"])
        self.assertEqual(status, 0, stderr)
        result = json.loads(stdout)["result"]
        self.assertEqual((result["status"], result["reply"], result["model_calls"]), ("completed", "Final: consult", 3))
        self.assertNotIn("PRIVATE_PEER", stdout+stderr)
        self.assertNotIn("ENTRY_PROMPT", stdout+stderr)
        self.assertNotIn("calls", result)
        self.assertIn("Working", stderr)
        self.assertEqual(len(self.client.requests), 3)
        sessions = await self.saved()
        self.assertTrue(sessions[0][0].closed)
        self.assertEqual(sessions[0][1][0].status, "completed")
        self.assertEqual(self.client.closed, 0)

    async def test_single_run_text_stdout_contains_only_final_reply(self):
        status, stdout, stderr = await self.invoke(["run", "--definition", str(self.definition), "--message", "hello"])
        self.assertEqual((status, stdout), (0, "Final: hello\n"))
        self.assertIn("status=completed", stderr)

    async def test_failed_action_returns_one_json_error_and_no_assistant_reply(self):
        status, stdout, stderr = await self.invoke(["run", "--definition", str(self.definition), "--message", "bad", "--json"])
        self.assertEqual(status, 5)
        envelope = json.loads(stdout)
        self.assertFalse(envelope["ok"])
        self.assertEqual(envelope["error"]["code"], "invalid_action")
        self.assertIsNone(envelope["result"]["reply"])
        self.assertNotIn("UNFINISHED_PRIVATE_TEXT", stdout+stderr)
        self.assertEqual((await self.saved())[0][1][0].status, "failed")

    async def test_provider_exception_details_and_credentials_never_reach_output_or_export(self):
        async def fail(*args, **kwargs):
            raise RuntimeError(SECRET)
        self.client.handler = fail
        status, stdout, stderr = await self.invoke(["run", "--definition", str(self.definition), "--message", "hello", "--json"])
        self.assertEqual(status, 5)
        self.assertNotIn(SECRET, stdout+stderr)
        session_id = json.loads(stdout)["result"]["session_id"]
        status, stdout, stderr = await self.invoke(["sessions", "export", session_id])
        self.assertEqual(status, 0, stderr)
        self.assertNotIn(SECRET, stdout+stderr)
        self.assertEqual(json.loads(stdout)["result"]["export_version"], "1")

    async def test_real_provider_adapters_receive_cli_requests_and_clients_are_closed(self):
        for provider in ("gemini", "deepseek"):
            requests, clients = [], []
            def handle(request):
                body = json.loads(request.content)
                data = json.loads(body["contents"][0]["parts"][0]["text"] if provider == "gemini" else body["messages"][1]["content"])
                requests.append(data)
                raw = '{"action":"reply","content":"Transport final"}'
                return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": raw}]}}]}
                    if provider == "gemini" else {"choices": [{"finish_reason": "stop", "message": {"content": raw}}]})
            @asynccontextmanager
            async def open_existing(settings):
                async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
                    clients.append(http)
                    yield create_provider(http, settings)[0]
            environment = {**self.environment, "LLM_PROVIDER": provider,
                           provider.upper()+"_API_KEY": SECRET, provider.upper()+"_MODEL": "test-model"}
            with self.subTest(provider=provider), patch("agent_harness.cli.services.open_provider", open_existing):
                status, stdout, stderr = await self.invoke(["chat", "--definition", str(self.definition)],
                    input="first\nsecond\n/exit\n", injected=False, environment=environment)
                self.assertEqual((status, stdout), (0, "Transport final\nTransport final\n"), stderr)
                self.assertEqual(len(clients), 1)
                self.assertTrue(clients[0].is_closed)
                self.assertEqual(requests[1]["history"], [{"user": "first", "assistant": "Transport final"}])
                self.assertNotIn(SECRET, stdout+stderr)

    async def test_named_environment_profiles_route_to_existing_providers_and_share_alias_clients(self):
        self.write_package(profile="lead")
        child = self.definition.parent / "agents" / "otter.agent.json"
        data = json.loads(child.read_text())
        data["model_profile"] = "analysis"
        child.write_text(json.dumps(data))
        routed, opened = [], []
        def handle(request):
            body = json.loads(request.content)
            provider = "gemini" if "contents" in body else "deepseek"
            data = json.loads(body["contents"][0]["parts"][0]["text"] if provider == "gemini" else body["messages"][1]["content"])
            routed.append((provider, data["agent_id"]))
            action = {"action": "reply", "content": "Peer" if data["agent_id"] == "otter" else "Final"}
            if data["agent_id"] == "cedar" and not data.get("delegation_results"):
                action = {"action": "delegate", "recipient": "otter", "content": "Question"}
            raw = json.dumps(action)
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": raw}]}}]}
                if provider == "gemini" else {"choices": [{"finish_reason": "stop", "message": {"content": raw}}]})
        @asynccontextmanager
        async def open_existing(settings):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
                opened.append(http)
                yield create_provider(http, settings)[0]
        environment = {**self.environment, "GEMINI_API_KEY": SECRET, "GEMINI_MODEL": "test-model",
                       "DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "test-model"}
        with patch("agent_harness.cli.services.open_provider", open_existing):
            status, stdout, stderr = await self.invoke(["run", "--definition", str(self.definition), "--message", "consult", "--json",
                "--profile", "lead=gemini", "--profile", "analysis=deepseek"], injected=False, environment=environment)
        self.assertEqual(status, 0, stderr)
        self.assertEqual(json.loads(stdout)["result"]["model_calls"], 3)
        self.assertEqual(routed, [("gemini", "cedar"), ("deepseek", "otter"), ("gemini", "cedar")])
        self.assertEqual(len(opened), 2)
        self.assertTrue(all(client.is_closed for client in opened))
        self.assertNotIn(SECRET, stdout+stderr)

    async def test_chat_reuses_factory_instances_and_keeps_multi_turn_history(self):
        created = []
        original = AgentFactory.create
        async def create(factory, spec, services):
            runner = await original(factory, spec, services)
            created.append(runner)
            return runner
        with patch.object(AgentFactory, "create", create):
            status, stdout, stderr = await self.invoke(["chat", "--definition", str(self.definition)], input="first\nsecond\n/exit\n")
        self.assertEqual((status, stdout), (0, "Final: first\nFinal: second\n"), stderr)
        self.assertEqual(len(created), 2)
        self.assertTrue(all(runner.closed for runner in created))
        self.assertEqual(self.client.requests[1][1]["history"], [{"user": "first", "assistant": "Final: first"}])
        self.assertEqual(len(await self.saved()), 1)

    async def test_chat_commands_history_and_new_session_do_not_expose_peer_trace(self):
        status, stdout, stderr = await self.invoke(["chat", "--definition", str(self.definition)],
            input="/help\n/agents\nconsult\n/history\n/status\n/unknown\n/new\nfresh\n/exit\n")
        self.assertEqual(status, 0, stderr)
        self.assertIn("Assistant: Final: consult", stdout)
        self.assertNotIn("PRIVATE_PEER", stdout+stderr)
        self.assertIn("cedar: Description cedar", stderr)
        self.assertIn("turns=1; last=completed", stderr)
        self.assertIn("Unknown chat command", stderr)
        self.assertEqual(len(await self.saved()), 2)
        self.assertNotIn("history", self.client.requests[-1][1])

    async def test_chat_failure_can_be_followed_by_new_success_without_failed_history(self):
        status, stdout, stderr = await self.invoke(["chat", "--definition", str(self.definition)], input="bad\ngood\n")
        self.assertEqual((status, stdout), (0, "Final: good\n"))
        self.assertIn("invalid_action", stderr)
        self.assertNotIn("history", self.client.requests[-1][1])
        self.assertEqual([turn.status for turn in (await self.saved())[0][1]], ["failed", "completed"])

    async def test_new_reloads_definition_and_failed_reload_keeps_previous_session_usable(self):
        owner = self
        class Input:
            def __init__(self):
                self.index = 0
            def readline(self):
                self.index += 1
                if self.index == 2:
                    owner.write_package(prompt="NEW_PROMPT")
                if self.index == 4:
                    owner.definition.write_text("{")
                return {1: "first\n", 2: "/new\n", 3: "second\n", 4: "/new\n", 5: "third\n"}.get(self.index, "")
        status, stdout, stderr = await self.invoke(["chat", "--definition", str(self.definition)], input=Input())
        self.assertEqual(status, 0, stderr)
        self.assertEqual(len(await self.saved()), 2)
        self.assertIn("invalid_definition", stderr)
        self.assertTrue(self.client.requests[0][0].startswith("ENTRY_PROMPT\n"))
        self.assertTrue(self.client.requests[1][0].startswith("NEW_PROMPT\n"))
        self.assertEqual(self.client.requests[2][1]["history"], [{"user": "second", "assistant": "Final: second"}])

    async def test_chat_restore_uses_snapshot_without_external_definition_and_new_uses_same_snapshot(self):
        status, stdout, _ = await self.invoke(["run", "--definition", str(self.definition), "--message", "old", "--json"])
        self.assertEqual(status, 0)
        session_id = json.loads(stdout)["result"]["session_id"]
        for path in self.definition.parent.rglob("*"):
            if path.is_file():
                path.unlink()
        status, stdout, stderr = await self.invoke(["chat", "--session", session_id], input="new\n/new\nfresh\n/exit\n")
        self.assertEqual(status, 0, stderr)
        self.assertEqual(self.client.requests[1][1]["history"], [{"user": "old", "assistant": "Final: old"}])
        self.assertNotIn("history", self.client.requests[2][1])
        self.assertEqual(len(await self.saved()), 2)

    async def test_sessions_and_runs_commands_use_storage_without_model_service(self):
        _, stdout, _ = await self.invoke(["run", "--definition", str(self.definition), "--message", "consult", "--json"])
        result = json.loads(stdout)["result"]
        self.client.requests.clear()
        status, stdout, stderr = await self.invoke(["sessions", "list", "--json"], injected=False)
        self.assertEqual(status, 0, stderr)
        self.assertEqual(json.loads(stdout)["result"][0]["session_id"], result["session_id"])
        status, stdout, _ = await self.invoke(["runs", "show", result["turn_id"]], injected=False)
        self.assertEqual(status, 0)
        trace = json.loads(stdout)["result"]
        self.assertEqual(len(trace["calls"]), 3)
        self.assertIn("PRIVATE_PEER_REPLY", stdout)
        self.assertNotIn(SECRET, stdout)
        self.assertEqual(self.client.requests, [])

    async def test_empty_session_list_and_missing_ids_do_not_create_data_directory(self):
        for args in (["sessions", "list", "--json"], ["sessions", "export", "missing", "--json"],
                     ["runs", "show", "missing", "--json"], ["sessions", "export", "missing"],
                     ["runs", "show", "missing"]):
            status, stdout, _ = await self.invoke(args, injected=False)
            self.assertEqual(status, 0 if args[1] == "list" else 5)
            self.assertEqual(json.loads(stdout)["ok"], args[1] == "list")
        self.assertFalse(self.data_dir.exists())

    async def test_restore_missing_session_or_unknown_snapshot_never_calls_model(self):
        status, stdout, stderr = await self.invoke(["chat", "--session", "missing"])
        self.assertEqual((status, stdout), (5, ""))
        self.assertFalse(self.data_dir.exists())
        _, stdout, _ = await self.invoke(["run", "--definition", str(self.definition), "--message", "one", "--json"])
        session_id = json.loads(stdout)["result"]["session_id"]
        self.client.requests.clear()
        with closing(sqlite3.connect(self.database)) as db, db:
            raw = json.loads(db.execute("SELECT data FROM definition_snapshots").fetchone()[0])
            raw["snapshot_version"] = "99"
            db.execute("UPDATE definition_snapshots SET data=?", (json.dumps(raw),))
        status, stdout, stderr = await self.invoke(["chat", "--session", session_id])
        self.assertEqual((status, stdout), (5, ""))
        self.assertIn("unsupported_snapshot_version", stderr)
        self.assertEqual(self.client.requests, [])

    async def test_common_flags_work_before_command_after_group_and_after_leaf(self):
        for arguments in (["--json", "sessions", "list"], ["sessions", "--json", "list"], ["sessions", "list", "--json"]):
            with self.subTest(arguments=arguments):
                status, stdout, stderr = await self.invoke(arguments)
                self.assertEqual(status, 0, stderr)
                self.assertEqual(json.loads(stdout)["result"], [])

    async def test_input_failure_is_safe_and_blocked_stdin_does_not_prevent_external_shutdown(self):
        class BadInput:
            def readline(self):
                raise OSError(SECRET)
        status, stdout, stderr = await self.invoke(["chat", "--definition", str(self.definition)], input=BadInput())
        self.assertEqual((status, stdout), (5, ""))
        self.assertIn("input_error", stderr)
        self.assertNotIn(SECRET, stderr)
        entered, release = threading.Event(), threading.Event()
        class BlockedInput:
            def readline(self):
                entered.set()
                release.wait()
                return ""
        task = asyncio.create_task(self.invoke(["chat", "--definition", str(self.definition)], input=BlockedInput()))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            task.cancel()
            status, stdout, stderr = await asyncio.wait_for(task, 1)
            self.assertEqual((status, stdout), (130, ""))
        finally:
            release.set()

    async def test_initial_progress_failure_restores_signal_handler_and_closes_session(self):
        class FailedOnce(io.StringIO):
            failed = False
            def write(self, text):
                if not self.failed:
                    self.failed = True
                    raise OSError(SECRET)
                return super().write(text)
        stdout, stderr = io.StringIO(), FailedOnce()
        previous = signal.getsignal(signal.SIGINT)
        status = await async_main(["chat", "--definition", str(self.definition), "--data-dir", str(self.data_dir)],
            stdin=io.StringIO(""), stdout=stdout, stderr=stderr, runtime_services=self.services)
        self.assertEqual((status, stdout.getvalue()), (5, ""))
        self.assertEqual(signal.getsignal(signal.SIGINT), previous)
        self.assertNotIn(SECRET, stderr.getvalue())
        self.assertTrue((await self.saved())[0][0].closed)

    async def test_storage_lock_and_bad_path_have_safe_json_failures(self):
        await self.invoke(["run", "--definition", str(self.definition), "--message", "one"])
        async with SQLiteSessionStore(self.database):
            status, stdout, _ = await self.invoke(["sessions", "list", "--json"])
        self.assertEqual(status, 5)
        self.assertEqual(json.loads(stdout)["error"]["details"]["reason"], "database_in_use")
        bad_path = self.root / SECRET
        bad_path.write_text("file")
        status, stdout, stderr = await self.invoke(["run", "--data-dir", str(bad_path), "--definition", str(self.definition), "--message", "one", "--json"])
        self.assertEqual(status, 5)
        self.assertNotIn(SECRET, stdout+stderr)

    async def test_interactive_json_and_invalid_profile_options_are_argument_errors_without_work(self):
        cases = [["chat", "--definition", str(self.definition), "--json"],
                 ["validate", "--definition", str(self.definition), "--profile", SECRET],
                 ["validate", "--definition", str(self.definition), "--profile", "a=gemini", "--profile", "a=deepseek"]]
        for arguments in cases:
            with self.subTest(command=arguments[0]):
                status, stdout, stderr = await self.invoke(["--json", *arguments], injected=False)
                self.assertEqual(status, 2)
                self.assertEqual(json.loads(stdout)["error"]["code"], "invalid_arguments")
                self.assertNotIn(SECRET, stdout+stderr)
        self.assertFalse(self.data_dir.exists())

    async def test_eof_closes_owned_agent_resources_once_and_preserves_saved_results(self):
        closed = []
        @asynccontextmanager
        async def owned():
            try:
                yield self.client
            finally:
                closed.append(True)
        services = RuntimeServices(owned_profiles={"default": owned})
        status, stdout, stderr = await self.invoke(["chat", "--definition", str(self.definition)], input="one\n", services=services)
        self.assertEqual((status, stdout), (0, "Final: one\n"), stderr)
        self.assertEqual(len(closed), 2)
        self.assertTrue((await self.saved())[0][0].closed)

    async def test_external_chat_cancellation_stops_model_and_does_not_wait_for_blocked_input(self):
        started = asyncio.Event()
        async def blocked(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
        self.client.handler = blocked
        task = asyncio.create_task(self.invoke(["chat", "--definition", str(self.definition)], input="hello\n"))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        status, stdout, stderr = await asyncio.wait_for(task, 1)
        self.assertEqual((status, stdout), (130, ""))
        self.assertIn("cancelled", stderr)
        self.assertEqual((await self.saved())[0][1][0].status, "cancelled")

    async def test_subprocess_run_and_controlled_stdin_chat_use_installed_package(self):
        args = ["--data-dir", str(self.data_dir), "run", "--definition", str(self.definition), "--message", "one", "--json"]
        result = await self.run_process(args, injected=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["result"]["reply"], "Final: one")
        result = await self.run_process(["chat", "--data-dir", str(self.data_dir), "--definition", str(self.definition)],
                                        injected=True, input="first\nsecond\n/exit\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "Final: first\nFinal: second\n")
        self.assertEqual(json.loads(self.metrics.read_text())["created"], 2)

    def interrupt_process(self, *, idle=False, single=False):
        args = (["run", "--message", "cancel-me", "--json"] if single else ["chat"])
        process = subprocess.Popen([sys.executable, "-I", "-c", _DRIVER, str(self.metrics),
            *args, "--data-dir", str(self.data_dir), "--definition", str(self.definition)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=self.environment, cwd=self.root, text=True)
        prefix = b""
        try:
            if not idle and not single:
                process.stdin.write("cancel-me\n")
                process.stdin.flush()
            marker = b"Session:" if idle else b"_BLOCKING_MODEL_"
            deadline = time.monotonic() + 5
            with selectors.DefaultSelector() as selector:
                selector.register(process.stderr, selectors.EVENT_READ)
                while marker not in prefix and time.monotonic() < deadline:
                    if selector.select(timeout=0.1):
                        chunk = os.read(process.stderr.fileno(), 4096)
                        if not chunk:
                            break
                        prefix += chunk
            self.assertIn(marker, prefix, prefix.decode())
            process.send_signal(signal.SIGINT)
            if not single:
                process.stdin.write("/status\nstill-here\n/exit\n")
                process.stdin.flush()
            stdout, stderr = process.communicate(timeout=5)
            return process.returncode, stdout, prefix.decode()+stderr
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()

    @unittest.skipUnless(os.name == "posix", "POSIX SIGINT subprocess verification")
    async def test_real_ctrl_c_cancels_only_active_turn_then_chat_accepts_next_message(self):
        status, stdout, stderr = await asyncio.to_thread(self.interrupt_process)
        self.assertEqual((status, stdout), (0, "Final: still-here\n"), stderr)
        self.assertIn("Turn cancelled", stderr)
        self.assertIn("last=cancelled", stderr)
        session, turns = (await self.saved())[0]
        self.assertTrue(session.closed)
        self.assertEqual([turn.status for turn in turns], ["cancelled", "completed"])
        self.assertNotIn("history", json.loads(self.metrics.read_text())["requests"][-1]["data"])

    @unittest.skipUnless(os.name == "posix", "POSIX SIGINT subprocess verification")
    async def test_real_ctrl_c_while_waiting_for_input_does_not_terminate_chat_or_create_turn(self):
        status, stdout, stderr = await asyncio.to_thread(self.interrupt_process, idle=True)
        self.assertEqual((status, stdout), (0, "Final: still-here\n"), stderr)
        self.assertIn("Input cancelled", stderr)
        self.assertEqual(len((await self.saved())[0][1]), 1)

    @unittest.skipUnless(os.name == "posix", "POSIX SIGINT subprocess verification")
    async def test_real_ctrl_c_single_run_returns_json_cancelled_and_exit_130(self):
        status, stdout, stderr = await asyncio.to_thread(self.interrupt_process, single=True)
        self.assertEqual(status, 130, stderr)
        self.assertEqual(json.loads(stdout)["error"]["code"], "cancelled")
        self.assertEqual((await self.saved())[0][1][0].status, "cancelled")
