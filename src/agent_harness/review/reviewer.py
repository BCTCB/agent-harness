"""Independent input/output review using caller-owned instructions and rules."""

from pydantic import ValidationError

from agent_harness.review.config import HarnessConfig, INPUT_REVIEW_INSTRUCTION, REVIEW_INSTRUCTION
from agent_harness.errors import AIProviderError
from agent_harness.providers.base import LLMClient
from agent_harness.review.models import InputReviewDecision, ReviewDecision
from agent_harness.observability import observation


class ReviewAgent:
    def __init__(self, client: LLMClient, config: HarnessConfig | None = None):
        self.client = client
        self.config = config or HarnessConfig()

    async def review(self, context: dict, message: str, *, draft: str | None = None,
                     previous: dict | None = None) -> ReviewDecision:
        input_stage = draft is None
        decision_model = InputReviewDecision if input_stage else ReviewDecision
        payload = {"stage": "input" if input_stage else "output", "context": context,
                   "message": message, "draft": draft, "previousReview": previous}
        with observation("review.input" if input_stage else "review.output",
                         as_type="guardrail", input=payload) as span:
            raw = await self.client.generate(
                self.config.input_review_instruction if input_stage else self.config.output_review_instruction,
                payload, schema=self.config.review_rules.schema(input_stage=input_stage),
            )
            try:
                decision = decision_model.model_validate_json(raw, strict=True)
            except (ValidationError, TypeError):
                raise AIProviderError from None
            self.config.review_rules.validate_review(decision, input_stage=input_stage)
            span.update(output=decision.model_dump())
            return decision
