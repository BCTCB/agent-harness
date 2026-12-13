"""Data-only packs, explicit scripted/live paths and bounded synthetic reports."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import MagicMock, patch
import unittest

import httpx

from agent_harness import observability as tracing
from agent_harness.cli.commands import async_main
from agent_harness.conversation import EventEmitter, InMemorySessionStore, RuntimeServices, SQLiteSessionStore, event_context, load_definition
from agent_harness.conversation.evaluation import (EvaluationError, EvaluationSuite, evaluate_conversation,
    load_evaluation_suite, load_experiment_definition, validate_evaluation)
from agent_harness.providers import create_provider


SECRET = "PRIVATE_EVALUATION_CREDENTIAL_1938"
PACKS = Path(__file__).resolve().parents[1] / "examples" / "definitions"


class EvaluationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(PACKS, self.root / "definitions")
        self.health = self.root / "definitions" / "health" / "team.json"
        self.learning = self.root / "definitions" / "learning" / "team.json"
        self.environment = {key: value for key, value in os.environ.items() if key not in {
            "LLM_PROVIDER", "GEMINI_API_KEY", "GEMINI_MODEL", "DEEPSEEK_API_KEY", "DEEPSEEK_MODEL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"}}
        self.environment["LANGFUSE_TRACING_ENABLED"] = "false"

    def suite(self, definition=None):
        return load_evaluation_suite((definition or self.health).parent / "demo.json")

    async def invoke(self, args, *, services=None, environment=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, environment if environment is not None else self.environment, clear=True):
            status = await async_main(["--json", *args], stdin=io.StringIO(""), stdout=stdout, stderr=stderr, runtime_services=services)
        return status, json.loads(stdout.getvalue()), stderr.getvalue()

    async def evaluate(self, definition=None, **options):
        definition = definition or self.health
        return await evaluate_conversation(load_experiment_definition(definition), self.suite(definition), **options)

    def modified_suite(self, mutate):
        data = self.suite().model_dump(mode="json")
        mutate(data)
        return EvaluationSuite.model_validate_json(json.dumps(data))

    async def test_both_packs_validate_with_external_prompts_and_different_role_combinations(self):
        health = load_definition(self.health, model_profiles={"default"})
        learning = load_definition(self.learning, model_profiles={"default"})
        self.assertEqual({agent.id for agent in health.agents}, {"host", "advisor", "reviewer"})
        self.assertEqual({agent.id for agent in learning.agents}, {"tutor", "checker"})
        for definition in (self.health, self.learning):
            status, envelope, stderr = await self.invoke(["validate", "--definition", str(definition)])
            self.assertEqual(status, 0, stderr)
            self.assertTrue(envelope["ok"])
            team = load_definition(definition, model_profiles={"default"})
            self.assertTrue(all(agent.source.prompt_path for agent in team.agents))

    async def test_both_complete_offline_suites_show_direct_consultation_history_and_expected_failure(self):
        for definition, expected_calls in ((self.health, 9), (self.learning, 7)):
            report = await self.evaluate(definition)
            self.assertTrue(report.passed)
            self.assertEqual((report.mode, report.model_calls), ("scripted", expected_calls))
            self.assertEqual([case.id for case in report.cases], ["direct", "consult", "history", "restricted"])
            self.assertTrue(all(case.script_matched for case in report.cases))
            self.assertEqual(report.cases[-1].turns[0].result.error_code, "forbidden_recipient")
            self.assertFalse(report.cases[-1].turns[0].routing_legal)
            self.assertEqual(report.cases[2].turns[1].calls[0].history_turns, 1)
            self.assertTrue(all(call.usage is None for case in report.cases for turn in case.turns for call in turn.calls))
            self.assertTrue(all(case.semantic_status == "not_evaluated" for case in report.cases))

    async def test_role_renaming_and_prompt_changes_need_only_data_edits(self):
        old = load_experiment_definition(self.learning)
        for path in list(self.learning.parent.rglob("*")):
            if path.is_file():
                path.write_text(path.read_text().replace("tutor", "guide").replace("checker", "critic"))
                renamed = path.with_name(path.name.replace("tutor", "guide").replace("checker", "critic"))
                if renamed != path:
                    path.rename(renamed)
        report = await self.evaluate(self.learning)
        self.assertTrue(report.passed)
        self.assertNotEqual(old.content_hash, report.definition_hash)
        self.assertEqual({call.agent_id for case in report.cases for turn in case.turns for call in turn.calls}, {"guide", "critic"})

    async def test_removing_allowed_edge_changes_actual_behavior_without_changing_python(self):
        path = self.learning.parent / "agents" / "tutor.agent.json"
        data = json.loads(path.read_text())
        data["collaboration"]["allowed_recipients"] = []
        path.write_text(json.dumps(data))
        report = await self.evaluate(self.learning, case_ids=("consult",))
        turn = report.cases[0].turns[0]
        self.assertFalse(report.passed)
        self.assertEqual((turn.result.status, turn.result.error_code, turn.model_calls), ("failed", "forbidden_recipient", 1))
        self.assertEqual(turn.routes, ())
        self.assertFalse(report.cases[0].script_matched)

    async def test_named_profiles_in_explicit_scripted_mode_do_not_need_real_credentials(self):
        for path in (self.learning.parent / "agents").glob("*.agent.json"):
            data = json.loads(path.read_text())
            data["model_profile"] = "synthetic_profile"
            path.write_text(json.dumps(data))
        status, envelope, stderr = await self.invoke(["demo", "--definition", str(self.learning)])
        self.assertEqual(status, 0, stderr)
        self.assertEqual(envelope["result"]["mode"], "scripted")

    async def test_script_mismatch_cannot_pass_even_if_expected_error_is_model_error(self):
        def change(data):
            turn = data["cases"][0]["turns"][0]
            turn.update(expected_status="failed", expected_error="model_error")
            data["cases"][0]["script"][0]["agent_id"] = "advisor"
        report = await evaluate_conversation(load_experiment_definition(self.health), self.modified_suite(change), case_ids=("direct",))
        self.assertFalse(report.passed)
        self.assertFalse(report.cases[0].script_matched)

    async def test_unused_script_steps_and_wrong_history_are_reported_as_fixture_failures(self):
        for mode in ("extra", "history", "task"):
            def change(data):
                script = data["cases"][0]["script"]
                if mode == "extra": script.append(deepcopy(script[0]))
                if mode == "history": script[0]["history_turns"] = 9
                if mode == "task": script[0]["expected_task"] = "Does not match"
            report = await evaluate_conversation(load_experiment_definition(self.health), self.modified_suite(change), case_ids=("direct",))
            self.assertFalse(report.passed)
            self.assertFalse(report.cases[0].script_matched)

    async def test_literal_reply_constraint_is_mechanical_and_never_claims_semantic_quality(self):
        suite = self.modified_suite(lambda data: data["cases"][0]["turns"][0].update(reply_contains=["UNMATCHED_LITERAL"]))
        report = await evaluate_conversation(load_experiment_definition(self.health), suite, case_ids=("direct",))
        self.assertFalse(report.passed)
        turn = report.cases[0].turns[0]
        self.assertFalse(next(check.passed for check in turn.checks if check.name == "reply_contains"))
        self.assertEqual(report.cases[0].semantic_status, "not_evaluated")
        self.assertNotIn("semantic_score", report.model_dump_json())

    async def test_sample_and_case_selection_limits_are_reported(self):
        report = await self.evaluate(max_samples=1)
        self.assertTrue(report.passed)
        self.assertEqual([case.id for case in report.cases], ["direct"])
        self.assertEqual({case.reason for case in report.skipped}, {"sample_limit"})
        report = await self.evaluate(case_ids=("history",))
        self.assertEqual([case.id for case in report.cases], ["history"])
        self.assertEqual({case.reason for case in report.skipped}, {"not_selected"})

    async def test_global_call_cap_stops_underlying_calls_mid_delegation_and_skips_remaining_work(self):
        report = await self.evaluate(max_model_calls=2)
        self.assertFalse(report.passed)
        self.assertEqual((report.model_calls, report.runtime_model_calls), (2, 3))
        self.assertTrue(report.budget_blocked)
        self.assertEqual(report.cases[-1].turns[0].result.error_code, "model_call_budget_exceeded")
        self.assertFalse(report.cases[-1].turns[0].calls[-1].request_started)
        self.assertEqual({case.reason for case in report.skipped}, {"call_budget"})

    async def test_exact_budget_completion_passes_and_unstarted_turns_are_not_fabricated(self):
        report = await self.evaluate(case_ids=("direct",), max_model_calls=1)
        self.assertTrue(report.passed)
        self.assertFalse(report.budget_blocked)
        store = InMemorySessionStore()
        report = await self.evaluate(case_ids=("history",), max_model_calls=1, store=store)
        case = report.cases[0]
        self.assertFalse(report.passed)
        self.assertEqual((len(case.turns), case.expected_turns), (1, 2))
        self.assertEqual(len(await store.list_turns(case.session_id)), 1)
        self.assertTrue((await store.get_session(case.session_id)).closed)

    async def test_expected_actors_routes_call_limits_and_status_mismatches_are_reported(self):
        changes = [lambda turn: turn.update(expected_agents=["advisor"]),
                   lambda turn: turn.update(expected_status="failed", expected_error="timeout"),
                   lambda turn: turn.update(entry_history_turns=5),
                   lambda turn: turn.update(routing_legal=False)]
        for change in changes:
            suite = self.modified_suite(lambda data: change(data["cases"][0]["turns"][0]))
            report = await evaluate_conversation(load_experiment_definition(self.health), suite, case_ids=("direct",))
            self.assertFalse(report.passed)
        suite = self.modified_suite(lambda data: data["cases"][1]["turns"][0].update(allowed_routes=[], max_model_calls=1))
        report = await evaluate_conversation(load_experiment_definition(self.health), suite, case_ids=("consult",))
        checks = {check.name: check.passed for check in report.cases[0].turns[0].checks}
        self.assertFalse(checks["allowed_routes"])
        self.assertFalse(checks["max_model_calls"])

    async def test_invalid_suite_versions_unknown_fields_duplicate_keys_and_types_are_rejected(self):
        original = self.suite().model_dump(mode="json")
        path = self.root / "invalid.json"
        bad = []
        for change in (lambda data: data.update(schema_version="99"), lambda data: data.update(data_origin="user_sessions"),
                       lambda data: data.update(api_key=SECRET), lambda data: data["cases"].append(deepcopy(data["cases"][0])),
                       lambda data: data["cases"][0]["turns"][0].update(max_model_calls=True),
                       lambda data: data["cases"][0]["script"][0]["action"].update(reasoning=SECRET)):
            data = deepcopy(original); change(data); bad.append(json.dumps(data))
        bad.extend(["{", json.dumps(original)[:-1] + ',"schema_version":"1"}', 'NaN'])
        for raw in bad:
            path.write_text(raw)
            with self.assertRaises(EvaluationError) as caught:
                load_evaluation_suite(path)
            self.assertNotIn(SECRET, str(caught.exception))

    async def test_selection_and_execution_modes_are_validated_before_model_calls(self):
        team, suite = load_experiment_definition(self.health), self.suite()
        for options in ({"case_ids":("missing",)}, {"case_ids":("direct","direct")}, {"max_samples":0},
                        {"max_model_calls":True}, {"live":True}, {"services":RuntimeServices()}):
            with self.subTest(options=list(options)), self.assertRaises(EvaluationError):
                await evaluate_conversation(team, suite, **options)
        bad = self.modified_suite(lambda data: data["cases"][0]["script"][0].update(agent_id="absent"))
        with self.assertRaises(EvaluationError):
            validate_evaluation(team, bad)
        with self.assertRaises(EvaluationError):
            validate_evaluation(team, suite, case_ids=("restricted",), live=True)

    async def test_scripted_path_does_not_initialize_providers_or_sdk_even_when_both_are_configured(self):
        sdk = MagicMock()
        sdk.start_as_current_observation.return_value.__exit__.return_value = False
        env = {**self.environment, "GEMINI_API_KEY":SECRET, "GEMINI_MODEL":"test-model", "LANGFUSE_TRACING_ENABLED":"true"}
        with patch.object(tracing, "_client", sdk), patch.object(tracing, "_initialized", True), \
             patch("agent_harness.cli.services.open_provider", side_effect=AssertionError("must remain offline")):
            status, envelope, stderr = await self.invoke(["evaluate", "--definition", str(self.health)], environment=env)
            self.assertEqual(status, 0, stderr)
            self.assertEqual(envelope["result"]["mode"], "scripted")
            sdk.start_as_current_observation.assert_not_called()
            with tracing.observation("outside"):
                pass
            sdk.start_as_current_observation.assert_called_once()

    async def test_offline_context_is_task_local_and_keeps_cli_event_consumer(self):
        sdk = MagicMock()
        sdk.start_as_current_observation.return_value.__exit__.return_value = False
        events = []
        async def outside():
            await asyncio.sleep(0)
            with tracing.observation("outside-task"):
                pass
        with patch.object(tracing, "_client", sdk), patch.object(tracing, "_initialized", True):
            with event_context(EventEmitter([events.append])):
                report, _ = await asyncio.gather(self.evaluate(case_ids=("direct",)), outside())
        self.assertTrue(report.passed)
        self.assertTrue(any(event.kind == "turn_completed" for event in events))
        names = [call.kwargs["name"] for call in sdk.start_as_current_observation.call_args_list]
        self.assertEqual(names, ["outside-task"])

    async def test_live_mode_never_consumes_scripts_and_requires_explicit_eligible_samples(self):
        calls = []
        class Live:
            async def generate(self, instruction, data, *, schema=None):
                calls.append(data)
                return '{"action":"reply","content":"INJECTED_LIVE_REPLY"}'
        report = await self.evaluate(live=True, services=RuntimeServices({"default":Live()}), case_ids=("direct",))
        self.assertTrue(report.passed)
        self.assertEqual((report.mode, report.model_calls, len(calls)), ("live", 1, 1))
        self.assertIsNone(report.cases[0].script_matched)
        self.assertEqual(report.cases[0].turns[0].result.reply, "INJECTED_LIVE_REPLY")
        self.assertEqual(report.cases[0].semantic_status, "not_evaluated")

    async def test_live_total_budget_cannot_be_bypassed_by_delegation_or_new_sample(self):
        calls = []
        class Live:
            async def generate(self, instruction, data, *, schema=None):
                calls.append(data)
                if data["agent_id"] == "host":
                    return '{"action":"delegate","recipient":"advisor","content":"Consult"}'
                return '{"action":"reply","content":"Peer reply"}'
        report = await self.evaluate(live=True, services=RuntimeServices({"default":Live()}), case_ids=("consult","history"), max_model_calls=1)
        self.assertEqual((report.model_calls, len(calls)), (1, 1))
        self.assertFalse(report.passed)
        self.assertTrue(report.budget_blocked)
        self.assertTrue(any(case.reason == "call_budget" for case in report.skipped))

    async def test_owned_live_clients_are_released_and_experiments_do_not_read_session_lists(self):
        released = []
        class Live:
            async def generate(self, *args, **kwargs):
                return '{"action":"reply","content":"Final"}'
        @asynccontextmanager
        async def owned():
            try: yield Live()
            finally: released.append(True)
        store = InMemorySessionStore()
        with patch.object(store, "list_sessions", side_effect=AssertionError("must not inspect real sessions")):
            report = await self.evaluate(live=True, services=RuntimeServices(owned_profiles={"default":owned}),
                                         case_ids=("direct",), store=store)
        self.assertTrue(report.passed)
        self.assertEqual(len(released), 3)

    async def test_live_selection_excludes_offline_negative_fixture_and_invalid_selection_precedes_credentials(self):
        team, suite = load_experiment_definition(self.health), self.suite()
        self.assertEqual(validate_evaluation(team, suite, live=True), ("direct","consult","history"))
        status, envelope, stderr = await self.invoke(["evaluate","--definition",str(self.health),"--live","--case","restricted"])
        self.assertEqual(status, 3, stderr)
        self.assertEqual(envelope["error"]["code"], "invalid_samples")

    async def test_live_without_keys_reports_configuration_error_and_does_not_create_store(self):
        directory = self.root / "uncreated"
        with patch("agent_harness.cli.services.open_provider", side_effect=AssertionError("no provider should open")):
            status, envelope, stderr = await self.invoke(["evaluate","--definition",str(self.health),"--live","--data-dir",str(directory)])
        self.assertEqual(status, 4, stderr)
        self.assertEqual(envelope["error"]["code"], "not_configured")
        self.assertFalse(directory.exists())

    async def test_real_provider_paths_are_selected_only_with_live_and_report_actual_fixture_usage(self):
        for provider in ("gemini","deepseek"):
            requests, clients = [], []
            def handle(request):
                requests.append(request)
                raw='{"action":"reply","content":"TRANSPORT_FIXTURE_REPLY"}'
                return httpx.Response(200,json={"usageMetadata":{"promptTokenCount":10,"candidatesTokenCount":3,"totalTokenCount":13},
                    "candidates":[{"finishReason":"STOP","content":{"parts":[{"text":raw}]}}]} if provider=="gemini" else
                    {"usage":{"prompt_tokens":10,"completion_tokens":3,"total_tokens":13},"choices":[{"finish_reason":"stop","message":{"content":raw}}]})
            @asynccontextmanager
            async def opener(settings):
                async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
                    clients.append(http)
                    yield create_provider(http,settings)[0]
            env={**self.environment,"LLM_PROVIDER":provider,provider.upper()+"_API_KEY":SECRET,provider.upper()+"_MODEL":"test-model"}
            with patch("agent_harness.cli.services.open_provider",opener):
                status,envelope,stderr=await self.invoke(["evaluate","--definition",str(self.health),"--live","--case","direct","--max-calls","1"],environment=env)
            self.assertEqual(status,0,stderr)
            report=envelope["result"]
            self.assertEqual((report["mode"],len(requests),report["model_calls"]),("live",1,1))
            self.assertEqual(report["cases"][0]["turns"][0]["calls"][0]["usage"]["total_tokens"],13)
            self.assertTrue(all(client.is_closed for client in clients))
            self.assertNotIn(SECRET,json.dumps(envelope)+stderr)

    async def test_cli_rejects_implicit_live_switches_bad_limits_and_session_import(self):
        for suffix in (["--live"], ["--max-calls","0"], ["--max-samples","-1"], ["--session",SECRET]):
            status,envelope,stderr=await self.invoke(["demo","--definition",str(self.health),*suffix])
            self.assertEqual(status,2,stderr)
            self.assertNotIn(SECRET,json.dumps(envelope)+stderr)
        status,envelope,_=await self.invoke(["evaluate","--definition",str(self.health),"--profile","default=gemini"])
        self.assertEqual(status,2)
        self.assertEqual(envelope["error"]["code"],"invalid_arguments")

    async def test_cli_failure_report_is_one_json_object_and_expected_restriction_is_not_fake_success(self):
        status,envelope,stderr=await self.invoke(["demo","--definition",str(self.health),"--max-calls","1"])
        self.assertEqual(status,5,stderr)
        self.assertEqual(envelope["error"]["code"],"evaluation_failed")
        self.assertEqual(envelope["result"]["model_calls"],1)
        status,envelope,stderr=await self.invoke(["demo","--definition",str(self.health),"--case","restricted"])
        self.assertEqual(status,0,stderr)
        turn=envelope["result"]["cases"][0]["turns"][0]
        self.assertEqual((turn["result"]["status"],turn["result"]["error_code"]),("failed","forbidden_recipient"))
        self.assertTrue(turn["passed"])

    async def test_default_experiments_do_not_open_user_database_and_explicit_storage_saves_only_new_cases(self):
        with patch("agent_harness.cli.experiments.SQLiteSessionStore",side_effect=AssertionError("no default user DB")):
            status,envelope,stderr=await self.invoke(["demo","--definition",str(self.health)])
        self.assertEqual(status,0,stderr)
        directory=self.root/"saved"
        status,envelope,stderr=await self.invoke(["demo","--definition",str(self.health),"--data-dir",str(directory)])
        self.assertEqual(status,0,stderr)
        async with SQLiteSessionStore(directory/"conversations.sqlite3") as store:
            sessions=await store.list_sessions()
            self.assertEqual(len(sessions),4)
            self.assertTrue(all(session.closed for session in sessions))
            history=next(case for case in envelope["result"]["cases"] if case["id"]=="history")
            self.assertEqual(len(await store.list_turns(history["session_id"])),2)

    async def test_report_omits_private_collaboration_bodies_but_keeps_call_and_route_metadata(self):
        report=await self.evaluate(case_ids=("consult",))
        raw=report.model_dump_json()
        self.assertIn('"parent_call_id"',raw)
        self.assertIn('"recipient":"advisor"',raw)
        self.assertNotIn("这是返回直接调用者的合成协作意见",raw)
        self.assertNotIn("【合成咨询】",raw)
        self.assertNotIn("你是日常健康习惯对话的协调者",raw)

    async def test_subprocess_module_and_installed_console_demo_work_outside_source_without_keys(self):
        console=Path(sys.executable).with_name("agent-harness.exe" if os.name=="nt" else "agent-harness")
        for prefix in ([sys.executable,"-I","-m","agent_harness.cli"],[str(console)]):
            result=await asyncio.to_thread(subprocess.run,[*prefix,"demo","--definition",str(self.learning),"--json"],
                capture_output=True,text=True,cwd=self.root,env=self.environment,timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
            report=json.loads(result.stdout)["result"]
            self.assertEqual((report["mode"],report["model_calls"]),("scripted",7))
            self.assertIn("SCRIPTED OFFLINE",result.stderr)

    async def test_human_demo_output_and_explicit_event_stream_are_labelled_without_protocol_json(self):
        stdout,stderr=io.StringIO(),io.StringIO()
        status=await async_main(["demo","--definition",str(self.health),"--events"],stdout=stdout,stderr=stderr)
        self.assertEqual(status,0,stderr.getvalue())
        self.assertIn("SCRIPTED OFFLINE",stdout.getvalue())
        self.assertIn("not evaluated",stdout.getvalue())
        self.assertIn("forbidden_recipient",stdout.getvalue())
        self.assertNotIn('"action":',stdout.getvalue())
        events=[json.loads(line) for line in stderr.getvalue().splitlines() if line.startswith("{")]
        self.assertTrue(any(event["kind"]=="turn_completed" for event in events))

    async def test_cancellation_propagates_and_saves_cancelled_turn_in_supplied_store(self):
        started=asyncio.Event()
        class Live:
            async def generate(self,*args,**kwargs):
                started.set()
                await asyncio.Event().wait()
        store=InMemorySessionStore()
        task=asyncio.create_task(self.evaluate(live=True,services=RuntimeServices({"default":Live()}),store=store,case_ids=("direct",)))
        await asyncio.wait_for(started.wait(),1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        session=(await store.list_sessions())[0]
        self.assertTrue(session.closed)
        self.assertEqual((await store.list_turns(session.session_id))[0].status,"cancelled")
