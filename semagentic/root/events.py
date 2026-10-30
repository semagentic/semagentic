"""Raised events, and delivering each to the tasks that listen to it in every chat.

Root raises an event when an action it carries out for a task has happened:
:mod:`semagentic.root.conversations` raises ``publish`` for each publishing
task that ran in a pass that succeeded, whether or not its files changed. What
happens next is the same for every event, and is here.

**Only an event its task still raises is delivered.** The task must have the
event's action on in the authored workflow as it is when the event is
delivered (``graph.events.raised_by``). An event from a task that no longer
performs the action reaches nobody.

**Its listeners take a turn in every chat.** They are the conversation tasks
whose ``listens_to`` names the event (``GraphSpec.listeners``). The chats are
those of the workflow's input, chosen by ``targets``. Each is sent the event's
message, which starts a pass that gives each listener a turn of its own. That
pass thaws a frozen conversation, and starts one for a chat that has none, as
a message would.

**A pass an event started raises no events**, so two tasks that listen to each
other cannot keep waking each other (:meth:`ConversationSupervisors.submit`'s
``wake``).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Iterable, List, Tuple

from ..graph.events import EVENT_PUBLISH, EventRef, raised_by
from ..graph.spec import GraphSpec
from ..relay.message import InboundMessage
from ..runtime.errors import EigenError


@dataclass(frozen=True)
class Event:
    """One event that happened: which task's, which event, and when."""

    source: str
    name: str
    at: datetime

    @property
    def ref(self) -> EventRef:
        return EventRef(self.source, self.name)


# What a listener is told each event means, after which task raised it and when.
# Every turn of a listener ends with the list of the published folders it
# reads, so the text points there rather than naming a path, which depends on
# how its sandbox was started.
_MEANINGS = {
    EVENT_PUBLISH: "It published its files, which may be unchanged. Its folder, and when its files last changed, "
                   "are listed under Published files below.",
}


def event_message(channel: str, conversation: str, event: Event) -> InboundMessage:
    """The message that gives ``event``'s listeners their turn in one chat. Its text is that turn."""
    when = event.at.isoformat(timespec="minutes")
    return InboundMessage(
        channel=channel,
        conversation=conversation,
        sender=f"event:{event.ref}",
        message_id=f"event-{secrets.token_hex(6)}",
        text=f"The event `{event.ref}`, which you listen to, was raised at {when}. "
             f"The node `{event.source}` raised it. {_MEANINGS[event.name]}",
        sender_label=str(event.ref),
    )


class EventDelivery:
    """Deliver raised events to their listeners, in every chat of the workflow's input."""

    def __init__(self, conversations, *, graph: Callable[[], GraphSpec],
                 targets: Callable[[str], List[Tuple[str, str]]], active: Callable[[], bool]):
        self.conversations = conversations
        # The authored workflow, read for each delivery.
        self.graph = graph
        # The (channel, conversation) of every chat a workflow whose input is
        # the one given should be reached in.
        self.targets = targets
        # Whether the workflow is running. Nothing is delivered while it is not.
        self.active = active

    def deliver(self, events: Iterable[Event]) -> None:
        """Give each event's listeners a turn in every chat. A chat that cannot take it is passed over."""
        if not self.active():
            return
        try:
            graph = self.graph()
        except EigenError:
            return
        for event in events:
            source = graph.nodes.get(event.source)
            if source is None or event.name not in raised_by(source):
                continue
            wake = tuple(sorted(graph.listeners(event.source, event.name)))
            if not wake:
                continue
            for channel, conversation in self.targets(graph.settings.input):
                try:
                    self.conversations.submit(event_message(channel, conversation, event), "", wake=wake)
                except EigenError:
                    continue
