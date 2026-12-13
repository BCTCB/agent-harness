"""Immutable session/turn records and an atomic in-memory storage contract."""

from typing import Literal, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from agent_harness.conversation.errors import SessionBusyError, SessionStoreError
from agent_harness.conversation.definitions.specs import NonBlankText, ResolvedTeamSpec, RoleId
from agent_harness.conversation.execution.messages import (
    AgentCall,
    ConversationMessage,
    DelegateAction,
    ReplyAction,
)
from agent_harness.conversation.delivery import DeliveryRecord, validate_delivery_audit
from agent_harness.conversation.delivery.quality import ContentCheck


TurnStatus = Literal["running", "completed", "failed", "cancelled", "interrupted"]


class _SessionModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, validate_default=True, hide_input_in_errors=True)


class Session(_SessionModel):
    session_id: NonBlankText
    team: ResolvedTeamSpec
    created_at: AwareDatetime
    closed: bool = False


class TurnResult(_SessionModel):
    session_id: NonBlankText
    turn_id: NonBlankText
    status: TurnStatus
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    reply: NonBlankText | None = None
    error_code: NonBlankText | None = None
    error_message: NonBlankText | None = None
    model_calls: int = Field(default=0, ge=0)
    error_agent_id: RoleId | None = None
    error_call_id: NonBlankText | None = None

    @model_validator(mode="after")
    def validate_state(self):
        if self.status == "running":
            if any(value is not None for value in (self.finished_at, self.reply, self.error_code, self.error_message,
                                                    self.error_agent_id, self.error_call_id)):
                raise ValueError("Running turns have no result")
        elif self.status == "completed":
            if (self.finished_at is None or self.reply is None or self.error_code is not None or self.error_message is not None
                    or self.error_agent_id is not None or self.error_call_id is not None):
                raise ValueError("Completed turns require a reply and no error")
        elif self.finished_at is None or self.reply is not None or self.error_code is None or self.error_message is None:
            raise ValueError("Unsuccessful turns require an error and no reply")
        if self.error_call_id is not None and self.error_agent_id is None:
            raise ValueError("Failure call identity requires an Agent identity")
        return self


class Turn(TurnResult):
    user_message: NonBlankText
    calls: tuple[AgentCall, ...] = ()
    messages: tuple[ConversationMessage, ...] = ()
    content_requirements: tuple[ContentCheck, ...] = ()
    delivery_checks: tuple[DeliveryRecord, ...] = ()

    @model_validator(mode="after")
    def validate_trace(self):
        if self.model_calls != sum(call.model_called for call in self.calls):
            raise ValueError("Model call count must match the call trace")
        known, frames = {}, {}
        for call in self.calls:
            if (call.call_id in known or call.session_id != self.session_id or call.turn_id != self.turn_id or
                    call.parent_call_id is not None and call.parent_call_id not in known or
                    call.previous_call_id is not None and call.previous_call_id not in known):
                raise ValueError("Call trace has invalid identity or ancestry")
            if self.status != "running" and call.status == "running":
                raise ValueError("Terminal turns cannot retain running calls")
            identity = (call.agent_id, call.sender, call.parent_call_id, call.depth)
            if call.frame_id in frames and frames[call.frame_id] != identity:
                raise ValueError("Frame identity cannot change between model calls")
            frames[call.frame_id] = identity
            if call.parent_call_id is None:
                if call.depth != 0 or call.sender is not None:
                    raise ValueError("Root frames require depth zero and a user caller")
            else:
                parent = known[call.parent_call_id]
                if (not isinstance(parent.action, DelegateAction) or parent.action.recipient != call.agent_id or
                        call.sender != parent.agent_id or call.depth != parent.depth + 1):
                    raise ValueError("Child frames must match the delegating parent call")
            if call.previous_call_id is not None and known[call.previous_call_id].frame_id != call.frame_id:
                raise ValueError("Continuation must reference its own frame")
            if call.purpose == "delivery_review":
                candidate = known.get(call.candidate_call_id)
                if candidate is None or candidate.purpose != "conversation" or not isinstance(candidate.action, ReplyAction):
                    raise ValueError("Review calls must reference a previous reply candidate")
                if call.review is not None and call.review.candidate_id != call.candidate_call_id:
                    raise ValueError("Review verdict must name its exact candidate")
            known[call.call_id] = call
        if self.error_call_id is not None and (self.error_call_id not in known or
                known[self.error_call_id].agent_id != self.error_agent_id):
            raise ValueError("Failure locator must match a recorded call and Agent")
        message_ids = set()
        for message in self.messages:
            if (message.message_id in message_ids or message.call_id not in known or
                    message.session_id != self.session_id or message.turn_id != self.turn_id):
                raise ValueError("Message trace has invalid identity or call reference")
            call = known[message.call_id]
            if message.parent_call_id != call.parent_call_id:
                raise ValueError("Message ancestry must match its source call")
            if message.kind == "request":
                if call.parent_call_id is not None or message.recipient != call.agent_id:
                    raise ValueError("User requests must address the entry frame")
            elif (message.sender != call.agent_id or call.action is None or message.content != call.action.content):
                raise ValueError("Message identity and content must match its source action")
            elif message.kind == "delegate":
                if not isinstance(call.action, DelegateAction) or message.recipient != call.action.recipient:
                    raise ValueError("Delegate messages must match their action recipient")
            elif (not isinstance(call.action, ReplyAction) or
                  message.recipient != (known[call.parent_call_id].agent_id if call.parent_call_id is not None else None)):
                raise ValueError("Replies must address their direct caller")
            message_ids.add(message.message_id)
        return self

    def result(self) -> TurnResult:
        return TurnResult.model_validate(self.model_dump(exclude={"user_message", "calls", "messages", "content_requirements", "delivery_checks"}))


