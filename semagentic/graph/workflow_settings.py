"""Settings shared by all nodes in a workflow run."""

from __future__ import annotations

from dataclasses import dataclass

from ..runtime.errors import GraphError

DEFAULT_MAX_PARALLEL = 4


@dataclass(frozen=True)
class WorkflowSettings:
    """The settings shared by every node in one workflow run."""

    max_parallel: int = DEFAULT_MAX_PARALLEL
    input: str = "Prompt"
    history_policy: str = "compaction"
    global_system_prompt: str = ""

    @classmethod
    def from_data(cls, data: dict, where: str) -> "WorkflowSettings":
        return cls(
            max_parallel=_max_parallel(data.get("max_parallel", DEFAULT_MAX_PARALLEL), where),
            input=str(data.get("input", "Prompt")),
            history_policy=str(data.get("history_policy", "compaction")),
            global_system_prompt=str(data.get("global_system_prompt", "")),
        )

    def to_dict(self) -> dict:
        return {
            "max_parallel": self.max_parallel,
            "input": self.input,
            "history_policy": self.history_policy,
            "global_system_prompt": self.global_system_prompt,
        }


def _max_parallel(raw, where: str) -> int:
    """How many nodes a run may have going at once. One is the floor."""
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        raise GraphError(f"{where}: 'max_parallel' must be a whole number")
