"""A rejected response must survive acceptance capture with its real diagnosis."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from agent_harness.cli.live_acceptance import run_acceptance
from agent_harness.cli.acceptance_budget import main as budget_main
from agent_harness.conversation.evaluation.acceptance import AcceptanceError, LedgerTransport, RequestLedger, response_diagnostic
from agent_harness.conversation import ConversationRuntime, RuntimeServices, load_definition
from agent_harness.providers.deepseek import DeepSeekClient, DeepSeekSettings, _validate_json
from agent_harness.observability.diagnostics import exception_failure
from agent_harness.errors import AIProviderError, AIUnavailable
from agent_harness.observability import capture_model_usage


PACK = Path(__file__).resolve().parents[1] / "examples" / "definitions" / "learning"
SECRET = "SYNTHETIC_STABILITY_CREDENTIAL_6914"


def completion(content='{"action":"reply","content":"Synthetic response"}'):
    return {"choices": [{"finish_reason": "stop", "message": {"content": content}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


class RuntimeStabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_capture_and_adapter_agree_on_every_rejection_layer(self):
        truncated = completion()
        truncated["choices"][0]["finish_reason"] = "length"
        strange_reason = completion()
        strange_reason["choices"][0]["finish_reason"] = [SECRET]
        tool_call = completion()
        tool_call["choices"][0]["message"]["tool_calls"] = [{"name": SECRET}]
        cases = [
            (200, b'{"choices":[{"finish_reason":"stop","message":{"content":"\\ud800"}}]}'),
            (200, b'{"choices":[],"choices":[]}'),
            (200, b'{"choices":NaN}'),
            (200, b'{"choices":1e999}'),
            (200, b'{"choices":"\xff"}'),
            (200, b'[]'),
            (200, b'{'),
        ]
        for body in ({}, {"choices": []}, {"choices": [None]},
                     {"choices": [{"finish_reason": "stop", "message": []}]},
                     truncated, strange_reason, tool_call, completion(None), completion(" "),
                     completion('{"value":1e999}'), completion('{"value":1,"value":2}'),
                     completion('{"value":"\\ud800"}'), completion('{"value":"bad\\q"}')):
            cases.append((200, json.dumps(body).encode()))
        cases.extend((status, SECRET.encode()) for status in (400, 401, 429, 503))
        for status, raw in cases:
            with self.subTest(status=status, raw_size=len(raw)):
                response = httpx.Response(status, content=raw)
                diagnostic, _ = response_diagnostic(response, "deepseek")
                async with httpx.AsyncClient(transport=httpx.MockTransport(
                        lambda request: httpx.Response(status, content=raw))) as http:
                    client = DeepSeekClient(DeepSeekSettings(SECRET, "synthetic-model"), http)
                    with self.assertRaises((AIProviderError, AIUnavailable)) as caught:
                        await client.generate("Synthetic instruction", {}, schema={})
                self.assertEqual(diagnostic["adapter_failure"], exception_failure(caught.exception).model_dump(mode="json"))
                self.assertNotIn(SECRET, json.dumps(diagnostic))

    async def test_diagnostic_validation_does_not_record_usage_twice(self):
        response = httpx.Response(200, json=completion())
        with capture_model_usage() as captured:
            diagnostic, content = response_diagnostic(response, "deepseek")
            self.assertIsNone(captured.usage)
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response)) as http:
                client = DeepSeekClient(DeepSeekSettings(SECRET, "synthetic-model"), http)
                self.assertEqual(await client.generate("Synthetic instruction", {}, schema={}), content)
            self.assertEqual(captured.usage, {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5})
        self.assertIsNone(diagnostic["adapter_failure"])

    async def test_invalid_unicode_capture_keeps_real_failure_in_ledger_and_report(self):
        attempts = []
        def handler(request):
            attempts.append(True)
            if len(attempts) == 1:
                return httpx.Response(200, json=completion())
            # The old capture returned an unpaired surrogate and write_json
            # raised UnicodeEncodeError before the adapter could classify it.
            return httpx.Response(200, content=(
                b'{"choices":[{"finish_reason":"stop","message":{"content":"\\ud800"}}]}'))
        original = LedgerTransport
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(provider="deepseek", suite=[(str(PACK/"team.json"), str(PACK/"online.json"))],
                output=str(root/"batch"), ledger=str(root/"ledger.json"), repeats=1,
                max_requests=2, max_calls_per_suite=1, case=["simple"])
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "synthetic-model"}), \
                 patch("agent_harness.cli.live_acceptance.LedgerTransport", transport):
                self.assertEqual(await run_acceptance(args), 5)
            ledger = json.loads((root/"ledger.json").read_text())
            result = json.loads((root/"batch/results.json").read_text())
            capture = json.loads((root/"batch/provider-responses/002.json").read_text())
            rejection = ledger["requests"][1]
            reported = result["summary"]["failures"][0]
            self.assertEqual(len(attempts), 2)
            self.assertEqual(result["online_status"], "completed")
            self.assertEqual((rejection["http_status"], rejection["model_outcome"]), (200, "rejected"))
            self.assertEqual(rejection["failure"]["reason"], "invalid_unicode")
            self.assertEqual(rejection["failure"]["stage"], "response_json")
            self.assertEqual(capture["protocol"]["adapter_failure"], rejection["failure"])
            self.assertEqual(reported["failure"], rejection["failure"])
            self.assertEqual(reported["call_id"], rejection["call_id"])
            self.assertIsNone(capture["generated_content"])
            self.assertFalse(list(root.rglob("*.tmp")))
            self.assertNotIn(SECRET, "".join(p.read_text() for p in root.rglob("*.json")))

    async def test_saved_generated_content_reproduces_json_rejection_without_http(self):
        raw = '{"action":"reply","content":"bad\\q"}'
        diagnostic, content = response_diagnostic(httpx.Response(200, json=completion(raw)), "deepseek")
        capture = json.loads(json.dumps({"protocol": diagnostic, "generated_content": content}))
        with self.assertRaises(AIProviderError) as caught:
            _validate_json(capture["generated_content"], http_status=200)
        self.assertEqual(exception_failure(caught.exception).model_dump(mode="json"),
                         capture["protocol"]["adapter_failure"])

    async def test_observed_reply_with_null_recipient_is_not_silently_rewritten_or_published(self):
        # Minimized from live request 71: JSON mode succeeded, but a reply
        # combined fields from the delegate branch. Prompt clarification must
        # not turn this invalid shape into an accepted action locally.
        attempted = []
        raw = json.dumps({"action": "reply", "content": "Synthetic reply", "recipient": None})
        def handler(request):
            attempted.append(True)
            return httpx.Response(200, json=completion(raw))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            provider = DeepSeekClient(DeepSeekSettings(SECRET, "synthetic-model"), http)
            team = load_definition(PACK/"team.json", model_profiles={"default"})
            async with ConversationRuntime(RuntimeServices({"default": provider})) as runtime:
                session = await runtime.create_session(team)
                result = await runtime.respond(session.session_id, "Synthetic task")
                self.assertEqual((result.status, result.error_code, result.reply), ("failed", "invalid_action", None))
                turns = await runtime.store.list_turns(session.session_id)
                self.assertFalse(any(t.status == "completed" for t in turns))
                self.assertEqual(turns[0].calls[0].failure.stage, "action_schema")
        self.assertEqual(len(attempted), 1)


class ExplicitBudgetTests(unittest.TestCase):
    def test_only_explicit_extension_increases_ceiling_and_retains_every_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"ledger.json"
            with RequestLedger(path, 2).locked() as ledger:
                ledger.reserve(phase="probe", batch="old", provider="deepseek", model="synthetic-model", endpoint="test")
                ledger.data["probe"] = {"status": "completed"}
                ledger.save()
                original = deepcopy(ledger.data)
            with RequestLedger(path, 120).locked() as ledger:
                self.assertEqual(ledger.data["maximum"], 2)
                ledger.extend_limit(120, authorization="synthetic_user_approval")
                self.assertEqual(ledger.data["requests"], original["requests"])
                self.assertEqual(ledger.data["probe"], original["probe"])
            with RequestLedger(path, 120).locked() as ledger:
                self.assertEqual(ledger.remaining, 119)
                self.assertEqual(ledger.data["budget_extensions"][0]["previous_maximum"], 2)
                self.assertEqual(ledger.data["budget_extensions"][0]["requests_used"], 1)
                next_attempt = ledger.reserve(phase="acceptance", batch="new", provider="deepseek", model="synthetic-model", endpoint="test")
                self.assertEqual(next_attempt["sequence"], 2)

    def test_invalid_extension_never_changes_stored_ceiling_or_spends_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"ledger.json"
            with RequestLedger(path, 60).locked() as ledger:
                original = path.read_bytes()
                for maximum, authorization in ((60, "approval"), (59, "approval"), (True, "approval"),
                        (10001, "approval"), (120, ""), (120, "unsafe reference")):
                    with self.assertRaises(AcceptanceError):
                        ledger.extend_limit(maximum, authorization=authorization)
                    self.assertEqual(path.read_bytes(), original)
                self.assertEqual(ledger.remaining, 60)

    def test_budget_command_requires_existing_ledger_and_explicit_approval_reference(self):
        with tempfile.TemporaryDirectory() as directory, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            path = Path(directory)/"ledger.json"
            args = ["--ledger", str(path), "--new-maximum", "120", "--authorization", "synthetic_user_approval"]
            self.assertEqual(budget_main(args), 2)
            self.assertFalse(path.exists())
            with RequestLedger(path).locked():
                pass
            self.assertEqual(budget_main(args), 0)
            data = json.loads(path.read_text())
            self.assertEqual(data["maximum"], 120)
            self.assertEqual(data["requests"], [])
            self.assertEqual(data["budget_extensions"][0]["authorization"], "synthetic_user_approval")


if __name__ == "__main__":
    unittest.main()
