"""Interactive input and SIGINT handling; all conversation work stays in Runtime."""

import asyncio
from queue import Queue
import signal
import threading

from agent_harness.conversation import DefinitionError
from agent_harness.errors import AINotConfigured
from agent_harness.cli.rendering import CLIError, safe_error


_INTERRUPT = object()
_INPUT_ERROR = object()


class LineReader:
    """One daemon reads on demand; no executor shutdown waits on blocked stdin.

    Only terminal input uses this thread. Runtime, SQLite and model clients remain
    on the event-loop thread. A pending read survives an idle Ctrl-C.
    """
    def __init__(self, stream):
        self._loop = asyncio.get_running_loop()
        self._stream = stream
        self._requests = Queue()
        self._responses = asyncio.Queue()
        self._pending = False
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._read, daemon=True, name="agent-harness-stdin")
        self._thread.start()

    def _deliver(self, value):
        if not self._closed.is_set():
            self._pending = False
            self._responses.put_nowait(value)

    def _read(self):
        while self._requests.get() is not None and not self._closed.is_set():
            try:
                value = self._stream.readline()
            except Exception:
                value = _INPUT_ERROR
            try:
                self._loop.call_soon_threadsafe(self._deliver, value)
            except RuntimeError:
                return

    async def readline(self):
        if not self._pending and self._responses.empty():
            self._pending = True
            self._requests.put(True)
        return await self._responses.get()

    def interrupt(self):
        self._responses.put_nowait(_INTERRUPT)

    def close(self):
        self._closed.set()
        self._requests.put(None)
        if not self._pending:
            self._thread.join(timeout=0.1)


async def chat(runtime, session, *, stdin, renderer, new_session):
    current_turn = None
    loop = asyncio.get_running_loop()
    previous_handler = None
    saved = await runtime.store.list_turns(session.session_id)
    pending_message = saved[-1].user_message if saved and saved[-1].status != "completed" else None
    pending_requirements = saved[-1].content_requirements if pending_message is not None else ()
    reader = LineReader(stdin)

    def recovery_hint():
        renderer.progress("The previous request did not finish. Use /retry, or restate the full request and its conditions (optionally with /replace); /new starts over.")

    def interrupt():
        if current_turn is not None and not current_turn.done():
            current_turn.cancel()
        else:
            reader.interrupt()

    try:
        if threading.current_thread() is threading.main_thread():
            previous_handler = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, lambda *_: loop.call_soon_threadsafe(interrupt))
        renderer.progress(f"Session: {session.session_id}. /help for commands.")
        if pending_message is not None:
            recovery_hint()
        while True:
            renderer.progress("You> ", end="")
            line = await reader.readline()
            if line is _INTERRUPT:
                renderer.progress("Input cancelled; continue typing.")
                continue
            if line is _INPUT_ERROR:
                raise CLIError("input_error", "Terminal input could not be read.", 5)
            if line == "":
                return 0
            message = line.rstrip("\r\n")
            requirements = ()
            if not message.strip():
                continue
            if message.strip() == "/retry":
                if pending_message is None:
                    renderer.progress("There is no unfinished request to retry.")
                    continue
                message = pending_message
                requirements = pending_requirements
            elif message.startswith("/replace "):
                message = message[len("/replace "):].strip()
                if not message:
                    recovery_hint()
                    continue
            elif message.startswith("/"):
                command = message.strip()
                if command == "/exit":
                    return 0
                if command == "/help":
                    renderer.progress("/help /agents /history /status /retry /replace FULL_REQUEST /new /exit; Ctrl-C cancels the current turn.")
                elif command == "/agents":
                    for agent in session.team.agents:
                        renderer.progress(f"{agent.id}: {agent.description}; recipients={','.join(agent.allowed_recipients) or '(none)'}")
                elif command == "/status":
                    turns = await runtime.store.list_turns(session.session_id)
                    last = turns[-1] if turns else None
                    renderer.progress(f"Session: {session.session_id}; turns={len(turns)}; "
                                      f"last={last.status if last else '(none)'}; "
                                      f"model_calls={last.model_calls if last else 0}")
                elif command == "/history":
                    for turn in await runtime.store.list_turns(session.session_id):
                        if turn.status == "completed":
                            renderer.text(f"User: {turn.user_message}\nAssistant: {turn.reply}")
                elif command == "/new":
                    try:
                        replacement = await new_session(session)
                    except (DefinitionError, AINotConfigured) as error:
                        renderer.failure("chat", safe_error(error))
                        continue
                    session = replacement
                    pending_message = None
                    pending_requirements = ()
                    renderer.progress(f"Session: {session.session_id}. New conversation.")
                else:
                    renderer.progress("Unknown chat command. Use /help.")
                continue
            elif pending_message is not None:
                renderer.progress("Starting a new request. Conditions from the unfinished request are not in the saved conversation; include them in this request if needed.")
            renderer.progress("Working...")
            current_turn = asyncio.create_task(runtime.respond(session.session_id, message, content_checks=requirements))
            try:
                result = await asyncio.shield(current_turn)
            except asyncio.CancelledError:
                if not current_turn.cancelled():
                    current_turn.cancel()
                    await asyncio.gather(current_turn, return_exceptions=True)
                    raise
                pending_message = message
                pending_requirements = requirements
                renderer.progress("Turn cancelled.")
                recovery_hint()
                continue
            finally:
                current_turn = None
            renderer.progress(f"Turn: {result.turn_id}; status={result.status}; model_calls={result.model_calls}")
            if result.status == "completed":
                pending_message = None
                pending_requirements = ()
                renderer.text(result.reply)
            else:
                pending_message = message
                pending_requirements = requirements
                renderer.failure("chat", CLIError(result.error_code, result.error_message, 5, result=result))
                recovery_hint()
    finally:
        if previous_handler is not None:
            signal.signal(signal.SIGINT, previous_handler)
        reader.close()
