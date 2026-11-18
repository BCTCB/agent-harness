"""Reproduce or check the public JSON Schemas from the definition models."""

import argparse
import json
from pathlib import Path
from typing import Any

from .specs import AgentSpec, TeamSpec


def definition_schemas() -> dict[str, dict[str, Any]]:
    return {"agent.schema.json": AgentSpec.model_json_schema(),
            "team.schema.json": TeamSpec.model_json_schema()}


def export_schemas(output_dir: str | Path, *, check: bool = False) -> tuple[Path, ...]:
    """Write deterministic UTF-8 files, or raise ValueError for missing/stale files."""
    directory = Path(output_dir)
    rendered = {directory / name: json.dumps(schema, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
                for name, schema in definition_schemas().items()}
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
    parser.add_argument("--output", type=Path, default=Path("schemas"), help="Output directory (default: ./schemas)")
    parser.add_argument("--check", action="store_true", help="Check existing files without changing them")
    args = parser.parse_args(argv)
    try:
        paths = export_schemas(args.output, check=args.check)
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")
    for path in paths:
        print(f"{'Checked' if args.check else 'Wrote'} {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
