"""Which conversation's audit log an entry produced in root belongs to.

Root runs one gateway for every conversation at once, so the entries that
gateway produces arrive without saying which conversation caused them. They
reach root two ways, and only one of them has a caller to ask:

* **Root calls the gateway.** ``GatewayProcess._call`` runs on the reader
  thread of the child that asked, so the conversation is whatever this thread
  is currently serving — which is what :func:`serving` records and
  :func:`current_tag` reads.
* **The gateway worker streams upward.** Its entries arrive on one stderr pipe
  shared by every conversation, drained on a thread with no caller above it.
  Nothing on that thread knows whose entry it is, so the worker stamps the tag
  itself and :func:`write_conversation_entry` routes on what it stamped.

The tag is the conversation's execution root name. Root already names the audit
log after it, so the two agree without a second identifier to keep in step.

Routing is by tag alone, never by ``rid``: a rid identifies a pass within its
own conversation, and two conversations running at once legitimately use the
same one.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator, Optional

from .logger import write_entry, write_entry_to

# The conversation this thread is serving a call for. A ContextVar rather than
# a plain global because root serves each child on its own reader thread and
# several can be inside a gateway call at once; each thread reads its own
# value, so there is no shared slot for one to overwrite for another.
_current_tag: ContextVar[str] = ContextVar("conversation_tag", default="")

# Every live conversation's audit destination, or None when logging is off.
# Written by the thread that starts or stops a child supervisor and
# read by the gateway's drain thread, which is what ``dict`` already makes safe
# for whole-key reads and writes.
_paths: dict[str, Optional[Path]] = {}


def register(tag: str, path: Optional[Path]) -> None:
    """Record whether and where a conversation's entries go while it is running."""
    if tag:
        _paths[tag] = Path(path) if path is not None else None


def forget(tag: str) -> None:
    """Stop routing to a conversation whose supervisor has stopped.

    Entries still in flight on the drain when this lands fall through to root's
    own log rather than being dropped: late is recoverable, gone is not.
    """
    _paths.pop(tag, None)


@contextmanager
def serving(tag: str) -> Iterator[None]:
    """Attribute everything this thread logs next to ``tag``."""
    token = _current_tag.set(tag)
    try:
        yield
    finally:
        _current_tag.reset(token)


def current_tag() -> str:
    """The conversation this thread is serving, or ``""`` for root's own work."""
    return _current_tag.get()


def audited(tag: str) -> bool:
    """Whether entries for ``tag`` are kept anywhere.

    False only for a live conversation running without an audit log. Anything
    else is root's own work or a conversation that has ended, and those entries
    are handled by :func:`write_conversation_entry`.
    """
    return tag not in _paths or _paths[tag] is not None


def write_conversation_entry(entry: dict) -> None:
    """File one gateway entry under the conversation that caused it."""
    tag = str(entry.get("tag") or "")
    if tag not in _paths:
        write_entry(entry)
        return
    path = _paths[tag]
    if path is not None:
        write_entry_to(path, entry)
