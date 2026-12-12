"""What a node does when it is scheduled.

A node is usually an agent. It does not have to be: it may be a python function
the user wrote, or had a coding agent write offline. The two kinds differ only
here. Everywhere else in the system they are the same thing — one workspace, one
inbox, one outbox, one session, one stream of events — which is what lets a
graph mix them and lets the runner schedule them without asking what they are.

Calling a tool is not one of the kinds. It is what an agent does inside its own
turn, so it belongs to the agent loop rather than to the graph: a node that
existed only to make one call would be a second, weaker way to reach the same
tools, with a graph edge in place of a decision.

**Both run inside the sandbox.** A function node's code is as steerable by a
model as an agent's next tool call, since a model may well have written it, so
it belongs on the same side of the boundary as everything else the model
influences (architecture §1). The runner starts a sandbox and asks for a turn;
what happens in there is this module's business and nobody else's.

**Both emit the same events.** ``ToolCallEvent``, ``ToolResultEvent`` and
``TurnDone`` are what the client renders and what a transcript records, so a
function node's run reads the same way an agent's does and the same rendering
code serves both.
"""

from __future__ import annotations

import importlib.util
import json
import traceback
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from ..config import context_mode
from ..graph.envelope import TEXT, Envelope
from ..graph.layout import PUBLISHED_CURRENT, published_at
from ..graph.mailbox import Mailbox
from ..graph.media import Attachment, media_ref
from ..graph.spec import NodeKind, NodeSpec
from .agent import Agent, AgentEvent, ToolCallEvent, ToolResultEvent, TurnDone
from .types import Message
from .errors import GraphError
from .providers import Usage
from .workspace_path import WorkspacePath

# How much of one input to put in front of an agent before it has read the file
# itself. Enough to know what arrived and decide what to do with it; the whole of
# it is in the workspace, which is what Read is for. A node without Read is given
# every input whole instead, since it has no way to open the file.
_PREVIEW = 2000


def _event_id() -> str:
    return uuid.uuid4().hex[:12]


class Node(ABC):
    """One node, ready to run in the workspace it was built from."""

    def __init__(self, spec: NodeSpec, mailbox: Mailbox):
        self.spec = spec
        self.mailbox = mailbox

    @abstractmethod
    def run(self, rid: int, prompt: str) -> Iterator[AgentEvent]:
        """Do this node's work, streaming events as it goes."""
        raise NotImplementedError

    # What a session status reports. Answered by the node because the answer
    # differs by kind: only an agent node has a conversation or a model.

    def tool_names(self) -> List[str]:
        return []

    def history_length(self) -> int:
        return 0

    def clear_history(self) -> None:
        return None

    def history(self) -> List[dict]:
        """What this node has said so far, in a form that survives a restart.

        A workflow normally retains a node's runtime between turns, but this
        is written after every turn so the conversation survives a restart.
        """
        return []

    def restore_history(self, messages: List[dict]) -> None:
        return None

    def apply_config(self, cfg) -> None:
        return None

    # -- shared helpers ----------------------------------------------------

    def inputs(self) -> Dict[str, List[Envelope]]:
        return self.mailbox.inbox_all(self.spec.input_names())



