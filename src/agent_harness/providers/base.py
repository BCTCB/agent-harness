"""Provider-independent model contract used by dialogue and review."""

from typing import Any, AsyncGenerator, Protocol


class ProviderSettings(Protocol):
    def ensure_configured(self) -> None: ...


class LLMClient(Protocol):
    supports_streaming: bool

    async def generate(
        self, instruction: str, data: dict[str, Any], *, schema: dict | None = None,
    ) -> str: ...

    def stream_generate(
        self, instruction: str, data: dict[str, Any], *, schema: dict,
    ) -> AsyncGenerator[str, None]: ...
