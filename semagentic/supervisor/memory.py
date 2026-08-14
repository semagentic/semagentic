"""What the supervisor remembers between runs, and the settings it applies.

One file, ``~/.semagentic/memory/supervisor.json``, holding both. It survives
every session and every agent, because what it records is the install rather
than a run of it:

* **Memory.** ``agent_zero`` is the agent this supervisor starts. It is written
  the first time one is minted, which is what makes an agent outlive the
  process that created it — an id nothing recorded cannot be found again, since
  ids are minted unguessably and no id is special.
* **Settings.** What the install runs with — the image, the workspace root, the
  egress allowlist — each of which is also an environment variable. Distinct
  from an agent's own config (:class:`~semagentic.config.AgentConfig`), which is
  per-session and goes to the runtime; a setting here is per-install and does
  not.

The two are resolved differently, and deliberately. ``agent_zero`` is read from
this file directly: it is not a setting, and a stray variable in a shell should
not be able to point a session at another agent's files. Every setting below is
resolved through the environment instead — ``apply_to_environment`` fills in the
variables nothing has already set, so an explicit variable still wins over the
file, and the processes the supervisor starts inherit the result without any of
them having to learn where this file lives.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Mapping, MutableMapping, Optional

from ..runtime.errors import EigenError

HOME_ENV = "SEMAGENTIC_HOME"
_DEFAULT_HOME = ".semagentic"
_MEMORY_DIR = "memory"
_CONFIG_FILE = "supervisor.json"

AGENT_ZERO_KEY = "agent_zero"

# Every setting this file can carry, and the variable that overrides each. The
# variable is the one the reading code already consults, so a setting reaches
# its reader by being put in the environment rather than by that reader
# learning about this file — including readers in other processes, which
# inherit the environment the supervisor was given.
#
# What is deliberately absent, and why. Every ``DEBUG_``-prefixed variable is
# out by definition: the prefix says the variable is not part of what a user
# configures, and a key for one here would say the opposite. ``XDG_CONFIG_HOME``
# is not this project's variable — it names a standard directory other software
# honors too, and a file of ours must not move it. ``SEMAGENTIC_HOME`` locates
# this file, so it cannot be configured by it.
SETTINGS: Dict[str, str] = {
    "workspace_root": "AGENT_WORKSPACE_ROOT",
    "runtime_image": "AGENT_RUNTIME_IMAGE",
    "container_cli": "CONTAINER_CLI",
    "egress_allowlist": "GATEWAY_EGRESS_ALLOWLIST",
    "openai_base_url": "OPENAI_BASE_URL",
    "anthropic_base_url": "ANTHROPIC_BASE_URL",
    "ollama_base_url": "OLLAMA_BASE_URL",
    "keyring_backend": "PYTHON_KEYRING_BACKEND",
    "log_output_type": "LOG_OUTPUT_TYPE",
    "log_path": "LOG_PATH",
}


def semagentic_home() -> Path:
    """The folder this install keeps everything in."""
    override = os.environ.get(HOME_ENV)
    if override:
        return Path(override).expanduser()
    return Path.home() / _DEFAULT_HOME


def memory_dir() -> Path:
    return semagentic_home() / _MEMORY_DIR


def config_path() -> Path:
    return memory_dir() / _CONFIG_FILE


class SupervisorMemory:
    """The supervisor's own file: what it remembers, and the settings it applies."""

    def __init__(self, data: Optional[Mapping] = None):
        # Kept whole. A key this version does not know is one a newer version
        # wrote, or one a user added, and saving must not drop it.
        self.data: Dict = dict(data or {})

    @classmethod
    def load(cls) -> "SupervisorMemory":
        """Read the file, or start empty.

        An unreadable or malformed file is treated as absent rather than
        fatal. What it holds are defaults and one id; refusing to start over a
        stray character would make a session depend on a file the user may
        never have opened.
        """
        try:
            data = json.loads(config_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        return cls(data if isinstance(data, dict) else None)

    # -- memory ------------------------------------------------------------

    @property
    def agent_zero(self) -> Optional[str]:
        value = self.data.get(AGENT_ZERO_KEY)
        return value.strip() if isinstance(value, str) and value.strip() else None

    @agent_zero.setter
    def agent_zero(self, agent_id: str) -> None:
        self.data[AGENT_ZERO_KEY] = agent_id

    def save(self) -> None:
        path = config_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(self.data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
        except OSError as e:
            raise EigenError(f"could not write the supervisor's memory at {path}: {e}")

    # -- settings ----------------------------------------------------------

    def apply_to_environment(self, env: Optional[MutableMapping[str, str]] = None) -> None:
        """Put the settings this file carries into the environment.

        Only where nothing has set them already, which is the whole of the
        precedence rule: an environment variable — including one from
        ``.env.local`` — beats the file, and the file beats the compiled-in
        default that each reader falls back to.

        Called once at a process's entry point, before anything reads a
        setting and before any child process is started.
        """
        target = os.environ if env is None else env
        for key, variable in SETTINGS.items():
            if variable in target:
                continue
            value = self.data.get(key)
            if value is None or value == "":
                continue
            target[variable] = str(value)


def apply_settings_to_environment() -> None:
    """Load the file and apply its settings. The whole of what an entry point does."""
    SupervisorMemory.load().apply_to_environment()