class AgentNode(Node):
    """A node whose work is done by the agent loop.

    The node's prompt is its system prompt and says what it is for. What it is
    working on *this run* is a different question with a different answer every
    time, so the inbox is described in the turn instead — which also keeps the
    system prompt exactly the text the user authored.
    """

    def __init__(self, spec: NodeSpec, mailbox: Mailbox, agent: Agent):
        super().__init__(spec, mailbox)
        self.agent = agent

    def run(self, rid: int, prompt: str) -> Iterator[AgentEvent]:
        yield from self.agent.run(rid, self._turn(prompt))

    def _turn(self, prompt: str) -> str:
        parts = []
        briefing = self._briefing()
        if briefing:
            parts.append(briefing)
        if prompt.strip():
            parts.append(prompt.strip())
        published = _published_note()
        if published:
            parts.append(published)
        return "\n\n".join(parts)

    def _briefing(self) -> str:
        """What arrived and where its complete content is available.

        A message from outside the workflow is said to be from outside it. Only
        an interactive node ever gets one, and it is the difference between
        something asked of the whole workflow and a work item from another
        agent — the same words call for a different answer depending on which
        they are.
        """
        outward_in = {p.name for p in self.spec.open_inputs()}
        waiting = self.inputs()
        received = [(port, envelope) for port, envelopes in waiting.items() for envelope in envelopes]
        can_read = "ReadFiles" in self.tool_names()
        if len(received) == 1:
            port, envelope = received[0]
            text = self.mailbox.text_of(envelope, port)
            if port in outward_in and (len(text) <= _PREVIEW or not can_read):
                return text + _images_note(envelope)

        lines = ["# Inputs"]
        for port, envelope in received:
            text = self.mailbox.text_of(envelope, port)
            cut = can_read and len(text) > _PREVIEW
            lines.extend(
                [
                    f"\n## {port} — from {envelope.node}:{envelope.port}",
                    text[:_PREVIEW] if cut else text,
                ]
            )
            if cut:
                lines.append(
                    f"\nThe complete message is available through the ReadFiles tool at "
                    f"inbox/{port}/{envelope.basename()}.json."
                )
            note = _images_note(envelope)
            if note:
                lines.append(note)
        return "\n".join(lines) if received else ""

    # -- what a session reports --------------------------------------------

    def tool_names(self) -> List[str]:
        return self.agent.tool_names()

    def history_length(self) -> int:
        return len(self.agent.history)

    def clear_history(self) -> None:
        self.agent.history.clear()

    def history(self) -> List[dict]:
        return [message.to_wire() for message in self.agent.history]

    def restore_history(self, messages: List[dict]) -> None:
        """Put a conversation back in front of the agent before it runs.

        Whatever cannot be read back is dropped rather than failing the turn.
        A node that has lost part of its history can still work on what is in
        its inbox, and refusing to start would turn a lossy record into a
        conversation that cannot continue at all.
        """
        history = []
        for message in messages or []:
            try:
                history.append(Message.from_wire(message))
            except (KeyError, TypeError, ValueError):
                continue
        self.agent.history = history

    def apply_config(self, cfg) -> None:
        self.agent.model = cfg.model
        self.agent.permissions = cfg.permissions
        self.agent.max_tokens = cfg.max_tokens
        self.agent.thinking_budget = cfg.thinking_budget
        self.agent.thinking_level = cfg.thinking_level
        self.agent.model_capabilities = cfg.model_capabilities
        self.agent.temperature = cfg.temperature
        self.agent.max_iterations = cfg.max_iterations
        self.agent.allowed_tools = cfg.allowed_tools
        self.agent.disallowed_tools = cfg.disallowed_tools
        self.agent.context_management = context_mode(cfg.context_management)
        self.agent.max_history_messages = cfg.max_history_messages
        self.agent.max_history_chars = cfg.max_history_chars
        self.agent.context_overflow_retries = cfg.context_overflow_retries


class FunctionNode(Node):
    """A node whose work is a python function in its own workspace.

    ``entrypoint`` is ``<path>:<callable>``, and the path is resolved through
    ``WorkspacePath`` like any other — a function node runs code from the
    workspace it was given and cannot load any from outside it.

    The contract is deliberately plain data in both directions, so code written
    for one of these imports nothing from this project:

        def run(inputs: dict[str, list[dict]]) -> dict[str, Any] | Any

    Each input item is ``{"node", "port", "id", "content_type", "text"}``. The
    return value maps output port names to values; a node with exactly one
    output port may return that value on its own. Anything that is not a string
    is written as JSON.
    """

    def run(self, rid: int, prompt: str) -> Iterator[AgentEvent]:
        call_id = _event_id()
        payload = self._payload()
        yield ToolCallEvent(
            id=call_id,
            name=self.spec.entrypoint,
            input={port: len(items) for port, items in payload.items()},
        )

        try:
            result = self._call(payload)
        except GraphError as e:
            yield ToolResultEvent(id=call_id, name=self.spec.entrypoint, output=str(e), is_error=True)
            raise

        produced = self._emit(result)
        yield ToolResultEvent(
            id=call_id,
            name=self.spec.entrypoint,
            output="emitted " + ", ".join(f"{p}×{n}" for p, n in produced.items())
            if produced
            else "produced nothing",
            is_error=False,
        )
        yield TurnDone(stop_reason="end_turn", usage=Usage())

    def _payload(self) -> Dict[str, List[dict]]:
        payload = {}
        for port, envelopes in self.inputs().items():
            payload[port] = [
                {
                    "id": envelope.id,
                    "node": envelope.node,
                    "port": envelope.port,
                    "content_type": envelope.content_type,
                    "text": self.mailbox.text_of(envelope, port),
                }
                for envelope in envelopes
            ]
        return payload

    def _call(self, payload: Dict[str, List[dict]]) -> Any:
        raw_path, _, attribute = self.spec.entrypoint.partition(":")
        if not raw_path or not attribute:
            raise GraphError(
                f"node '{self.spec.name}': entrypoint '{self.spec.entrypoint}' must be "
                "'<path in the workspace>:<callable>'", code="runtime.nodes.node_entrypoint_must_path"
            )

        path = WorkspacePath.check(raw_path)
        if not path.is_file():
            raise GraphError(
                f"node '{self.spec.name}': there is no file at {raw_path} in its workspace", code="runtime.nodes.node_no_file_workspace"
            )

        module = _load_module(path, f"semagentic_node_{self.spec.name}")
        function = getattr(module, attribute, None)
        if not callable(function):
            raise GraphError(
                f"node '{self.spec.name}': {raw_path} has no callable named '{attribute}'", code="runtime.nodes.node_no_callable_named"
            )

        # The one line in this module that runs code this project did not write,
        # so it is the one place that catches everything: the node's function
        # can raise anything at all, and its failing is this node failing rather
        # than the runtime being in a state nobody reasoned about. Nothing of
        # ours is inside the try, which is what keeps the breadth from
        # swallowing one of our own bugs.
        try:
            return function(payload)
        except Exception as e:
            detail = "".join(traceback.format_exception_only(type(e), e)).strip()
            raise GraphError(f"node '{self.spec.name}' raised in {self.spec.entrypoint}: {detail}", code="runtime.nodes.node_raised")

    def _emit(self, result: Any) -> Dict[str, int]:
        ports = self.spec.output_names()
        if result is None:
            return {}

        if not isinstance(result, dict):
            if len(ports) != 1:
                raise GraphError(
                    f"node '{self.spec.name}' declares {len(ports)} output ports, so its "
                    "function must return a dict keyed by port name", code="runtime.nodes.node_declares_output_ports"
                )
            result = {ports[0]: result}

        produced: Dict[str, int] = {}
        for port, value in result.items():
            if port not in ports:
                raise GraphError(
                    f"node '{self.spec.name}' returned output for '{port}', which is not one "
                    f"of its output ports ({', '.join(ports) or 'none'})", code="runtime.nodes.node_returned_output_not"
                )
            for item in value if isinstance(value, list) else [value]:
                text, content_type = _as_text(item)
                self.mailbox.emit(port, text, content_type)
                produced[port] = produced.get(port, 0) + 1
        return produced


