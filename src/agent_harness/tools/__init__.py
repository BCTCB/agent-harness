"""Validated, provider-independent tool definitions and execution boundary."""

import asyncio
import inspect
import json
from typing import Awaitable, Callable, Generic, Literal, TypeVar, get_args

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, field_validator, model_validator


class ToolModel(BaseModel):
    """Base for tool parameter/result models, including nested model fields."""

    model_config = ConfigDict(
        extra="forbid", strict=True, validate_default=True, populate_by_name=True,
        revalidate_instances="always", allow_inf_nan=False,
    )


class ToolDefinition(ToolModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    description: str = Field(min_length=1)
    parameters_schema: dict[str, JsonValue]
    result_schema: dict[str, JsonValue]

    @field_validator("description")
    @classmethod
    def nonempty_description(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Tool description must not be blank")
        return value.strip()


class ToolError(ToolModel):
    code: Literal["invalid_arguments", "execution_failed", "invalid_result", "tool_not_found", "permission_denied"]
    message: str


ParametersT = TypeVar("ParametersT", bound=ToolModel)
ResultT = TypeVar("ResultT", bound=ToolModel)


class ToolResult(ToolModel, Generic[ResultT]):
    tool_name: str
    success: bool
    data: ResultT | None = None
    error: ToolError | None = None

    @model_validator(mode="after")
    def consistent_outcome(self):
        if self.success:
            if self.data is None or self.error is not None:
                raise ValueError("Successful tool results require data and no error")
        elif self.data is not None or self.error is None:
            raise ValueError("Failed tool results require an error and no data")
        return self


_JSON_OBJECT = TypeAdapter(
    dict[str, JsonValue], config=ConfigDict(strict=True, allow_inf_nan=False),
)
_ERROR_MESSAGES = {
    "invalid_arguments": "Tool arguments do not match the parameter schema.",
    "execution_failed": "Tool execution failed.",
    "invalid_result": "Tool output does not match the result schema.",
}


def _require_tool_model(model: type[ToolModel]) -> None:
    """Prevent nested models from silently dropping fields or skipping revalidation."""
    seen: set[type[BaseModel]] = set()

    def check(annotation):
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            if annotation in seen:
                return
            seen.add(annotation)
            if not issubclass(annotation, ToolModel) or any(
                annotation.model_config.get(key) != value
                for key, value in ToolModel.model_config.items()
            ):
                raise TypeError("Tool schemas and nested models must preserve ToolModel validation settings")
            for field in annotation.model_fields.values():
                check(field.annotation)
        else:
            for argument in get_args(annotation):
                check(argument)

    if not isinstance(model, type) or not issubclass(model, ToolModel):
        raise TypeError("Tool schemas must be ToolModel subclasses")
    check(model)


class Tool(Generic[ParametersT, ResultT]):
    """Validate model arguments before invoking a typed sync or async handler."""

    def __init__(
        self, *, name: str, description: str,
        parameters_model: type[ParametersT], result_model: type[ResultT],
        handler: Callable[[ParametersT], ResultT | dict[str, object] | Awaitable[ResultT | dict[str, object]]],
    ):
        _require_tool_model(parameters_model)
        _require_tool_model(result_model)
        if not callable(handler):
            raise TypeError("Tool handler must be callable")
        definition = ToolDefinition(
            name=name, description=description,
            parameters_schema=parameters_model.model_json_schema(),
            result_schema=result_model.model_json_schema(mode="serialization"),
        )
        self._name = definition.name
        self._description = definition.description
        self._parameters_model = parameters_model
        self._result_model = result_model
        self._handler = handler

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    @property
    def parameters_schema(self) -> dict[str, JsonValue]:
        return self._parameters_model.model_json_schema()

    @property
    def result_schema(self) -> dict[str, JsonValue]:
        return self._result_model.model_json_schema(mode="serialization")

    def definition(self) -> ToolDefinition:
        """Return fresh metadata for a provider adapter or tool catalogue."""
        return ToolDefinition(
            name=self.name, description=self.description,
            parameters_schema=self.parameters_schema, result_schema=self.result_schema,
        )

    async def execute(self, arguments: object) -> ToolResult[ResultT]:
        """Accept a JSON object; never forward raw arguments to the handler."""
        result_type = ToolResult[self._result_model]

        def failure(code):
            # Do not expose submitted values, validator messages, or exception details.
            return result_type(
                tool_name=self.name, success=False,
                error=ToolError(code=code, message=_ERROR_MESSAGES[code]),
            )

        try:
            payload = _JSON_OBJECT.validate_python(arguments, strict=True)
            # JSON mode allows schema-defined dates/UUIDs while retaining strict numbers.
            parameters = self._parameters_model.model_validate_json(
                json.dumps(payload, allow_nan=False), strict=True,
            )
        except Exception:
            return failure("invalid_arguments")

        try:
            if inspect.iscoroutinefunction(self._handler):
                output = self._handler(parameters)
            else:
                # Keep synchronous handlers from blocking model/tool deadlines.
                output = await asyncio.to_thread(self._handler, parameters)
            if inspect.isawaitable(output):
                output = await output
        except Exception:
            return failure("execution_failed")

        try:
            validated = self._result_model.model_validate(output, strict=True)
            payload = _JSON_OBJECT.validate_python(
                validated.model_dump(mode="json", by_alias=True, warnings="error"), strict=True,
            )
            # Check the serialized payload too, including custom field serializers.
            validated = self._result_model.model_validate_json(
                json.dumps(payload, allow_nan=False), strict=True,
            )
            return result_type(tool_name=self.name, success=True, data=validated)
        except Exception:
            return failure("invalid_result")
