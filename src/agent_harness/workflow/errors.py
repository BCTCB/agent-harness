"""Serializable workflow errors. Paths use RFC 6901 JSON Pointer."""

from ._base import Spec, Text


class WorkflowIssue(Spec):
    code: Text
    message: Text
    node_id: str | None = None
    edge_id: str | None = None
    field_path: str
    retryable: bool = False


class WorkflowValidationError(ValueError):
    def __init__(self, issues: list[WorkflowIssue]):
        self.issues = tuple(issues)
        super().__init__("; ".join(f"{issue.field_path}: {issue.message}" for issue in issues))


def pointer(parts) -> str:
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)
