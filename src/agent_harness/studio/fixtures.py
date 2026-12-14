"""Explicit server-owned model fixtures; production routing never uses role names."""

import asyncio
import json

from .errors import StudioError

FIXTURES = ("schema_v1", "slow_schema_v1", "tools_learning_v1", "invalid_json_v1", "learning_pass_v1", "learning_revise_v1", "learning_exhaust_v1", "learning_reject_v1")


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


class SlowSchemaFixture(SchemaFixture):
    """Explicit server-side delay for cancellation and reconnect acceptance."""

    async def generate(self, instruction, data, *, schema=None):
        await asyncio.sleep(3)
        return await super().generate(instruction, data, schema=schema)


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


class LearningReviewFixture:
    """Explicit controlled learning responses; not semantic quality evaluation."""
    supports_streaming = False

    def __init__(self, scenario):
        self.scenario = scenario

    async def generate(self, instruction, data, *, schema=None):
        from agent_harness.workflow.compiler import canonical_json
        if data.get("stage") == "delivery_review":
            candidate = json.loads(data["candidate"])
            assessment = {"status": "passed", "reason": "controlled engineering fixture", "evidence": [
                {"source": "candidate", "excerpt": data["candidate"][:300]}]}
            review = {"candidate_id": data["candidate_id"], "decision": "allow", "feedback": "受控独立审核批准当前精确候选。",
                      **{key: dict(assessment) for key in ("knowledge_correctness", "constraint_adherence", "task_fulfillment")}}
            citations = []
            fact = next((item for item in data["tool_facts"] if item["tool_id"] == "sum_minutes" and item["output"]["total"] == candidate["total"]), None)
            if fact is not None:
                excerpt = '"total":' + str(candidate["total"])
                review["constraint_adherence"] = {"status": "passed", "reason": "observed actual tool result", "evidence": [{"source": "consultation", "excerpt": excerpt}]}
                citations = [{"call_id": fact["call_id"], "candidate_path": ["total"], "result_path": ["total"], "excerpt": str(candidate["total"])}]
            if self.scenario == "reject":
                review["decision"] = "refuse"
                review["knowledge_correctness"] = {"status": "failed", "reason": "controlled refusal", "evidence": []}
                review["feedback"] = "受控独立审核拒绝；本次不交付候选。"
            return canonical_json({"review": review, "tool_evidence": citations})
        inputs = data["inputs"]
        if "goal" in schema.get("properties", {}):
            return canonical_json({"goal": "理解" + inputs["topic"], "focus": "先讲解再练习", "duration": inputs["duration"]})
        revising = "candidate" in inputs
        requirements = inputs["requirements"] if revising else inputs
        topic, limit = requirements["topic"], requirements["duration"]
        total = limit + (2 if self.scenario == "exhaust" else 0) if revising else limit + (3 if self.scenario in {"revise", "exhaust"} else 0)
        minutes = [min(total, 5), min(max(total - 5, 0), 8), max(total - 13, 0)]
        automatic = "oneOf" in schema
        if automatic and not data["tool_observations"]:
            return canonical_json({"kind": "tool_calls", "calls": [
                {"tool_id": "question_bank", "arguments": {"topic": topic, "limit": 2}},
                {"tool_id": "sum_minutes", "arguments": {"minutes": minutes}}]})
        content = "讲解与练习" + topic
        if automatic:
            bank, summed = data["tool_observations"]
            if not bank["success"] or not summed["success"]:
                raise ValueError("Controlled fixture cannot use failed tool results")
            total = summed["data"]["total"]
            content += "；" + "；".join(question["prompt"] for question in bank["data"]["questions"])
        output = {"topic": topic, "sections": [{"name": name, "minutes": value, "content": content}
                    for name, value in zip(("讲解", "练习", "回顾"), minutes)], "total": total}
        return canonical_json({"kind": "final", "output": output} if automatic else output)


def fixture_client(fixture_id):
    scenarios = {"learning_pass_v1": "pass", "learning_revise_v1": "revise", "learning_exhaust_v1": "exhaust", "learning_reject_v1": "reject"}
    if fixture_id in scenarios:
        return LearningReviewFixture(scenarios[fixture_id])
    types = {"schema_v1": SchemaFixture, "slow_schema_v1": SlowSchemaFixture, "tools_learning_v1": LearningToolsFixture, "invalid_json_v1": InvalidJSONFixture}
    if fixture_id not in types:
        raise StudioError(422, "unknown_fixture", "Simulation fixture is not registered", "/fixture_id")
    return types[fixture_id]()
