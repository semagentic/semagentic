"""Voice models: what a voice call needs from whichever model it is on.

The live counterpart of :mod:`..providers`, kept apart because the shape is
different. A provider there takes one request and streams one reply. A voice
model holds a session open for a whole call, with audio going both ways.

**One adapter for each API, and nothing about any of them anywhere else.** An
adapter's single job is translation: it writes what :class:`~..live.LiveCall` wants
to say in its API's messages, and reads that API's messages back as the events
below. Threads, Emit, history and turns are ``LiveCall``'s and are the same on every
model. To add a model, add an adapter here and its row in
``gateway/live.py``, which holds what a sandbox must not choose: where to connect
and with which key.

A task is on a voice model when its own ``model`` names one, and the name says
which adapter it needs, as ``kind_from_model`` does for typed turns.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Type, Union

from ..types import Message, ToolDef


class LiveEvent:
    """One thing a voice model told the call."""


@dataclass
class Ready(LiveEvent):
    """The connection is set up, and may be sent what :meth:`LiveProvider.once_ready` gives."""


@dataclass
class Heard(LiveEvent):
    """More of the transcript of what the user is saying."""

    text: str


@dataclass
class Said(LiveEvent):
    """More of the transcript of what the model is saying."""

    text: str


@dataclass
class Audio(LiveEvent):
    """Base64 audio to play, at :attr:`LiveProvider.output_rate`."""

    data: str


@dataclass
class Interrupted(LiveEvent):
    """The user talked over the model. What the page has queued should not be played."""


@dataclass
class TurnComplete(LiveEvent):
    """The model has finished what it was saying."""


@dataclass
class ToolCall(LiveEvent):
    """The model asked for a tool."""

    id: str
    name: str
    input: dict


@dataclass
class MoveConnection(LiveEvent):
    """This connection is ending, and :meth:`LiveProvider.can_resume` says a new one can carry on."""


@dataclass
class WorkFailed(LiveEvent):
    """Work the model asked for failed, and the call goes on."""

    reason: str


@dataclass
class Failed(LiveEvent):
    """The API has said the call cannot go on, and why."""

    reason: str


class LiveProvider:
    """One voice model's API. ``voice`` is the task's ``voice`` block."""

    # What the gateway and the egress policy know this API by.
    name = ""
    # Who a person's audio goes to, in the words an error about it uses.
    label = ""
    # The model names this adapter serves are the ones starting with these.
    prefixes: Sequence[str] = ()
    # Hertz of the 16-bit mono audio each way.
    input_rate = 0
    output_rate = 0
    # For an API that does not say when a turn ends: how long both sides must be
    # quiet for one to have ended. ``None`` for one that sends :class:`TurnComplete`.
    turn_gap_seconds: Optional[float] = None

    def __init__(self, model: str, voice):
        self.model = model
        self.voice = voice

    def opening(self, system: str, tools: List[ToolDef], history: List[Message]) -> List[dict]:
        """What to send first on a new connection."""
        raise NotImplementedError

    def once_ready(self) -> List[dict]:
        """What to send after :class:`Ready`, before the call's audio."""
        return []

    def audio(self, data: str) -> dict:
        raise NotImplementedError

    def text(self, text: str) -> Union[dict, List[dict]]:
        """A message that arrived during the call, which must not cut off what the model is saying."""
        raise NotImplementedError

    def tool_result(self, call_id: str, name: str, text: str, is_error: bool, speak: bool) -> Union[dict, List[dict]]:
        """What to tell the model about a call to a tool.

        ``speak`` says whether this is something to talk to the user about, once the
        model has finished what it is saying.
        """
        raise NotImplementedError

    def closing(self) -> List[dict]:
        """What to send when the call ends, before the connection closes."""
        return []

    def read(self, message: dict) -> List[LiveEvent]:
        """What one message from the API says. A shape it does not document may raise
        ``AttributeError`` or ``TypeError``, and that message goes unread."""
        raise NotImplementedError

    def can_resume(self) -> bool:
        """Whether a new connection could carry this call on."""
        return False


LIVE_PROVIDERS: List[Type[LiveProvider]] = []


def live_provider_class(model: str) -> Optional[Type[LiveProvider]]:
    """The adapter for ``model``, or ``None`` when nothing here serves that name."""
    for provider in LIVE_PROVIDERS:
        if model.startswith(tuple(provider.prefixes)):
            return provider
    return None


def live_prefixes() -> List[str]:
    """What a voice model's name starts with, so a client can tell one from any other."""
    return [prefix for provider in LIVE_PROVIDERS for prefix in provider.prefixes]


from .gemini import GeminiLive  # noqa: E402  (they need the classes above)
from .openai import OpenAILive  # noqa: E402

LIVE_PROVIDERS.extend([GeminiLive, OpenAILive])
