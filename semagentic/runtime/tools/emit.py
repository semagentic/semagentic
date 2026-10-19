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

from pathlib import Path
from typing import List

from ...graph import confined
from ...graph.envelope import TEXT
from ...graph.mailbox import Mailbox
from ...graph.media import MAX_IMAGE_BYTES, REF_PREFIX, ref_id, sniff_image
from ...graph.spec import NodeSpec
from ..errors import SandboxError, ToolError
from ..workspace_path import WorkspacePath
from . import Tool, req_str

# The most images one message carries.
MAX_ATTACHMENTS = 10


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
                return " — to outside this workflow"
            if port.returns:
                # What makes dispatching work different from answering. A node
                # told only that a port goes somewhere has to treat every send
                # as final; told that the answer comes back to it, it can hand
                # work over and pick it up again.
                return (
                    " — to another node, whose reply arrives later on "
                    + ", ".join("'" + name + "'" for name in port.returns)
                )
            return " — to another node"

        ports = "; ".join(
            p.name + says(p) + (f" ({p.description})" if p.description else "")
            for p in self.spec.outputs
        )
        return (
            f"Send a message on one of this node's output ports. Ports: {ports}. Calling "
            "Emit finishes your work on the messages you were given: what you emitted is "
            "sent after this response, and you receive nothing more until new messages "
            "arrive on your input ports. To send several messages, call Emit once for each, "
            "all in the same response."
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
                "attachments": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Images to send with the message: paths in your working directory, such as "
                        f"media/route.png, or {REF_PREFIX}<id> references to images you were given. "
                        "Refer to each one in the message as ![a short description](its path or reference)"
                    ),
                },
            },
            "required": ["port", "content"],
        }

    def ends_turn(self, input: dict) -> bool:
        """A message on any port completes this turn.

        What a node emits is delivered only when its turn ends, so a turn that
        goes on after emitting holds the next task back while it asks the model
        for more, and anything the model says then that is not another Emit is
        never delivered. Every Emit in the same response is still made.
        """
        return True

    def call(self, input: dict) -> str:
        port = req_str(input, "port")
        if not self.spec.has_output(port):
            raise ToolError(
                f"'{port}' is not one of this node's output ports "
                f"({', '.join(self.spec.output_names()) or 'none'}). Emit only sends a "
                "message on one of those ports"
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

        attachments = self._attachments(input.get("attachments"))
        content_type = input.get("content_type")
        envelope = self.mailbox.emit(
            port,
            content,
            content_type if isinstance(content_type, str) and content_type else TEXT,
            attachments=attachments,
        )
        nbytes = len(content.encode("utf-8"))
        images = f" with {len(attachments)} image{'s' if len(attachments) != 1 else ''}" if attachments else ""
        return f"Emitted {nbytes} bytes{images} on '{port}' as {envelope.basename()}"

    def _attachments(self, raw) -> List[str]:
        """The images a message names, checked, as paths relative to the workspace or references.

        A path is checked here, where the model can be told what is wrong with
        it and try again. The supervisor checks each one again when it collects
        the message, because this process shares its sandbox with whatever the
        model makes ``Bash`` do.
        """
        if raw is None:
            return []
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            raise ToolError("'attachments' must be a list of paths or media references")
        if len(raw) > MAX_ATTACHMENTS:
            raise ToolError(f"a message carries at most {MAX_ATTACHMENTS} images; this one names {len(raw)}")
        named: List[str] = []
        for item in raw:
            entry = item.strip()
            if entry.startswith(REF_PREFIX):
                if ref_id(entry) is None:
                    raise ToolError(f"{entry!r} is not a media reference: one is {REF_PREFIX} and 64 hex digits")
            else:
                entry = _image_path(entry)
            if entry not in named:
                named.append(entry)
        return named


def _image_path(raw: str) -> str:
    """``raw`` as a path relative to the workspace, once it is known to be an image there."""
    try:
        resolved = WorkspacePath.check(raw)
    except SandboxError as e:
        raise ToolError(str(e))
    root = WorkspacePath.root.resolve()
    try:
        relative = resolved.relative_to(root)
    except ValueError:
        raise ToolError(f"{raw} is not in your working directory, and only an image there can be sent")
    try:
        head = confined.read_bytes(root, root / relative, limit=MAX_IMAGE_BYTES)[:16]
    except FileNotFoundError:
        raise ToolError(f"there is no file at {raw}")
    except OSError as e:
        raise ToolError(f"{raw} cannot be sent: {e}")
    if sniff_image(head) is None:
        raise ToolError(f"{raw} is not a PNG, JPEG, WebP or GIF image")
    return Path(relative).as_posix()
