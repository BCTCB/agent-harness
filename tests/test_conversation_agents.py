"""Factory lifecycle, session registration and isolated single-call generation."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from agent_harness import AINotConfigured, AIProviderError, AIUnavailable
from agent_harness.conversation import (ActionPermissionError, ActionValidationError, AgentCallInput, AgentCallTimedOut, AgentSpec,
                                        AgentFactory, AgentInitializationError, AgentLifecycleError, AgentRegistry,
                                        AgentRegistryError, CallBudget, CollaborationMessage, DelegateAction,
                                        ResolvedAgentSpec, ResolvedTeamSpec, ReplyAction, RuntimeServices, action_schema,
                                        load_definition, open_provider)
from agent_harness.conversation.execution.messages import ACTION_PROTOCOL
from agent_harness.conversation.definitions.specs import ContextSpec, RuntimeSpec, TeamCollaborationSpec
from agent_harness.providers.deepseek import DeepSeekClient, DeepSeekSettings
from agent_harness.providers.gemini import GeminiClient, GeminiSettings


def resolved(agent_id="alpha", *, recipients=(), profile="default", prompt=None):
    return ResolvedAgentSpec(id=agent_id, description=f"Description for {agent_id}",
                              prompt=prompt if prompt is not None else f"Exact instructions for {agent_id}.\n",
                              model_profile=profile, context=ContextSpec(), allowed_recipients=tuple(recipients),
                              content_hash="a" * 64)


def team(*agents):
    agents = agents or (resolved(),)
    return ResolvedTeamSpec(id="sample_team", entry_agent=agents[0].id, collaboration=TeamCollaborationSpec(),
                             runtime=RuntimeSpec(), agents=tuple(agents), content_hash="b" * 64)


def request(task="Current question", *, messages=(), **budget):
    values = {"remaining_model_calls": 4, "remaining_seconds": 10, "depth": 0, "max_depth": 3, **budget}
    return AgentCallInput(task=task, budget=CallBudget(**values), messages=messages)


def model(raw='{"action":"reply","content":"An answer."}'):
    client = Mock()
    client.generate = AsyncMock(return_value=raw)
    client.aclose = AsyncMock()
    return client


class FactoryRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def registry(self, spec=None, services=None, factory=None, session_id=None):
        registry = await (factory or AgentFactory()).create_registry(spec or team(), services or RuntimeServices({"default": model()}),
                                                                    session_id=session_id)
        self.addAsyncCleanup(registry.aclose)
        return registry

    async def test_creation_preserves_definition_identity_uses_unique_instances_and_never_calls_models(self):
        client = model()
        services = RuntimeServices({"default": client})
        first = await self.registry(team(resolved(), resolved("beta")), services)
        second = await self.registry(team(), services)
        self.assertEqual([agent.agent_id for agent in first.agents], ["alpha", "beta"])
        self.assertEqual(len({*(agent.instance_id for agent in first.agents), second.get("alpha").instance_id}), 3)
        self.assertNotEqual(first.session_id, second.session_id)
        self.assertEqual(first.get("alpha").session_id, first.session_id)
        self.assertEqual(first.get("alpha").spec.prompt, resolved().prompt)
        client.generate.assert_not_called()
        client.aclose.assert_not_called()

    async def test_unregistered_runner_cannot_call_model_and_cannot_be_registered_twice(self):
        client = model()
        runner = await AgentFactory().create(resolved(), RuntimeServices({"default": client}))
        self.addAsyncCleanup(runner.aclose)
        with self.assertRaises(AgentRegistryError) as error:
            await runner.run(request())
        self.assertEqual(error.exception.code, "not_registered")
        first, second = AgentRegistry("first"), AgentRegistry("second")
        self.addAsyncCleanup(first.aclose)
        self.addAsyncCleanup(second.aclose)
        first.register(runner)
        with self.assertRaises(AgentRegistryError) as error:
            second.register(runner)
        self.assertEqual(error.exception.code, "already_registered")
        self.assertEqual(runner.session_id, "first")
        client.generate.assert_not_called()

    async def test_duplicate_role_or_instance_does_not_replace_existing_registration(self):
        registry = await self.registry()
        factory = AgentFactory(instance_id_factory=lambda: registry.get("alpha").instance_id)
        duplicate = await factory.create(resolved(), RuntimeServices({"default": model()}))
        collision = await factory.create(resolved("beta"), RuntimeServices({"default": model()}))
        self.addAsyncCleanup(duplicate.aclose)
        self.addAsyncCleanup(collision.aclose)
        for runner, code in ((duplicate, "duplicate_agent_id"), (collision, "duplicate_instance_id")):
            with self.assertRaises(AgentRegistryError) as error:
                registry.register(runner)
            self.assertEqual(error.exception.code, code)
            self.assertFalse(runner.closed)
        self.assertEqual(len(registry.agents), 1)
        self.assertIsNone(duplicate.session_id)

    async def test_recipient_catalog_uses_registered_descriptions_and_declared_edges(self):
        registry = await self.registry(team(resolved(recipients=("beta",)), resolved("beta"), resolved("gamma")))
        catalog = registry.recipient_catalog("alpha")
        self.assertEqual([item.model_dump() for item in catalog], [{"id": "beta", "description": "Description for beta"}])
        self.assertEqual(registry.recipient_catalog("beta"), ())
        with self.assertRaises(AgentRegistryError) as error:
            registry.get("unknown")
        self.assertEqual(error.exception.code, "agent_not_found")

    async def test_missing_unregistered_recipient_blocks_model_call(self):
        client = model()
        runner = await AgentFactory().create(resolved(recipients=("missing",)), RuntimeServices({"default": client}))
        registry = AgentRegistry()
        registry.register(runner)
        self.addAsyncCleanup(registry.aclose)
        with self.assertRaises(AgentRegistryError):
            await runner.run(request())
        client.generate.assert_not_called()

    async def test_shared_clients_are_never_closed_and_service_mapping_is_captured(self):
        client = model()
        profiles = {"default": client}
        services = RuntimeServices(profiles)
        profiles.clear()
        registry = await self.registry(services=services)
        await asyncio.gather(registry.aclose(), registry.aclose())
        await registry.aclose()
        self.assertTrue(registry.closed)
        self.assertTrue(registry.agents[0].closed)
        client.aclose.assert_not_called()

    async def test_owned_resources_close_once_per_runner_even_with_concurrent_repeated_close(self):
        events = []
        client = model()
        @asynccontextmanager
        async def owned():
            token = len(events)
            events.append(("open", token))
            try:
                yield client
            finally:
                events.append(("close", token))
        registry = await self.registry(team(resolved(), resolved("beta")), RuntimeServices(owned_profiles={"default": owned}))
        self.assertEqual([event[0] for event in events], ["open", "open"])
        await asyncio.gather(registry.aclose(), registry.aclose(), registry.get("alpha").aclose())
        await registry.aclose()
        self.assertEqual(sorted(token for kind, token in events if kind == "open"),
                         sorted(token for kind, token in events if kind == "close"))
        client.generate.assert_not_called()

    async def test_failure_after_resource_acquisition_closes_current_resource(self):
        closed = Mock()
        @asynccontextmanager
        async def owned():
            try:
                yield model()
            finally:
                closed()
        with patch("agent_harness.conversation.agents.factory.AgentRunner", side_effect=RuntimeError("PRIVATE_DETAIL")):
            with self.assertRaises(AgentInitializationError) as error:
                await AgentFactory().create(resolved(), RuntimeServices(owned_profiles={"default": owned}))
        closed.assert_called_once()
        self.assertNotIn("PRIVATE_DETAIL", str(error.exception))

    async def test_batch_initialization_failure_rolls_back_previous_and_failing_resources(self):
        closed = []
        @asynccontextmanager
        async def first():
            try:
                yield model()
            finally:
                closed.append("first")
        @asynccontextmanager
        async def failing():
            try:
                raise RuntimeError("PRIVATE_DETAIL")
                yield
            finally:
                closed.append("failing")
        services = RuntimeServices(owned_profiles={"first": first, "failing": failing})
        with self.assertRaises(AgentInitializationError) as error:
            await AgentFactory().create_registry(team(resolved(profile="first"), resolved("beta", profile="failing")), services)
        self.assertEqual(closed, ["failing", "first"])
        self.assertNotIn("PRIVATE_DETAIL", str(error.exception))

    async def test_batch_registration_failure_closes_rejected_and_registered_runners(self):
        closed = Mock()
        @asynccontextmanager
        async def owned():
            try:
                yield model()
            finally:
                closed()
        factory = AgentFactory(instance_id_factory=lambda: "fixed")
        with self.assertRaises(AgentInitializationError):
            await factory.create_registry(team(resolved(), resolved("beta")), RuntimeServices(owned_profiles={"default": owned}))
        self.assertEqual(closed.call_count, 2)

    async def test_cancelled_initialization_releases_opening_and_previous_resources(self):
        started, gate = asyncio.Event(), asyncio.Event()
        closed = []
        @asynccontextmanager
        async def first():
            try:
                yield model()
            finally:
                closed.append("first")
        @asynccontextmanager
        async def second():
            try:
                started.set()
                await gate.wait()
                yield model()
            finally:
                closed.append("second")
        services = RuntimeServices(owned_profiles={"first": first, "second": second})
        task = asyncio.create_task(AgentFactory().create_registry(team(resolved(profile="first"), resolved("beta", profile="second")), services))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(closed, ["second", "first"])

    async def test_cleanup_failure_does_not_skip_other_agents_or_retry_resource_release(self):
        closed = []
        @asynccontextmanager
        async def normal():
            try:
                yield model()
            finally:
                closed.append("normal")
        @asynccontextmanager
        async def failing():
            try:
                yield model()
            finally:
                closed.append("failing")
                raise RuntimeError("PRIVATE_DETAIL")
        registry = await AgentFactory().create_registry(team(resolved(profile="normal"), resolved("beta", profile="failing")),
                                                        RuntimeServices(owned_profiles={"normal": normal, "failing": failing}))
        for _ in range(2):
            with self.assertRaises(AgentLifecycleError) as error:
                await registry.aclose()
            self.assertNotIn("PRIVATE_DETAIL", str(error.exception))
        self.assertEqual(closed, ["failing", "normal"])

    async def test_cancelled_close_waiter_does_not_interrupt_resource_cleanup(self):
        started, gate = asyncio.Event(), asyncio.Event()
        closed = Mock()
        @asynccontextmanager
        async def owned():
            try:
                yield model()
            finally:
                started.set()
                await gate.wait()
                closed()
        registry = await AgentFactory().create_registry(team(), RuntimeServices(owned_profiles={"default": owned}))
        closing = asyncio.create_task(registry.aclose())
        await asyncio.wait_for(started.wait(), 1)
        closing.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await closing
        gate.set()
        await registry.aclose()
        closed.assert_called_once()

    async def test_cancelled_resource_closer_is_reported_without_skipping_other_resources(self):
        closed = []
        next_token = iter(("first", "second"))
        @asynccontextmanager
        async def owned():
            token = next(next_token)
            try:
                yield model()
            finally:
                closed.append(token)
                if token == "second":
                    raise asyncio.CancelledError
        registry = await AgentFactory().create_registry(team(resolved(), resolved("beta")),
                                                        RuntimeServices(owned_profiles={"default": owned}))
        with self.assertRaises(AgentLifecycleError):
            await registry.aclose()
        self.assertEqual(closed, ["second", "first"])

    async def test_closed_registry_rejects_lookup_registration_and_calls(self):
        registry = await self.registry()
        runner = registry.get("alpha")
        await registry.aclose()
        for action in (lambda: registry.get("alpha"), lambda: registry.register(runner)):
            with self.assertRaises(AgentRegistryError):
                action()
        with self.assertRaises(AgentRegistryError):
            await runner.run(request())

    async def test_invalid_service_or_team_reference_fails_before_resource_acquisition(self):
        opener = Mock()
        with self.assertRaises(AgentInitializationError):
            RuntimeServices({"default": model()}, owned_profiles={"default": opener})
        for spec in (team(resolved(profile="missing")), team(resolved(recipients=("missing",))),
                     team(resolved(), resolved())):
            with self.subTest(spec=spec.id), self.assertRaises(AgentInitializationError):
                await AgentFactory().create_registry(spec, RuntimeServices(owned_profiles={"default": opener}))
        opener.assert_not_called()

    async def test_raw_specs_and_invalid_client_bindings_are_not_accepted_as_ready_runners(self):
        opener = Mock()
        raw = AgentSpec(id="alpha", description="A role", prompt={"file": "not_loaded.md"})
        with self.assertRaises(AgentInitializationError):
            await AgentFactory().create(raw, RuntimeServices(owned_profiles={"default": opener}))
        opener.assert_not_called()
        closed = Mock()
        @asynccontextmanager
        async def invalid_client():
            try:
                yield object()
            finally:
                closed()
        with self.assertRaises(AgentInitializationError):
            await AgentFactory().create(resolved(), RuntimeServices(owned_profiles={"default": invalid_client}))
        closed.assert_called_once()

    async def test_context_manager_closes_on_body_failure_without_owning_shared_client(self):
        client = model()
        registry = await AgentFactory().create_registry(team(), RuntimeServices({"default": client}))
        with self.assertRaisesRegex(ValueError, "body failure"):
            async with registry:
                raise ValueError("body failure")
        self.assertTrue(registry.closed)
        client.aclose.assert_not_called()


class AgentRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def make(self, client=None, spec=None, services=None):
        client = client if client is not None else model()
        registry = await AgentFactory().create_registry(spec or team(), services or RuntimeServices({"default": client}))
        self.addAsyncCleanup(registry.aclose)
        return registry, client

    async def test_one_call_uses_exact_role_prompt_protocol_task_messages_catalog_and_budget(self):
        registry, client = await self.make(spec=team(resolved(recipients=("beta",)), resolved("beta"), resolved("gamma")))
        explicit = CollaborationMessage(sender="beta", recipient="alpha", content="Explicit result")
        call = request(messages=(explicit,))
        action = await registry.get("alpha").run(call)
        self.assertIsInstance(action, ReplyAction)
        client.generate.assert_awaited_once()
        instruction, data = client.generate.await_args.args
        self.assertEqual(instruction, resolved().prompt + "\n\n" + ACTION_PROTOCOL)
        self.assertEqual(data, {"agent_id": "alpha", "task": call.task, "messages": [explicit.model_dump()],
                                "recipients": [{"id": "beta", "description": "Description for beta"}],
                                "budget": call.budget.model_dump()})
        self.assertEqual(client.generate.await_args.kwargs["schema"], action_schema(("beta",)))

    async def test_delegate_returns_action_without_calling_recipient_or_old_review_pipeline(self):
        registry, client = await self.make(model('{"action":"delegate","recipient":"beta","content":"Question"}'),
                                           team(resolved(recipients=("beta",)), resolved("beta")))
        action = await registry.get("alpha").run(request())
        self.assertIsInstance(action, DelegateAction)
        client.generate.assert_awaited_once()

    async def test_registered_but_forbidden_unknown_or_budget_blocked_delegation_is_rejected(self):
        registry, client = await self.make(spec=team(resolved(recipients=("beta",)), resolved("beta"), resolved("gamma")))
        for recipient, budget in (("gamma", {}), ("missing", {}), ("beta", {"depth": 3}),
                                  ("beta", {"remaining_model_calls": 1})):
            with self.subTest(recipient=recipient, budget=budget):
                client.generate.return_value = json.dumps({"action": "delegate", "recipient": recipient, "content": "Question"})
                with self.assertRaises(ActionPermissionError):
                    await registry.get("alpha").run(request(**budget))
                if budget:
                    self.assertEqual(client.generate.await_args.args[1]["recipients"], [])
                    self.assertEqual(client.generate.await_args.kwargs["schema"], action_schema(()))
        self.assertEqual(client.generate.await_count, 4)

    async def test_malformed_output_fails_after_exactly_one_call_without_retry_or_final_reply(self):
        registry, client = await self.make(model('{"action":"reply","content":"first","content":"second"}'))
        with self.assertRaises(ActionValidationError):
            await registry.get("alpha").run(request())
        client.generate.assert_awaited_once()

    async def test_shared_model_does_not_share_inputs_between_roles_sessions_or_concurrent_calls(self):
        seen = []
        async def generate(instruction, data, *, schema):
            await asyncio.sleep(0)
            seen.append((instruction, json.loads(json.dumps(data))))
            return json.dumps({"action": "reply", "content": data["task"]})
        client = model()
        client.generate.side_effect = generate
        registry, _ = await self.make(client, team(resolved(), resolved("beta")))
        other, _ = await self.make(client)
        answers = await asyncio.gather(registry.get("alpha").run(request("private one")),
                                        registry.get("beta").run(request("private two")),
                                        other.get("alpha").run(request("private three")))
        self.assertEqual([answer.content for answer in answers], ["private one", "private two", "private three"])
        self.assertEqual({data["task"] for _, data in seen}, {"private one", "private two", "private three"})
        for instruction, data in seen:
            self.assertEqual(instruction, resolved(data["agent_id"]).prompt + "\n\n" + ACTION_PROTOCOL)
            self.assertEqual(data["messages"], [])
            self.assertNotIn("history", data)

    async def test_mutating_provider_payload_and_schema_cannot_expand_permissions_or_poison_later_calls(self):
        client = model()
        async def mutate(instruction, data, *, schema):
            data["recipients"].append({"id": "gamma", "description": "Forged"})
            schema["$defs"]["DelegateAction"]["properties"]["recipient"]["enum"].append("gamma")
            return '{"action":"delegate","recipient":"gamma","content":"Question"}'
        client.generate.side_effect = mutate
        registry, _ = await self.make(client, team(resolved(recipients=("beta",)), resolved("beta"), resolved("gamma")))
        original = request()
        with self.assertRaises(ActionPermissionError):
            await registry.get("alpha").run(original)
        client.generate.side_effect = None
        await registry.get("alpha").run(original)
        self.assertEqual(client.generate.await_args.kwargs["schema"], action_schema(("beta",)))
        self.assertEqual(len(client.generate.await_args.args[1]["recipients"]), 1)

    async def test_messages_for_other_agents_are_rejected_before_model_call(self):
        registry, client = await self.make()
        with self.assertRaises(ValueError):
            await registry.get("alpha").run(request(messages=(CollaborationMessage(sender="beta", recipient="gamma", content="Private"),)))
        client.generate.assert_not_called()

    async def test_provider_errors_are_reused_and_unexpected_exception_details_are_hidden(self):
        registry, client = await self.make()
        for error in (AINotConfigured(), AIUnavailable(), AIProviderError(), RuntimeError("PRIVATE_DETAIL")):
            client.generate.side_effect = error
            expected = type(error) if isinstance(error, (AIUnavailable, AIProviderError)) else AIProviderError
            with self.assertRaises(expected) as caught:
                await registry.get("alpha").run(request())
            self.assertNotIn("PRIVATE_DETAIL", str(caught.exception))
        self.assertEqual(client.generate.await_count, 4)

    async def test_deadline_cancels_the_single_model_call(self):
        cancelled = asyncio.Event()
        async def generate(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        client = model()
        client.generate.side_effect = generate
        registry, _ = await self.make(client)
        with self.assertRaises(AgentCallTimedOut):
            await registry.get("alpha").run(request(remaining_seconds=0.01))
        self.assertTrue(cancelled.is_set())
        client.generate.assert_awaited_once()

    async def test_caller_cancellation_does_not_leave_state_or_close_shared_client(self):
        started = asyncio.Event()
        async def generate(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()
        client = model()
        client.generate.side_effect = generate
        registry, _ = await self.make(client)
        task = asyncio.create_task(registry.get("alpha").run(request("Cancelled task")))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        client.generate.side_effect = None
        self.assertIsInstance(await registry.get("alpha").run(request("Next task")), ReplyAction)
        self.assertEqual(client.generate.await_args.args[1]["task"], "Next task")
        client.aclose.assert_not_called()

    async def test_registry_close_cancels_active_call_before_closing_owned_resource(self):
        started = asyncio.Event()
        events = []
        client = model()
        async def generate(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                events.append("call_cancelled")
        client.generate.side_effect = generate
        @asynccontextmanager
        async def owned():
            try:
                yield client
            finally:
                events.append("resource_closed")
        registry, _ = await self.make(client, services=RuntimeServices(owned_profiles={"default": owned}))
        call = asyncio.create_task(registry.get("alpha").run(request()))
        await asyncio.wait_for(started.wait(), 1)
        await registry.aclose()
        with self.assertRaises(asyncio.CancelledError):
            await call
        self.assertEqual(events, ["call_cancelled", "resource_closed"])


class ProviderIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_existing_providers_receive_the_conversation_schema_and_return_legal_actions(self):
        for settings, provider_type in ((GeminiSettings("fake-secret", "test-model"), GeminiClient),
                                         (DeepSeekSettings("fake-secret", "test-model"), DeepSeekClient)):
            with self.subTest(provider=provider_type.__name__):
                seen = []
                def handler(req):
                    body = json.loads(req.content)
                    gemini = "contents" in body
                    payload = json.loads(body["contents"][0]["parts"][0]["text"] if gemini else body["messages"][1]["content"])
                    instruction = body["systemInstruction"]["parts"][0]["text"] if gemini else body["messages"][0]["content"]
                    self.assertTrue(instruction.startswith(resolved().prompt + "\n\n" + ACTION_PROTOCOL))
                    self.assertEqual(payload["agent_id"], "alpha")
                    self.assertEqual(payload["task"], "A task")
                    if gemini:
                        self.assertEqual(body["generationConfig"]["responseJsonSchema"], action_schema(()))
                    else:
                        self.assertEqual(json.loads(instruction.rsplit("\n", 1)[1]), action_schema(()))
                    seen.append(req)
                    raw = '{"action":"reply","content":"Provider reply"}'
                    return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": raw}]}}]}
                                          if gemini else {"choices": [{"finish_reason": "stop", "message": {"content": raw}}]})
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                    registry = await AgentFactory().create_registry(team(), RuntimeServices({"default": provider_type(settings, http)}))
                    async with registry:
                        action = await registry.get("alpha").run(request("A task"))
                    self.assertEqual(action.content, "Provider reply")
                    self.assertFalse(http.is_closed)
                self.assertEqual(len(seen), 1)

    async def test_both_provider_transports_forward_the_generated_delegation_schema(self):
        for settings, provider_type in ((GeminiSettings("fake-secret", "test-model"), GeminiClient),
                                         (DeepSeekSettings("fake-secret", "test-model"), DeepSeekClient)):
            with self.subTest(provider=provider_type.__name__):
                def handler(req):
                    body = json.loads(req.content)
                    gemini = "contents" in body
                    schema = (body["generationConfig"]["responseJsonSchema"] if gemini else
                              json.loads(body["messages"][0]["content"].rsplit("\n", 1)[1]))
                    self.assertEqual(schema, action_schema(("beta",)))
                    raw = '{"action":"delegate","recipient":"beta","content":"Question for beta"}'
                    return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": raw}]}}]}
                                          if gemini else {"choices": [{"finish_reason": "stop", "message": {"content": raw}}]})
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                    services = RuntimeServices({"default": provider_type(settings, http)})
                    async with await AgentFactory().create_registry(team(resolved(recipients=("beta",)), resolved("beta")), services) as registry:
                        self.assertIsInstance(await registry.get("alpha").run(request()), DelegateAction)

    async def test_owned_real_provider_path_configures_only_when_called_and_closes_http_client(self):
        http = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: self.fail("Missing configuration cannot call HTTP")))
        with patch("agent_harness.conversation.agents.factory.httpx.AsyncClient", return_value=http):
            services = RuntimeServices(owned_profiles={"default": lambda: open_provider(GeminiSettings("", ""))})
            registry = await AgentFactory().create_registry(team(), services)
            self.assertFalse(http.is_closed)
            async with registry:
                with self.assertRaises(AINotConfigured):
                    await registry.get("alpha").run(request())
        self.assertTrue(http.is_closed)

    async def test_provider_initialization_failure_closes_owned_http_client(self):
        http = httpx.AsyncClient()
        with patch("agent_harness.conversation.agents.factory.httpx.AsyncClient", return_value=http):
            services = RuntimeServices(owned_profiles={"default": lambda: open_provider(object())})
            with self.assertRaises(AgentInitializationError):
                await AgentFactory().create_registry(team(), services)
        self.assertTrue(http.is_closed)

    async def test_compiled_package_can_create_registered_agent_and_generate_one_reply(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "agents").mkdir()
            (root / "team.json").write_text('{"id":"example","entry_agent":"custom_role"}', encoding="utf-8")
            (root / "agents/unrelated_filename.agent.json").write_text(json.dumps({
                "id": "custom_role", "description": "A configurable role", "prompt": {"text": "Exact package prompt."}}), encoding="utf-8")
            compiled = load_definition(root / "team.json", model_profiles={"default"})
        client = model()
        async with await AgentFactory().create_registry(compiled, RuntimeServices({"default": client})) as registry:
            self.assertIsInstance(await registry.get("custom_role").run(request()), ReplyAction)
        self.assertEqual(client.generate.await_args.args[0], "Exact package prompt.\n\n" + ACTION_PROTOCOL)
