"""Core message/content types mirroring the Anthropic wire format.

These are the canonical in-memory shape. Provider modules (Anthropic,
OpenAI, Ollama) adapt their own wire formats to/from these types.

The (de)serialization helpers (``to_wire`` / ``from_wire``) reproduce the
representations the engine relies on:

  * ``Role``          -> lowercase string ("user" / "assistant" / "system")
  * ``ContentBlock``  -> internally-tagged by ``type`` in snake_case
                         ({"type": "text", "text": ...}, {"type": "tool_use", ...})
  * ``ToolResultContent`` -> untagged: either a bare string or a list of blocks.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any, Optional, Union


class Role(str, enum.Enum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


# --------------------------------------------------------------------------
# Image sources & tool-result blocks
# --------------------------------------------------------------------------

@dataclass
class ImageSource:
    """Where an image's bytes come from. Today only inline base64."""

    media_type: str
    data: str  # base64

    def to_wire(self) -> dict:
        return {"type": "base64", "media_type": self.media_type, "data": self.data}

    @staticmethod
    def from_wire(v: dict) -> "ImageSource":
        return ImageSource(media_type=v["media_type"], data=v["data"])


@dataclass
class TextBlock:
    text: str

    def to_wire(self) -> dict:
        return {"type": "text", "text": self.text}


@dataclass
class ImageBlock:
    source: ImageSource

    def to_wire(self) -> dict:
        return {"type": "image", "source": self.source.to_wire()}


# One element of a multimodal tool_result content array.
ToolResultBlock = Union[TextBlock, ImageBlock]


class ToolResultContent:
    """A tool's returned content: either a plain string (the common case)
    or a sequence of mixed text/image blocks (ReadFiles on an image file).

    Mirrors the original ``ToolResultContent`` enum (untagged)."""

    def __init__(self, value: Union[str, list]):
        self.value = value
        # UI data crosses the tool transport, never the provider wire format.
        self.app: Optional[dict] = None

    @staticmethod
    def text(s: str) -> "ToolResultContent":
        return ToolResultContent(s)

    @staticmethod
    def blocks(blocks: list) -> "ToolResultContent":
        return ToolResultContent(list(blocks))

    def is_blocks(self) -> bool:
        return isinstance(self.value, list)

    def to_text(self) -> str:
        """Plain-text rendering for callers that can't display images
        (history, compaction, non-vision providers). Image blocks render
        as nothing — the ReadFiles tool always pairs each Image with a Text
        summary, so the summary still reaches the model."""
        if isinstance(self.value, str):
            return self.value
        out = []
        for b in self.value:
            if isinstance(b, TextBlock):
                out.append(b.text)
        return "\n".join(out)

    def is_empty(self) -> bool:
        if isinstance(self.value, str):
            return len(self.value) == 0
        return len(self.value) == 0

    def to_wire(self) -> Any:
        if isinstance(self.value, str):
            return self.value
        return [b.to_wire() for b in self.value]

    @staticmethod
    def from_wire(v: Any) -> "ToolResultContent":
        if isinstance(v, str):
            return ToolResultContent(v)
        blocks: list = []
        for b in v:
            if b.get("type") == "image":
                blocks.append(ImageBlock(source=ImageSource.from_wire(b["source"])))
            else:
                blocks.append(TextBlock(text=b.get("text", "")))
        return ToolResultContent(blocks)


# --------------------------------------------------------------------------
# Content blocks
# --------------------------------------------------------------------------

@dataclass
class Text:
    text: str

    def to_wire(self) -> dict:
        return {"type": "text", "text": self.text}


@dataclass
class Thinking:
    """Reasoning / chain-of-thought emitted by thinking models. ``signature``
    is only set by providers that emit one (Anthropic, Gemini).

    ``provider`` is the ``ProviderKind`` value of the provider that issued the
    signature. A provider refuses a signature it did not issue, and a task can
    change model with its history kept. Unset on an Anthropic signature.
    """

    content: str
    signature: Optional[str] = None
    provider: Optional[str] = None

    def to_wire(self) -> dict:
        d = {"type": "thinking", "content": self.content}
        if self.signature is not None:
            d["signature"] = self.signature
        if self.provider is not None:
            d["provider"] = self.provider
        return d


@dataclass
class RedactedThinking:
    data: str

    def to_wire(self) -> dict:
        return {"type": "redacted_thinking", "data": self.data}


@dataclass
class ToolUse:
    id: str
    name: str
    input: Any
    thought_signature: Optional[str] = None

    def to_wire(self) -> dict:
        d = {"type": "tool_use", "id": self.id, "name": self.name, "input": self.input}
        if self.thought_signature is not None:
            d["thought_signature"] = self.thought_signature
        return d


@dataclass
class ToolResult:
    tool_use_id: str
    content: ToolResultContent
    is_error: bool = False

    def to_wire(self) -> dict:
        d = {
            "type": "tool_result",
            "tool_use_id": self.tool_use_id,
            "content": self.content.to_wire(),
        }
        if self.is_error:
            d["is_error"] = True
        return d


@dataclass
class Image:
    """Inline image attached directly to a user message."""

    source: ImageSource

    def to_wire(self) -> dict:
        return {"type": "image", "source": self.source.to_wire()}


# A single piece of message content (the ``ContentBlock`` enum).
ContentBlock = Union[Text, Thinking, RedactedThinking, ToolUse, ToolResult, Image]


def block_from_wire(v: dict) -> ContentBlock:
    t = v.get("type")
    if t == "text":
        return Text(text=v.get("text", ""))
    if t == "thinking":
        return Thinking(content=v.get("content", ""), signature=v.get("signature"), provider=v.get("provider"))
    if t == "redacted_thinking":
        return RedactedThinking(data=v["data"])
    if t == "tool_use":
        return ToolUse(
            id=v["id"],
            name=v["name"],
            input=v.get("input", {}),
            thought_signature=v.get("thought_signature"),
        )
    if t == "tool_result":
        return ToolResult(
            tool_use_id=v["tool_use_id"],
            content=ToolResultContent.from_wire(v.get("content", "")),
            is_error=bool(v.get("is_error", False)),
        )
    if t == "image":
        return Image(source=ImageSource.from_wire(v["source"]))
    raise ValueError(f"unknown content block type: {t!r}")


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------

@dataclass
class Message:
    role: Role
    content: list  # list[ContentBlock]

    @staticmethod
    def user(text: str) -> "Message":
        return Message(role=Role.USER, content=[Text(text=text)])

    @staticmethod
    def assistant(text: str) -> "Message":
        return Message(role=Role.ASSISTANT, content=[Text(text=text)])

    def to_wire(self) -> dict:
        return {
            "role": self.role.value,
            "content": [b.to_wire() for b in self.content],
        }

    @staticmethod
    def from_wire(v: dict) -> "Message":
        return Message(
            role=Role(v["role"]),
            content=[block_from_wire(b) for b in v.get("content", [])],
        )

    def text(self) -> str:
        """Concatenate all plain-text blocks."""
        return "".join(b.text for b in self.content if isinstance(b, Text))


# --------------------------------------------------------------------------
# Tool definitions exposed to the model
# --------------------------------------------------------------------------

@dataclass
class ToolDef:
    name: str
    description: str
    input_schema: dict = field(default_factory=dict)

    def to_wire(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }
