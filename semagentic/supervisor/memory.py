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

A setting reaches its reader through the environment: ``apply_to_environment``
writes the recognized variables at a process's entry point, and the processes
the supervisor starts inherit them without any of them having to learn where
this file lives.

Written, and also **unwritten**. A recognized variable the files do not set is
removed from the environment, so the reader falls back to its compiled default
rather than to whatever the shell that launched us happened to hold. This is the
point of the mechanism, not a detail of it: a value inherited from a shell is an
input nobody declared, and one of these decides whether the agent runs in a
container at all. Only two files may speak — this one, and ``.env.local`` in the
directory the command was run from, which fills in what this one leaves unset.

``agent_zero`` is not a setting and never travels this way. It is read from this
file directly, so no variable anywhere can point a session at another agent's
files.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Mapping, MutableMapping, Optional

from ..gateway.bind import GATEWAY_BIND_ENV
from ..runtime.errors import EigenError
from ..startup_env import parse_env_file
from .backends import BACKEND_ENV
from .launcher import RUNTIME_SOURCE_ENV

HOME_ENV = "SEMAGENTIC_HOME"
_DEFAULT_HOME = ".semagentic"
_MEMORY_DIR = "memory"
_CONFIG_FILE = "supervisor.json"

AGENT_ZERO_KEY = "agent_zero"

# The file a project directory may use to fill in what the install file leaves
# unset. It loses to the install file: a directory the user happened to run in
# must not be able to overrule the machine's own settings.
ENV_FILE = ".env.local"

# Every setting this file can carry, and the variable each one is written to.
# The variable is the one the reading code already consults, so a setting
# reaches its reader by being put in the environment — including readers in
# other processes, which inherit what the supervisor was given.
#
# ``DEBUG_``-prefixed variables have no key here on purpose: the prefix says the
# variable is not part of what a user configures. They are still *recognized*
# (see ``RECOGNIZED`` below), so a shell cannot set one either — ``.env.local``
# is where a debugging session declares it.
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


# The variables the code reads and this layer therefore owns. Owning one means
# both halves: writing it when a file sets it, and clearing it when neither
# does. ``HOME_ENV`` is absent because it locates the files themselves, and
# clearing it would be sawing the branch off.
RECOGNIZED = tuple(SETTINGS.values()) + (
    BACKEND_ENV,
    RUNTIME_SOURCE_ENV,
    GATEWAY_BIND_ENV,
)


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
        """Make the environment say what the files say, and nothing else.

        For each recognized variable: this file's value, else ``.env.local``'s,
        else *removed*. Removing is the half that matters — a variable left
        standing is one the shell set, and the reader cannot tell the
        difference. Clearing it puts the reader on its compiled default, which
        is a value this project chose.

        Called once at a process's entry point, before anything reads a setting
        and before any child process is started, so the children inherit the
        same answer.
        """
        target = os.environ if env is None else env
        declared = self._declared_values()
        for variable in RECOGNIZED:
            value = declared.get(variable)
            if value:
                target[variable] = str(value)
            else:
                target.pop(variable, None)

    def _declared_values(self) -> Dict[str, str]:
        """What the two files say, by variable name. This one wins."""
        values = dict(_env_file_values())
        for key, variable in SETTINGS.items():
            value = self.data.get(key)
            if value is not None and value != "":
                values[variable] = str(value)
        return values


def _env_file_values() -> Dict[str, str]:
    """What ``.env.local`` in the current directory declares, if it is there.

    Read rather than merged wholesale: only the recognized variables are used,
    so a name this project does not know cannot reach a child process through
    it.
    """
    path = Path.cwd() / ENV_FILE
    if not path.is_file():
        return {}
    try:
        return parse_env_file(path)
    except OSError:
        return {}


def apply_settings_to_environment() -> None:
    """Load the file and apply its settings. The whole of what an entry point does."""
    SupervisorMemory.load().apply_to_environment()
