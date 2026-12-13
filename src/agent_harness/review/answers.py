"""One caller-owned answer vocabulary for schemas, parsing, and preview policy."""

import copy
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_harness.errors import AIProviderError


class AnswerType(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    description: str = ""
    allow_empty: bool = False
    requires_processor: bool = False
    preview: Literal["model", "processed", "none"] = "model"
    source_tool: str | None = None
    data_path: tuple[str, ...] = ()
    reply_text: str | None = None

    @model_validator(mode="after")
    def validate_rendering(self):
        if self.source_tool is not None:
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.source_tool):
                raise ValueError("Invalid source tool name")
            if not self.reply_text or not self.reply_text.strip() or self.preview == "model":
                raise ValueError("Structured answers need fixed reply text and a processed or disabled preview")
        elif self.data_path or self.reply_text is not None:
            raise ValueError("Structured extraction requires a source tool")
        if self.requires_processor and self.preview == "model":
            raise ValueError("Host-rendered answers cannot preview model prose")
        if self.allow_empty and not (self.requires_processor or self.source_tool):
            raise ValueError("Empty model text needs a trusted renderer")
        if any(not key for key in self.data_path):
            raise ValueError("Structured data path cannot contain blank keys")
        return self

    def extract(self, attempt_observations: list[dict]) -> dict | None:
        """Only this attempt's latest matching, successful host result is eligible."""
        if self.source_tool is None:
            return None
        latest = next((item["result"] for item in reversed(attempt_observations)
                       if item["call"]["name"] == self.source_tool), None)
        if latest is None or latest["success"] is not True:
            raise AIProviderError
        value = latest["data"]
        for key in self.data_path:
            if not isinstance(value, dict) or key not in value:
                raise AIProviderError
            value = value[key]
        if not isinstance(value, dict):
            raise AIProviderError
        return copy.deepcopy(value)


class AnswerTypes(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kinds: tuple[AnswerType, ...] = (AnswerType(name="general", description="A textual answer."),)

    @model_validator(mode="after")
    def validate_kinds(self):
        names = [kind.name for kind in self.kinds]
        if len(set(names)) != len(names) or "general" not in names:
            raise ValueError("Answer types must be unique and include general")
        general = next(kind for kind in self.kinds if kind.name == "general")
        if general.allow_empty or general.source_tool:
            raise ValueError("The default general answer requires nonblank model text")
        return self

    def get(self, name: str) -> AnswerType:
        for kind in self.kinds:
            if kind.name == name:
                return kind
        raise AIProviderError

    def for_tools(self, names: set[str]) -> "AnswerTypes":
        return AnswerTypes(kinds=tuple(kind for kind in self.kinds
                                      if kind.source_tool is None or kind.source_tool in names))

    def instruction(self) -> str:
        return "\nCaller answer types:\n" + "\n".join(
            f"{kind.name}: {kind.description or kind.name}; "
            f"{'answer may be empty; the host renders it' if kind.allow_empty else 'answer must be nonblank'}."
            for kind in self.kinds
        )
