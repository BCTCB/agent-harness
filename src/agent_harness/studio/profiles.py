"""Shared provider transports and explicit offline workflow profile bindings."""

import httpx

from agent_harness.providers.deepseek import DeepSeekClient, DeepSeekSettings
from agent_harness.providers.gemini import GeminiClient, GeminiSettings
from agent_harness.workflow import ModelProfileBinding
from agent_harness.errors import AINotConfigured
from .errors import StudioError
from .transport import RecordedTransport


class ModelProfiles:
    def __init__(self, database, lease, settings, *, http_transport=None):
        self.settings = settings
        self.http = httpx.AsyncClient(timeout=60, follow_redirects=False, transport=RecordedTransport(
            database, lease, self.settings, httpx.AsyncHTTPTransport(retries=0) if http_transport is None else http_transport))
        self.simulated = {"default": ModelProfileBinding("fixture", "studio-controlled-v1", "{}", "json_schema")}
        self.live_clients = {}
        self.live = {}
        self.live_descriptions = []
        for name, settings_type, client_type, parameters in (
            ("deepseek", DeepSeekSettings, DeepSeekClient, {"temperature": 0.2, "max_tokens": 4096, "thinking": {"type": "disabled"}}),
            ("gemini", GeminiSettings, GeminiClient, {"temperature": 0.2, "maxOutputTokens": 4096}),
        ):
            settings = settings_type.from_environment()
            try:
                settings.ensure_configured()
                configured = True
            except AINotConfigured:
                configured = False
            capability = "json_object" if name == "deepseek" else "json_schema"
            self.live_descriptions.append({"id": name, "provider": name, "model": settings.model,
                "parameters": parameters, "output_capability": capability, "configured": configured,
                "mode": "live", "live_enabled": bool(self.settings.live_enabled and self.settings.live_authorization and configured)})
            if configured:
                self.live_clients[name] = client_type(settings, self.http)
                import json
                self.live[name] = ModelProfileBinding(name, settings.model, json.dumps(parameters), capability)

    def bindings(self, mode):
        return self.simulated if mode == "simulate" else self.live

    def compile_bindings(self, config, mode):
        bindings = self.bindings(mode)
        used_roles = {node.role_id for node in config.workflow.nodes if node.type == "agent"}
        for role in config.roles:
            if role.id in used_roles and role.model_profile not in bindings:
                known = {item["id"] for item in self.live_descriptions}
                code = "profile_not_configured" if mode == "live" and role.model_profile in known else "profile_mode_mismatch"
                raise StudioError(422, code, "Selected profile is unavailable for this mode", "/roles")
        return bindings

    def preflight(self, plan, *, require_authorization=True):
        import json
        from agent_harness.conversation.execution.deepseek_actions import StrictDeepSeekActionClient
        bindings = self.compile_bindings(plan.config, plan.mode)
        for key, expected in json.loads(plan.model_bindings_json).items():
            if key not in bindings or bindings[key].description() != expected:
                raise StudioError(409, "model_binding_mismatch", "Actual profile changed since this snapshot was saved")
            if plan.mode == "live" and (key not in self.live_clients or isinstance(self.live_clients[key], StrictDeepSeekActionClient)
                    or not callable(getattr(self.live_clients[key], "generate", None))):
                raise StudioError(422, "unsupported_model_client", "Profile has no structured generation client")
        if plan.mode == "live" and require_authorization and not (self.settings.live_enabled and self.settings.live_authorization):
            raise StudioError(503, "live_not_authorized", "Live access remains stopped; explicit server authorization is required")

    async def close(self):
        await self.http.aclose()

    def descriptions(self):
        return [{"id": key, **profile.description(), "configured": True, "mode": "simulate"}
                for key, profile in self.simulated.items()] + self.live_descriptions
