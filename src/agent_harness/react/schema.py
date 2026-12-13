"""Provider response schemas built from the current authorized tool catalogue."""

import copy
from typing import Any

from agent_harness.tools import ToolDefinition
from agent_harness.review.answers import AnswerTypes


def _has_open_object(value: Any) -> bool:
    """Gemini rejects the unrestricted argument object previously used by ReAct."""
    if isinstance(value, dict):
        if value.get("type") == "object" and value.get("additionalProperties", True) is not False:
            return True
        return any(_has_open_object(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_open_object(item) for item in value)
    return False


def _namespace_refs(value: Any, prefix: str) -> Any:
    if isinstance(value, dict):
        return {
            key: "#/$defs/" + prefix + item[len("#/$defs/"):]
            if key == "$ref" and isinstance(item, str) and item.startswith("#/$defs/")
            else _namespace_refs(item, prefix)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_namespace_refs(item, prefix) for item in value]
    return value


def response_schema(
    definitions: list[ToolDefinition], remaining_calls: int, *, encode_tool_arguments: bool = False,
    answer_types: AnswerTypes | None = None,
) -> dict[str, Any]:
    """Expose explicit tool arguments, or a final-only shape when tools are absent."""
    answer_types = (answer_types or AnswerTypes()).for_tools({item.name for item in definitions})
    schema: dict[str, Any] = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "action": {"type": "string", "enum": ["final"]},
            "answer": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "answer_kind": {"type": "string", "enum": [kind.name for kind in answer_types.kinds],
                            "description": "Selects rendering only for action=final; use general while requesting tools."},
            # Gemini needs an item schema even for an array constrained to be empty.
            "tool_calls": {"type": "array", "items": {"type": "string"}, "maxItems": 0},
        },
        "required": ["action", "answer", "tool_calls"],
    }
    if not definitions or remaining_calls <= 0:
        return schema

    variants = []
    nested_definitions = {}
    for index, definition in enumerate(definitions):
        arguments = copy.deepcopy(definition.parameters_schema)
        if encode_tool_arguments or _has_open_object(arguments):
            # Providers may reject some argument schemas. The Tool still validates
            # the decoded object against its full Pydantic parameter model.
            arguments = {
                "type": "string",
                "description": "JSON-encoded parameter object matching this tool's parameters_schema.",
            }
        else:
            prefix = f"tool_{index}__"
            arguments = _namespace_refs(arguments, prefix)
            nested_definitions.update({
                prefix + name: value for name, value in arguments.pop("$defs", {}).items()
            })
        variants.append({
            "type": "object", "additionalProperties": False,
            "properties": {
                "name": {"type": "string", "enum": [definition.name]},
                "arguments": arguments,
            },
            "required": ["name", "arguments"],
        })

    schema["properties"]["action"]["enum"] = ["final", "tool_calls"]
    schema["properties"]["answer"] = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    schema["properties"]["tool_calls"] = {
        "type": "array", "maxItems": min(remaining_calls, 32),
        "items": variants[0] if len(variants) == 1 else {"anyOf": variants},
    }
    if nested_definitions:
        schema["$defs"] = nested_definitions
    return schema
