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
from ..graph.mailbox import Mailbox
from ..graph.spec import NodeKind, NodeSpec
from .agent import Agent, AgentEvent, ToolCallEvent, ToolResultEvent, TurnDone
from .types import Message
from .errors import GraphError
from .providers import Usage
from .workspace_path import WorkspacePath

# How much of one input to put in front of an agent before it has read the file
# itself. Enough to know what arrived and decide what to do with it; the whole of
# it is in the workspace, which is what Read is for.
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

    def memory(self) -> List[dict]:
        """What this node has said so far, in a form that survives a restart.

        A firing is its own process with its own session, so nothing carries
        forward on its own. This is what is written down between firings and
        read back at the start of the next one.
        """
        return []

    def remember(self, messages: List[dict]) -> None:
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
        elif self.spec.can_interact:
            # Not "produce your result", which would contradict waiting: this
            # node may have asked a question and have nothing to say until it is
            # answered. What it does need is the fact that speech is an Emit —
            # a reply written as ordinary text reads like a reply and reaches
            # nobody, and nothing else in the turn would tell it so.
            outward = ", ".join("'" + p.name + "'" for p in self.spec.open_outputs())
            parts.append(
                "Do the work this node is for. Anything you want the counterpart "
                f"to see has to go through the Emit tool on {outward} — what you "
                "say in your own message does not reach them."
            )
        elif self.spec.outputs:
            parts.append(
                "Do the work this node is for, then produce your result with the Emit tool."
            )
        else:
            # A graph run hands every node an empty prompt, so this branch is
            # the whole of what a node with no output ports is asked to do.
            # Without it such a node is given its inbox and no instruction, and
            # restating what arrived is the only thing left to answer with.
            parts.append("Do the work this node is for.")
        return "\n\n".join(parts)

    def _briefing(self) -> str:
        """What arrived, where it is, and where this node's answer is expected.

        A message from outside the workflow is said to be from outside it. Only
        an interactive node ever gets one, and it is the difference between
        something asked of the whole workflow and a work item from another
        agent — the same words call for a different answer depending on which
        they are.
        """
        sections = []
        outward_in = {p.name for p in self.spec.open_inputs()}
        waiting = self.inputs()
        if any(waiting.values()):
            reading = (
                "What has arrived for you, cut short here if it is long. The path "
                "under each one is where the whole of it is, for the Read tool."
            )
            if self.spec.outputs:
                # Said where the paths are, because that is where the confusion
                # starts: a task shown only where a message arrived completed the
                # pattern the other way and wrote a file to send its reply.
                reading += (
                    " These are for reading: a message is produced with Emit, "
                    "never by writing a file."
                )
            lines = ["# Inputs", "", reading]
            for port, envelopes in waiting.items():
                if not envelopes:
                    continue
                whose = " — from outside this workflow" if port in outward_in else ""
                lines.append(f"\n## {port} ({len(envelopes)}){whose}")
                for envelope in envelopes:
                    lines.append(
                        f"\nFrom {envelope.node}:{envelope.port} · {envelope.content_type} · "
                        f"inbox/{port}/{envelope.basename()}.json"
                    )
                    lines.append(self.mailbox.text_of(envelope, port)[:_PREVIEW])
            sections.append("\n".join(lines))

        if self.spec.outputs:
            outward_out = {p.name for p in self.spec.open_outputs()}
            lines = ["# Outputs", "", "Produce your result with the Emit tool on:"]
            for port in self.spec.outputs:
                if port.name in outward_out:
                    where = "leaves this workflow"
                elif port.returns:
                    where = "goes to another task, whose answer comes back to you on " + ", ".join(
                        "'" + name + "'" for name in port.returns
                    )
                else:
                    where = "goes to another task"
                described = (
                    f" — {port.description}"
                    if port.description and port.name not in outward_out
                    else ""
                )
                lines.append(f"- {port.name} — {where}{described}")
            sections.append("\n".join(lines))

        sections.append(self._turn_taking())
        return "\n\n".join(section for section in sections if section)

    def _turn_taking(self) -> str:
        """What ending this turn means, and what happens after it.

        A node runs in its own process and is given no view of the schedule, so
        without this it has no way to know it will run again. That is what makes
        an agent answer a question it cannot yet answer and dispatch work in the
        same breath as asking for the details it needs: one turn looks like the
        only one it will get, so it does everything it can in that turn.

        Said every firing rather than written into the node's prompt, because it
        is a fact about how the workflow runs and not about what this node is
        for — and because a prompt describing it would be a second copy of the
        wiring, going stale the moment a connection moved.
        """
        # Only the endings this node has the ports for. A node told it may answer
        # when nothing it emits leaves the workflow has been told something that
        # is not true of it, and a node with no output ports at all has one way
        # for a turn to end rather than three.
        #
        # Written as what is true when the turn stops, not as named outcomes. A
        # short capitalised name sitting beside a list of ports reads as another
        # port, and a node that took one for a port tried to emit on it.
        outward = {p.name for p in self.spec.open_outputs()}
        inward = [p for p in self.spec.outputs if p.name not in outward]
        endings = []
        if outward:
            endings.append(
                "- If you used the Emit tool on "
                + ", ".join("'" + name + "'" for name in sorted(outward))
                + ", whoever is outside this workflow hears you. That is the only "
                "way to say anything to them — what you say in your own message "
                "reaches nobody."
            )
        if inward:
            endings.append(
                "- If you emitted only to other tasks, their answers come back to "
                "you and you carry on then."
            )
        endings.append(
            "- If you emitted nothing at all, nothing is lost. You will run again "
            "when something arrives, still knowing what you know now. There is no "
            "tool for this and nothing to emit — it is simply how a turn ends "
            "when you have said all you have to say for now."
        )

        lines = [
            "# This turn",
            "",
            "You are not answering once and for all. This workflow will run you "
            "again whenever a message reaches one of your input ports, and you "
            "will have this conversation in front of you when it does.",
            "",
            "These are the ways a turn can end. They are not things to do — they "
            "describe what is true once you stop:",
            "",
        ] + endings
        if self.spec.can_interact:
            lines += [
                "",
                "You are the way in and out of this workflow. If you have asked "
                "a question, end your turn and wait for the answer rather than "
                "acting on a guess — the reply will reach you on "
                + ", ".join("'" + p.name + "'" for p in self.spec.open_inputs())
                + ".",
            ]
        return "\n".join(lines)

    # -- what a session reports --------------------------------------------

    def tool_names(self) -> List[str]:
        return self.agent.tool_names()

    def history_length(self) -> int:
        return len(self.agent.history)

    def clear_history(self) -> None:
        self.agent.history.clear()

    def memory(self) -> List[dict]:
        return [message.to_wire() for message in self.agent.history]

    def remember(self, messages: List[dict]) -> None:
        """Put a conversation back in front of the agent before it runs.

        Whatever cannot be read back is dropped rather than failing the firing.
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
                "'<path in the workspace>:<callable>'"
            )

        path = WorkspacePath.check(raw_path)
        if not path.is_file():
            raise GraphError(
                f"node '{self.spec.name}': there is no file at {raw_path} in its workspace"
            )

        module = _load_module(path, f"semagentic_node_{self.spec.name}")
        function = getattr(module, attribute, None)
        if not callable(function):
            raise GraphError(
                f"node '{self.spec.name}': {raw_path} has no callable named '{attribute}'"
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
            raise GraphError(f"node '{self.spec.name}' raised in {self.spec.entrypoint}: {detail}")

    def _emit(self, result: Any) -> Dict[str, int]:
        ports = self.spec.output_names()
        if result is None:
            return {}

        if not isinstance(result, dict):
            if len(ports) != 1:
                raise GraphError(
                    f"node '{self.spec.name}' declares {len(ports)} output ports, so its "
                    "function must return a dict keyed by port name"
                )
            result = {ports[0]: result}

        produced: Dict[str, int] = {}
        for port, value in result.items():
            if port not in ports:
                raise GraphError(
                    f"node '{self.spec.name}' returned output for '{port}', which is not one "
                    f"of its output ports ({', '.join(ports) or 'none'})"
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
            raise GraphError(f"node '{spec.name}' is an agent node but was built without an agent")
        return AgentNode(spec, mailbox, agent)
    return FunctionNode(spec, mailbox)


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise GraphError(f"could not load {path} as a python module")
    module = importlib.util.module_from_spec(spec)
    # Running a module body is running the node's own code, for the same reason
    # and with the same one-foreign-call-in-the-try shape as ``_call`` above.
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        detail = "".join(traceback.format_exception_only(type(e), e)).strip()
        raise GraphError(f"could not import {path}: {detail}")
    return module


def _as_text(value: Any) -> tuple:
    if isinstance(value, str):
        return value, TEXT
    try:
        return json.dumps(value, indent=2, sort_keys=True, default=str), "application/json"
    except (TypeError, ValueError) as e:
        raise GraphError(f"a node returned a value that cannot be written as JSON: {e}")
