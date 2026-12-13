"""Argparse commands wired to Loader, Factory, Runtime and SQLite storage."""

import argparse
import asyncio
import json
from importlib.metadata import version
import os
from pathlib import Path
import sys

from agent_harness.conversation import (
    ConversationRuntime,
    EventEmitter,
    RuntimeServices,
    SessionStoreError,
    SQLiteSessionStore,
    event_context,
    load_definition,
)
from agent_harness.cli.chat import chat
from agent_harness.cli.rendering import CLIError, Renderer, inspection, inspection_text, safe_error
from agent_harness.cli.services import ModelProfiles


class _ParserExit(Exception):
    def __init__(self, status):
        self.status = status


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, stdout, stderr, **kwargs):
        self.stdout, self.stderr = stdout, stderr
        super().__init__(*args, **kwargs)

    def _print_message(self, message, file=None):
        if message:
            (self.stdout if file is sys.stdout else self.stderr).write(message)

    def error(self, message):
        # argparse's original message may include arbitrary argument values.
        raise CLIError("invalid_arguments", "Invalid command arguments. Use --help for usage.", 2)

    def exit(self, status=0, message=None):
        self._print_message(message)
        raise _ParserExit(status)


def _nonblank(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("Expected nonblank text")
    return value


def _positive_int(value):
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Expected a positive integer") from None
    if parsed <= 0:
        raise argparse.ArgumentTypeError("Expected a positive integer")
    return parsed


def build_parser(*, stdout=None, stderr=None):
    stdout, stderr = stdout if stdout is not None else sys.stdout, stderr if stderr is not None else sys.stderr
    def parser_type(*args, **kwargs):
        return _Parser(*args, stdout=stdout, stderr=stderr, **kwargs)
    def common(parser):
        parser.add_argument("--data-dir", type=_nonblank, default=argparse.SUPPRESS,
                            help="Directory containing conversations.sqlite3")
        parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                            help="Write one versioned result envelope to stdout (except chat)")
        parser.add_argument("--events", action="store_true", default=argparse.SUPPRESS,
                            help="Write content-free lifecycle event JSON lines to stderr")
    def definition(parser):
        parser.add_argument("--definition", required=True, type=_nonblank, help="External team JSON definition file")
    def profiles(parser):
        parser.add_argument("--profile", action="append", default=[], metavar="NAME=PROVIDER",
                            help="Map a model profile to gemini or deepseek; repeat for more names")
    parser = parser_type(prog="agent-harness", description="Run conversations from versioned Agent definitions.", allow_abbrev=False)
    common(parser)
    parser.add_argument("--version", action="version", version=version("agent-harness"))
    subparsers = parser.add_subparsers(dest="command", required=True, parser_class=parser_type)
    commands = {"validate": "Validate external definitions without model requests",
                "inspect": "Inspect roles, allowed edges and budgets",
                "doctor": "Check local configuration without network requests",
                "run": "Run one real-model user turn and save the session",
                "chat": "Start or restore an interactive real-model conversation",
                "demo": "Play deterministic offline samples from an external definition pack",
                "evaluate": "Evaluate synthetic samples offline; real models require --live"}
    for command, description in commands.items():
        child = subparsers.add_parser(command, allow_abbrev=False, help=description, description=description)
        common(child)
        profiles(child)
        if command == "chat":
            source = child.add_mutually_exclusive_group(required=True)
            source.add_argument("--definition", type=_nonblank)
            source.add_argument("--session", type=_nonblank)
        else:
            definition(child)
        if command == "run":
            child.add_argument("--message", required=True, type=_nonblank)
        if command in {"demo", "evaluate"}:
            child.add_argument("--samples", type=_nonblank, help="Synthetic sample JSON; defaults to demo.json beside the team file")
            child.add_argument("--case", action="append", default=[], metavar="ID", help="Select case IDs; repeat for multiple cases")
            child.add_argument("--max-samples", type=_positive_int, default=20, help="Maximum cases to start (default: 20)")
            child.add_argument("--max-calls", type=_positive_int, default=20, help="Total underlying generate-call attempts across all samples")
        if command == "evaluate":
            child.add_argument("--live", action="store_true", help="Explicitly enable real model profiles for live-eligible synthetic cases")
    for group, names in (("sessions", ("list", "export")), ("runs", ("show",))):
        parent = subparsers.add_parser(group, allow_abbrev=False)
        common(parent)
        nested = parent.add_subparsers(dest="operation", required=True, parser_class=parser_type)
        for name in names:
            child = nested.add_parser(name, allow_abbrev=False)
            common(child)
            if name != "list":
                child.add_argument("id", type=_nonblank)
    return parser


def _data_directory(args) -> Path:
    value = getattr(args, "data_dir", None)
    return Path(value).expanduser() if value is not None else Path.home() / ".local" / "share" / "agent-harness"


def _directory_check(path):
    parent = path
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    return {"exists": path.is_dir(), "writable": parent.is_dir() and os.access(parent, os.W_OK)}


def _summary(session):
    return {"session_id": session.session_id, "team_id": session.team.id, "entry_agent": session.team.entry_agent,
            "created_at": session.created_at.isoformat(), "closed": session.closed, "content_hash": session.team.content_hash}


