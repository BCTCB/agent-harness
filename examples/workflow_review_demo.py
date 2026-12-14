"""Offline P4 engineering paths through the actual graph, tools and review gate."""

import argparse
import asyncio
from importlib.resources import files
import json

from agent_harness.studio.fixtures import fixture_client
from agent_harness.observability import tracing_disabled
from agent_harness.workflow import (MemoryResultStore, ModelProfileBinding, WorkflowModelBinding,
    WorkflowRuntime, builtin_tool_registry, compile_workflow)


async def demonstrate(scenario, without_tools=False):
    application = json.loads(files("agent_harness.studio").joinpath("templates/learning.json").read_text(encoding="utf-8"))["application"]
    config = application["config"]
    if without_tools:
        for node in config["workflow"]["nodes"]:
            if node["type"] == "agent":
                node["tool_mode"] = "off"
    registry = builtin_tool_registry()
    profile = ModelProfileBinding("fixture", "p4-controlled-demo", "{}", "json_schema")
    plan = compile_workflow(config, catalog=registry.catalog, model_profiles={"default": profile})
    runtime = WorkflowRuntime(model_bindings={"default": WorkflowModelBinding(profile, fixture_client("learning_" + scenario + "_v1"))},
        tool_registry=registry, store=MemoryResultStore())
    with tracing_disabled():
        result = await runtime.run(plan, {"topic": "分数加减法", "level": "初学", "duration": 15})
    return {"scenario": scenario, "mode": result.run.mode, "status": result.run.status,
        "model_attempts": result.run.model_attempts, "tool_calls": result.run.tool_calls, "agent_steps": result.run.agent_steps,
        "candidate_totals": [candidate.data["total"] for candidate in result.candidates],
        "checks": [{"status": check.status, "sum": check.actual_sum, "limit": check.limit} for check in result.checks],
        "reviews": [{"candidate_id": review.candidate_id, "verdict": review.verdict, "attempt_id": review.attempt_id} for review in result.reviews],
        "approval_id": result.run.approval_id, "final_output": result.run.output,
        "error": result.run.error.model_dump(mode="json") if result.run.error else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("pass", "revise", "exhaust", "reject"), default="revise")
    parser.add_argument("--without-tools", action="store_true")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(demonstrate(args.scenario, args.without_tools)), ensure_ascii=False, indent=2))
