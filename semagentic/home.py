"""Where this install keeps its files.

One function, in a module of its own because both halves of the system need it
and they may not import each other. The supervisor resolves the workflow
document, the workspaces and its own settings against this; the logger resolves
where the log goes. The logger runs in every process, including the sandboxed
runtime, so reaching into ``semagentic.supervisor`` for the answer would pull
the supervisor into the sandbox image behind it.

Standard library only, for the same reason.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .constants import HOME_DIR_NAME

# The install this process was pointed at, if it was pointed at one. Set once,
# at an entry point, before anything resolves a path against it: the
# supervisor's ``--home`` flag sets it, and so does a test isolating itself from
# the developer's own install.
#
# There is no environment variable for this. It locates the settings file, so it
# has to be resolved before any setting exists, and a variable a shell could set
# would let the shell choose which install every other setting is read from.
_home: Optional[Path] = None


def semagentic_home() -> Path:
    """The folder this install keeps everything in."""
    if _home is not None:
        return _home
    return Path.home() / HOME_DIR_NAME


def set_home(path) -> None:
    """Point this process at ``path``. ``None`` restores the default.

    Call it once, at an entry point. Anything that already resolved a path
    against the previous answer keeps that path, which now points into a
    different install.
    """
    global _home
    _home = None if path is None else Path(path).expanduser()
