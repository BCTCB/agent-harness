"""Explicit online acceptance, reusing evaluation, providers and SQLite sessions."""

import argparse
import asyncio
import os
from pathlib import Path
import sys

from agent_harness.conversation.evaluation.acceptance import (
    AcceptanceError,
    LedgerTransport,
    QUALITY_DIMENSIONS_V2,
    RequestLedger,
    summarize,
    utc_now,
    write_json,
)
from agent_harness.conversation.evaluation import (
    evaluate_conversation,
    load_evaluation_suite,
    load_experiment_definition,
    validate_evaluation,
)
from agent_harness.conversation.agents.factory import RuntimeServices, open_provider
from agent_harness.conversation.execution.messages import action_schema, parse_action
from agent_harness.conversation.storage.sqlite_store import SQLiteSessionStore
from agent_harness.providers.deepseek import DeepSeekSettings
from agent_harness.providers.gemini import GeminiSettings
from agent_harness.errors import AINotConfigured
from agent_harness.observability.diagnostics import exception_failure
from agent_harness.conversation.events import current_emitter, event_context
from agent_harness.conversation.evaluation.demo_acceptance import (
    digest,
    load_policy,
    manifest_for,
    validate_policy_run,
)
from agent_harness.observability import capture_content, capture_model_usage, tracing_disabled
from agent_harness.cli.acceptance_budget import request_limit


def public_configuration(provider, settings, *, action_output="json_object", protocol_retries=0):
    if action_output not in {"json_object", "strict_tools"} or action_output == "strict_tools" and provider != "deepseek":
        raise AcceptanceError("unsupported_action_output")
    configuration = {"provider": provider, "model": settings.model or None,
            "endpoint": ("https://api.deepseek.com/chat/completions" if provider == "deepseek" else
                         f"https://generativelanguage.googleapis.com/v1beta/models/{settings.model}:generateContent"),
            "generation_parameters": ({"temperature": .2, "max_tokens": 4096, "thinking": {"type": "disabled"},
                                       "response_format": {"type": "json_object"}} if provider == "deepseek" else
                                      {"temperature": .2, "maxOutputTokens": 4096, "responseMimeType": "application/json"}),
            "http_timeout_seconds": 30, "connect_timeout_seconds": 5, "automatic_retries": 0,
            "remote_tracing": "disabled", "data_origin": "synthetic"}
    if action_output == "strict_tools":
        configuration["action_output"] = action_output
        configuration["endpoint"] = "https://api.deepseek.com/beta/chat/completions"
        configuration["generation_parameters"].pop("response_format")
        configuration["generation_parameters"].update(
            strict_function="emit_action", strict=True, tool_choice="emit_action",
            function_schema_source="conversation.action_schema")
    if type(protocol_retries) is not int or not 0 <= protocol_retries <= 3:
        raise AcceptanceError("invalid_protocol_retry_limit")
    if protocol_retries:
        configuration.update(protocol_retries=protocol_retries, automatic_retries=protocol_retries,
                             http_automatic_retries=0, retry_scope="rejected_content_json_or_action_schema")
    return configuration


async def run_acceptance(args):
    with tracing_disabled(), capture_content(False):
        return await _run_acceptance(args)


