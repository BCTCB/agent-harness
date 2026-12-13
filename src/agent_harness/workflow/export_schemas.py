"""Generate or check the front/back-end workflow JSON Schema contracts."""

import argparse
import json
from importlib.resources import files
from pathlib import Path

from .errors import WorkflowIssue
from .specs import AppConfigSpec, ToolCatalogSpec, WorkflowAppSpec


def workflow_schemas() -> dict[str, dict]:
    return {name: {"$schema": "https://json-schema.org/draft/2020-12/schema", **model.model_json_schema()}
            for name, model in {"workflow-config.schema.json": AppConfigSpec,
                                "workflow-app.schema.json": WorkflowAppSpec,
                                "workflow-tool-catalog.schema.json": ToolCatalogSpec,
                                "workflow-error.schema.json": WorkflowIssue}.items()}


def _rendered():
    return {name: json.dumps(schema, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
            for name, schema in workflow_schemas().items()}


def export_schemas(output_dir: str | Path, *, check: bool = False) -> tuple[Path, ...]:
    directory = Path(output_dir)
    rendered = _rendered()
    if check:
        stale = [name for name, text in rendered.items()
                 if not (directory / name).is_file() or (directory / name).read_text(encoding="utf-8") != text]
        if stale:
            raise ValueError("Missing or stale workflow schemas: " + ", ".join(stale))
    else:
        directory.mkdir(parents=True, exist_ok=True)
        for name, text in rendered.items():
            (directory / name).write_text(text, encoding="utf-8")
    return tuple(directory / name for name in rendered)


def check_packaged_schemas() -> tuple[str, ...]:
    directory = files("agent_harness.workflow").joinpath("schemas")
    stale = [name for name, text in _rendered().items()
             if not directory.joinpath(name).is_file() or directory.joinpath(name).read_text(encoding="utf-8") != text]
    if stale:
        raise ValueError("Missing or stale packaged workflow schemas: " + ", ".join(stale))
    return tuple(_rendered())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--check-packaged", action="store_true")
    args = parser.parse_args(argv)
    if args.check_packaged and (args.output is not None or args.check):
        parser.error("--check-packaged cannot be combined with --output or --check")
    try:
        paths = check_packaged_schemas() if args.check_packaged else export_schemas(args.output or "schemas", check=args.check)
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
