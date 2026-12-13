"""Public service errors contain no connection strings or driver diagnostics."""

from agent_harness.workflow.errors import WorkflowIssue


class StudioError(Exception):
    def __init__(self, status, code, message, field_path=""):
        self.status = status
        self.issue = WorkflowIssue(code=code, message=message, field_path=field_path)
        super().__init__(message)


class StudioStartupError(RuntimeError):
    pass
