"""Bounded agent orchestration without HTTP or database dependencies."""

import asyncio
import copy
from dataclasses import dataclass, field
from typing import Callable, Protocol

from agent_harness.errors import AIProviderError, AIUnavailable
from agent_harness.review.models import ReviewDecision, SafetyAssessment
from agent_harness.review.config import HarnessConfig
from agent_harness.react import current_tool_evidence, react_turn
from agent_harness.observability.progress import ProgressCallback, progress_events, report_progress
from agent_harness.observability.draft_stream import (
    DraftCallback,
    draft_events,
    start_draft,
    replace_draft,
    reset_draft,
)


@dataclass
class AgentReply:
    reply: str
    safety: SafetyAssessment
    reason_codes: list[str]
    # Public source snapshots from a trusted retrieval adapter, not raw model text.
    # The default pipeline has no knowledge retrieval and supplies no citations.
    citations: list[dict] = field(default_factory=list)
    grounding: dict | None = None
    structured_draft: dict | None = None
    answer_kind: str = "general"


class Dialogue(Protocol):
    async def draft(self, context: dict, message: str, review: dict, previous: str | None = None) -> str: ...


class Reviewer(Protocol):
    async def review(self, context: dict, message: str, *, draft: str | None = None, previous: dict | None = None) -> ReviewDecision: ...


@dataclass
class AgentPair:
    dialogue: Dialogue
    reviewer: Reviewer
    check_configuration: Callable[[], None] = lambda: None
    config: HarnessConfig = field(default_factory=HarnessConfig)

    def __post_init__(self):
        for component in (self.dialogue, self.reviewer):
            component_config = getattr(component, "config", None)
            if isinstance(component_config, HarnessConfig) and component_config != self.config:
                raise ValueError("AgentPair, DialogueAgent and ReviewAgent must share the same HarnessConfig")

    async def respond(self, context: dict, message: str, *, draft_processor: Callable[[str], str] | None = None,
                      on_event: ProgressCallback | None = None, on_draft: DraftCallback | None = None) -> AgentReply:
        """Produce a reviewed reply within the complete workflow deadline."""
        self.check_configuration()
        try:
            return await asyncio.wait_for(
                reviewed_reply(self, context, message, draft_processor=draft_processor, on_event=on_event, on_draft=on_draft), timeout=120,
            )
        except asyncio.TimeoutError:
            raise AIUnavailable from None


async def reviewed_reply(
    agents: AgentPair, context: dict, message: str, *,
    draft_processor: Callable[[str], str] | None = None,
    on_event: ProgressCallback | None = None,
    on_draft: DraftCallback | None = None,
) -> AgentReply:
    with react_turn(), progress_events(on_event), draft_events(on_draft):
        try:
            return await _reviewed_reply(agents, context, message, draft_processor=draft_processor)
        except BaseException:
            reset_draft()
            raise


async def _reviewed_reply(
    agents: AgentPair, context: dict, message: str, *,
    draft_processor: Callable[[str], str] | None = None,
) -> AgentReply:
    report_progress("input_review")
    assessment = await agents.reviewer.review(context, message)
    reviews = [assessment]
    agents.config.review_rules.validate_review(assessment, input_stage=True)
    draft = None
    structured_draft = None
    answer_kind = "general"
    approved = False
    if assessment.decision == "revise":
        raise AIProviderError
    if assessment.decision == "allow":
        # Drafts may be previewed, but only an approved reply can be persisted.
        for _ in range(2):
            report_progress("revising" if draft is not None else "generating")
            start_draft()
            feedback = {"reviews": [item.model_dump() for item in reviews]}
            prior_calls = len(current_tool_evidence()["toolObservations"])
            draft = await agents.dialogue.draft(context, message, feedback, previous=draft)
            if not isinstance(draft, str):
                raise AIProviderError
            evidence = current_tool_evidence()
            answer_kind = evidence["answerKind"]
            answer_type = agents.config.answer_types.get(answer_kind)
            structured_draft = answer_type.extract(evidence["toolObservations"][prior_calls:])
            if answer_type.source_tool:
                draft = answer_type.reply_text
            if answer_type.requires_processor and draft_processor is None:
                raise AIProviderError
            if not draft.strip() and not answer_type.allow_empty:
                raise AIProviderError
            # Trusted host validation/formatting happens BEFORE output review.
            # It does not grant publication or bypass the existing revision cap.
            if draft_processor is not None:
                report_progress("preparing_reply")
                draft = draft_processor(draft)
                if not isinstance(draft, str) or not draft.strip():
                    raise AIProviderError
            if not isinstance(draft, str) or not draft.strip():
                raise AIProviderError
            if answer_type.preview != "none":
                replace_draft(draft)
            review_context = {**context, **evidence, "structuredDraft": copy.deepcopy(structured_draft)}
            report_progress("output_review")
            assessment = await agents.reviewer.review(review_context, message, draft=draft, previous=feedback)
            agents.config.review_rules.validate_review(assessment, input_stage=False)
            reviews.append(assessment)
            if assessment.decision == "allow":
                approved = True
                break
            reset_draft()
            if assessment.decision != "revise":
                break
    reply = draft if approved else agents.config.fallback_replies.for_review(assessment)
    priority = {label: rank for rank, label in enumerate(agents.config.review_rules.classifications)}
    classification = max((item.classification for item in reviews), key=priority.get)
    safety = SafetyAssessment(
        classification=classification,
        restricted=any(item.restricted for item in reviews) or (not approved and assessment.decision != "clarify"),
        user_message=None if approved else reply,
        escalation_recommended=any(item.escalation_recommended for item in reviews),
    )
    reasons = sorted({reason for review in reviews for reason in review.reason_codes})
    return AgentReply(reply=reply, safety=safety, reason_codes=reasons,
                      structured_draft=copy.deepcopy(structured_draft) if approved else None,
                      answer_kind=answer_kind if approved else "general")
