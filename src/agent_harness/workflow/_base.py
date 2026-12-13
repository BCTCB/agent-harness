"""Shared strict contracts for the independent workflow format."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]{0,127}$")]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
PathPart = Annotated[str, Field(min_length=1, pattern=r"^[^*\[\]{}]+$")] | Annotated[int, Field(ge=0, le=1023)]
DataPath = Annotated[list[PathPart], Field(max_length=8)]


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_default=True,
                              allow_inf_nan=False, hide_input_in_errors=True)
