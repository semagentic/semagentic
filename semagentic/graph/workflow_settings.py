"""Settings shared by all nodes in a workflow run."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple

from ..runtime.errors import GraphError

DEFAULT_MAX_PARALLEL = 4
DEFAULT_MAX_FIRINGS = 64
DEFAULT_IDLE_TIMEOUT_MINUTES = 5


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
    # How many times one node may fire in a pass. A pass normally ends because
    # nothing can fire, not because of this; it is the stop for a feedback loop
    # whose condition is never met, so that a reviewer who never approves costs
    # a bounded number of turns rather than an unbounded one.
    max_firings: int = DEFAULT_MAX_FIRINGS
    input: str = "Prompt"
    # How long a channel conversation may wait for its user's next message
    # before it ends, in whole minutes. A channel such as Telegram has no "end
    # chat", so this is what ends one. A browser chat is ended by its user and
    # has no timeout.
    idle_timeout_minutes: int = DEFAULT_IDLE_TIMEOUT_MINUTES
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
            max_firings=_max_firings(data.get("max_firings", DEFAULT_MAX_FIRINGS), where),
            input=str(data.get("input", "Prompt")),
            idle_timeout_minutes=_idle_timeout_minutes(
                data.get("idle_timeout_minutes", DEFAULT_IDLE_TIMEOUT_MINUTES), where
            ),
            egress_allowlist=_egress_allowlist(data.get("egress_allowlist"), where),
        )

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "max_parallel": self.max_parallel,
            "max_firings": self.max_firings,
            "input": self.input,
            "idle_timeout_minutes": self.idle_timeout_minutes,
            "egress_allowlist": list(self.egress_allowlist),
        }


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


def _max_firings(raw, where: str) -> int:
    """How many times one node may fire in a pass. One is the floor."""
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        raise GraphError(f"{where}: 'max_firings' must be a whole number")


def _idle_timeout_minutes(raw, where: str) -> int:
    """Whole minutes, one at the least. A fraction is refused rather than rounded.

    YAML reads ``5`` as an int and ``5.0`` as a float, and both mean five
    minutes. ``5.5`` means something this setting cannot hold, and rounding it
    would run the workflow on a number nobody wrote.
    """
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    elif isinstance(raw, str) and raw.strip().isdigit():
        raw = int(raw)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise GraphError(f"{where}: 'idle_timeout_minutes' must be a whole number of minutes, 1 or more")
    return raw


def normalized_allowlist(entries) -> List[str]:
    """Allowlist entries as the proxy is given them.

    Case is dropped because host matching ignores it, and a blank entry is
    dropped because it names no host. Order is kept, so an allowlist reads back
    the way it was authored.

    Here rather than beside the matcher in :mod:`semagentic.egress`, because
    this package is copied into the sandbox image and that module is not.
    """
    return [entry.strip().lower() for entry in (entries or ()) if str(entry).strip()]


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
        entries.append(entry)
    return tuple(normalized_allowlist(entries))
