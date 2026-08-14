"""The agent's configuration.

``AgentConfig`` collects the knobs one agent session runs with — the model, its
limits, the tools it may call. It is per-session and changeable mid-session, and
it is the one config object handed to the runtime, so nothing belongs in it that
the sandboxed half must not see. What the *install* runs with is separate and
lives in the supervisor's settings (:mod:`semagentic.supervisor.memory`).

Resolved in a layered precedence order (higher wins):

  1. CLI flags (applied by the caller after ``load``)
  2. ``.semagentic/settings.json`` (project, walked up from cwd)
  3. ``~/.config/semagentic/settings.json`` (user)
  4. Compiled-in defaults

API keys are never read from these files. Secrets live in the OS keychain,
not in config or ``.env`` files.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import List, Optional

PROJECT_DIR = ".semagentic"
SETTINGS_FILE = "settings.json"

# Permission modes, mirroring the original ``permissions`` string field.
PERMISSION_ASK = "ask"          # approve each mutating tool call
PERMISSION_AUTO = "auto"        # auto-approve everything
PERMISSION_PLAN = "plan"        # read-only; refuse mutations (simplified)

# The fields nobody outside the supervisor may set. Everything else in
# ``AgentConfig`` is what a user chooses, so the exception is the thing worth
# naming — and naming it once, next to the field, is what keeps a settings file
# and a client payload from disagreeing about it.
SUPERVISOR_OWNED = frozenset({"working_dir"})


@dataclass
class AgentConfig:
    model: str = "claude-sonnet-5"
    max_tokens: int = 8192
    permissions: str = PERMISSION_ASK
    system_prompt: str = ""            # extra text appended to the base prompt
    thinking_budget: Optional[int] = None
    temperature: Optional[float] = None
    max_iterations: int = 200
    context_management: str = "auto"  # auto|off: compact history when context gets large
    max_history_messages: int = 80
    max_history_chars: int = 120_000
    context_overflow_retries: int = 2
    allowed_tools: Optional[List[str]] = None
    disallowed_tools: Optional[List[str]] = None
    stream_chunk_timeout_secs: int = 120

    # Non-persisted runtime context: the folder the agent works in, which the
    # supervisor assigns. Before it answers, this holds the directory this
    # process started in — the directory project settings are read from.
    working_dir: str = field(default_factory=lambda: os.getcwd())

    # -- loading --------------------------------------------------------

    @classmethod
    def settable_fields(cls) -> frozenset:
        """The fields a settings file or a client payload may set.

        Derived from the dataclass rather than listed, so a field added above
        needs no second edit somewhere else to take effect — and cannot be
        half-added, honored from one source and dropped by the other.
        """
        return frozenset(f.name for f in fields(cls)) - SUPERVISOR_OWNED

    @staticmethod
    def _user_settings_path() -> Path:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(Path.home(), ".config")
        return Path(base) / "semagentic" / SETTINGS_FILE

    @staticmethod
    def _project_settings_paths(start: Path) -> List[Path]:
        """Walk up from ``start`` collecting ``.semagentic/settings.json`` files,
        nearest last so nearer settings win when merged in order."""
        found = []
        cur = start.resolve()
        while True:
            candidate = cur / PROJECT_DIR / SETTINGS_FILE
            if candidate.is_file():
                found.append(candidate)
            if cur.parent == cur:
                break
            cur = cur.parent
        found.reverse()  # farthest first, nearest last
        return found

    @classmethod
    def load(cls, cwd: Optional[str] = None) -> "AgentConfig":
        cfg = cls()
        cfg.working_dir = cwd or os.getcwd()

        # 3. user settings
        up = cls._user_settings_path()
        if up.is_file():
            cfg._merge_file(up)
        # 2. project settings (nearest last, so it wins)
        for p in cls._project_settings_paths(Path(cfg.working_dir)):
            cfg._merge_file(p)
        return cfg

    def _merge_file(self, path: Path) -> None:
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

    def apply_cli_overrides(self, **overrides) -> None:
        """Apply CLI flags last (highest precedence). Ignores ``None`` values."""
        for k, v in overrides.items():
            if v is not None and hasattr(self, k):
                setattr(self, k, v)
