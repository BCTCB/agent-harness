"""Tool validation boundaries with no provider, database, or network access."""

import asyncio
import json
import unittest
from datetime import date
from unittest.mock import AsyncMock, Mock
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_serializer, field_validator

from agent_harness import Tool, ToolDefinition, ToolError, ToolModel, ToolResult


class LineItem(ToolModel):
    quantity: int = Field(ge=1, le=100)
    unit_price: float = Field(ge=0, le=500)


class InvoiceParameters(ToolModel):
    items: list[LineItem] = Field(min_length=1, max_length=20)


class InvoiceResult(ToolModel):
    total: float = Field(ge=0)


PAYLOAD = {"items": [{"quantity": 10, "unit_price": 20.0}]}


def total_tool(handler):
    return Tool(
        name="calculate_total", description="Calculate a synthetic invoice total.",
        parameters_model=InvoiceParameters, result_model=InvoiceResult, handler=handler,
    )


class ToolExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_sync_handler_receives_typed_parameters_and_returns_validated_data(self):
        received = []

        def calculate(parameters):
            received.append(parameters)
            return {"total": sum(item.quantity * item.unit_price for item in parameters.items)}

        result = await total_tool(calculate).execute(PAYLOAD)
        self.assertIsInstance(received[0], InvoiceParameters)
        self.assertIsInstance(received[0].items[0], LineItem)
        self.assertIsInstance(result.data, InvoiceResult)
        self.assertEqual(json.loads(result.model_dump_json()), {
            "tool_name": "calculate_total", "success": True,
            "data": {"total": 200.0}, "error": None,
        })

    async def test_async_handler_is_awaited_once(self):
        handler = AsyncMock(return_value=InvoiceResult(total=200.0))
        result = await total_tool(handler).execute(PAYLOAD)
        self.assertTrue(result.success)
        handler.assert_awaited_once()
        self.assertIsInstance(handler.await_args.args[0], InvoiceParameters)

    async def test_invalid_arguments_never_reach_handler(self):
        handler = Mock(return_value={"total": 200.0})
        tool = total_tool(handler)
        invalid = [
            None, [], "{}", {}, {**PAYLOAD, "user_id": "another-account"},
            {"items": []}, {"items": [PAYLOAD["items"][0]] * 21},
            {"items": [{"quantity": "10", "unit_price": 20.0}]},
            {"items": [{"quantity": True, "unit_price": 20.0}]},
            {"items": [{"quantity": 1.5, "unit_price": 20.0}]},
            {"items": [{"quantity": 0, "unit_price": 20.0}]},
            {"items": [{"quantity": 10, "unit_price": -1.0}]},
            {"items": [{"quantity": 10, "unit_price": float("nan")}]},
            {"items": [{"quantity": 10, "unit_price": float("inf")}]},
            {"items": [{"quantity": 10, "unit_price": 20.0, "raw_sql": "private-value"}]},
            {"items": (PAYLOAD["items"][0],)}, {"items": [{1: "private-value"}]},
            {"items": [LineItem.model_construct(quantity=-1, unit_price=20.0)]},
        ]
        for arguments in invalid:
            with self.subTest(arguments=repr(arguments)):
                result = await tool.execute(arguments)
                self.assertFalse(result.success)
                self.assertIsNone(result.data)
                self.assertEqual(result.error.code, "invalid_arguments")
                self.assertNotIn("private-value", result.model_dump_json())
        handler.assert_not_called()

    async def test_nested_constraints_preserve_valid_input_and_do_not_mutate_payload(self):
        payload = {"items": [{"quantity": 2, "unit_price": 5}]}
        handler = Mock(return_value={"total": 10.0})
        result = await total_tool(handler).execute(payload)
        self.assertTrue(result.success)
        self.assertEqual(payload, {"items": [{"quantity": 2, "unit_price": 5}]})

    async def test_invalid_defaults_are_checked_before_execution(self):
        class InvalidDefault(ToolModel):
            quantity: int = Field(default=-1, ge=1)

        handler = Mock()
        tool = Tool(name="bad_default", description="Validate defaults.",
                    parameters_model=InvalidDefault, result_model=InvoiceResult, handler=handler)
        result = await tool.execute({})
        self.assertEqual(result.error.code, "invalid_arguments")
        handler.assert_not_called()

    async def test_invalid_outputs_are_not_published(self):
        invalid = [
            None, [], {}, {"total": "200"}, {"total": True},
            {"total": -1.0}, {"total": float("nan")}, {"total": float("inf")},
            {"total": 200.0, "private_detail": "private-value"},
            InvoiceResult.model_construct(total=-1.0),
        ]
        for output in invalid:
            with self.subTest(output=repr(output)):
                handler = Mock(return_value=output)
                result = await total_tool(handler).execute(PAYLOAD)
                handler.assert_called_once()
                self.assertFalse(result.success)
                self.assertIsNone(result.data)
                self.assertEqual(result.error.code, "invalid_result")
                self.assertNotIn("private-value", result.model_dump_json())

    async def test_nested_constructed_output_is_revalidated(self):
        class NestedResult(ToolModel):
            items: list[LineItem]

        output = NestedResult.model_construct(items=[LineItem.model_construct(quantity=-1, unit_price=20.0)])
        tool = Tool(name="nested", description="Validate nested results.",
                    parameters_model=InvoiceParameters, result_model=NestedResult, handler=lambda args: output)
        result = await tool.execute(PAYLOAD)
        self.assertEqual(result.error.code, "invalid_result")
        self.assertIsNone(result.data)

    async def test_execution_exceptions_use_the_same_safe_failure_format(self):
        for handler in [Mock(side_effect=RuntimeError("private-sql-and-credentials")),
                        AsyncMock(side_effect=RuntimeError("private-sql-and-credentials"))]:
            result = await total_tool(handler).execute(PAYLOAD)
            self.assertEqual(result.error.code, "execution_failed")
            self.assertIsNone(result.data)
            self.assertNotIn("private-sql", result.model_dump_json())

    async def test_custom_validator_messages_do_not_leak_input(self):
        class PrivateParameters(ToolModel):
            value: str

            @field_validator("value")
            @classmethod
            def reject(cls, value):
                raise ValueError(f"Private value: {value}")

        handler = Mock()
        tool = Tool(name="private", description="Check error sanitization.",
                    parameters_model=PrivateParameters, result_model=InvoiceResult, handler=handler)
        result = await tool.execute({"value": "secret-value"})
        self.assertEqual(result.error.code, "invalid_arguments")
        self.assertNotIn("secret-value", result.model_dump_json())
        handler.assert_not_called()

    async def test_invalid_custom_serialization_is_rejected(self):
        class BrokenResult(ToolModel):
            total: float

            @field_serializer("total")
            def broken(self, value):
                return "private-invalid-number"

        tool = Tool(name="serialization", description="Validate serialized results.",
                    parameters_model=InvoiceParameters, result_model=BrokenResult,
                    handler=lambda args: BrokenResult(total=200.0))
        result = await tool.execute(PAYLOAD)
        self.assertEqual(result.error.code, "invalid_result")
        self.assertNotIn("private-invalid-number", result.model_dump_json())

    async def test_json_dates_uuids_and_aliases_match_advertised_schema(self):
        class Parameters(ToolModel):
            record_id: UUID = Field(alias="recordId")
            target_date: date = Field(alias="targetDate")

        class Output(ToolModel):
            record_id: UUID = Field(alias="recordId")

        handler = Mock(side_effect=lambda args: Output(recordId=args.record_id))
        tool = Tool(name="json_types", description="Support typed JSON fields.",
                    parameters_model=Parameters, result_model=Output, handler=handler)
        record_id = "12345678-1234-5678-1234-567812345678"
        result = await tool.execute({"recordId": record_id, "targetDate": "2026-10-11"})
        self.assertTrue(result.success)
        self.assertEqual(handler.call_args.args[0].target_date, date(2026, 10, 11))
        self.assertEqual(result.model_dump(mode="json", by_alias=True)["data"], {"recordId": record_id})

    async def test_cancellation_propagates_to_handler(self):
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def handler(parameters):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        task = asyncio.create_task(total_tool(handler).execute(PAYLOAD))
        self.addAsyncCleanup(self.cancel_task, task)
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cancelled.is_set())

    async def cancel_task(self, task):
        if not task.done():
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task


