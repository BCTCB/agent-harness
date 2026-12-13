"""Rejected responses remain rejected, with safe, correlated evidence and no retries."""

import argparse
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from agent_harness.cli.live_acceptance import run_acceptance
from agent_harness.conversation import EventEmitter, RuntimeServices, SQLiteSessionStore
from agent_harness.conversation.evaluation.acceptance import LedgerTransport
from agent_harness.conversation.errors import ActionPermissionError, ActionValidationError
from agent_harness.conversation.evaluation import evaluate_conversation, load_evaluation_suite, load_experiment_definition
from agent_harness.conversation.events import event_context
from agent_harness.conversation.execution.messages import AgentCall, parse_action
from agent_harness.providers.deepseek import DeepSeekClient, DeepSeekSettings
from agent_harness.observability.diagnostics import ModelFailure, exception_failure
from agent_harness.errors import AIProviderError, AIUnavailable


PACK = Path(__file__).resolve().parents[1] / "examples" / "definitions" / "learning"
SECRET = "PRIVATE_DIAGNOSTIC_CREDENTIAL_4192"


def completion(content='{"action":"reply","content":"Synthetic reply"}', **changes):
    return {"choices": [{"finish_reason": "stop", "message": {"content": content}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}, **changes}


class FailureDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def provider(self, handler):
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(http.aclose)
        return DeepSeekClient(DeepSeekSettings(SECRET, "synthetic-model"), http)

    async def rejected(self, response, *, schema=None, unavailable=False):
        provider = await self.provider(lambda request: response)
        with self.assertRaises(AIUnavailable if unavailable else AIProviderError) as caught:
            await provider.generate("Synthetic instruction", {}, schema={} if schema is None else schema)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertNotIn(SECRET, repr(caught.exception))
        failure = exception_failure(caught.exception)
        self.assertIsNotNone(failure)
        self.assertNotIn(SECRET, failure.model_dump_json())
        return failure

    async def test_http_200_rejection_stages_remain_distinct_without_provider_prose(self):
        cases = [
            (httpx.Response(200, text=SECRET), "response_json", "invalid_json"),
            (httpx.Response(200, content=b'{"bad":"\xff"}'), "response_json", "invalid_unicode"),
            (httpx.Response(200, json=[]), "response_json", "not_object"),
            (httpx.Response(200, json={"error": SECRET}), "response_shape", "provider_error"),
            (httpx.Response(200, json={}), "response_shape", "missing_field"),
            (httpx.Response(200, json={"choices": {}}), "response_shape", "invalid_field_type"),
            (httpx.Response(200, json={"choices": []}), "response_shape", "empty_choices"),
            (httpx.Response(200, json={"choices": [None]}), "response_shape", "invalid_field_type"),
            (httpx.Response(200, json={"choices": [{"message": {}}]}), "response_shape", "missing_field"),
            (httpx.Response(200, json={"choices": [{"finish_reason": SECRET}]}), "completion", "unexpected_finish_reason"),
            (httpx.Response(200, json={"choices": [{"finish_reason": "stop"}]}), "response_shape", "missing_field"),
            (httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": []}]}), "response_shape", "invalid_field_type"),
            (httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {}}]}), "response_shape", "missing_field"),
            (httpx.Response(200, json=completion(None)), "content", "invalid_field_type"),
            (httpx.Response(200, json=completion(" \n")), "content", "empty_content"),
            (httpx.Response(200, json=completion("x"*200001)), "content", "content_too_large"),
        ]
        for response, stage, reason in cases:
            with self.subTest(stage=stage, reason=reason):
                failure = await self.rejected(response)
                self.assertEqual((failure.stage, failure.reason, failure.http_status, failure.provider),
                                 (stage, reason, 200, "deepseek"))

    async def test_finish_reason_and_tool_call_checks_are_not_relaxed(self):
        for reason, expected in [("length", "length"), ("content_filter", "content_filter"), (SECRET, "other"), ([SECRET], "other")]:
            body = completion()
            body["choices"][0]["finish_reason"] = reason
            failure = await self.rejected(httpx.Response(200, json=body))
            self.assertEqual((failure.reason, failure.finish_reason), ("unexpected_finish_reason", expected))
        body = completion()
        body["choices"][0]["message"]["tool_calls"] = [{"name": SECRET}]
        failure = await self.rejected(httpx.Response(200, json=body))
        self.assertEqual(failure.reason, "unexpected_tool_calls")

    async def test_json_failures_distinguish_syntax_duplicate_nonfinite_and_unicode(self):
        for text, reason in [("{" + SECRET, "invalid_json"), ('{"a":1,"a":2}', "duplicate_json_key"),
                             ('{"a":NaN}', "non_finite_json"), ('{"a":1e999}', "non_finite_json"),
                             ('[]', "not_object"), ('{"a":"\\ud800"}', "invalid_unicode")]:
            with self.subTest(reason=reason):
                failure = await self.rejected(httpx.Response(200, json=completion(text)))
                self.assertEqual((failure.stage, failure.reason), ("content_json", reason))
                if reason == "invalid_json":
                    self.assertIsInstance(failure.json_error_offset, int)

    async def test_http_status_and_network_classification_preserves_exception_types(self):
        for status in (400, 401, 402, 403, 408, 429, 503):
            failure = await self.rejected(httpx.Response(status, text=SECRET), unavailable=status != 400)
            self.assertEqual((failure.stage, failure.reason, failure.http_status), ("http", "http_status", status))
        for error, reason in [(httpx.ReadTimeout(SECRET), "timeout"), (httpx.ConnectError(SECRET), "network_error")]:
            def handler(request):
                raise error
            provider = await self.provider(handler)
            with self.assertRaises(AIUnavailable) as caught:
                await provider.generate("instruction", {})
            self.assertEqual(exception_failure(caught.exception).reason, reason)
            self.assertNotIn(SECRET, str(caught.exception))

    async def test_valid_and_plain_text_responses_keep_existing_contract(self):
        provider = await self.provider(lambda request: httpx.Response(200, json=completion(" Plain response ")))
        self.assertEqual(await provider.generate("instruction", {}), "Plain response")
        provider = await self.provider(lambda request: httpx.Response(200, json=completion()))
        self.assertEqual(parse_action(await provider.generate("instruction", {}, schema={})).action, "reply")

    async def test_action_json_schema_and_permission_failures_have_separate_stages(self):
        for text, error, stage, reason in [
            ('{', ActionValidationError, "content_json", "invalid_json"),
            ('{"action":"reply","content":"a","content":"b"}', ActionValidationError, "content_json", "duplicate_json_key"),
            ('{"action":"reply","content":"' + SECRET + '","extra":true}', ActionValidationError, "action_schema", "invalid_action"),
            ('{"action":"delegate","recipient":"absent","content":"' + SECRET + '"}', ActionPermissionError, "action_permission", "forbidden_recipient"),
        ]:
            with self.assertRaises(error) as caught:
                parse_action(text, allowed_recipients=())
            failure = exception_failure(caught.exception)
            self.assertEqual((failure.stage, failure.reason), (stage, reason))
            self.assertNotIn(SECRET, str(caught.exception) + failure.model_dump_json())

    async def test_failure_is_correlated_in_events_sqlite_export_and_evaluation(self):
        provider = await self.provider(lambda request: httpx.Response(200, json=completion('{"broken":' + SECRET)))
        team = load_experiment_definition(PACK / "team.json")
        suite = load_evaluation_suite(PACK / "online.json")
        events = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.sqlite3"
            async with SQLiteSessionStore(path) as store:
                with event_context(EventEmitter([events.append], trace=False)):
                    report = await evaluate_conversation(team, suite, live=True, services=RuntimeServices({"default": provider}),
                                                         store=store, case_ids=("simple",))
                turn_report = report.cases[0].turns[0]
                call = turn_report.calls[0]
                self.assertEqual((turn_report.result.error_code, call.failure.reason), ("model_error", "invalid_json"))
                self.assertEqual(call.usage.total_tokens, 5)
                turn = await store.get_turn(turn_report.result.turn_id)
                self.assertEqual(turn.calls[0].failure, call.failure)
                export = await store.export_session(report.cases[0].session_id)
                self.assertNotIn(SECRET, export.model_dump_json())
                legacy = turn.calls[0].model_dump()
                legacy.pop("failure")
                self.assertIsNone(AgentCall.model_validate(legacy).failure)
            async with SQLiteSessionStore(path) as store:
                self.assertEqual((await store.get_turn(turn.turn_id)).calls[0].failure, call.failure)
        for event in (e for e in events if e.kind in {"agent_failed", "turn_failed"}):
            self.assertEqual((event.call_id, event.failure), (call.call_id, call.failure))
        self.assertNotIn(SECRET, json.dumps([e.model_dump(mode="json") for e in events]))

    async def test_valid_provider_json_with_invalid_action_keeps_invalid_action_error(self):
        provider = await self.provider(lambda request: httpx.Response(200, json=completion('{"unexpected":"' + SECRET + '"}')))
        report = await evaluate_conversation(load_experiment_definition(PACK/"team.json"),
            load_evaluation_suite(PACK/"online.json"), live=True, services=RuntimeServices({"default": provider}), case_ids=("simple",))
        turn = report.cases[0].turns[0]
        self.assertEqual((turn.result.error_code, turn.calls[0].failure.stage), ("invalid_action", "action_schema"))
        self.assertNotIn(SECRET, report.model_dump_json())

    async def test_acceptance_ledger_joins_http_200_to_the_actual_rejection(self):
        attempted = []
        events = []
        def handler(request):
            attempted.append(True)
            body = completion() if len(attempted) == 1 else completion("{" + SECRET)
            return httpx.Response(200, json=body)
        original = LedgerTransport
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(provider="deepseek", suite=[(str(PACK/"team.json"), str(PACK/"online.json"))],
                output=str(root/"batch"), ledger=str(root/"ledger.json"), repeats=1, max_requests=2, max_calls_per_suite=1, case=["simple"])
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "synthetic-model"}), \
                 patch("agent_harness.cli.live_acceptance.LedgerTransport", transport), \
                 event_context(EventEmitter([events.append], trace=False)):
                self.assertEqual(await run_acceptance(args), 5)
            ledger = json.loads((root/"ledger.json").read_text())
            result = json.loads((root/"batch/results.json").read_text())
            rejection = ledger["requests"][1]
            failure = result["summary"]["failures"][0]
            self.assertEqual(len(attempted), 2)  # One probe, one rejection, no retry.
            self.assertEqual((rejection["http_status"], rejection["model_outcome"]), (200, "rejected"))
            self.assertEqual((rejection["call_id"], rejection["failure"]), (failure["call_id"], failure["failure"]))
            self.assertEqual(failure["failure"]["reason"], "invalid_json")
            self.assertEqual(next(e.call_id for e in events if e.kind == "agent_failed"), rejection["call_id"])
            self.assertNotIn(SECRET, "".join(p.read_text() for p in root.rglob("*.json")))

    async def test_untrusted_failure_attributes_cannot_enter_metadata(self):
        for value in ({"stage": SECRET}, ModelFailure.model_construct(stage=SECRET, reason=SECRET)):
            error = AIProviderError(SECRET)
            error.failure = value
            self.assertIsNone(exception_failure(error))
        with self.assertRaises(ValidationError):
            ModelFailure(stage="content", reason=SECRET)
