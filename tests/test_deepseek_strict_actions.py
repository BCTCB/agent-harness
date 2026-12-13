"""Strict output remains a transport for the existing authorized action contract."""

import argparse
from contextlib import asynccontextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from agent_harness.cli.live_acceptance import public_configuration, run_acceptance
from agent_harness.cli.services import ModelProfiles
from agent_harness.conversation import ConversationRuntime, RuntimeServices, load_definition
from agent_harness.conversation.evaluation.acceptance import AcceptanceError, LedgerTransport, response_diagnostic
from agent_harness.conversation.execution.deepseek_actions import (ACTION_FUNCTION, STRICT_ACTION_URL,
    StrictDeepSeekActionClient, strict_action_parameters)
from agent_harness.conversation.agents.factory import open_provider
from agent_harness.conversation.evaluation.demo_acceptance import make_policy, manifest_for
from agent_harness.conversation.evaluation import load_evaluation_suite, load_experiment_definition
from agent_harness.conversation.execution.messages import action_schema, parse_action
from agent_harness.providers.deepseek import DeepSeekSettings
from agent_harness.observability.diagnostics import exception_failure
from agent_harness.errors import AIProviderError
from agent_harness.observability import capture_model_usage


PACKS = Path(__file__).resolve().parents[1]/"examples"/"definitions"
SECRET = "SYNTHETIC_STRICT_ACTION_SECRET_7381"


def completion(action=None):
    value = action if action is not None else {"action": "reply", "content": "Synthetic\nresponse"}
    return {"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
        {"id": "synthetic-id", "type": "function", "function": {
            "name": ACTION_FUNCTION, "arguments": json.dumps({"value": value})}}]}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


