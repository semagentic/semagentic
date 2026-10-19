"""Settings shared by all nodes in a workflow run."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Tuple

from ..runtime.errors import GraphError

DEFAULT_MAX_PARALLEL = 4
DEFAULT_IDLE_TIMEOUT_MINUTES = 5
IDLE_TIMEOUT_MINUTES_RANGE = (1, 60)
DEFAULT_SUSPENDED_TIMEOUT_MINUTES = 90
SUSPENDED_TIMEOUT_MINUTES_RANGE = (60, 300)
DEFAULT_MAX_SAVED_CONVERSATIONS = 64
MAX_SAVED_CONVERSATIONS_CEILING = 256

# The input of a workflow whose conversations are the browser client's own chat.
INPUT_LOCAL = "local"
_INPUT_LOCAL_OLD_NAME = "Prompt"


@dataclass(frozen=True)
class WorkflowSettings:
    """The settings shared by every node in one workflow run.

    These travel with the authored document, so a workflow opened on another
    install runs with the same answers. What belongs to the machine instead —
    where the log goes — is in
    :mod:`semagentic.system_settings`.
    """

    # What the workflow is called on screen. Blank is a workflow nobody has
    # named yet, which the client shows as "Untitled workflow".
    name: str = ""
    max_parallel: int = DEFAULT_MAX_PARALLEL
    # Where the workflow's conversations come from: ``local``, the chat in the
    # browser client, or the name of a chat channel such as ``telegram``.
    input: str = INPUT_LOCAL
    # How long a conversation, browser or channel, may wait for its user's next
    # message before it is frozen, in whole minutes. Freezing stops the
    # conversation's processes and keeps what its nodes remember, so the user's
    # next message carries on from where it left off.
    idle_timeout_minutes: int = DEFAULT_IDLE_TIMEOUT_MINUTES
    # How long a frozen conversation is kept waiting for its user before it is
    # ended, in whole minutes, counted from when it was frozen. Ending it means
    # the user's next message starts a new conversation that remembers nothing
    # of this one, so a channel chat does not grow without end.
    suspended_timeout_minutes: int = DEFAULT_SUSPENDED_TIMEOUT_MINUTES
    # How many conversations that are not running are kept, frozen and ended
    # together, each with its whole folder. Past this, the one least recently
    # active is deleted, and a frozen one's user starts afresh on their next
    # message.
    max_saved_conversations: int = DEFAULT_MAX_SAVED_CONVERSATIONS
    # The hosts this workflow's nodes may reach through the managed egress
    # proxy, on top of the ones semagentic always allows. An empty list narrows
    # nothing. It belongs to the workflow rather than to a node because the
    # proxy enforces one policy for the whole run and cannot tell which node a
    # request came from.
    egress_allowlist: Tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_data(cls, data: dict, where: str) -> "WorkflowSettings":
        return cls(
            name=_name(data.get("name"), where),
            max_parallel=_max_parallel(data.get("max_parallel", DEFAULT_MAX_PARALLEL), where),
            input=_input(data.get("input", INPUT_LOCAL)),
            idle_timeout_minutes=_minutes(
                data.get("idle_timeout_minutes", DEFAULT_IDLE_TIMEOUT_MINUTES),
                "idle_timeout_minutes", IDLE_TIMEOUT_MINUTES_RANGE, where,
            ),
            suspended_timeout_minutes=_minutes(
                data.get("suspended_timeout_minutes", DEFAULT_SUSPENDED_TIMEOUT_MINUTES),
                "suspended_timeout_minutes", SUSPENDED_TIMEOUT_MINUTES_RANGE, where,
            ),
            max_saved_conversations=_max_saved_conversations(
                data.get("max_saved_conversations", DEFAULT_MAX_SAVED_CONVERSATIONS), where
            ),
            egress_allowlist=_egress_allowlist(data.get("egress_allowlist"), where),
        )

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "max_parallel": self.max_parallel,
            "input": self.input,
            "idle_timeout_minutes": self.idle_timeout_minutes,
            "suspended_timeout_minutes": self.suspended_timeout_minutes,
            "max_saved_conversations": self.max_saved_conversations,
            "egress_allowlist": list(self.egress_allowlist),
        }


def _input(raw) -> str:
    """The workflow's input. ``Prompt`` is read as ``local``: workflow files
    written by earlier versions name the browser's chat that way."""
    value = str(raw)
    return INPUT_LOCAL if value == _INPUT_LOCAL_OLD_NAME else value


