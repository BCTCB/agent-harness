"""Conversation diagnostics use locations and fixed messages, never inputs."""

from dataclasses import dataclass

from agent_harness.errors import AIProviderError, AIUnavailable


@dataclass(frozen=True)
class DefinitionIssue:
    path: str
    field: tuple[str | int, ...]
    code: str
    message: str
    related_path: str | None = None
    line: int | None = None
    column: int | None = None

    def __str__(self) -> str:
        location = "$" + "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in self.field)
        position = f":{self.line}:{self.column}" if self.line is not None else ""
        related = f" (reference: {self.related_path})" if self.related_path is not None else ""
        return f"{self.path}{position} {location} [{self.code}] {self.message}{related}"


class DefinitionError(ValueError):
    """One or more definition errors; no partially valid team is returned."""

    def __init__(self, issues: tuple[DefinitionIssue, ...]):
        self.issues = tuple(issues)
        super().__init__("\n".join(str(issue) for issue in self.issues))


class ActionValidationError(AIProviderError):
    def __init__(self, *, failure=None):
        super().__init__("Model returned an invalid conversation action.", failure=failure)


class ActionPermissionError(AIProviderError):
    def __init__(self, *, failure=None):
        super().__init__("Action recipient is not available to this Agent.", failure=failure)


class AgentInitializationError(RuntimeError):
    def __init__(self):
        super().__init__("Agent initialization failed; check definitions and runtime services.")


class AgentLifecycleError(RuntimeError):
    def __init__(self):
        super().__init__("Agent resource cleanup failed.")


class AgentRegistryError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(f"Agent registry operation failed ({code}).")


class AgentCallTimedOut(AIUnavailable):
    def __init__(self):
        super().__init__("Agent model call exceeded its remaining deadline.")


class ContextBudgetExceeded(ValueError):
    def __init__(self, *, required_chars: int, max_chars: int):
        self.required_chars = required_chars
        self.max_chars = max_chars
        super().__init__(f"Required context exceeds the character budget ({required_chars} > {max_chars}).")


class SessionStoreError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(f"Session operation failed ({code}).")


class SessionBusyError(SessionStoreError):
    def __init__(self):
        super().__init__("session_busy")


class DeliveryRejected(RuntimeError):
    def __init__(self):
        super().__init__("The candidate did not pass configured delivery checks.")


class ModelCallBudgetExceeded(ActionPermissionError):
    def __init__(self):
        AIProviderError.__init__(self, "The turn's model call budget is exhausted.")


class DelegationDepthExceeded(ActionPermissionError):
    def __init__(self):
        AIProviderError.__init__(self, "Delegation exceeds the team's maximum depth.")


class DelegationCycleError(ActionPermissionError):
    def __init__(self):
        AIProviderError.__init__(self, "Delegation would re-enter an active Agent frame.")
