"""Explicit server-owned model fixtures; production routing never uses role names."""

import json

from .errors import StudioError

FIXTURES = ("schema_v1", "tools_learning_v1", "invalid_json_v1")


def sample(schema, inputs):
    if "default" in schema:
        return schema["default"]
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema["type"]
    if kind == "object":
        return {key: sample(schema["properties"][key], inputs) for key in schema.get("required", [])}
    if kind == "array":
        return [sample(schema["items"], inputs) for _ in range(schema.get("minItems", 0))]
    if kind == "boolean":
        return True
    if kind in {"integer", "number"}:
        return schema.get("minimum", 0)
    text = next((value for value in inputs.values() if isinstance(value, str)), "模拟输出")
    minimum = schema.get("minLength", 0)
    text = text + "x" * max(0, minimum - len(text))
    return text[:schema["maxLength"]] if "maxLength" in schema else text


class SchemaFixture:
    supports_streaming = False

    async def generate(self, instruction, data, *, schema=None):
        automatic = "oneOf" in schema
        output_schema = schema["oneOf"][0]["properties"]["output"] if automatic else schema
        output = sample(output_schema, data["inputs"])
        return json.dumps({"kind": "final", "output": output} if automatic else output, ensure_ascii=False)


class LearningToolsFixture:
    """The named learning example only; no real inference or quality assessment."""
    supports_streaming = False

    async def generate(self, instruction, data, *, schema=None):
        if not data["tool_observations"]:
            return json.dumps({"kind": "tool_calls", "calls": [{"tool_id": "sum_minutes", "arguments": {"minutes": [5, 8, 2]}}]})
        bank = data["inputs"]["questionBank"]
        total = data["tool_observations"][-1]["data"]["total"]
        return json.dumps({"kind": "final", "output": {"topic": data["inputs"]["topic"], "sections": [
            {"name": "练习", "minutes": total, "content": "；".join(q["prompt"] for q in bank["questions"])}], "total": total}}, ensure_ascii=False)


class InvalidJSONFixture:
    supports_streaming = False

    async def generate(self, instruction, data, *, schema=None):
        return "controlled invalid JSON"


def fixture_client(fixture_id):
    types = {"schema_v1": SchemaFixture, "tools_learning_v1": LearningToolsFixture, "invalid_json_v1": InvalidJSONFixture}
    if fixture_id not in types:
        raise StudioError(422, "unknown_fixture", "Simulation fixture is not registered", "/fixture_id")
    return types[fixture_id]()