class SessionStore(Protocol):
    """Mutations are atomic; begin_turn must reject an already active session.

    Backends must not expose mutable records. The terminal transition is the
    completion point; cancellation must not leave partially applied mutations.
    """

    async def create_session(self, session: Session) -> None: ...
    async def get_session(self, session_id: str) -> Session: ...
    async def close_session(self, session_id: str) -> None: ...
    async def reopen_session(self, session_id: str) -> Session: ...
    async def list_sessions(self) -> tuple[Session, ...]: ...
    async def begin_turn(self, turn: Turn) -> None: ...
    async def finish_turn(self, turn: Turn) -> None: ...
    async def get_turn(self, turn_id: str) -> Turn: ...
    async def list_turns(self, session_id: str) -> tuple[Turn, ...]: ...


class InMemorySessionStore:
    def __init__(self):
        self._sessions: dict[str, Session] = {}
        self._turns: dict[str, Turn] = {}
        self._order: dict[str, list[str]] = {}
        self._active: dict[str, str] = {}

    async def create_session(self, session: Session) -> None:
        if session.session_id in self._sessions:
            raise SessionStoreError("duplicate_session_id")
        self._sessions[session.session_id] = session
        self._order[session.session_id] = []

    async def get_session(self, session_id: str) -> Session:
        if session_id not in self._sessions:
            raise SessionStoreError("session_not_found")
        return self._sessions[session_id]

    async def close_session(self, session_id: str) -> None:
        session = await self.get_session(session_id)
        if session_id in self._active:
            raise SessionBusyError
        self._sessions[session_id] = session.model_copy(update={"closed": True})

    async def reopen_session(self, session_id: str) -> Session:
        session = await self.get_session(session_id)
        if session_id in self._active:
            raise SessionBusyError
        session = session.model_copy(update={"closed": False})
        self._sessions[session_id] = session
        return session

    async def list_sessions(self) -> tuple[Session, ...]:
        return tuple(self._sessions.values())

    async def begin_turn(self, turn: Turn) -> None:
        session = await self.get_session(turn.session_id)
        if session.closed:
            raise SessionStoreError("session_closed")
        if turn.session_id in self._active:
            raise SessionBusyError
        if turn.turn_id in self._turns:
            raise SessionStoreError("duplicate_turn_id")
        if turn.status != "running":
            raise SessionStoreError("invalid_turn_state")
        self._turns[turn.turn_id] = turn
        self._order[turn.session_id].append(turn.turn_id)
        self._active[turn.session_id] = turn.turn_id

    async def finish_turn(self, turn: Turn) -> None:
        previous = await self.get_turn(turn.turn_id)
        if previous.status != "running":
            raise SessionStoreError("turn_already_finished")
        if (turn.status == "running" or turn.session_id != previous.session_id or
                turn.user_message != previous.user_message or turn.started_at != previous.started_at or
                turn.content_requirements != previous.content_requirements or
                self._active.get(turn.session_id) != turn.turn_id):
            raise SessionStoreError("invalid_turn_transition")
        try:
            validate_delivery_audit(turn, (await self.get_session(turn.session_id)).team.delivery)
        except ValueError:
            raise SessionStoreError("invalid_delivery_audit") from None
        self._turns[turn.turn_id] = turn
        self._active.pop(turn.session_id)

    async def get_turn(self, turn_id: str) -> Turn:
        if turn_id not in self._turns:
            raise SessionStoreError("turn_not_found")
        return self._turns[turn_id]

    async def list_turns(self, session_id: str) -> tuple[Turn, ...]:
        await self.get_session(session_id)
        return tuple(self._turns[turn_id] for turn_id in self._order[session_id])
