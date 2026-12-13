"""Prepare a fixed demo policy or assess one saved batch, without model requests."""

import argparse
import json
from pathlib import Path
import re
import sys

from agent_harness.conversation.evaluation.acceptance import AcceptanceError
from agent_harness.conversation.evaluation.demo_acceptance import (
    assess_demo,
    load_json,
    load_policy,
    make_policy,
    manifest_for,
)
from agent_harness.conversation.evaluation import load_evaluation_suite, load_experiment_definition
from agent_harness.providers.deepseek import DeepSeekSettings
from agent_harness.providers.gemini import GeminiSettings
from agent_harness.observability import tracing_disabled
from agent_harness.cli.live_acceptance import public_configuration


def _write_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline preparation and assessment of a fixed demo acceptance policy.")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("--suite", nargs=2, action="append", required=True, metavar=("DEFINITION", "SAMPLES"))
    prepare.add_argument("--provider", choices=("deepseek", "gemini"), required=True)
    prepare.add_argument("--model", required=True)
    prepare.add_argument("--action-output", choices=("json_object", "strict_tools"), default="json_object")
    prepare.add_argument("--protocol-retries", type=int, choices=range(4), default=0)
    prepare.add_argument("--id", default="formal_demo_v1")
    prepare.add_argument("--output", required=True)
    check = commands.add_parser("check")
    check.add_argument("--batch", required=True)
    check.add_argument("--policy", required=True)
    check.add_argument("--review")
    check.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        with tracing_disabled():
            if args.command == "prepare":
                if not re.fullmatch(r"[A-Za-z0-9._-]+", args.model):
                    raise AcceptanceError("invalid_model_configuration")
                settings = {"deepseek": DeepSeekSettings, "gemini": GeminiSettings}[args.provider]("", args.model)
                manifests = [manifest_for(load_experiment_definition(definition, model_profiles={"default"}),
                    load_evaluation_suite(samples), samples) for definition, samples in args.suite]
                policy = make_policy(public_configuration(args.provider, settings, action_output=args.action_output,
                    protocol_retries=args.protocol_retries), manifests, identifier=args.id)
                _write_new(args.output, policy.model_dump(mode="json"))
                print("Prepared fixed acceptance policy: " + str(Path(args.output).resolve()))
                return 0
            batch = Path(args.batch)
            decision = assess_demo(load_json(batch/"results.json"), load_json(batch/"transcripts.json"),
                load_json(args.review or batch/"quality-review.json"), load_policy(args.policy))
            _write_new(args.output, decision)
            print(json.dumps(decision, ensure_ascii=False, allow_nan=False))
            return 0 if decision["formal_demo_ready"] else 5
    except FileExistsError:
        print("output_already_exists", file=sys.stderr)
        return 2
    except (AcceptanceError, OSError, ValueError, TypeError, KeyError):
        print("invalid_acceptance_input_or_output", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
