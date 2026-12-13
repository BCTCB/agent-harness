"""Environment model profiles; no simulated clients or credential serialization."""

from contextlib import AsyncExitStack, asynccontextmanager
import os

from agent_harness.conversation import RuntimeServices, open_provider
from agent_harness.providers.deepseek import DeepSeekSettings
from agent_harness.errors import AINotConfigured
from agent_harness.providers.gemini import GeminiSettings
from agent_harness.cli.rendering import CLIError


_SETTINGS = {"gemini": GeminiSettings, "deepseek": DeepSeekSettings}


class ModelProfiles:
    def __init__(self, aliases: list[str], injected: RuntimeServices | None = None):
        if injected is not None and aliases:
            raise CLIError("invalid_arguments", "Profile options cannot be combined with injected services.", 2)
        self.injected = injected
        try:
            self.protocol_retries = int(os.getenv("AGENT_HARNESS_PROTOCOL_RETRIES", "0"))
            if not 0 <= self.protocol_retries <= 3:
                raise ValueError
        except ValueError:
            raise CLIError("invalid_arguments", "AGENT_HARNESS_PROTOCOL_RETRIES must be from 0 to 3.", 2) from None
        self.providers = {"default": os.getenv("LLM_PROVIDER", "").strip().lower() or "gemini"}
        supplied = set()
        for alias in aliases:
            name, separator, provider = alias.partition("=")
            if not separator or not name.strip() or name != name.strip() or provider not in _SETTINGS or name in supplied:
                raise CLIError("invalid_arguments", "Use unique --profile NAME=gemini or NAME=deepseek options.", 2)
            supplied.add(name)
            self.providers[name] = provider
        self.profile_names = injected.profile_names if injected is not None else frozenset(self.providers)

    def check(self, team):
        if self.injected is not None:
            if any(agent.model_profile not in self.profile_names for agent in team.agents):
                raise AINotConfigured
            return
        for name in {agent.model_profile for agent in team.agents}:
            provider = self.providers.get(name)
            if provider not in _SETTINGS:
                raise AINotConfigured
            _SETTINGS[provider].from_environment().ensure_configured()

    def diagnose(self, team) -> list[dict]:
        results = []
        for name in sorted({agent.model_profile for agent in team.agents}):
            if self.injected is not None:
                results.append({"profile": name, "source": "injected", "configured": name in self.profile_names})
                continue
            provider = self.providers.get(name)
            if provider not in _SETTINGS:
                results.append({"profile": name, "provider": "unsupported", "configured": False})
                continue
            settings = _SETTINGS[provider].from_environment()
            configured = True
            try:
                settings.ensure_configured()
            except AINotConfigured:
                configured = False
            prefix = provider.upper()
            results.append({"profile": name, "provider": provider, "credential_present": bool(settings.api_key),
                            "model_present": bool(settings.model), "configured": configured,
                            "required_variables": [prefix + "_API_KEY", prefix + "_MODEL"]})
        return results

    @asynccontextmanager
    async def open(self):
        if self.injected is not None:
            yield self.injected
            return
        async with AsyncExitStack() as stack:
            clients = {}
            # All supported aliases are available for /new. Unused profiles may
            # be unconfigured, but the selected team's profiles are checked first.
            for provider in sorted(set(self.providers.values()) & set(_SETTINGS)):
                settings = _SETTINGS[provider].from_environment()
                mode = os.getenv("AGENT_HARNESS_DEEPSEEK_ACTION_OUTPUT", "json_object").strip()
                if provider == "deepseek" and mode != "json_object":
                    if mode != "strict_tools":
                        raise CLIError("invalid_arguments", "Unsupported DeepSeek action output mode.", 2)
                    opened = open_provider(settings, action_output=mode)
                else:
                    opened = open_provider(settings)
                clients[provider] = await stack.enter_async_context(opened)
            yield RuntimeServices({name: clients[provider] for name, provider in self.providers.items()
                                   if provider in clients})
