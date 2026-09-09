"""Emit tool — how an agent node produces an output.

An agent node's work leaves it as an envelope on one of its declared output
ports, and this is the tool that writes one. The port is checked against the
node's spec, so naming a port the node does not have is an ordinary tool error
the model reads and corrects, rather than a message that goes nowhere and a
consumer that waits for it.

It is registered per session rather than by ``ToolRegistry.default``, because it
needs to know which node it belongs to and where that node's outbox is — both of
which are session facts. A node with no output ports gets no Emit tool at all,
which is the truthful thing to advertise.

No approval. The one place it can write is the node's own outbox, which is the
one place the node exists in order to write; asking the user to confirm each
output would be asking them to confirm the work they scheduled.
"""

from __future__ import annotations

from ...graph.envelope import TEXT
from ...graph.mailbox import Mailbox
from ...graph.spec import NodeSpec
from ..errors import ToolError
from . import Tool, req_str


class EmitTool(Tool):
    name = "Emit"

    def __init__(self, spec: NodeSpec, mailbox: Mailbox):
        self.spec = spec
        self.mailbox = mailbox

    @property
    def description(self) -> str:
        """What the model is told this tool is for, and where each port goes.

        Which port leaves the workflow is said outright, without saying what is
        on the other end. It may be a person in a chat, a schedule that started
        the pass, or another system — the node cannot tell and does not need to.
        What it does need is to know that this port is not another agent, so it
        does not write a hand-off note where an answer belongs.
        """
        outward = {p.name for p in self.spec.open_outputs()}

        def says(port) -> str:
            if port.name in outward:
                return " — leaves this workflow, and goes to whoever asked it to run"
            if port.returns:
                # What makes dispatching work different from answering. A node
                # told only that a port goes somewhere has to treat every send
                # as final; told that the answer comes back to it, it can hand
                # work over and pick it up again.
                return (
                    " — goes to another task, whose answer comes back to you on "
                    + ", ".join("'" + name + "'" for name in port.returns)
                )
            return " — goes to another task"

        ports = ", ".join(
            p.name + says(p) + (f" ({p.description})" if p.description else "")
            for p in self.spec.outputs
        )
        return (
            "Produce one of this node's outputs. What you emit is delivered to whatever "
            "the graph connects this port to; it is the only thing that leaves this node. "
            f"Ports: {ports}. Emit more than once to produce several results on a port."
        )

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "port": {
                    "type": "string",
                    "enum": self.spec.output_names(),
                    "description": "Which output port to produce on",
                },
                "content": {
                    "type": "string",
                    "description": "The message itself — the whole text to produce on that port",
                },
                "content_type": {
                    "type": "string",
                    "description": f"Media type of the content (default {TEXT})",
                },
            },
            "required": ["port", "content"],
        }

    def ends_turn(self, input: dict) -> bool:
        """An external message completes this turn; internal work does not."""
        return input.get("port") in {port.name for port in self.spec.open_outputs()}

    def call(self, input: dict) -> str:
        port = req_str(input, "port")
        if not self.spec.has_output(port):
            raise ToolError(
                f"'{port}' is not one of this node's output ports "
                f"({', '.join(self.spec.output_names()) or 'none'}). Emit is for "
                "producing a message on a port; ending your turn is not something "
                "you emit"
            )

        content = input.get("content")
        if not isinstance(content, str):
            # What was actually passed, named. A caller that reached for the
            # wrong parameter has written the whole message and lost it to one
            # word, and an error that only restates the schema leaves it
            # guessing which word — so the guess it made is spelled out.
            given = ", ".join("'" + str(key) + "'" for key in input if key != "port")
            raise ToolError(
                "missing or non-string required parameter: 'content'. It holds the "
                "message itself"
                + (f"; this call passed {given} instead" if given else "")
            )

        content_type = input.get("content_type")
        envelope = self.mailbox.emit(
            port,
            content,
            content_type if isinstance(content_type, str) and content_type else TEXT,
        )
        nbytes = len(content.encode("utf-8"))
        return f"Emitted {nbytes} bytes on '{port}' as {envelope.basename()}"
