"""Provider-independent errors exposed to hosting applications."""


class AIUnavailable(Exception):
    """Missing configuration, timeout, or a temporary provider outage."""


class AINotConfigured(AIUnavailable):
    """The deployment has not configured its provider yet."""


class AIProviderError(Exception):
    """The provider did not return a complete usable result."""
