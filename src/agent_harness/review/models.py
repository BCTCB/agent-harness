"""Strict orchestration decisions; business labels belong to caller rules."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Label = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^\S(?:.*\S)?$")]


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    classification: Label
    decision: Literal["allow", "clarify", "revise", "refuse"]
    restricted: bool
    escalation_recommended: bool = False
    reason_codes: list[Label] = Field(max_length=12)
    constraints: list[str] = Field(max_length=8)

    @model_validator(mode="after")
    def validate_decision(self):
        if self.decision == "allow" and self.restricted:
            raise ValueError("A restricted response cannot be approved")
        if self.decision == "refuse" and (not self.restricted or not self.reason_codes):
            raise ValueError("Refusals must be restricted and include a reason")
        if any(not text.strip() or len(text) > 1000 for text in self.constraints):
            raise ValueError("Constraints must contain 1 to 1000 characters")
        return self


class InputReviewDecision(ReviewDecision):
    """Input routing and business intent labels validated by caller rules."""

    decision: Literal["allow", "refuse"]
    intents: list[Label] = Field(default_factory=list, max_length=12)


class SafetyAssessment(BaseModel):
    """Aggregated review only; persistence and business interpretation are external."""

    classification: Label
    restricted: bool
    user_message: str | None = None
    escalation_recommended: bool = False
