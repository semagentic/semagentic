"""A node's configuration.

``AgentConfig`` collects the knobs one node's session runs with — the model, its
limits, the tools it may call. It is per-session and changeable mid-session, and
it is the one config object handed to the runtime, so nothing belongs in it that
the sandboxed half must not see. What the *install* runs with is separate and
lives in the supervisor's settings (:mod:`semagentic.supervisor.memory`).

Resolved in a layered precedence order (higher wins):

  1. what this run asked for — a flag on the command line
    2. ``config`` in the node's entry in the project's ``workflow.yaml``
    3. ``defaults`` in the project's ``workflow.yaml`` — what every node starts from
  4. Compiled-in defaults

The chain is resolved by the supervisor, which is the process that knows which
node it is scheduling and where the install keeps things. This module therefore
discovers nothing: it holds the fields and merges what it is handed.

A node's *prompt* is authored in the workflow document, then copied into the
node's own workspace, where only that node can read it, and the runtime assembles
it there (:func:`semagentic.runtime.server.build_system_prompt`).

The directory the command was run in decides none of it. A node works in a
folder of its own and cannot see that directory, so a settings file sitting
there would configure a node with no access to it.

API keys are never read from these files. Secrets live in the OS keychain,
not in config or ``.env`` files.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Dict, List, Optional

# What is done with a conversation that outgrows the model's context window.
# ``compaction`` summarises the oldest turns and keeps the recent ones, and is
# also what lets an overflow be retried instead of ending the turn;
# ``default`` sends the history as it stands and leaves the outcome to the
# provider. The older spellings are still read (see ``context_mode``), because a
# node spec written before these names existed must not quietly lose its
# compaction.
CONTEXT_COMPACTION = "compaction"
CONTEXT_DEFAULT = "default"
_CONTEXT_ALIASES = {"auto": CONTEXT_COMPACTION, "off": CONTEXT_DEFAULT}


def context_mode(value) -> str:
    """One of the two context modes, whichever spelling was written down."""
    text = str(value or "").strip().lower()
    return _CONTEXT_ALIASES.get(text, text) or CONTEXT_COMPACTION


# Permission modes, mirroring the original ``permissions`` string field.
PERMISSION_ASK = "ask"          # approve each mutating tool call
PERMISSION_AUTO = "auto"        # auto-approve everything
PERMISSION_PLAN = "plan"        # read-only; refuse mutations (simplified)

# The fields nobody outside the supervisor may set. Everything else in
# ``AgentConfig`` is what a user chooses, so the exception is the thing worth
# naming — and naming it once, next to the field, is what keeps a settings file
# and a client payload from disagreeing about it.
SUPERVISOR_OWNED = frozenset({"working_dir", "source_dir", "published_dirs", "publish_dir", "rendering"})


@dataclass
class AgentConfig:
    model: str = "gpt-5.6-luna"
    # Where the server serving :attr:`model` listens, for a model served on
    # this machine. It is a node's rather than the install's because a graph
    # may hold two nodes on two engines on two ports, and one variable cannot
    # be both addresses. Unset leaves the provider on ``OPENAI_BASE_URL`` or
    # ``OLLAMA_BASE_URL`` and then its own default, which is what a hosted
    # model wants and what every node had before there was a field to set.
    base_url: Optional[str] = None
    # The cap on one response. Every provider is told it, so a model that would
    # ramble is stopped at a length the user chose rather than at the provider's.
    max_tokens: int = 32768
    permissions: str = PERMISSION_ASK
    # Whether the model may reason before it answers, and how much, in one
    # field because they are one question. Three states, and there is no fourth:
    # unset leaves it to the model's own default, ``0`` asks for none, and a
    # positive number is a budget to think within. A second boolean beside this
    # could disagree with it, and one of the two would have to lose.
    thinking_budget: Optional[int] = None
    # How deeply to think, by name, for a model that takes named levels instead
    # of a budget (see ``ThinkingCapabilities.levels``). Unset leaves the
    # model's default level. A budget and a level both say how much, so a model
    # is given one or the other, never both.
    thinking_level: Optional[str] = None
    temperature: Optional[float] = None
    max_iterations: int = 200
    context_management: str = CONTEXT_COMPACTION  # compaction|default
    max_history_messages: int = 80
    # Characters of history kept before compaction. Unset means the budget is
    # worked out from the model's context window: from the known models' table
    # when the supervisor resolves the config, else from what the provider
    # reports, else a fixed default. A number set here is used as given.
    max_history_chars: Optional[int] = None
    context_overflow_retries: int = 2
    allowed_tools: Optional[List[str]] = None
    disallowed_tools: Optional[List[str]] = None
    stream_chunk_timeout_secs: int = 120

    # Non-persisted runtime context: the folder the agent works in, which the
    # supervisor assigns. Before it answers, this holds the directory this
    # process started in, which nothing else reads.
    working_dir: str = field(default_factory=lambda: os.getcwd())

    # The read-only folder of sources this node may read and run, assigned by
    # the supervisor, and empty for a node that has none. It is a second path
    # rather than somewhere under ``working_dir`` because the node may not write
    # it: what the author put there serves every run, and a run that could
    # change it would be changing the next one's inputs.
    source_dir: str = ""

    # The published folders this node may read, by the name of the task that
    # publishes each, assigned by the supervisor from the node's
    # ``uses_files_from``. Read-only, like ``source_dir``: what is published
    # serves every conversation, and only root replaces it.
    published_dirs: Dict[str, str] = field(default_factory=dict)

    # The folder this node writes what it publishes in, assigned by the
    # supervisor to a node whose ``publishes`` is on. Empty for every other
    # node. Root makes it before the node starts and publishes it after each
    # pass.
    publish_dir: str = ""

    # How the conversation's channel shows visuals, one of
    # ``graph.rendering.RENDERINGS``, assigned by the supervisor from the
    # workflow's input. Empty for a runtime started without one, whose system
    # prompt then says nothing about visuals.
    rendering: str = ""

    # -- loading --------------------------------------------------------

    @classmethod
    def settable_fields(cls) -> frozenset:
        """The fields a settings file or a client payload may set.

        Derived from the dataclass rather than listed, so a field added above
        needs no second edit somewhere else to take effect — and cannot be
        half-added, honored from one source and dropped by the other.
        """
        return frozenset(f.name for f in fields(cls)) - SUPERVISOR_OWNED

    def merge_file(self, path: Path) -> None:
        """Merge a settings file over this config. A missing one changes nothing."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        settable = self.settable_fields()
        for k, v in data.items():
            if k in settable:
                setattr(self, k, v)

    @classmethod
    def from_dict(cls, data: dict) -> "AgentConfig":
        """Rebuild a config another process already resolved.

        Values are taken as given. Settings files were read where the session
        was started, and a sandbox must not re-read them: it may not have them,
        and if it does they may not be the ones the user's session was built
        from.
        """
        cfg = cls()
        for key, value in (data or {}).items():
            if hasattr(cfg, key):
                setattr(cfg, key, value)
        return cfg

    def apply_overrides(self, overrides: dict) -> None:
        """Apply the highest layer: what this run asked for, explicitly.

        Only settable fields, so this is safe to hand a payload that arrived
        from another process.
        """
        settable = self.settable_fields()
        for k, v in (overrides or {}).items():
            if k in settable:
                setattr(self, k, v)
