"""Closed, non-referencing JSON Schema subset; no executable expressions."""

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, JsonValue, TypeAdapter, ValidationError, model_serializer

from ._base import Spec
from .errors import WorkflowIssue, WorkflowValidationError, pointer

MAX_SCHEMA_DEPTH = 8
_JSON_VALUE = TypeAdapter(JsonValue, config=ConfigDict(strict=True, allow_inf_nan=False))


class _DataSchema(Spec):
    title: str | None = None
    description: str | None = None
    default: JsonValue = None
    enum: list[JsonValue] | None = Field(default=None, min_length=1)

    @model_serializer(mode="wrap")
    def serialize_schema(self, handler):
        # Preserve explicit JSON defaults (including null), omit absent annotations.
        return {key: value for key, value in handler(self).items()
                if key in self.model_fields_set or key in {"type", "additionalProperties"}}


class StringSchema(_DataSchema):
    type: Literal["string"]
    minLength: int = Field(default=0, ge=0)
    maxLength: int | None = Field(default=None, ge=0)


class IntegerSchema(_DataSchema):
    type: Literal["integer"]
    minimum: int | None = None
    maximum: int | None = None


class NumberSchema(_DataSchema):
    type: Literal["number"]
    minimum: float | None = None
    maximum: float | None = None


class BooleanSchema(_DataSchema):
    type: Literal["boolean"]


class ObjectSchema(_DataSchema):
    type: Literal["object"]
    properties: dict[str, "DataSchema"]
    required: list[str] = Field(default_factory=list)
    additionalProperties: Literal[False] = False


class ArraySchema(_DataSchema):
    type: Literal["array"]
    items: "DataSchema"
    minItems: int = Field(default=0, ge=0)
    maxItems: int = Field(ge=0, le=1024)


DataSchema = Annotated[
    ObjectSchema | ArraySchema | StringSchema | IntegerSchema | NumberSchema | BooleanSchema,
    Field(discriminator="type"),
]
ObjectSchema.model_rebuild()
ArraySchema.model_rebuild()


def schema_issues(schema: ObjectSchema, path: tuple = ()) -> list[WorkflowIssue]:
    """Validate semantic constraints once at the configuration/catalog boundary."""
    from jsonschema import Draft202012Validator, SchemaError
    issues = []
    try:
        Draft202012Validator.check_schema(schema.model_dump())
    except SchemaError as exc:
        return [WorkflowIssue(code="unsupported_schema", message=exc.message,
                              field_path=pointer((*path, *exc.absolute_path)))]

    def add(parts, message):
        issues.append(WorkflowIssue(code="unsupported_schema", message=message,
                                    field_path=pointer(parts)))

    def visit(item, parts, depth):
        if depth > MAX_SCHEMA_DEPTH:
            add(parts, f"Schema nesting exceeds {MAX_SCHEMA_DEPTH}")
            return
        doc = item.model_dump()
        for lower, upper in (("minLength", "maxLength"), ("minimum", "maximum"), ("minItems", "maxItems")):
            if doc.get(lower) is not None and doc.get(upper) is not None and doc[lower] > doc[upper]:
                add(parts + (upper,), f"{upper} must be at least {lower}")
        validator = Draft202012Validator({k: v for k, v in doc.items() if k != "enum"})
        if "enum" in item.model_fields_set:
            if item.enum is None:
                add(parts + ("enum",), "enum must be a nonempty array")
            else:
                for i, value in enumerate(item.enum):
                    if not validator.is_valid(value):
                        add(parts + ("enum", i), "Enum value does not match its Schema")
                # The metaschema defines JSON equality (including 1 == 1.0).
                if not Draft202012Validator({"type": "array", "uniqueItems": True}).is_valid(item.enum):
                    add(parts + ("enum",), "Enum values must be unique")
        if "default" in item.model_fields_set and not Draft202012Validator(doc).is_valid(item.default):
            add(parts + ("default",), "Default does not match its Schema")
        if isinstance(item, ObjectSchema):
            if len(set(item.required)) != len(item.required) or not set(item.required) <= item.properties.keys():
                add(parts + ("required",), "Required fields must be unique declared properties")
            for key, child in item.properties.items():
                visit(child, parts + ("properties", key), depth + 1)
        elif isinstance(item, ArraySchema):
            visit(item.items, parts + ("items",), depth + 1)

    visit(schema, path, 1)
    return issues


def validate_instance(schema: ObjectSchema, value: JsonValue, *, field_path: tuple = ()) -> None:
    """Validate data using the exact normalized Schema; never populate defaults."""
    from jsonschema import Draft202012Validator
    try:
        _JSON_VALUE.validate_python(value)
    except ValidationError as exc:
        raise WorkflowValidationError([WorkflowIssue(code="invalid_data", message="Data must be finite JSON values",
                                                     field_path=pointer(field_path))]) from exc
    issues = [WorkflowIssue(code="invalid_data", message=error.message,
                            field_path=pointer((*field_path, *error.absolute_path)))
              for error in Draft202012Validator(schema.model_dump()).iter_errors(value)]
    if issues:
        raise WorkflowValidationError(issues)
