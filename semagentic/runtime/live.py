"""A voice call: the node's session with its voice model, held by its runtime.

The ``call`` verb runs one of these from the moment a call starts until it
ends. The runtime is then doing something a typed turn never does, which is why
this is a path of its own rather than a mode of the agent loop:

* **Stdin stays busy.** Audio arrives for the whole call, so this reads stdin
  itself.
* **The voice model decides when a turn happens.** A *turn* here is what it is
  everywhere else, one round of the node's work. It ends when the model has finished
  speaking or the user interrupted, and this says so with ``call_turn_done``, which
  is when the supervisor collects what the node emitted. An Emit made with no speech
  under way is a turn of its own, because nothing else would end one.
* **The model has the node's tools on a call**, except any that would stop to ask a
  person. Stdin carries the call's audio, and an approval reads
  stdin for its one answer. So those are neither offered nor run.
* **A tool never holds up the call.** Reading the model is what keeps its audio moving,
  so any tool but Emit runs on a thread of its own, one at a time in the order asked.
  Emit stays on the reading thread: it only writes a file, and a request for a worker
  should not wait behind a slow tool.
* **Work can also go to a node connected to this one, as a message.** If the author has
  wired an edge back, the answer is one more message arriving on this node's input
  port, as it is for a typed interactive node. Nothing here pairs the two.

Nothing here knows which voice model it is talking to. That is the adapter's
(:mod:`.live_providers`), which writes this class's intentions in its API's messages
and reads its API's messages back as events.

The call never goes through ``Agent.run``. It uses the agent's history and
``Agent._dispatch``, which is where a node's grants are enforced.

What ends a call that the supervisor did not end (the model going away for good, or
the page no longer sending audio) is reported with ``call_over``. The supervisor
answers with ``call_end``, which is what stops the read of stdin. It has to be
that way round: this process cannot interrupt its own read, and a read left
running would take the next frame meant for the main loop.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from ..graph.layout import write_history
from ..graph.spec import EMIT_TOOL, MEMORY_UPDATE_PROFILE_TOOL, NodeSpec
from ..logger import log_message
from .agent import Agent, Notice, ToolResultEvent, ToolCallEvent
from .errors import EigenError, FatalError, ProviderError, error_code
from .server import RuntimeServer, build_system_prompt, serialize_agent_event
from .live_providers import (
    Audio,
    Failed,
    Heard,
    Interrupted,
    LiveEvent,
    MoveConnection,
    Ready,
    Said,
    ToolCall,
    TurnComplete,
    WorkFailed,
    live_provider_class,
)
from .types import Message, ToolDef, ToolUse

_SUPERVISOR = "super"
_AGENT = "agent"

# What :meth:`LiveCall.run` returns when the runtime was told to stop during the call.
SHUT_DOWN = "shutdown"

# The page sends audio for as long as the call is open, silence included, so this
# long without any means the page has gone. A call left open would go on being billed.
NO_AUDIO_SECONDS = 30.0

# How many times in a row to try opening a new connection to the voice model.
_RECONNECT_ATTEMPTS = 3

# How long an identical Emit counts as the same one. A voice model may repeat a call,
# and the second copy would send a worker the same job again.
_DUPLICATE_SECONDS = 10.0

# How often to look for a turn that has gone quiet, for a model that does not mark its turns.
_WATCH_SECONDS = 0.25

# What a model is told when it calls a tool that would stop to ask a person.
_NEEDS_APPROVAL = (
    "This tool needs a person's approval, which cannot be asked for on a voice call. "
    "To use it, set Tool's permission to Auto."
)

# WebSocket close codes that say the request itself was refused, such as a bad
# key. A new connection would meet the same answer.
_NOT_RETRIED = {1003, 1007, 1008}


def _where(port, open_outputs: set) -> str:
    if port.name in open_outputs:
        return (
            "shows text on the user's screen. It is not read aloud, and nobody replies to it. "
            "Use it for text the user needs to see, such as a link. Do not use it to ask for anything"
        )
    if port.returns:
        names = ", ".join(f"`{name}`" for name in port.returns)
        return f"to another node, whose reply arrives later as a text message on {names}"
    return "to another node, which sends no reply to you"


def _emit_description(spec: NodeSpec) -> str:
    ports = ", ".join(port.name for port in spec.outputs)
    return f"Send a message on one of this node's output ports. Ports: {ports}. The call carries on after you use this."


def _call_instructions(spec: NodeSpec, has_tools: bool = False) -> str:
    """How a call works, as the model sees it: what it hears, what it says, and what it can do."""
    lines = [
        "# Voice call",
        "",
        "You are on a live voice call with the user. The user hears what you say, and you hear them.",
        "Text messages may also arrive during the call. Say what matters in them out loud.",
    ]
    open_outputs = {port.name for port in spec.open_outputs()}
    if spec.outputs:
        lines.extend([
            "",
            f"To send a message, call {EMIT_TOOL}. Its output ports are:",
        ])
        lines.extend(f"- `{port.name}`: {_where(port, open_outputs)}" for port in spec.outputs)
    lines.append("")
    if has_tools:
        lines.append(
            "Your tools run while you keep talking, and a tool's result arrives when it finishes. "
            "Tell the user you have started, and keep talking with them."
        )
    if any(port.name not in open_outputs for port in spec.outputs):
        lines.extend([
            "Send anything you cannot do with your tools to another node.",
            "A message to another node takes time. Tell the user you have sent it, and keep talking with them.",
        ])
    elif has_tools:
        lines.append("If your tools cannot do something, say so.")
    else:
        lines.append(
            "You cannot look anything up or do other work on this call. If you cannot answer from what you "
            "know, say so. Do not say you are checking or waiting for anything."
        )
    return "\n".join(lines)


def _arrived_text(params: dict) -> str:
    """A message that arrived during the call, as the model is given it."""
    text = str(params.get("text") or "")
    port = str(params.get("port") or "")
    if not port:
        return f"The user typed this during the call:\n\n{text}"
    return f"A message arrived on input port `{port}` from {params.get('from') or 'another node'}:\n\n{text}"


class LiveCall:
    """One call, from the first frame to the last."""

    def __init__(
        self,
        rid: int,
        runtime: RuntimeServer,
        reader,
        send: Callable[[dict], None],
        open_channel: Callable[[int, str], object],
    ):
        self.rid = rid
        self.runtime = runtime
        self.reader = reader
        self._write_frame = send
        self._send_lock = threading.Lock()
        # Set once the verb is about to answer. A tool left running on its own
        # thread may finish after that, and the supervisor would then read what
        # it sends as the answer to its next request.
        self._closed = False
        self.open_channel = open_channel
        self.spec: NodeSpec = runtime.spec
        self.agent: Agent = runtime.node.agent
        provider = live_provider_class(self.spec.voice_model)
        if provider is None:
            raise ProviderError(f"task '{self.spec.name}' is not on a voice model", code="runtime.live.unknown_model")
        self.provider = provider(self.spec.voice_model, self.spec.voice)

        self._channel = None
        self._memory = ""
        # Audio is sent only once the model is ready for it. It is dropped until
        # then: nobody wants to hear what they said a moment ago, late.
        self._ready = threading.Event()
        self._over = threading.Event()
        self._reconnect_now = False
        self._attempts = 0
        self._failure: Optional[EigenError] = None
        self._last_audio = time.monotonic()

        # What this turn has been so far.
        self._turn_lock = threading.Lock()
        # Held while a turn is written down, which more than one thread may end.
        self._ending_lock = threading.Lock()
        self._last_spoken = time.monotonic()
        self._speech = ""
        self._arrived: List[str] = []
        self._said = ""
        self._generating = False
        self._emitted = False

        # When each Emit was last made, by what it said.
        self._sent: Dict[str, float] = {}
        # The calls to any other tool, waiting their turn.
        self._tools: "queue.Queue[Optional[ToolUse]]" = queue.Queue()

    # -- the call ----------------------------------------------------------

    def run(self) -> str:
        """Hold the call until it ends. Returns :data:`SHUT_DOWN`, or ``""``."""
        threads = [
            threading.Thread(target=self._watch_audio, name="live-watch", daemon=True),
            threading.Thread(target=self._run_tools, name="live-tools", daemon=True),
        ]
        try:
            # Redialling reuses a runtime. A reconnect within this call keeps
            # the same prompt and the profile revision the model saw.
            self._memory = self.runtime.memory_context(self.rid)
            self._channel = self.open_channel(self.rid, self.provider.name)
            self._send_opening()
            threads.append(threading.Thread(target=self._read_model, name="live-read", daemon=True))
            for thread in threads:
                thread.start()
            outcome = self._read_supervisor()
        finally:
            self._over.set()
            self._tools.put(None)
            channel = self._channel
            if channel is not None:
                self._to_model(self.provider.closing())
                channel.close()
            for thread in threads:
                if thread.is_alive():
                    thread.join(timeout=2.0)
            self._end_turn()
            with self._send_lock:
                self._closed = True
        if self._failure is not None and outcome != SHUT_DOWN:
            raise self._failure
        return outcome

    def _finish(self, failure: Optional[EigenError] = None) -> None:
        """Say the call is over, once. The supervisor's ``call_end`` is what stops it."""
        if self._over.is_set():
            return
        self._over.set()
        self._failure = failure
        self._event({"type": "call_over"})

    def send(self, frame: dict) -> None:
        with self._send_lock:
            if not self._closed:
                self._write_frame(frame)

    def _event(self, event: dict) -> None:
        self.send({"rid": self.rid, "type": "event", "event": event})

    # -- the supervisor ----------------------------------------------------

    def _read_supervisor(self) -> str:
        while True:
            raw = self.reader.readline()
            if not raw:
                return ""
            try:
                frame = json.loads(raw)
            except json.JSONDecodeError:
                continue
            log_message(_SUPERVISOR, _AGENT, frame, "receive")
            method = frame.get("method")
            params = frame.get("params") or {}
            if method == "call_audio":
                self._last_audio = time.monotonic()
                if self._ready.is_set():
                    self._to_model(self.provider.audio(params.get("data")))
            elif method == "call_input":
                self._arrive(params)
            elif method == "call_end":
                return ""
            elif method == "shutdown":
                return SHUT_DOWN

    def _arrive(self, params: dict) -> None:
        text = _arrived_text(params)
        with self._turn_lock:
            self._arrived.append(text)
        self._to_model(self.provider.text(text))

    def _to_model(self, message) -> None:
        """Send what an adapter wrote: one message, or several."""
        channel = self._channel
        if channel is None:
            return
        try:
            for one in message if isinstance(message, list) else [message]:
                channel.send(json.dumps(one, ensure_ascii=True))
        except EigenError:
            # The read of the model notices the same connection ending, and decides
            # what comes next.
            pass

    # -- the voice model ---------------------------------------------------

    def _offered(self) -> List[ToolDef]:
        """The tools the model is told of, which leaves out any that cannot run with nobody there to ask."""
        return [tool for tool in self.agent._tool_defs() if self.agent.can_run_unattended(tool.name, {})]

    def _send_opening(self) -> None:
        tools = [
            ToolDef(tool.name, _emit_description(self.spec), tool.input_schema) if tool.name == EMIT_TOOL else tool
            for tool in self._offered()
        ]
        for message in self.provider.opening(self._system(), tools, self.agent.history):
            self._to_model(message)

    def _system(self) -> str:
        names = [tool.name for tool in self._offered()]
        has_tools = any(name != EMIT_TOOL for name in names)
        # Where its files are is of use only to a model with a tool that can open them.
        cfg = self.runtime.cfg
        files = {"published_dirs": cfg.published_dirs, "publish_dir": cfg.publish_dir} if has_tools else {}
        parts = [
            build_system_prompt(self.spec.prompt, names, memory=self._memory, **files),
            _call_instructions(self.spec, has_tools),
        ]
        if self._memory:
            parts.append(
                "Use the caller's saved preferences when talking to them. If they introduce themselves "
                "or tell you what to call them, treat that as a preferred name. When the memory instructions "
                f"permit it, use {MEMORY_UPDATE_PROFILE_TOOL} right away, preserving the rest of the profile. "
                "Clarify an uncertain name first. Only say something was saved after the tool succeeds."
            )
        if self.spec.voice.prompt.strip():
            parts.append(self.spec.voice.prompt.strip())
        return "\n\n---\n\n".join(parts)

    def _read_model(self) -> None:
        declared = False
        try:
            while not self._over.is_set():
                ended_with = self._read_connection(self._channel)
                if self._over.is_set():
                    break
                if not self._reconnect(ended_with):
                    break
            declared = True
        except EigenError as e:
            declared = True
            self._finish(e)
        finally:
            if not declared:
                self._finish_unknown()

    def _finish_unknown(self) -> None:
        """End the call over an error nobody declared, which goes on to end its thread.

        Unrecoverable, as an unknown error is in the rest of this process: the verb
        raises this on the main thread, whose handler takes the runtime down.
        """
        self._finish(FatalError("the voice call failed unexpectedly", code="runtime.live.unexpected"))

    def _read_connection(self, channel) -> dict:
        """Read one connection until it ends or must be replaced. Returns how it closed."""
        self._reconnect_now = False
        while True:
            text = channel.receive()
            if text is None:
                return {}
            try:
                message = json.loads(text)
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict):
                continue
            if "liveClosed" in message:
                return message["liveClosed"] or {}
            try:
                events = self.provider.read(message)
            except (AttributeError, TypeError):
                # A shape the API does not document. One message going unread is
                # not worth ending the call over.
                continue
            for event in events:
                self._apply(event)
            if self._reconnect_now:
                return {}

    def _reconnect(self, ended_with: dict) -> bool:
        """Carry the call on over a new connection. False if the call has ended."""
        self._ready.clear()
        label = self.provider.label
        reason = str(ended_with.get("reason") or "")
        if ended_with.get("error"):
            ended = ProviderError(str(ended_with["error"]), code=str(ended_with.get("code") or "runtime.live.connection_ended"))
        elif reason:
            # The model's own account: a key it refuses, or a model it does not have.
            ended = ProviderError(f"{label} closed the connection: {reason}", code="runtime.live.provider_closed")
        else:
            ended = ProviderError(f"the connection to {label} ended and could not be resumed", code="runtime.live.connection_ended")
        if not self.provider.can_resume() or ended_with.get("status") in _NOT_RETRIED:
            self._finish(ended)
            return False
        while self._attempts < _RECONNECT_ATTEMPTS:
            self._attempts += 1
            try:
                channel = self.open_channel(self.rid, self.provider.name)
            except EigenError as e:
                if self._attempts >= _RECONNECT_ATTEMPTS:
                    self._finish(ProviderError(f"could not reconnect to {label}: {e}", code=error_code(e)))
                    return False
                time.sleep(self._attempts)
                continue
            old, self._channel = self._channel, channel
            old.close()
            self._send_opening()
            return True
        self._finish(ProviderError(f"the connection to {label} kept ending", code="runtime.live.connection_kept_ending"))
        return False

    def _apply(self, event: LiveEvent) -> None:
        if isinstance(event, Ready):
            self._attempts = 0
            for message in self.provider.once_ready():
                self._to_model(message)
            self._ready.set()
        elif isinstance(event, Heard):
            with self._turn_lock:
                self._speech += event.text
                self._last_spoken = time.monotonic()
        elif isinstance(event, Said):
            with self._turn_lock:
                self._said += event.text
                self._generating = True
                self._last_spoken = time.monotonic()
        elif isinstance(event, Audio):
            # This does not move _last_spoken. Audio can arrive with nobody talking,
            # so only a transcript says that someone is.
            with self._turn_lock:
                self._generating = True
            self.send({"rid": self.rid, "type": "call_audio", "data": event.data, "unlogged": True})
        elif isinstance(event, Interrupted):
            # What the page has queued to play is what the user just talked over.
            self.send({"rid": self.rid, "type": "call_audio", "clear": True, "unlogged": True})
            self._end_turn(interrupted=True)
        elif isinstance(event, TurnComplete):
            self._end_turn()
        elif isinstance(event, ToolCall):
            self._call_tool(ToolUse(id=event.id, name=event.name, input=event.input))
        elif isinstance(event, WorkFailed):
            self._event(serialize_agent_event(Notice(f"{self.provider.label} could not use this task's tools: {event.reason}")))
            self._to_model(self.provider.text(f"That could not be done: {event.reason}. Tell the user."))
        elif isinstance(event, Failed):
            self._finish(ProviderError(f"{self.provider.label} ended the call: {event.reason}", code="runtime.live.provider_ended"))
        elif isinstance(event, MoveConnection):
            self._reconnect_now = True

    def _end_turn(self, *, interrupted: bool = False) -> None:
        """Remember this turn, and tell the supervisor it ended if anything came of it."""
        with self._ending_lock:
            self._write_turn(interrupted)

    def _write_turn(self, interrupted: bool) -> None:
        with self._turn_lock:
            speech, arrived, said, emitted = self._speech.strip(), self._arrived, self._said.strip(), self._emitted
            self._speech, self._arrived, self._said, self._generating, self._emitted = "", [], "", False, False
        heard = "\n\n".join(([speech] if speech else []) + arrived)
        if not (heard or said or emitted):
            return
        if heard:
            self.agent.history.append(Message.user(heard))
        if said:
            self.agent.history.append(Message.assistant(said + (" (The user cut this off.)" if interrupted else "")))
        if heard or said:
            write_history(self.runtime.cfg.working_dir, self.runtime.node.history())
        if speech:
            self._event({"type": "call_said", "role": "user", "text": speech})
        if said:
            self._event({"type": "call_said", "role": "model", "text": said, "interrupted": interrupted})
        self._event({"type": "call_turn_done"})

    # -- tools -------------------------------------------------------------

    def _call_tool(self, use: ToolUse) -> None:
        if use.name == EMIT_TOOL:
            self._emit(use)
        else:
            self._tools.put(use)

    def _run_tools(self) -> None:
        """Run each call to a tool other than Emit, until the call ends.

        An error here ends the call the way one in the read of the model does. One
        call may still be running when the call ends, and what it finds goes nowhere.
        """
        declared = False
        try:
            while True:
                use = self._tools.get()
                if use is None or self._over.is_set():
                    break
                text, is_error = self._run_tool(use)
                self._to_model(self.provider.tool_result(use.id, use.name, text, is_error, True))
            declared = True
        except EigenError as e:
            declared = True
            self._finish(e)
        finally:
            if not declared:
                self._finish_unknown()

    def _run_tool(self, use: ToolUse) -> Tuple[str, bool]:
        """Run one call and show it in the transcript. Returns its text, and whether it failed.

        Checked here as well as left out of what the model was offered, because a model
        can name a tool it was never offered. ``Agent._dispatch`` holds the node's grants.
        """
        self._event(serialize_agent_event(ToolCallEvent(id=use.id, name=use.name, input=use.input)))
        app = None
        if self.agent.asks_approval(use.name, use.input):
            text, is_error = _NEEDS_APPROVAL, True
        else:
            content, is_error = self.agent._dispatch(self.rid, use)
            text, app = content.to_text(), content.app
        self._event(serialize_agent_event(ToolResultEvent(id=use.id, name=use.name, output=text, is_error=is_error, app=app)))
        return text, is_error

    def _emit(self, use: ToolUse) -> None:
        said = json.dumps(use.input, sort_keys=True)
        now = time.monotonic()
        if now - self._sent.get(said, -_DUPLICATE_SECONDS) < _DUPLICATE_SECONDS:
            self._to_model(self.provider.tool_result(use.id, use.name, "This was already sent.", False, False))
            return
        text, is_error = self._run_tool(use)
        if not is_error:
            self._sent[said] = now
            self._after_emit()
        # A message going out is nothing to speak about. A failed one is.
        self._to_model(self.provider.tool_result(use.id, use.name, text, is_error, is_error))

    def _after_emit(self) -> None:
        with self._turn_lock:
            self._emitted = True
            speaking = self._generating
        if not speaking:
            self._end_turn()

    # -- the page ----------------------------------------------------------

    def _watch_audio(self) -> None:
        gap = self.provider.turn_gap_seconds
        while not self._over.wait(_WATCH_SECONDS if gap else 1.0):
            now = time.monotonic()
            if now - self._last_audio > NO_AUDIO_SECONDS:
                self._finish()
                return
            if gap:
                with self._turn_lock:
                    quiet = now - self._last_spoken > gap
                if quiet:
                    self._end_turn()
