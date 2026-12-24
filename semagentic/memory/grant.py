"""The memory grant: one visitor's memory, given to one gateway session.

Root makes it, and sends it to the gateway over the control pipe with the
session's registration. Nothing below root names a visitor or a folder: a
supervisor's request to register a session carries no memory, and root adds
the grant only to the session of the task it bound the visitor to.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Tuple

from ..graph.spec import COMPACTION_TOOLS, MEMORY_TOOLS
from ..runtime.errors import GatewaySessionError


@dataclass(frozen=True)
class MemoryGrant:
    """Which visitor's memory one session reads and writes, and the rules it keeps.

    ``folder`` is that visitor's memory folder. ``instructions`` is the interactive
    task's memory prompt. ``source_conv`` is what each fact the session saves
    records as where it was written. ``compaction`` also grants access to
    the tool that lists recent facts.
    """

    folder: str
    instructions: str
    max_profile_chars: int
    max_facts: int
    embedding: str = ""
    source_conv: str = ""
    compaction: bool = False

    @property
    def path(self) -> Path:
        return Path(self.folder)

    def tools(self) -> Tuple[str, ...]:
        return COMPACTION_TOOLS if self.compaction else MEMORY_TOOLS

    def to_wire(self) -> dict:
        return {
            "folder": self.folder,
            "instructions": self.instructions,
            "max_profile_chars": self.max_profile_chars,
            "max_facts": self.max_facts,
            "embedding": self.embedding,
            "source_conv": self.source_conv,
            "compaction": self.compaction,
        }

    @classmethod
    def from_wire(cls, data) -> "MemoryGrant":
        if not isinstance(data, dict):
            raise GatewaySessionError("register_session: 'memory' must be an object", code="memory.grant.not_object")
        folder = data.get("folder")
        if not isinstance(folder, str) or not Path(folder).is_absolute():
            raise GatewaySessionError("register_session: a memory grant names its folder by an absolute path",
                                      code="memory.grant.folder")
        instructions = data.get("instructions")
        if not isinstance(instructions, str) or not instructions.strip():
            raise GatewaySessionError("register_session: a memory grant needs memory instructions",
                                      code="memory.grant.instructions")
        numbers = [data.get("max_profile_chars"), data.get("max_facts")]
        if not all(isinstance(value, int) and not isinstance(value, bool) and value > 0 for value in numbers):
            raise GatewaySessionError("register_session: a memory grant needs its limits",
                                      code="memory.grant.limits")
        texts = [data.get("embedding", ""), data.get("source_conv", "")]
        if not all(isinstance(value, str) for value in texts) or not isinstance(data.get("compaction", False), bool):
            raise GatewaySessionError("register_session: a memory grant is malformed", code="memory.grant.malformed")
        return cls(folder=folder, instructions=instructions, max_profile_chars=numbers[0], max_facts=numbers[1],
                   embedding=texts[0], source_conv=texts[1], compaction=data.get("compaction", False))
