"""Provider-independent errors exposed to hosting applications."""

from agent_harness.observability.diagnostics import ModelFailure


class AIUnavailable(Exception):
    """Missing configuration, timeout, or a temporary provider outage."""

    def __init__(self, *args, failure: ModelFailure | None = None):
        super().__init__(*args)
        self.failure = failure if type(failure) is ModelFailure else None


class AINotConfigured(AIUnavailable):
    """The deployment has not configured its provider yet."""


class AIProviderError(Exception):
    """The provider did not return a complete usable result."""

    def __init__(self, *args, failure: ModelFailure | None = None):
        super().__init__(*args)
        self.failure = failure if type(failure) is ModelFailure else None