def _name(raw, where: str) -> str:
    """The workflow's display name, trimmed. Absent means blank."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise GraphError(f"{where}: 'name' must be a string")
    return raw.strip()


def _max_parallel(raw, where: str) -> int:
    """How many nodes a run may have going at once. One is the floor."""
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        raise GraphError(f"{where}: 'max_parallel' must be a whole number")


def _minutes(raw, key: str, bounds: Tuple[int, int], where: str) -> int:
    """Whole minutes within ``bounds``, both ends included, refused rather than rounded or clamped.

    YAML reads ``5`` as an int and ``5.0`` as a float, and both mean five
    minutes. ``5.5`` means something this setting cannot hold, and rounding it
    would run the workflow on a number nobody wrote.
    """
    low, high = bounds
    count = _whole_number(raw)
    if count is None or not low <= count <= high:
        raise GraphError(f"{where}: '{key}' must be a whole number of minutes from {low} to {high}")
    return count


def _max_saved_conversations(raw, where: str) -> int:
    """A whole number of conversations, from one to the ceiling, refused rather than rounded or clamped."""
    count = _whole_number(raw)
    if count is None or not 1 <= count <= MAX_SAVED_CONVERSATIONS_CEILING:
        raise GraphError(
            f"{where}: 'max_saved_conversations' must be a whole number from 1 to {MAX_SAVED_CONVERSATIONS_CEILING}"
        )
    return count


def _whole_number(raw):
    """``raw`` as an int if it states a whole number exactly, else ``None``."""
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    elif isinstance(raw, str) and raw.strip().isdigit():
        raw = int(raw)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw


def normalized_allowlist(entries) -> List[str]:
    """Allowlist entries as the proxy is given them.

    Case is dropped because host matching ignores it, and a blank entry is
    dropped because it names no host. An entry typed as a URL, or as a host
    with a path or a port, is cut back to its host, because the proxy matches
    hosts only: `https://mcp.example.com/api/mcp` is `mcp.example.com`. Order
    is kept, so an allowlist reads back the way it was authored.

    Here rather than beside the matcher in :mod:`semagentic.egress`, because
    this package is copied into the sandbox image and that module is not.
    """
    hosts = (_host_pattern(str(entry)) for entry in (entries or ()))
    return [host for host in hosts if host]


# One label of a host pattern: letters, digits and '-', not starting or ending
# with '-', at most 63 characters, where '*' and '?' may stand for characters.
# A pattern is matched with fnmatch, so '[' is not allowed: it would start a
# character class that nobody meant.
_HOST_LABEL = re.compile(r"^[a-z0-9*?](?:[a-z0-9*?-]{0,61}[a-z0-9*?])?$")
_HOST_MAX_CHARS = 253


def host_pattern_problem(host: str) -> str:
    """Why ``host`` is not an allowlist entry, or "" when it is one.

    The editor holds the same rule in ``allowlistProblem``, to say so as an
    entry is typed. This one is what a saved workflow is held to.
    """
    if len(host) > _HOST_MAX_CHARS:
        return f"is longer than {_HOST_MAX_CHARS} characters"
    if any(not label for label in host.split(".")):
        return "has an empty part between dots"
    bad = sorted({ch for ch in host if not (ch.isascii() and (ch.isalnum() or ch in ".-*?"))})
    if bad:
        return "contains " + " ".join(repr(ch) for ch in bad)
    if not all(_HOST_LABEL.match(label) for label in host.split(".")):
        return "has a part that starts or ends with '-', or is longer than 63 characters"
    return ""


def _host_pattern(entry: str) -> str:
    """The host an allowlist entry names, with any scheme, path, query or port taken off."""
    text = entry.strip().lower()
    # '?' is a wildcard in a host pattern, so it starts a query only in a URL.
    ends = r"[/#]"
    if "://" in text:
        text, ends = text.split("://", 1)[1], r"[/?#]"
    text = re.split(ends, text, maxsplit=1)[0]
    return re.sub(r":\d*$", "", text)


def _egress_allowlist(raw, where: str) -> Tuple[str, ...]:
    """The authored host patterns, tidied. Absent means an empty list.

    A bare string is refused rather than accepted as one entry, because YAML
    would also let it through as a list of its characters.
    """
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise GraphError(f"{where}: 'egress_allowlist' must be a list of host patterns")
    entries: List[str] = []
    for entry in raw:
        if not isinstance(entry, str):
            raise GraphError(f"{where}: every 'egress_allowlist' entry must be a host pattern")
        host = _host_pattern(entry)
        problem = host_pattern_problem(host) if host else ""
        if problem:
            raise GraphError(
                f"{where}: egress_allowlist entry {entry.strip()!r} is not a host name: it {problem}. "
                "An entry is a host such as mcp.example.com, with * and ? as wildcards"
            )
        entries.append(entry)
    return tuple(normalized_allowlist(entries))
