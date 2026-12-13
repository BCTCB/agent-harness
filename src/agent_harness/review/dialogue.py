"""Generation uses host instructions and a bounded, authorized tool loop."""

from agent_harness.review.config import HarnessConfig
from agent_harness.providers.base import LLMClient
from agent_harness.observability import observation
from agent_harness.react import ReActLimits, ReActLoop
from agent_harness.tools.registry import AgentTools, ToolRegistry


class DialogueAgent:
    def __init__(self, client: LLMClient, tools: AgentTools | None = None,
                 limits: ReActLimits | None = None, *, config: HarnessConfig | None = None):
        self.client = client
        self.config = config or HarnessConfig()
        self.react = ReActLoop(client, tools if tools is not None else ToolRegistry().for_agent("dialogue"), limits,
                               answer_types=self.config.answer_types)

    async def draft(self, context: dict, message: str, review: dict, previous: str | None = None) -> str:
        payload = {"context": context, "message": message, "review": review, "previousDraft": previous}
        with observation("dialogue.revise" if previous is not None else "dialogue.draft",
                         as_type="agent", input=payload) as span:
            reviews = review.get("reviews", [])
            intents = set(reviews[0].get("intents", [])) if reviews else set()
            result = await self.react.run(self.config.dialogue_instruction, payload,
                                         excluded_tools=self.config.tool_policy.excluded(intents))
            span.update(output=result)
            return result
