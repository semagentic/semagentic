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
        ports = ", ".join(
            p.name + (f" ({p.description})" if p.description else "") for p in self.spec.outputs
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
                "content": {"type": "string", "description": "The output itself"},
                "content_type": {
                    "type": "string",
                    "description": f"Media type of the content (default {TEXT})",
                },
            },
            "required": ["port", "content"],
        }

    def call(self, input: dict) -> str:
        port = req_str(input, "port")
        if not self.spec.has_output(port):
            raise ToolError(
                f"'{port}' is not one of this node's output ports "
                f"({', '.join(self.spec.output_names()) or 'none'})"
            )

        content = input.get("content")
        if not isinstance(content, str):
            raise ToolError("missing or non-string required parameter: 'content'")

        content_type = input.get("content_type")
        envelope = self.mailbox.emit(
            port,
            content,
            content_type if isinstance(content_type, str) and content_type else TEXT,
        )
        nbytes = len(content.encode("utf-8"))
        return f"Emitted {nbytes} bytes on '{port}' as {envelope.basename()}"