async def _execute(args, renderer, stdin, injected):
    if args.command in {"demo", "evaluate"}:
        from agent_harness.cli.experiments import run_experiment
        return await run_experiment(args, renderer, injected)
    data_dir = _data_directory(args)
    database = data_dir / "conversations.sqlite3"
    if args.command in {"sessions", "runs"}:
        command = args.command + "." + args.operation
        if not database.exists() and command == "sessions.list":
            renderer.success(command, [], text="No saved sessions.")
            return 0
        if not database.exists():
            raise SessionStoreError("session_not_found" if args.command == "sessions" else "turn_not_found")
        async with SQLiteSessionStore(database) as store:
            if command == "sessions.list":
                sessions = [_summary(session) for session in await store.list_sessions()]
                text = "\n".join(f"{item['session_id']}  {item['team_id']}  closed={item['closed']}" for item in sessions)
                result = sessions
            elif command == "sessions.export":
                result, text = await store.export_session(args.id), None
            else:
                result, text = await store.get_turn(args.id), None
        renderer.success(command, result, text=text or ("No saved sessions." if command == "sessions.list" else None),
                         force_json=command != "sessions.list")
        return 0

    profiles = ModelProfiles(args.profile, injected)
    if args.command == "chat" and renderer.json_mode:
        raise CLIError("invalid_arguments", "Interactive chat uses text output; --json is available for run and inspection commands.", 2)
    team = load_definition(args.definition, model_profiles=profiles.profile_names) if args.definition else None
    if args.command == "validate":
        result = {"team_id": team.id, "agents": len(team.agents), "content_hash": team.content_hash}
        renderer.success("validate", result, text=f"Valid definition: {team.id}; agents={len(team.agents)}")
        return 0
    if args.command == "inspect":
        renderer.success("inspect", inspection(team), text=inspection_text(team))
        return 0
    if args.command == "doctor":
        checks = profiles.diagnose(team)
        directory = _directory_check(data_dir)
        result = {"definition_valid": True, "profiles": checks, "data_directory": directory,
                  "model_requests": 0, "ready": all(check["configured"] for check in checks) and directory["writable"]}
        if not result["ready"]:
            raise CLIError("not_configured", "Local model configuration or data directory is not ready.", 4, result=result,
                           details=result if not renderer.json_mode else None)
        renderer.success("doctor", result)
        return 0
    if team is not None:
        profiles.check(team)
    elif not database.exists():
        raise SessionStoreError("session_not_found")
    async with SQLiteSessionStore(database) as store:
        if team is None:
            team = (await store.get_session(args.session)).team
            profiles.check(team)
        async with profiles.open() as services:
            async with ConversationRuntime(services, store=store, protocol_retries=profiles.protocol_retries) as runtime:
                if args.command == "chat" and args.session:
                    session = await runtime.restore_session(args.session)
                else:
                    session = await runtime.create_session(team)
                if args.command == "chat":
                    async def new_session(previous):
                        current = (load_definition(args.definition, model_profiles=profiles.profile_names)
                                   if args.definition else previous.team)
                        profiles.check(current)
                        replacement = await runtime.create_session(current)
                        await runtime.close_session(previous.session_id)
                        return replacement
                    return await chat(runtime, session, stdin=stdin, renderer=renderer, new_session=new_session)
                renderer.progress(f"Session: {session.session_id}. Working...")
                result = await runtime.respond(session.session_id, args.message)
                renderer.progress(f"Turn: {result.turn_id}; status={result.status}; model_calls={result.model_calls}")
    if result.status != "completed":
        raise CLIError(result.error_code, result.error_message, 4 if result.error_code == "not_configured" else 5, result=result)
    renderer.success("run", result, text=result.reply)
    return 0


async def async_main(argv=None, *, stdin=None, stdout=None, stderr=None,
                     runtime_services: RuntimeServices | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    renderer = Renderer(stdout if stdout is not None else sys.stdout, stderr if stderr is not None else sys.stderr,
                        json_mode="--json" in argv)
    command = None
    try:
        args = build_parser(stdout=renderer.stdout, stderr=renderer.stderr).parse_args(argv)
        command = args.command + ("." + args.operation if hasattr(args, "operation") else "")
        renderer.json_mode = getattr(args, "json", False) or command in {"sessions.export", "runs.show"}
        if getattr(args, "events", False):
            def show_event(event):
                renderer.progress(json.dumps(event.model_dump(mode="json"), ensure_ascii=False, allow_nan=False))
            with event_context(EventEmitter([show_event])):
                return await _execute(args, renderer, stdin if stdin is not None else sys.stdin, runtime_services)
        return await _execute(args, renderer, stdin if stdin is not None else sys.stdin, runtime_services)
    except _ParserExit as error:
        return error.status
    except asyncio.CancelledError:
        error = CLIError("cancelled", "The command was cancelled.", 130)
    except Exception as cause:
        error = safe_error(cause)
    renderer.failure(command, error)
    return error.exit_code


def main(argv=None, *, stdin=None, stdout=None, stderr=None,
         runtime_services: RuntimeServices | None = None) -> int:
    try:
        return asyncio.run(async_main(argv, stdin=stdin, stdout=stdout, stderr=stderr, runtime_services=runtime_services))
    except KeyboardInterrupt:
        renderer = Renderer(stdout if stdout is not None else sys.stdout, stderr if stderr is not None else sys.stderr,
                            json_mode="--json" in (sys.argv[1:] if argv is None else argv))
        renderer.failure(None, CLIError("cancelled", "The command was cancelled.", 130))
        return 130
