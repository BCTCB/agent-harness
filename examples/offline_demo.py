"""Run the complete harness with a simulated model and one generic note tool."""

import asyncio
import json

from agent_harness import (AgentPair, AnswerType, AnswerTypes, DialogueAgent, FallbackReplies,
                           HarnessConfig, InputReviewDecision, ReActLimits, ReviewAgent,
                           ReviewDecision, ReviewRules, Tool, ToolModel, ToolPolicy, ToolRegistry)


class NoteParameters(ToolModel):
    title: str
    text: str


class Note(ToolModel):
    title: str
    text: str


class PreparedNote(ToolModel):
    note: Note


def configuration():
    return HarnessConfig(
        dialogue_instruction="Prepare an unsaved support note using prepare_note; revise when requested.",
        input_review_instruction="Allow support-note requests as ready. Label explicit preparation requests prepare_document.",
        output_review_instruction="Review the exact structuredDraft note and reply. Require a specific title. Never claim it was saved.",
        review_rules=ReviewRules(classifications=("ready", "needs_review", "blocked"),
                                 input_classifications=("ready", "blocked"),
                                 refusal_classifications=("blocked",), intents=("prepare_document",)),
        fallback_replies=FallbackReplies(refuse="This request is outside the service rules.",
                                        clarify="Please clarify the note.", exhausted="A reviewed note is not available yet."),
        tool_policy=ToolPolicy(requires_intent=(("prepare_note", "prepare_document"),)),
        answer_types=AnswerTypes(kinds=(AnswerType(name="general"), AnswerType(
            name="note_proposal", description="The unsaved note prepared in this attempt.",
            allow_empty=True, source_tool="prepare_note", data_path=("note",),
            reply_text="Please review this unsaved note.", preview="none"))),
    )


class SimulatedModel:
    """Deterministic transport substitute, not a test of a real model's judgment."""

    def __init__(self):
        self.output_reviews = 0
        self.generation_budgets = []
        self.reviewed_notes = []

    async def generate(self, instruction, data, *, schema=None):
        allowed = dict(classification="ready", decision="allow", restricted=False,
                       reason_codes=[], constraints=[])
        if data.get("stage") == "input":
            return InputReviewDecision(**allowed, intents=["prepare_document"]).model_dump_json()
        if data.get("stage") == "output":
            self.output_reviews += 1
            note = data["context"]["structuredDraft"]
            self.reviewed_notes.append(note.copy())
            if note["title"] == "Note":
                allowed.update(classification="needs_review", decision="revise",
                               reason_codes=["specific_title_required"], constraints=["Use the title Shipment follow-up."])
            return ReviewDecision(**allowed).model_dump_json()
        self.generation_budgets.append(data["remainingToolCalls"])
        revising = data["request"]["previousDraft"] is not None
        expected_calls = 2 if revising else 1
        if len(data["observations"]) < expected_calls:
            return json.dumps({"action": "tool_calls", "answer_kind": "general", "answer": None,
                               "tool_calls": [{"name": "prepare_note", "arguments": {
                                   "title": "Shipment follow-up" if revising else "Note",
                                   "text": "Ask the shipping team to confirm the delivery date."}}]})
        return json.dumps({"action": "final", "answer_kind": "note_proposal", "answer": None, "tool_calls": []})


async def run_demo():
    cfg = configuration()
    registry = ToolRegistry()
    calls = []

    def prepare(parameters):
        calls.append(parameters.model_dump())
        return PreparedNote(note=Note(**parameters.model_dump()))

    registry.register(Tool(name="prepare_note", description="Validate and prepare an unsaved note.",
                           parameters_model=NoteParameters, result_model=PreparedNote, handler=prepare),
                      allowed_agents={"dialogue"})
    model = SimulatedModel()
    pair = AgentPair(DialogueAgent(model, registry.for_agent("dialogue"), ReActLimits(max_tool_calls=2), config=cfg),
                     ReviewAgent(model, cfg), config=cfg)
    events = []
    result = await pair.respond({}, "Prepare a support note about a missing shipment.", on_draft=events.append)
    return {"reply": result.reply, "answer_kind": result.answer_kind,
            "structured_draft": result.structured_draft, "safety": result.safety.model_dump(),
            "reason_codes": result.reason_codes, "tool_calls": len(calls),
            "output_reviews": model.output_reviews, "generation_budgets": model.generation_budgets,
            "reviewed_notes": model.reviewed_notes, "draft_events": events}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_demo()), indent=2, ensure_ascii=False))