class ToolContractTests(unittest.TestCase):
    def test_definition_exports_constraints_and_fresh_schemas(self):
        tool = total_tool(Mock())
        definition = tool.definition()
        self.assertIsInstance(definition, ToolDefinition)
        self.assertEqual(tool.name, "calculate_total")
        self.assertTrue(tool.description)
        self.assertEqual(definition.parameters_schema["required"], ["items"])
        self.assertFalse(definition.parameters_schema["additionalProperties"])
        self.assertFalse(definition.parameters_schema["$defs"]["LineItem"]["additionalProperties"])
        self.assertEqual(definition.parameters_schema["$defs"]["LineItem"]["properties"]["quantity"]["minimum"], 1)
        self.assertEqual(definition.result_schema["required"], ["total"])
        definition.parameters_schema.clear()
        self.assertIn("items", tool.parameters_schema["properties"])

    def test_incomplete_or_invalid_metadata_is_rejected(self):
        defaults = dict(name="valid_name", description="Valid description.",
                        parameters_model=InvoiceParameters, result_model=InvoiceResult, handler=Mock())
        for changes in [{"name": ""}, {"name": "bad name"}, {"name": "a" * 65},
                        {"description": "   "}, {"handler": None},
                        {"parameters_model": BaseModel}, {"result_model": dict}]:
            with self.subTest(changes=changes):
                with self.assertRaises((TypeError, ValidationError)):
                    Tool(**{**defaults, **changes})
        with self.assertRaises(TypeError):
            Tool(name="incomplete", description="Missing schemas and handler.")

    def test_loose_nested_models_and_weakened_settings_are_rejected(self):
        class LooseNested(BaseModel):
            value: int

        class NestedParameters(ToolModel):
            items: list[LooseNested]

        class PermissiveResult(ToolModel):
            model_config = ConfigDict(extra="ignore")
            total: float

        for parameters_model, result_model in [(NestedParameters, InvoiceResult), (InvoiceParameters, PermissiveResult)]:
            with self.assertRaises(TypeError):
                Tool(name="loose", description="Reject loose validation settings.",
                     parameters_model=parameters_model, result_model=result_model, handler=Mock())

    def test_result_envelope_rejects_inconsistent_success_and_failure(self):
        error = ToolError(code="execution_failed", message="Tool execution failed.")
        data = InvoiceResult(total=200.0)
        for changes in [{"success": True}, {"success": True, "data": data, "error": error},
                        {"success": False}, {"success": False, "data": data, "error": error},
                        {"success": "true", "data": data}]:
            with self.subTest(changes=changes):
                with self.assertRaises(ValidationError):
                    ToolResult[InvoiceResult](tool_name="calculate_total", **changes)
