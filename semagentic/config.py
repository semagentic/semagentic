"""Configuration.

``AppConfig`` collects the knobs the engine needs. Settings are resolved in
a layered precedence order (higher wins):

  1. CLI flags (applied by the caller after ``load``)
  2. ``.semagentic/settings.json`` (project, walked up from cwd)
  3. ``~/.config/semagentic/settings.json`` (user)
  4. Compiled-in defaults

API keys are never read from these files — only from the environment
(``ANTHROPIC_API_KEY`` / ``OPENAI_API_KEY``); secrets live in the OS
keychain / env, not config.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

PROJECT_DIR = ".semagentic"
SETTINGS_FILE = "settings.json"

# Permission modes, mirroring the original ``permissions`` string field.
PERMISSION_ASK = "ask"          # approve each mutating tool call
PERMISSION_AUTO = "auto"        # auto-approve everything
PERMISSION_PLAN = "plan"        # read-only; refuse mutations (simplified)


@dataclass
class AppConfig:
    model: str = "qwen3.5"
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
    ollama_base_url: str = "http://localhost:11434"
    stream_chunk_timeout_secs: int = 120

    # Non-persisted runtime context.
    working_dir: str = field(default_factory=lambda: os.getcwd())

    # -- loading --------------------------------------------------------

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
    def load(cls, cwd: Optional[str] = None) -> "AppConfig":
        cfg = cls()
        cfg.working_dir = cwd or os.getcwd()

        # Load local dotenv-style files for runtime credentials (best effort).
        # Existing process env vars always win.
        cls._load_local_env_files(Path(cfg.working_dir))

        # 3. user settings
        up = cls._user_settings_path()
        if up.is_file():
            cfg._merge_file(up)
        # 2. project settings (nearest last, so it wins)
        for p in cls._project_settings_paths(Path(cfg.working_dir)):
            cfg._merge_file(p)
        return cfg

    @staticmethod
    def _load_local_env_files(start: Path) -> None:
        """Best-effort dotenv loader for `.env.local` and `.env`.

        Walks up from `start` and loads files farthest->nearest so closer files
        override farther ones, while never overriding an already-set process env.
        """
        names = (".env.local", ".env")
        found: List[Path] = []
        cur = start.resolve()
        while True:
            for name in names:
                p = cur / name
                if p.is_file():
                    found.append(p)
            if cur.parent == cur:
                break
            cur = cur.parent
        found.reverse()
        for p in found:
            AppConfig._merge_env_file(p)

    @staticmethod
    def _merge_env_file(path: Path) -> None:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines:
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            key = k.strip()
            if not key:
                continue
            # Keep simple dotenv semantics and strip surrounding quotes.
            val = v.strip()
            if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
                val = val[1:-1]
            if key not in os.environ:
                os.environ[key] = val

    def _merge_file(self, path: Path) -> None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        for k, v in data.items():
            if hasattr(self, k) and k not in ("working_dir",):
                setattr(self, k, v)

    def apply_cli_overrides(self, **overrides) -> None:
        """Apply CLI flags last (highest precedence). Ignores ``None`` values."""
        for k, v in overrides.items():
            if v is not None and hasattr(self, k):
                setattr(self, k, v)
