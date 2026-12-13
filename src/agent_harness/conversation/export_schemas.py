"""Compatibility entry point for definition Schema export."""

from agent_harness.conversation.definitions.export_schemas import (
    check_packaged_schemas, definition_schemas, export_schemas, main,
)

__all__ = ["check_packaged_schemas", "definition_schemas", "export_schemas", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
