"""Regression tests for provider schemas and decoded tool argument boundaries."""

import json
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import Field, create_model

from agent_harness import AIProviderError, ReActLimits, ReActLoop, Tool, ToolModel, ToolRegistry
from agent_harness.react.schema import response_schema


class Output(ToolModel):
    value: int


class Parameters(ToolModel):
    value: int = Field(ge=1, le=10, alias="inputValue")


def tool(name, parameters=Parameters, handler=None):
    return Tool(name=name, description="Synthetic test tool.", parameters_model=parameters,
                result_model=Output, handler=handler or (lambda args: Output(value=1)))


def final():
    return json.dumps({"action": "final", "answer": "Done", "tool_calls": []})


def call(name, arguments):
    return json.dumps({"action": "tool_calls", "answer": None,
                       "tool_calls": [{"name": name, "arguments": arguments}]})


def assert_closed_response_objects(test, value):
    """Model the unsupported free-object shape observed in the real Gemini API."""
    if isinstance(value, dict):
        if value.get("type") == "object":
            test.assertIn("properties", value)
            test.assertIs(value.get("additionalProperties"), False)
        for item in value.values():
            assert_closed_response_objects(test, item)
    elif isinstance(value, list):
        for item in value:
            assert_closed_response_objects(test, item)


class SchemaContractTests(unittest.TestCase):
    def test_empty_catalogue_and_exhausted_budget_have_no_tool_argument_schema(self):
        for definitions, remaining in [([], 8), ([tool("calculate").definition()], 0)]:
            schema = response_schema(definitions, remaining)
            self.assertEqual(schema["properties"]["action"]["enum"], ["final"])
            self.assertEqual(schema["properties"]["answer"]["anyOf"], [{"type": "string"}, {"type": "null"}])
            self.assertEqual(schema["properties"]["tool_calls"]["maxItems"], 0)
            self.assertNotIn("arguments", json.dumps(schema))
            self.assertNotIn("$defs", schema)
            assert_closed_response_objects(self, schema)

    def test_parameters_keep_aliases_constraints_and_required_fields(self):
        definition = tool("calculate").definition()
        before = definition.model_dump_json()
        schema = response_schema([definition], 3)
        item = schema["properties"]["tool_calls"]["items"]
        self.assertEqual(item["properties"]["name"]["enum"], ["calculate"])
        arguments = item["properties"]["arguments"]
        self.assertEqual(arguments["required"], ["inputValue"])
        self.assertEqual(arguments["properties"]["inputValue"]["minimum"], 1)
        self.assertEqual(arguments["properties"]["inputValue"]["maximum"], 10)
        self.assertEqual(schema["properties"]["tool_calls"]["maxItems"], 3)
        assert_closed_response_objects(self, schema)
        item["properties"]["arguments"]["properties"].clear()
        self.assertEqual(definition.model_dump_json(), before)

    def test_two_tools_with_same_nested_model_name_do_not_share_references(self):
        first_item = create_model("Item", __base__=ToolModel, count=(int, ...))
        second_item = create_model("Item", __base__=ToolModel, label=(str, ...))
        first_parameters = create_model("FirstParameters", __base__=ToolModel, item=(first_item, ...))
        second_parameters = create_model("SecondParameters", __base__=ToolModel, item=(second_item, ...))
        schema = response_schema([tool("first", first_parameters).definition(),
                                  tool("second", second_parameters).definition()], 8)
        variants = schema["properties"]["tool_calls"]["items"]["anyOf"]
        references = [item["properties"]["arguments"]["properties"]["item"]["$ref"] for item in variants]
        self.assertNotEqual(*references)
        definitions = [schema["$defs"][reference.removeprefix("#/$defs/")] for reference in references]
        self.assertEqual(definitions[0]["properties"]["count"]["type"], "integer")
        self.assertEqual(definitions[1]["properties"]["label"]["type"], "string")
        assert_closed_response_objects(self, schema)

    def test_recursive_model_references_are_namespaced_consistently(self):
        class Node(ToolModel):
            value: int
            children: list["Node"] = Field(default_factory=list)

        schema = response_schema([tool("tree", Node).definition()], 8)
        arguments = schema["properties"]["tool_calls"]["items"]["properties"]["arguments"]
        reference = arguments["$ref"]
        nested = schema["$defs"][reference.removeprefix("#/$defs/")]
        self.assertEqual(nested["properties"]["children"]["items"]["$ref"], reference)

    def test_tool_names_cannot_collide_with_nested_model_names(self):
        first_item = create_model("tail__Item", __base__=ToolModel, count=(int, ...))
        second_item = create_model("Item", __base__=ToolModel, label=(str, ...))
        first_parameters = create_model("FirstParameters", __base__=ToolModel, item=(first_item, ...))
        second_parameters = create_model("SecondParameters", __base__=ToolModel, item=(second_item, ...))
        schema = response_schema([tool("same", first_parameters).definition(),
                                  tool("same__tail", second_parameters).definition()], 8)
        self.assertEqual(len(schema["$defs"]), 2)
        variants = schema["properties"]["tool_calls"]["items"]["anyOf"]
        references = [item["properties"]["arguments"]["properties"]["item"]["$ref"] for item in variants]
        self.assertNotEqual(*references)

    def test_zero_parameter_tool_uses_an_explicit_empty_object(self):
        class Empty(ToolModel):
            pass

        schema = response_schema([tool("empty", Empty).definition()], 8)
        arguments = schema["properties"]["tool_calls"]["items"]["properties"]["arguments"]
        self.assertEqual(arguments["type"], "object")
        self.assertEqual(arguments["properties"], {})
        self.assertFalse(arguments["additionalProperties"])

    def test_open_objects_in_nested_parameters_use_string_transport(self):
        class Metadata(ToolModel):
            fields: dict[str, int]

        class NestedParameters(ToolModel):
            metadata: Metadata

        schema = response_schema([tool("metadata", NestedParameters).definition()], 8)
        arguments = schema["properties"]["tool_calls"]["items"]["properties"]["arguments"]
        self.assertEqual(arguments["type"], "string")
        self.assertNotIn("$defs", schema)
        assert_closed_response_objects(self, schema)


class SchemaExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_sends_only_authorized_tool_variants(self):
        registry = ToolRegistry()
        registry.register(tool("allowed"), allowed_agents={"dialogue"})
        registry.register(tool("private"), allowed_agents={"reviewer"})
        model = AsyncMock()
        model.generate.return_value = final()
        await ReActLoop(model, registry.for_agent("dialogue")).run("instruction", {})
        schema = model.generate.await_args.kwargs["schema"]
        self.assertNotIn("private", json.dumps(schema))
        self.assertEqual(schema["properties"]["tool_calls"]["items"]["properties"]["name"]["enum"], ["allowed"])

    async def test_no_tool_runtime_and_exhausted_budget_use_final_only_schema(self):
        for empty_catalogue in (True, False):
            registry = ToolRegistry()
            if not empty_catalogue:
                registry.register(tool("calculate"), allowed_agents={"dialogue"})
            model = AsyncMock()
            model.generate.side_effect = [final()] if empty_catalogue else [call("calculate", {"inputValue": 2}), final()]
            loop = ReActLoop(model, registry.for_agent("dialogue"), ReActLimits(max_tool_calls=1))
            self.assertEqual(await loop.run("instruction", {}), "Done")
            schema = model.generate.await_args.kwargs["schema"]
            self.assertEqual(schema["properties"]["action"]["enum"], ["final"])
            self.assertEqual(schema["properties"]["tool_calls"]["maxItems"], 0)

    async def test_free_form_json_string_is_decoded_and_strictly_validated(self):
        class MetadataParameters(ToolModel):
            counts: dict[str, int]

        handler = Mock(return_value=Output(value=2))
        registry = ToolRegistry()
        registry.register(tool("metadata", MetadataParameters, handler), allowed_agents={"dialogue"})
        for arguments, success in [('{"counts":{"sets":2}}', True),
                                   ('{"counts":{"sets":"2"}}', False),
                                   ('{"counts":{"sets":2},"user_id":"other"}', False)]:
            model = AsyncMock()
            model.generate.side_effect = [call("metadata", arguments), final()]
            await ReActLoop(model, registry.for_agent("dialogue")).run("instruction", {})
            observation = model.generate.await_args.args[1]["observations"][0]
            self.assertEqual(observation["result"]["success"], success)
            self.assertIsInstance(observation["call"]["arguments"], dict)
            self.assertEqual(model.generate.await_args_list[0].kwargs["schema"]["properties"]["tool_calls"]["items"]["properties"]["arguments"]["type"], "string")
        handler.assert_called_once()
        self.assertEqual(handler.call_args.args[0].counts, {"sets": 2})

    async def test_malformed_encoded_arguments_never_reach_handlers(self):
        handler = Mock(return_value=Output(value=1))
        registry = ToolRegistry()
        registry.register(tool("calculate", handler=handler), allowed_agents={"dialogue"})
        for arguments in ["not JSON", "[]", "null", "1", '"text"', '{"inputValue":NaN}']:
            model = AsyncMock()
            model.generate.return_value = call("calculate", arguments)
            with self.subTest(arguments=arguments), self.assertRaises(AIProviderError):
                await ReActLoop(model, registry.for_agent("dialogue")).run("instruction", {})
        handler.assert_not_called()

    async def test_encoding_closed_arguments_keeps_tool_validation(self):
        handler = Mock(return_value=Output(value=2))
        registry = ToolRegistry()
        registry.register(tool("calculate", handler=handler), allowed_agents={"dialogue"})
        model = AsyncMock()
        model.generate.side_effect = [
            call("calculate", '{"inputValue":2}'),
            call("calculate", '{"inputValue":"2"}'),
            final(),
        ]
        loop = ReActLoop(model, registry.for_agent("dialogue"), ReActLimits(encode_tool_arguments=True))
        await loop.run("instruction", {})

        schema = model.generate.await_args_list[0].kwargs["schema"]
        self.assertEqual(schema["properties"]["tool_calls"]["items"]["properties"]["arguments"]["type"], "string")
        observations = model.generate.await_args.args[1]["observations"]
        self.assertEqual([entry["result"]["success"] for entry in observations], [True, False])
        handler.assert_called_once()
