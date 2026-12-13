"""Shared provider transports and explicit offline workflow profile bindings."""

import httpx

from agent_harness.providers.deepseek import DeepSeekClient, DeepSeekSettings
from agent_harness.providers.gemini import GeminiClient, GeminiSettings
from agent_harness.workflow import ModelProfileBinding


class ModelProfiles:
    def __init__(self):
        self.http = httpx.AsyncClient(timeout=60)
        self.simulated = {"default": ModelProfileBinding("fixture", "studio-controlled-v1", "{}", "json_schema")}
        self.live_clients = {}
        self.live_descriptions = []
        for name, settings_type, client_type, parameters in (
            ("deepseek", DeepSeekSettings, DeepSeekClient, {"temperature": 0.2, "max_tokens": 4096, "thinking": {"type": "disabled"}}),
            ("gemini", GeminiSettings, GeminiClient, {"temperature": 0.2, "maxOutputTokens": 4096}),
        ):
            settings = settings_type.from_environment()
            configured = bool(settings.api_key and settings.model)
            self.live_descriptions.append({"id": name, "provider": name, "model": settings.model,
                                           "parameters": parameters, "configured": configured, "live_enabled": False})
            if configured:
                self.live_clients[name] = client_type(settings, self.http)

    async def close(self):
        await self.http.aclose()

    def descriptions(self):
        return [{"id": key, **profile.description(), "configured": True, "mode": "simulate"}
                for key, profile in self.simulated.items()] + self.live_descriptions