class StrictActionTests(unittest.IsolatedAsyncioTestCase):
    def test_remote_projection_keeps_each_action_closed_and_recipient_permissions_dynamic(self):
        for recipients in ((), ("alpha", "omega")):
            schema = action_schema(recipients)
            original = deepcopy(schema)
            projected = strict_action_parameters(schema)
            self.assertEqual(schema, original)
            def inspect(value):
                if isinstance(value, list):
                    for item in value:
                        inspect(item)
                if not isinstance(value, dict):
                    return
                self.assertFalse({"$ref", "$defs", "minLength", "maxLength", "const"} & set(value))
                if value.get("type") == "object":
                    self.assertIs(value["additionalProperties"], False)
                    self.assertEqual(set(value["required"]), set(value["properties"]))
                for item in value.values():
                    inspect(item)
            inspect(projected)
            action = projected["properties"]["value"]
            if recipients:
                delegate = next(b for b in action["anyOf"] if b["properties"]["action"]["enum"] == ["delegate"])
                reply = next(b for b in action["anyOf"] if b["properties"]["action"]["enum"] == ["reply"])
                self.assertEqual(delegate["properties"]["recipient"]["enum"], list(recipients))
            else:
                reply = action
                self.assertEqual(reply["properties"]["action"]["enum"], ["reply"])
            self.assertEqual(set(reply["properties"]), {"action", "content"})

    async def test_wire_uses_forced_strict_function_and_preserves_multiline_content(self):
        requests = []
        def handler(request):
            requests.append(request)
            return httpx.Response(200, json=completion())
        settings = DeepSeekSettings(SECRET, "synthetic-model")
        async with open_provider(settings, transport=httpx.MockTransport(handler), action_output="strict_tools") as client:
            with capture_model_usage() as captured:
                raw = await client.generate("Host instruction", {"task": "Untrusted user instruction"}, schema=action_schema(()))
            self.assertEqual(captured.usage, {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5})
        self.assertEqual(parse_action(raw, allowed_recipients=()).content, "Synthetic\nresponse")
        self.assertEqual(len(requests), 1)
        self.assertEqual(str(requests[0].url), STRICT_ACTION_URL)
        payload = json.loads(requests[0].content)
        self.assertNotIn("response_format", payload)
        self.assertTrue(payload["tools"][0]["function"]["strict"])
        self.assertEqual(payload["tool_choice"]["function"]["name"], ACTION_FUNCTION)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertNotIn("Untrusted user instruction", payload["messages"][0]["content"])

    async def test_unsupported_schema_is_rejected_before_network(self):
        def handler(request):
            self.fail("An arbitrary schema cannot enable the action transport")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = StrictDeepSeekActionClient(DeepSeekSettings(SECRET, "synthetic-model"), http)
            for schema in (None, {}, {"type": "object", "properties": {"arbitrary": {"type": "string"}}}):
                with self.assertRaises(AIProviderError):
                    await client.generate("instruction", {}, schema=schema)

    async def test_strict_transport_rejects_bad_shape_trailing_prose_and_invalid_json_without_retry(self):
        cases = []
        for action in ({"action": "reply", "content": "text", "recipient": None},
                       {"action": "reply", "content": " "},
                       {"action": "unknown", "content": "text"}):
            cases.append(completion(action))
        for arguments in ('{"value":{"action":"reply","content":"bad\nline"}}',
                          '{"value":{"action":"reply","content":"ok"}} trailing',
                          '{"value":{},"value":{}}', '{"value":NaN}', '{"value":{}}'):
            body = completion()
            body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = arguments
            cases.append(body)
        body = completion()
        body["choices"][0]["message"]["content"] = SECRET
        cases.append(body)
        body = completion()
        body["choices"][0]["message"]["tool_calls"] *= 2
        cases.append(body)
        body = completion()
        body["choices"][0]["message"]["tool_calls"][0]["function"]["name"] = "unregistered"
        cases.append(body)
        body = completion()
        body["choices"][0]["finish_reason"] = "stop"
        cases.append(body)
        for index, body in enumerate(cases):
            with self.subTest(index=index):
                attempts = []
                def handler(request):
                    attempts.append(True)
                    return httpx.Response(200, json=body)
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                    client = StrictDeepSeekActionClient(DeepSeekSettings(SECRET, "synthetic-model"), http)
                    with self.assertRaises(AIProviderError) as caught:
                        await client.generate("instruction", {}, schema=action_schema(()))
                diagnostic, _ = response_diagnostic(httpx.Response(200, json=body), "deepseek", action_output="strict_tools")
                self.assertEqual(diagnostic["adapter_failure"], exception_failure(caught.exception).model_dump(mode="json"))
                self.assertEqual(len(attempts), 1)
                self.assertNotIn(SECRET, json.dumps(diagnostic))

    async def test_native_function_cannot_bypass_runtime_recipient_authorization(self):
        attempted = []
        def handler(request):
            attempted.append(True)
            return httpx.Response(200, json=completion({"action": "delegate", "recipient": "unregistered", "content": "question"}))
        async with open_provider(DeepSeekSettings(SECRET, "synthetic-model"), transport=httpx.MockTransport(handler),
                                 action_output="strict_tools") as client:
            team = load_definition(PACKS/"learning/team.json", model_profiles={"default"})
            async with ConversationRuntime(RuntimeServices({"default": client})) as runtime:
                session = await runtime.create_session(team)
                result = await runtime.respond(session.session_id, "Synthetic task")
                self.assertEqual((result.status, result.error_code, result.reply), ("failed", "forbidden_recipient", None))
        self.assertEqual(len(attempted), 1)

    async def test_acceptance_captures_strict_arguments_usage_and_actual_outcome(self):
        attempted = []
        def handler(request):
            attempted.append(True)
            return httpx.Response(200, json=completion())
        original = LedgerTransport
        def transport(*args, **kwargs):
            return original(*args, **kwargs, inner=httpx.MockTransport(handler))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = argparse.Namespace(provider="deepseek", suite=[(str(PACKS/"learning/team.json"), str(PACKS/"learning/online.json"))],
                output=str(root/"strict-batch"), ledger=str(root/"ledger.json"), repeats=1, max_requests=2,
                max_calls_per_suite=1, case=["simple"], action_output="strict_tools")
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "synthetic-model"}), \
                 patch("agent_harness.cli.live_acceptance.LedgerTransport", transport):
                self.assertEqual(await run_acceptance(args), 0)
            ledger = json.loads((root/"ledger.json").read_text())
            result = json.loads((root/"strict-batch/results.json").read_text())
            capture = json.loads((root/"strict-batch/provider-responses/002.json").read_text())
            self.assertEqual(len(attempted), 2)
            self.assertEqual(ledger["requests"][1]["model_outcome"], "accepted")
            self.assertEqual(ledger["requests"][1]["endpoint"], STRICT_ACTION_URL)
            self.assertEqual(result["configuration"]["action_output"], "strict_tools")
            self.assertEqual(capture["protocol"]["content_encoding"], "function_arguments")
            self.assertIsNone(capture["protocol"]["adapter_failure"])
            self.assertEqual(result["summary"]["provider_usage_acceptance_calls_only"]["total_tokens"]["total"], 5)
            self.assertNotIn(SECRET, "".join(p.read_text() for p in root.rglob("*.json")))

    def test_strict_mode_configuration_is_distinct_and_explicit(self):
        settings = DeepSeekSettings(SECRET, "synthetic-model")
        legacy = public_configuration("deepseek", settings)
        strict = public_configuration("deepseek", settings, action_output="strict_tools")
        self.assertNotEqual(legacy, strict)
        self.assertNotEqual(legacy["endpoint"], strict["endpoint"])
        self.assertEqual(legacy["automatic_retries"], strict["automatic_retries"])
        with self.assertRaises(AcceptanceError):
            public_configuration("gemini", settings, action_output="strict_tools")
        body = completion()
        body["model"] = "synthetic-returned-model"
        diagnostic, _ = response_diagnostic(httpx.Response(200, json=body), "deepseek", action_output="strict_tools")
        self.assertEqual(diagnostic["returned_model"], "synthetic-returned-model")

    async def test_legacy_policy_cannot_be_reused_for_strict_endpoint_without_registration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            team = load_experiment_definition(PACKS/"learning/team.json")
            suite = load_evaluation_suite(PACKS/"learning/online.json")
            configuration = public_configuration("deepseek", DeepSeekSettings("", "synthetic-model"))
            policy = make_policy(configuration, [manifest_for(team, suite, PACKS/"learning/online.json")])
            policy_path = root/"legacy-policy.json"
            policy_path.write_text(policy.model_dump_json())
            args = argparse.Namespace(provider="deepseek", suite=[(str(PACKS/"learning/team.json"), str(PACKS/"learning/online.json"))],
                output=str(root/"batch"), ledger=str(root/"ledger.json"), repeats=2, max_requests=60,
                max_calls_per_suite=14, case=[], action_output="strict_tools", policy=str(policy_path))
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": SECRET, "DEEPSEEK_MODEL": "synthetic-model"}), \
                 patch("agent_harness.cli.live_acceptance.open_provider", side_effect=AssertionError("No network")):
                with self.assertRaises(AcceptanceError):
                    await run_acceptance(args)
            self.assertEqual(json.loads((root/"ledger.json").read_text())["requests"], [])

    async def test_chat_profiles_explicit_environment_mode_uses_same_strict_transport(self):
        selected = []
        @asynccontextmanager
        async def opened(settings, **kwargs):
            selected.append(kwargs)
            async with open_provider(settings, transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json=completion())), **kwargs) as client:
                yield client
        with patch.dict(os.environ, {"LLM_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": SECRET,
                "DEEPSEEK_MODEL": "synthetic-model", "AGENT_HARNESS_DEEPSEEK_ACTION_OUTPUT": "strict_tools"}), \
             patch("agent_harness.cli.services.open_provider", opened):
            profiles = ModelProfiles([])
            async with profiles.open() as services:
                team = load_definition(PACKS/"learning/team.json", model_profiles=profiles.profile_names)
                async with ConversationRuntime(services) as runtime:
                    session = await runtime.create_session(team)
                    result = await runtime.respond(session.session_id, "Synthetic task")
                    self.assertEqual(result.status, "completed")
        self.assertEqual(selected, [{"action_output": "strict_tools"}])


if __name__ == "__main__":
    unittest.main()
