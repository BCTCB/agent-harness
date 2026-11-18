"""Synthetic answer rules shared by regression fixtures, with no business tools."""
from agent_harness import AnswerType, AnswerTypes, HarnessConfig


def record_answer_types():
    return AnswerTypes(kinds=(AnswerType(name="general"), AnswerType(
        name="records", description="Render synthetic records from actual tool evidence.",
        allow_empty=True, requires_processor=True, preview="processed")))


def record_config():
    return HarnessConfig(answer_types=record_answer_types())
