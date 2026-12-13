"""Reproduce or check the public JSON Schemas from the definition models."""

import argparse
from importlib.resources import files
import json
from pathlib import Path
from typing import Any

from agent_harness.conversation.definitions.specs import AgentSpec, TeamSpec


def definition_schemas() -> dict[str, dict[str, Any]]:
    return {"agent.schema.json": AgentSpec.model_json_schema(),
            "team.schema.json": TeamSpec.model_json_schema()}


def _render_schemas() -> dict[str, str]:
    return {name: json.dumps(schema, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
            for name, schema in definition_schemas().items()}


def check_packaged_schemas() -> tuple[str, ...]:
    """Check installed resources against the models without writing to site-packages."""
    directory = files("agent_harness.conversation").joinpath("schemas")
    rendered = _render_schemas()
    stale = [name for name, content in rendered.items()
             if not directory.joinpath(name).is_file()
             or directory.joinpath(name).read_text(encoding="utf-8") != content]
    if stale:
        raise ValueError("Missing or stale packaged schemas: " + ", ".join(stale))
    return tuple(rendered)


def export_schemas(output_dir: str | Path, *, check: bool = False) -> tuple[Path, ...]:
    """Write deterministic UTF-8 files, or raise ValueError for missing/stale files."""
    directory = Path(output_dir)
    rendered = {directory / name: content for name, content in _render_schemas().items()}
    if check:
        stale = [str(path) for path, content in rendered.items()
                 if not path.is_file() or path.read_text(encoding="utf-8") != content]
        if stale:
            raise ValueError("Missing or stale schemas: " + ", ".join(stale))
    else:
        directory.mkdir(parents=True, exist_ok=True)
        for path, content in rendered.items():
            path.write_text(content, encoding="utf-8")
    return tuple(rendered)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Output directory (default: ./schemas)")
    parser.add_argument("--check", action="store_true", help="Check existing files without changing them")
    parser.add_argument("--check-packaged", action="store_true", help="Check installed Schema resources without writing files")
    args = parser.parse_args(argv)
    if args.check_packaged and (args.output is not None or args.check):
        parser.error("--check-packaged cannot be combined with --output or --check")
    try:
        paths = check_packaged_schemas() if args.check_packaged else export_schemas(args.output or Path("schemas"), check=args.check)
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")
    for path in paths:
        print(f"{'Checked' if args.check or args.check_packaged else 'Wrote'} {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
