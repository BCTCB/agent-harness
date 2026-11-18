"""Developer-controlled provider selection; add future adapters to this registry."""

import os
from typing import Callable

import httpx

from .deepseek import DeepSeekClient, DeepSeekSettings
from .errors import AINotConfigured
from .gemini import GeminiClient, GeminiSettings
from .llm import LLMClient, ProviderSettings


_PROVIDERS = {
    "gemini": (GeminiSettings, GeminiClient),
    "deepseek": (DeepSeekSettings, DeepSeekClient),
}


def create_provider(
    client: httpx.AsyncClient, settings: ProviderSettings | None = None,
) -> tuple[LLMClient, Callable[[], None]]:
    if settings is None:
        name = os.getenv("LLM_PROVIDER", "").strip().lower() or "gemini"
        registration = _PROVIDERS.get(name)
        if registration is None:
            raise AINotConfigured from None
        settings_type, client_type = registration
        settings = settings_type.from_environment()
        return client_type(settings, client), settings.ensure_configured

    # Explicit settings keep standalone callers and existing Gemini integrations
    # independent of the host process's selected provider.
    for settings_type, client_type in _PROVIDERS.values():
        if isinstance(settings, settings_type):
            return client_type(settings, client), settings.ensure_configured
    raise AINotConfigured