def build_node(spec: NodeSpec, mailbox: Mailbox, agent: Optional[Agent] = None) -> Node:
    """The node this spec describes.

    ``agent`` is required for an agent node and unused by a function node, which
    is what keeps a function node from building a provider — it has no model to
    call and should not be able to reach one by accident.
    """
    if spec.kind is NodeKind.AGENT:
        if agent is None:
            raise GraphError(f"node '{spec.name}' is an agent node but was built without an agent", code="runtime.nodes.node_agent_node_built")
        return AgentNode(spec, mailbox, agent)
    return FunctionNode(spec, mailbox)


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise GraphError(f"could not load {path} as a python module", code="runtime.nodes.could_not_load_python")
    module = importlib.util.module_from_spec(spec)
    # Running a module body is running the node's own code, for the same reason
    # and with the same one-foreign-call-in-the-try shape as ``_call`` above.
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        detail = "".join(traceback.format_exception_only(type(e), e)).strip()
        raise GraphError(f"could not import {path}: {detail}", code="runtime.nodes.could_not_import")
    return module


def _as_text(value: Any) -> tuple:
    if isinstance(value, str):
        return value, TEXT
    try:
        return json.dumps(value, indent=2, sort_keys=True, default=str), "application/json"
    except (TypeError, ValueError) as e:
        raise GraphError(f"a node returned a value that cannot be written as JSON: {e}", code="runtime.nodes.node_returned_value_cannot")


def _published_note() -> str:
    """When each published folder this node reads was last published, for a turn to carry.

    Read at every turn, because a folder is published again while the node's
    sandbox runs. Said whatever the turn is about, so the node can tell whether
    what it read earlier is still the latest.
    """
    if not WorkspacePath.published:
        return ""
    lines = ["# Published files"]
    for task, folder in sorted(WorkspacePath.published.items()):
        when = published_at(folder)
        shown = f"{folder}/{PUBLISHED_CURRENT}/"
        if when is None:
            lines.append(f"- {shown}: `{task}` has published nothing yet")
        else:
            lines.append(f"- {shown}: published by `{task}` at {when.isoformat(timespec='minutes')}")
    return "\n".join(lines)


def _images_note(envelope: Envelope) -> str:
    """What a node is told about the images a message carries: their references, not their pixels."""
    images = [a for a in (Attachment.from_dict(m) for m in envelope.media) if a is not None]
    if not images:
        return ""
    lines = ["", "Images with this message, which you are not shown:"]
    for image in images:
        described = f', "{image.alt}"' if image.alt else ""
        lines.append(f"- {media_ref(image.id)} ({image.content_type}, {image.size} bytes{described})")
    lines.append("To send one on, list its reference in Emit's attachments and refer to it in the message "
                 "as ![a short description](the reference).")
    return "\n".join(lines)
