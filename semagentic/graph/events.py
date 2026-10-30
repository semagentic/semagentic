"""Events: what a task's actions raise, and how a task that listens names one.

An action is something a task does that root carries out for it, such as
publishing files. An event is the fact that an action happened, and it is
specific to that action: ``publish`` is raised when a task that publishes has
run and its work succeeded, whether or not its files changed. A task raises the event of every action it
has on, so nothing declares it. A task that hears one names it
``<task>:<event>`` in ``listens_to``, and only that opt-in decides who is
woken.

Listening to an event is not access to anything. Reading what a task publishes
is granted by ``uses_files_from``, and a task that listens to an event about
those files must be granted them too.

Which events there are, and which action raises each, is said here once. The
graph checks listeners against it, root raises events by these names, and
delivering an event to its listeners is the same whatever the event.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, Tuple

# Raised when a task that publishes has run and its work succeeded, whether or
# not its files changed.
EVENT_PUBLISH = "publish"


@dataclass(frozen=True)
class EventKind:
    """One event a task may raise, and the action that raises it."""

    name: str
    # Whether a task's spec has the action on that raises this event.
    performs: Callable[[object], bool]
    # The spec key that turns the action on, as a problem names it.
    action_key: str
    # Whether the event is about the files its task publishes, so that a task
    # listening to it must also use those files (``uses_files_from``).
    about_files: bool = False


EVENT_KINDS: Dict[str, EventKind] = {
    EVENT_PUBLISH: EventKind(EVENT_PUBLISH, performs=lambda spec: spec.publishes, action_key="publishes",
                             about_files=True),
}


@dataclass(frozen=True, order=True)
class EventRef:
    """One task's event, as a task that listens names it: ``<task>:<event>``."""

    task: str
    event: str

    def __str__(self) -> str:
        return f"{self.task}:{self.event}"


def raised_by(spec) -> Tuple[str, ...]:
    """The events a task raises: one for each action it has on."""
    return tuple(name for name, kind in EVENT_KINDS.items() if kind.performs(spec))