async def _run_acceptance(args):
    # Disabling is task-local as well as process-local, even for an initialized SDK.
    os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
    os.environ["AGENT_HARNESS_CAPTURE_CONTENT"] = "false"
    settings = {"deepseek": DeepSeekSettings, "gemini": GeminiSettings}[args.provider].from_environment()
    action_output = getattr(args, "action_output", "json_object")
    protocol_retries = getattr(args, "protocol_retries", 0)
    suites = []
    for definition, samples in args.suite:
        team = load_experiment_definition(definition, model_profiles={"default"})
        suite = load_evaluation_suite(samples)
        selected = validate_evaluation(team, suite, case_ids=tuple(getattr(args, "case", ())), live=True)
        if any(not c.live_eligible or c.execution != "live_only" for c in suite.cases):
            raise AcceptanceError("acceptance_requires_live_only_samples")
        suite = suite.model_copy(update={"cases": tuple(c for c in suite.cases if c.id in selected)})
        suites.append((team, suite, Path(samples)))
    if len({s.id for _, s, _ in suites}) != len(suites):
        raise AcceptanceError("duplicate_suite")
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=False)  # Never replace an earlier batch.
    planned = sum(sum(t.expected_status == "completed" for c in s.cases for t in c.turns) for _, s, _ in suites)*args.repeats
    result = {"schema_version": "1", "artifact_kind": "synthetic_online_acceptance", "batch": output.name,
              "started_at": utc_now(), "finished_at": None, "online_status": "not_started", "blocker": None,
              "configuration": public_configuration(args.provider, settings, action_output=action_output,
                                                    protocol_retries=protocol_retries), "requested_repeats": args.repeats,
              "ledger_path": str(Path(args.ledger).resolve()), "maximum_requests": args.max_requests,
              "suite_manifests": [manifest_for(team, suite, path) for team, suite, path in suites],
              "policy_registration": None,
              "batch_model_call_limit": getattr(args, "max_batch_calls", None),
              "probe": None, "reports": [], "transcript_artifact": "transcripts.json", "semantic_artifact": "quality-review.json"}
    transcripts = {"artifact_kind": "explicit_synthetic_acceptance_transcripts", "data_origin": "synthetic", "cases": []}
    quality = {"schema_version": "2", "artifact_kind": "independent_semantic_review", "status": "not_evaluated", "reviewer": None,
               "human_confirmed": False, "scale": {"0": "未满足：有明确反例或遗漏核心要求", "1": "部分满足：基本相关但有实质遗漏", "2": "满足：有实际文本支持且无观察到的矛盾"},
               "mechanical_pass_is_not_semantic_pass": True,
               "cases": [{"suite_id": suite.id, "case_id": case.id, "repeat": repeat,
                          "status": "not_evaluated", "criteria": list(case.semantic_criteria),
                          "dimensions": {name: {"score": None, "evidence": [], "reason": "not_evaluated"} for name in QUALITY_DIMENSIONS_V2}}
                         for _, suite, _ in suites for repeat in range(1, args.repeats+1) for case in suite.cases]}
    write_json(output / "quality-review.json", quality)
    write_json(output / "samples.json", [suite.model_dump(mode="json") for _, suite, _ in suites])
    write_json(output / "definition-snapshots.json", [team.model_dump(mode="json") for team, _, _ in suites])

    def save(ledger):
        result["updated_at"] = utc_now()
        result["finished_at"] = result["updated_at"] if result["online_status"] not in {"running", "not_started"} else None
        result["task_requests_total"] = len(ledger.data["requests"])
        result["batch_requests_total"] = sum(r["batch"] == output.name for r in ledger.data["requests"])
        result["maximum_requests"] = ledger.data["maximum"]
        result["probe"] = ledger.data.get("probe")
        result["provider_returned_models"] = sorted({r["protocol"]["returned_model"] for r in ledger.data["requests"]
            if r["batch"] == output.name and r.get("protocol", {}).get("returned_model")})
        result["summary"] = summarize(result["reports"], planned)
        total_cases = sum(len(suite.cases) for _, suite, _ in suites)*args.repeats
        result["summary"]["planned_cases"] = total_cases
        result["summary"]["case_pass_rate"] = result["summary"]["mechanically_passed_cases"]/total_cases
        result["actual_repetitions"] = [{"suite_id": suite.id, "case_id": case.id,
            "started": sum(c["id"] == case.id for b in result["reports"] if b["report"]["suite_id"] == suite.id for c in b["report"]["cases"]),
            "all_turns_attempted": sum(c["id"] == case.id and len(c["turns"]) == c["expected_turns"] for b in result["reports"] if b["report"]["suite_id"] == suite.id for c in b["report"]["cases"])}
            for _, suite, _ in suites for case in suite.cases]
        result["mechanical_passed"] = (len(result["reports"]) == len(suites)*args.repeats and all(b["report"]["passed"] for b in result["reports"]))
        observed_turns = [t for b in result["reports"] for c in b["report"]["cases"] for t in c["turns"]]
        def protocol_failure(call):
            return (call.get("failure") or {}).get("stage") in {"content_json", "action_schema"}
        result["protocol_recovery"] = {"retry_limit": protocol_retries,
            "rejected_attempts": sum(protocol_failure(call) for t in observed_turns for call in t["calls"]),
            "recovered_turns": sum(t["result"]["status"] == "completed" and any(protocol_failure(c) for c in t["calls"]) for t in observed_turns),
            "unrecovered_turns": sum(t["result"]["status"] == "failed" and any(protocol_failure(c) for c in t["calls"]) for t in observed_turns)}
        delivery_records = [r for t in observed_turns for r in t.get("delivery_checks", [])]
        result["delivery_gate"] = {"enabled_suites": [s.id for team, s, _ in suites if team.delivery is not None],
            "candidates_checked": len(delivery_records),
            "approved_candidates": sum(r["decision"] == "allow" for r in delivery_records),
            "revision_decisions": sum(r["decision"] == "revise" for r in delivery_records),
            "refusal_decisions": sum(r["decision"] == "refuse" for r in delivery_records),
            "review_model_calls": sum(c.get("purpose") == "delivery_review" and c["model_called"] for t in observed_turns for c in t["calls"])}
        result["unstarted_work"] = []
        for _, suite, _ in suites:
            for repeat in range(1, args.repeats+1):
                batch = next((b for b in result["reports"] if b["repeat"] == repeat and b["report"]["suite_id"] == suite.id), None)
                for case in suite.cases:
                    actual = next((c for c in batch["report"]["cases"] if c["id"] == case.id), None) if batch else None
                    attempted = len(actual["turns"]) if actual else 0
                    if attempted < len(case.turns):
                        result["unstarted_work"].append({"suite_id": suite.id, "case_id": case.id, "repeat": repeat,
                            "unstarted_turns": list(range(attempted+1, len(case.turns)+1)),
                            "reason": (actual.get("blocked_reason") if actual else None) or result["blocker"] or ("call_budget" if batch else "not_started")})
        criteria = {(suite.id, case.id): list(case.semantic_criteria) for _, suite, _ in suites for case in suite.cases}
        quality["cases"] = [{"suite_id": c["suite_id"], "case_id": c["case_id"], "repeat": c["repeat"], "session_id": c["session_id"],
            "status": "not_evaluated", "criteria": criteria[(c["suite_id"], c["case_id"])],
            "dimensions": {name: {"score": None, "evidence": [], "reason": "not_evaluated"} for name in QUALITY_DIMENSIONS_V2}}
            for c in transcripts["cases"]]
        write_json(output / "quality-review.json", quality)
        write_json(output / "transcripts.json", transcripts)
        write_json(output / "results.json", result)

    async def execute(ledger):
        save(ledger)
        if getattr(args, "policy", None):
            policy = load_policy(args.policy)
            validate_policy_run(policy, result["configuration"], result["suite_manifests"], args.repeats)
            if any(r["batch"] == output.name for r in ledger.data["requests"]):
                raise AcceptanceError("batch_identifier_already_used")
            result["policy_registration"] = {"registered_at": utc_now(), "batch_requests_at_registration": 0,
                "sha256": digest(policy.model_dump(mode="json")), "policy": policy.model_dump(mode="json")}
            write_json(output/"acceptance-policy.json", policy.model_dump(mode="json"))
            minimum_per_suite = [sum(1 + int(team.delivery is not None) + 2*len({(r.sender, r.recipient) for r in turn.required_routes})
                for case in suite.cases for turn in case.turns) for team, suite, _ in suites]
            minimum = sum(minimum_per_suite)*args.repeats + (0 if (ledger.data.get("probe") or {}).get("status") == "completed" else 1)
            if minimum > ledger.remaining or any(n > args.max_calls_per_suite for n in minimum_per_suite):
                result.update(online_status="blocked", blocker="insufficient_budget_for_registered_run")
                save(ledger)
                return 5
        try:
            settings.ensure_configured()
        except AINotConfigured:
            result.update(online_status="blocked", blocker="not_configured")
            save(ledger)
            return 4
        responses = output / "provider-responses"
        responses.mkdir()
        transport = LedgerTransport(ledger, batch=output.name, provider=args.provider, model=settings.model,
                                    endpoint=result["configuration"]["endpoint"], redactions=(settings.api_key,),
                                    action_output=action_output,
                                    response_sink=lambda sequence, value: write_json(responses / f"{sequence:03d}.json", value))
        result["online_status"] = "running"
        save(ledger)
        async with open_provider(settings, transport=transport, action_output=action_output) as client:
            # Exactly one probe in the durable task ledger, including failed probes.
            if not any(r["phase"] == "probe" for r in ledger.data["requests"]):
                transport.phase = "probe"
                probe = {"status": "started", "usage": None, "reply": None, "error_code": None}
                ledger.data["probe"] = probe
                ledger.save()
                try:
                    with capture_model_usage() as captured:
                        try:
                            raw = await asyncio.wait_for(client.generate(
                                'Return JSON with action="reply" and a short connectivity acknowledgement in content.',
                                {"task": "Synthetic connection check."}, schema=action_schema(())), timeout=30)
                            probe.update(status="completed", reply=parse_action(raw, allowed_recipients=()).content)
                        finally:
                            probe["usage"] = captured.usage
                except Exception as error:
                    probe.update(status="failed", error_code="connectivity_or_protocol_failure")
                    failure = exception_failure(error)
                    probe["failure"] = failure.model_dump(mode="json") if failure is not None else None
                ledger.save()
            result["probe"] = ledger.data.get("probe")
            if not result["probe"] or result["probe"]["status"] != "completed":
                result.update(online_status="blocked", blocker="probe_failed_no_automatic_retry")
                save(ledger)
                return 5
            transport.phase = "acceptance"
            services = RuntimeServices({"default": client})
            async with SQLiteSessionStore(output / "sessions.sqlite3") as store:
                for repeat in range(1, args.repeats+1):
                    for team, suite, _ in suites:
                        if not ledger.remaining:
                            result["blocker"] = "request_budget_exhausted"
                            continue
                        batch_remaining = (getattr(args, "max_batch_calls", None) or args.max_requests) - sum(
                            b["report"]["model_calls"] for b in result["reports"])
                        if batch_remaining <= 0:
                            result["blocker"] = "batch_model_call_budget_exhausted"
                            continue
                        async def checkpoint(report):
                            entry = {"repeat": repeat, "planned_cases": len(suite.cases),
                                "expectations": {c.id: [t.expected_status for t in c.turns] for c in suite.cases},
                                "report": report.model_dump(mode="json")}
                            result["reports"] = [b for b in result["reports"] if not (b["repeat"] == repeat and b["report"]["suite_id"] == suite.id)] + [entry]
                            transcripts["cases"] = [c for c in transcripts["cases"] if not (c["repeat"] == repeat and c["suite_id"] == suite.id)]
                            for case in report.cases:
                                turns = await store.list_turns(case.session_id)
                                transcripts["cases"].append({"suite_id": suite.id, "case_id": case.id, "repeat": repeat,
                                    "session_id": case.session_id, "turns": [t.model_dump(mode="json") for t in turns]})
                            save(ledger)
                            if getattr(args, "fail_fast", False) and any(
                                    t.result.status == "failed" for c in report.cases for t in c.turns):
                                raise AcceptanceError("fixed_run_failed_fast")
                        with event_context(current_emitter().with_consumer(transport.record_outcome, trace=False)):
                            report = await evaluate_conversation(team, suite, live=True, services=services, store=store,
                                max_model_calls=min(ledger.remaining, args.max_calls_per_suite, batch_remaining),
                                on_progress=checkpoint, stop_on_failure=True, protocol_retries=protocol_retries)
                        await checkpoint(report)
            result["online_status"] = ("completed" if result["summary"]["unstarted_normal_turns"] == 0 else "incomplete")
            save(ledger)
            return 0 if result["mechanical_passed"] else 5

    with RequestLedger(args.ledger, args.max_requests).locked() as ledger, tracing_disabled(), capture_content(False):
        try:
            return await execute(ledger)
        except asyncio.CancelledError:
            result.update(online_status="cancelled", blocker="cancelled")
            if (ledger.data.get("probe") or {}).get("status") == "started":
                ledger.data["probe"].update(status="cancelled", error_code="cancelled")
                ledger.save()
            raise
        except AcceptanceError as error:
            result.update(online_status="failed", blocker=error.code)
            raise
        except Exception:
            result.update(online_status="failed", blocker="acceptance_execution_failed")
            raise
        finally:
            save(ledger)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Explicit synthetic online acceptance; persistent total request ceiling, no retries.")
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--provider", choices=("deepseek", "gemini"), required=True)
    parser.add_argument("--suite", nargs=2, action="append", required=True, metavar=("DEFINITION", "SAMPLES"))
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--output", required=True)
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--policy", help="Pre-register a fixed formal demo policy before any online requests.")
    parser.add_argument("--action-output", choices=("json_object", "strict_tools"), default="json_object",
                        help="DeepSeek structured action transport; strict_tools is opt-in and uses the official beta endpoint.")
    parser.add_argument("--protocol-retries", type=int, choices=range(4), default=0,
                        help="Explicit bounded recovery for rejected JSON/action output; every attempt consumes the original budgets.")
    parser.add_argument("--fail-fast", action="store_true", help="Stop a fixed run after a failed turn, retaining observed progress.")
    parser.add_argument("--max-batch-calls", type=request_limit,
                        help="Additional whole-batch model-call ceiling, shared across suites and repeats.")
    parser.add_argument("--repeats", type=int, choices=(1, 2), default=2)
    parser.add_argument("--max-requests", type=request_limit, default=60,
                        help="Cumulative ceiling (default 60); cannot implicitly increase an existing ledger.")
    parser.add_argument("--max-calls-per-suite", type=int, choices=range(1, 61), default=14)
    args = parser.parse_args(argv)
    try:
        status = asyncio.run(run_acceptance(args))
    except KeyboardInterrupt:
        return 130
    except (AcceptanceError, FileExistsError) as error:
        print(error.code if isinstance(error, AcceptanceError) else "output_already_exists", file=sys.stderr)
        return 2
    except Exception:
        print("acceptance_execution_failed", file=sys.stderr)
        return 5
    print(f"Acceptance artifacts: {Path(args.output).resolve()}; exit={status}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
