"""Where this install keeps its files.

One function, in a module of its own because both halves of the system need it
and they may not import each other. The supervisor resolves the graph, the
workspaces and its own settings against this; the logger resolves where the log
goes. The logger runs in every process, including the sandboxed runtime, so
reaching into ``semagentic.supervisor`` for the answer would pull the supervisor
into the sandbox image behind it.

Standard library only, for the same reason.
"""

from __future__ import annotations

import os
from pathlib import Path

HOME_ENV = "SEMAGENTIC_HOME"
_DEFAULT_HOME = ".semagentic"


def semagentic_home() -> Path:
    """The folder this install keeps everything in.

    ``SEMAGENTIC_HOME`` moves it, and is the one variable outside the settings
    scheme in :mod:`semagentic.supervisor.memory`: it locates the file those
    settings are read from, so clearing it would saw off the branch.
    """
    override = os.environ.get(HOME_ENV)
    if override:
        return Path(override).expanduser()
    return Path.home() / _DEFAULT_HOME
