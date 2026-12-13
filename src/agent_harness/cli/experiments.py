"""Explicit offline demo/evaluation and an opt-in, bounded provider path."""

from contextlib import nullcontext
from pathlib import Path

from agent_harness.conversation import InMemorySessionStore, SQLiteSessionStore
from agent_harness.conversation.evaluation import (
    evaluate_conversation,
    load_evaluation_suite,
    load_experiment_definition,
    validate_evaluation,
)
from agent_harness.observability import tracing_disabled
from agent_harness.cli.rendering import CLIError
from agent_harness.cli.services import ModelProfiles


def report_text(report):
    lines = ["SCRIPTED OFFLINE: deterministic fixture playback." if report.mode == "scripted" else "LIVE: explicitly requested synthetic model evaluation.",
             "Semantic role adherence and conversation quality: not evaluated; human review required.",
             f"Team: {report.team_id}; cases={len(report.cases)}; model_calls={report.model_calls}/{report.max_model_calls}; passed={report.passed}"]
    for case in report.cases:
        lines.append(f"{case.id}: {'PASS' if case.passed else 'FAIL'}; turns={len(case.turns)}/{case.expected_turns}")
        for index, turn in enumerate(case.turns, 1):
            result = turn.result
            lines.append(f"  turn {index}: {result.status}; error={result.error_code or '(none)'}; "
                         f"model_calls={turn.model_calls}; routing_legal={turn.routing_legal}; elapsed={turn.elapsed_seconds:.3f}s")
            if result.reply is not None:
                lines.append("  " + result.reply)
    for case in report.skipped:
        lines.append(f"{case.id}: SKIPPED ({case.reason})")
    return "\n".join(lines)


async def run_experiment(args, renderer, injected):
    live = args.command == "evaluate" and args.live
    if not live and (args.profile or injected is not None):
        raise CLIError("invalid_arguments", "Scripted experiments do not accept real profiles or injected model services; use evaluate --live explicitly.", 2)
    with nullcontext() if live else tracing_disabled():
        suite = load_evaluation_suite(args.samples if args.samples is not None else Path(args.definition).parent / "demo.json")
        profiles = ModelProfiles(args.profile, injected) if live else None
        team = load_experiment_definition(args.definition, model_profiles=profiles.profile_names if live else None)
        options = {"case_ids": tuple(args.case), "max_samples": args.max_samples, "max_model_calls": args.max_calls}
        validate_evaluation(team, suite, case_ids=options["case_ids"], max_samples=args.max_samples, live=live)
        if live:
            profiles.check(team)
        renderer.progress(f"{'LIVE' if live else 'SCRIPTED OFFLINE'} synthetic experiment; max model calls={args.max_calls}; semantic quality not evaluated.")
        async def execute(store):
            if live:
                async with profiles.open() as services:
                    return await evaluate_conversation(team, suite, live=True, services=services, store=store,
                                                       protocol_retries=profiles.protocol_retries, **options)
            return await evaluate_conversation(team, suite, store=store, **options)
        if getattr(args, "data_dir", None) is not None:
            async with SQLiteSessionStore(Path(args.data_dir).expanduser() / "conversations.sqlite3") as store:
                report = await execute(store)
        else:
            report = await execute(InMemorySessionStore())
    if not report.passed:
        raise CLIError("evaluation_failed", "One or more mechanical constraints were not met; semantic quality was not evaluated.", 5, result=report)
    renderer.success(args.command, report, text=report_text(report))
    return 0
