"""Offline P1 demonstration: explicit tool -> model fixture -> actual sum tool."""

import asyncio
import json
from pathlib import Path

from agent_harness.observability import tracing_disabled
from agent_harness.workflow import (
    MemoryResultStore, ModelProfileBinding, WorkflowModelBinding, WorkflowRuntime,
    builtin_tool_registry, compile_workflow, load_workflow_app,
)


class PlanningFixture:
    """Controlled responses for this example only; not a model or quality review."""
    supports_streaming = False

    async def generate(self, instruction, data, *, schema=None):
        if not data["tool_observations"]:
            decision = {"kind": "tool_calls", "calls": [{"tool_id": "sum_minutes", "arguments": {"minutes": [5, 8, 2]}}]}
        else:
            total = data["tool_observations"][-1]["data"]["total"]
            questions = data["inputs"]["questionBank"]["questions"]
            decision = {"kind": "final", "output": {"topic": data["inputs"]["topic"], "sections": [
                {"name": "讲解", "minutes": 5, "content": "复习通分方法。"},
                {"name": "练习", "minutes": 8, "content": "；".join(item["prompt"] for item in questions)},
                {"name": "回顾", "minutes": 2, "content": "检查计算过程。"}], "total": total}}
        return json.dumps(decision, ensure_ascii=False)


async def main():
    registry = builtin_tool_registry()
    source = Path(__file__).resolve().parents[1] / "docs/studio/examples/tool-node.workflow.json"
    app = load_workflow_app(source.read_text(encoding="utf-8"), catalog=registry.catalog)
    profile = ModelProfileBinding(provider="fixture", model="offline-planning-example", parameters_json="{}", output_capability="json_schema")
    plan = compile_workflow(app.application.config, catalog=registry.catalog, model_profiles={"default": profile})
    store = MemoryResultStore()
    runtime = WorkflowRuntime(model_bindings={"default": WorkflowModelBinding(profile, PlanningFixture())}, tool_registry=registry, store=store)
    with tracing_disabled():
        result = await runtime.run(plan, {"topic": "分数加减法", "level": "通分容易出错", "duration": 15})
    print(json.dumps({"mode": "offline fixture", "semantic_hash": plan.semantic_hash, "run": result.run.model_dump(mode="json"),
                      "path": [execution.node_id for execution in result.executions],
                      "tools": [call.model_dump(mode="json") for call in result.tool_executions]}, ensure_ascii=False, indent=2))
    if result.run.status != "completed":
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
