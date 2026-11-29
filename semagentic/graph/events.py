"""Events: what a task raises, and how a task that listens names one.

An event is a fact about a task that other tasks may hear of. There is one:
``finish_turn``, raised for each task that took a turn in a pass that
succeeded, once the pass is over. A task that took several turns in one pass
raises it once. Every task raises it, so nothing declares it. A task that
hears one names it ``<task>:<event>`` in ``listens_to``, and only that opt-in
decides who is woken.

Listening to an event is not access to anything. Reading what a task publishes
is granted by ``uses_files_from``.

Which events there are is said here once. The graph checks listeners against
it, root raises events by these names, and delivering an event to its
listeners is the same whatever the event.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import FrozenSet

# Raised for each task that took a turn in a pass that succeeded.
EVENT_FINISH_TURN = "finish_turn"

# Every event there is.
EVENTS: FrozenSet[str] = frozenset({EVENT_FINISH_TURN})


@dataclass(frozen=True, order=True)
class EventRef:
    """One task's event, as a task that listens names it: ``<task>:<event>``."""

    task: str
    event: str

    def __str__(self) -> str:
        return f"{self.task}:{self.event}"
