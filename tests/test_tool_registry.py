"""Registry dispatch and authorization tests without a database or provider."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import Field, ValidationError, field_validator

from agent_harness import AgentTools, Tool, ToolModel, ToolRegistry


class Arguments(ToolModel):
    quantity: int = Field(ge=1, le=100)


class Output(ToolModel):
    quantity: int = Field(ge=1, le=100)


def make_tool(name="echo_quantity", handler=None):
    return Tool(
        name=name, description="Return validated item quantity.",
        parameters_model=Arguments, result_model=Output,
        handler=handler if handler is not None else lambda args: Output(quantity=args.quantity),
    )


class ToolRegistryTests(unittest.IsolatedAsyncioTestCase):
    async def test_lookup_resolves_authorized_tool_and_dispatch_preserves_typed_result(self):
        handler = Mock(side_effect=lambda args: Output(quantity=args.quantity))
        tool = make_tool(handler=handler)
        registry = ToolRegistry()
        registry.register(tool, allowed_agents={"dialogue"})
        self.assertIs(registry.get("echo_quantity", agent_name="dialogue"), tool)
        result = await registry.execute("echo_quantity", {"quantity": 10}, agent_name="dialogue")
        self.assertIsInstance(handler.call_args.args[0], Arguments)
        self.assertIsInstance(result.data, Output)
        self.assertEqual(json.loads(result.model_dump_json()), {
            "tool_name": "echo_quantity", "success": True,
            "data": {"quantity": 10}, "error": None,
        })
        handler.assert_called_once()

    async def test_async_handler_is_awaited_once(self):
        handler = AsyncMock(return_value={"quantity": 10})
        registry = ToolRegistry()
        registry.register(make_tool(handler=handler), allowed_agents=["dialogue", "reviewer"])
        result = await registry.execute("echo_quantity", {"quantity": 10}, agent_name="reviewer")
        self.assertTrue(result.success)
        handler.assert_awaited_once()

    async def test_unknown_tools_and_invalid_names_return_standard_failure(self):
        handler = Mock()
        registry = ToolRegistry()
        registry.register(make_tool(handler=handler), allowed_agents={"dialogue"})
        for name in ["unknown", "", None, [], {}, 123]:
            with self.subTest(name=name):
                result = await registry.execute(name, {"private": "secret"}, agent_name="dialogue")
                self.assertFalse(result.success)
                self.assertIsNone(result.data)
                self.assertEqual(result.error.code, "tool_not_found")
                self.assertNotIn("secret", result.model_dump_json())
        handler.assert_not_called()
        with self.assertRaises(KeyError):
            registry.get("unknown", agent_name="dialogue")

    async def test_unauthorized_agents_cannot_lookup_or_execute(self):
        handler = Mock()
        registry = ToolRegistry()
        registry.register(make_tool(handler=handler), allowed_agents={"reviewer"})
        for agent_name in ["dialogue", "unknown", "reviewer ", None, [], {}, 123]:
            with self.subTest(agent_name=agent_name):
                with self.assertRaises(PermissionError):
                    registry.get("echo_quantity", agent_name=agent_name)
                result = await registry.execute("echo_quantity", {"quantity": 10}, agent_name=agent_name)
                self.assertEqual(result.error.code, "permission_denied")
                self.assertFalse(result.success)
                self.assertIsNone(result.data)
        handler.assert_not_called()

    async def test_omitted_or_empty_permissions_deny_every_agent(self):
        for allowed_agents in [None, set()]:
            registry = ToolRegistry()
            handler = Mock()
            if allowed_agents is None:
                registry.register(make_tool(handler=handler))
            else:
                registry.register(make_tool(handler=handler), allowed_agents=allowed_agents)
            for agent_name in ["dialogue", "reviewer"]:
                result = await registry.execute("echo_quantity", {"quantity": 10}, agent_name=agent_name)
                self.assertEqual(result.error.code, "permission_denied")
                self.assertEqual(registry.definitions(agent_name=agent_name), [])
            handler.assert_not_called()

    async def test_authorization_precedes_parameter_validation(self):
        validations, handler = Mock(), Mock()

        class ObservedArguments(ToolModel):
            quantity: int

            @field_validator("quantity")
            @classmethod
            def observed(cls, value):
                validations(value)
                return value

        tool = Tool(name="observed", description="Check authorization ordering.",
                    parameters_model=ObservedArguments, result_model=Output, handler=handler)
        registry = ToolRegistry()
        registry.register(tool, allowed_agents={"reviewer"})
        for arguments in [{"quantity": 10}, {"quantity": "invalid"}, None]:
            result = await registry.execute("observed", arguments, agent_name="dialogue")
            self.assertEqual(result.error.code, "permission_denied")
        validations.assert_not_called()
        handler.assert_not_called()

    async def test_invalid_arguments_never_reach_registered_handler(self):
        handler = Mock()
        registry = ToolRegistry()
        registry.register(make_tool(handler=handler), allowed_agents={"dialogue"})
        for arguments in [{}, {"quantity": "10"}, {"quantity": True}, {"quantity": 0},
                          {"quantity": 10, "raw_sql": "private-value"}]:
            result = await registry.execute("echo_quantity", arguments, agent_name="dialogue")
            self.assertEqual(result.error.code, "invalid_arguments")
            self.assertNotIn("private-value", result.model_dump_json())
        handler.assert_not_called()

    async def test_output_validation_and_execution_errors_keep_tool_contract(self):
        for handler, expected in [(Mock(return_value={"quantity": "10"}), "invalid_result"),
                                  (Mock(side_effect=RuntimeError("private-details")), "execution_failed")]:
            registry = ToolRegistry()
            registry.register(make_tool(handler=handler), allowed_agents={"dialogue"})
            result = await registry.execute("echo_quantity", {"quantity": 10}, agent_name="dialogue")
            self.assertEqual(result.error.code, expected)
            self.assertIsNone(result.data)
            self.assertNotIn("private-details", result.model_dump_json())

    async def test_duplicate_registration_preserves_original_handler_and_permissions(self):
        original, replacement = Mock(return_value={"quantity": 10}), Mock()
        registry = ToolRegistry()
        registry.register(make_tool(handler=original), allowed_agents={"dialogue"})
        with self.assertRaises(ValueError):
            registry.register(make_tool(handler=replacement), allowed_agents={"reviewer"})
        result = await registry.execute("echo_quantity", {"quantity": 10}, agent_name="dialogue")
        self.assertTrue(result.success)
        denied = await registry.execute("echo_quantity", {"quantity": 10}, agent_name="reviewer")
        self.assertEqual(denied.error.code, "permission_denied")
        original.assert_called_once()
        replacement.assert_not_called()

    async def test_permissions_are_copied_from_mutable_host_configuration(self):
        allowed_agents = {"dialogue"}
        registry = ToolRegistry()
        registry.register(make_tool(), allowed_agents=allowed_agents)
        allowed_agents.clear()
        allowed_agents.add("reviewer")
        self.assertTrue((await registry.execute("echo_quantity", {"quantity": 10}, agent_name="dialogue")).success)
        denied = await registry.execute("echo_quantity", {"quantity": 10}, agent_name="reviewer")
        self.assertEqual(denied.error.code, "permission_denied")

    async def test_bound_agent_identity_cannot_be_overridden_by_arguments(self):
        registry, handler = ToolRegistry(), Mock()
        registry.register(make_tool(handler=handler), allowed_agents={"reviewer"})
        dialogue = registry.for_agent("dialogue")
        self.assertIsInstance(dialogue, AgentTools)
        self.assertEqual(dialogue.agent_name, "dialogue")
        result = await dialogue.execute("echo_quantity", {
            "quantity": 10, "agent_name": "reviewer", "allowed_agents": ["dialogue"],
        })
        self.assertEqual(result.error.code, "permission_denied")
        with self.assertRaises(PermissionError):
            dialogue.get("echo_quantity")
        with self.assertRaises(AttributeError):
            dialogue.agent_name = "reviewer"
        handler.assert_not_called()

    async def test_bound_agent_dispatches_through_live_registry(self):
        registry = ToolRegistry()
        dialogue = registry.for_agent("dialogue")
        self.assertEqual(dialogue.definitions(), [])
        tool = make_tool()
        registry.register(tool, allowed_agents={"dialogue"})
        self.assertIs(dialogue.get("echo_quantity"), tool)
        self.assertEqual([item.name for item in dialogue.definitions()], ["echo_quantity"])
        result = await dialogue.execute("echo_quantity", {"quantity": 10})
        self.assertTrue(result.success)

    async def test_cancellation_reaches_async_handler(self):
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def handler(arguments):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        registry = ToolRegistry()
        registry.register(make_tool(handler=handler), allowed_agents={"dialogue"})
        task = asyncio.create_task(registry.for_agent("dialogue").execute("echo_quantity", {"quantity": 10}))
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(cancelled.is_set())


class RegistryConfigurationTests(unittest.TestCase):
    def test_definitions_are_filtered_sorted_and_isolated(self):
        registry = ToolRegistry()
        registry.register(make_tool("z_dialogue"), allowed_agents={"dialogue"})
        registry.register(make_tool("private_reviewer"), allowed_agents={"reviewer"})
        registry.register(make_tool("a_shared"), allowed_agents={"dialogue", "reviewer"})
        self.assertEqual([item.name for item in registry.definitions(agent_name="dialogue")], ["a_shared", "z_dialogue"])
        self.assertEqual([item.name for item in registry.definitions(agent_name="reviewer")], ["a_shared", "private_reviewer"])
        for agent_name in ["unknown", None, []]:
            self.assertEqual(registry.definitions(agent_name=agent_name), [])
        definitions = registry.for_agent("dialogue").definitions()
        definitions[0].parameters_schema.clear()
        definitions.clear()
        self.assertIn("quantity", registry.definitions(agent_name="dialogue")[0].parameters_schema["properties"])

    def test_invalid_permissions_are_rejected_without_partial_registration(self):
        for allowed_agents in [None, "dialogue", b"dialogue", {"dialogue": False},
                               ["dialogue", None], ["dialogue", 123], {"*"}, {""}, {" dialogue"}]:
            with self.subTest(allowed_agents=allowed_agents):
                registry = ToolRegistry()
                with self.assertRaises((TypeError, ValidationError)):
                    registry.register(make_tool(), allowed_agents=allowed_agents)
                with self.assertRaises(KeyError):
                    registry.get("echo_quantity", agent_name="dialogue")
                registry.register(make_tool(), allowed_agents={"dialogue"})

    def test_non_tool_objects_and_invalid_bound_identities_are_rejected(self):
        registry = ToolRegistry()
        for tool in [None, lambda: None, {"name": "fake_tool"}]:
            with self.assertRaises(TypeError):
                registry.register(tool, allowed_agents={"dialogue"})
        for agent_name in [None, [], 123, "", "Dialogue", "dialogue ", "*"]:
            with self.assertRaises(ValidationError):
                registry.for_agent(agent_name)
