"""Where this project keeps its files.

A project is a folder the user chose. Its top holds what the user authored —
``workflow.yaml`` and ``sources/`` — and ``.semagentic/`` inside it holds what
running it produces: the job directories, the logs, channel state, the proxy's
session file and the project's own settings. :func:`project_root` answers the
first and :func:`semagentic_home` the second.

One module, of its own, because both halves of the system need it and they may
not import each other. The supervisor resolves the workflow document, the
workspaces and its own settings against this; the logger resolves where the log
goes. The logger runs in every process, including the sandboxed runtime, so
reaching into ``semagentic.supervisor`` for the answer would pull the
supervisor into the sandbox image behind it.

Standard library only, for the same reason.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from .constants import HOME_DIR_NAME

# What identifies one project to everything outside its folder — Docker names
# and labels, the keychain store — written into ``.semagentic/`` when the
# project is created.
INSTANCE_FILE = "instance.json"

# The project this process was pointed at. Set once, at an entry point, before
# anything resolves a path against it: ``semagentic serve`` sets it, a child
# supervisor sets it from its ``configure`` frame, and a test isolating itself
# from the developer's own files sets it too.
#
# There is no default and no environment variable. The project locates the
# settings file, so it has to be resolved before any setting exists, and a
# process that guessed one would read and write files in a folder nobody chose.
_project: Optional[Path] = None


def project_root() -> Path:
    """The project folder: ``workflow.yaml``, ``sources/`` and ``.semagentic/``."""
    if _project is None:
        raise RuntimeError("this process was not given a semagentic project")
    return _project


def semagentic_home() -> Path:
    """The project's state folder, ``<project>/.semagentic``."""
    return project_root() / HOME_DIR_NAME


def set_project(path) -> None:
    """Point this process at the project in ``path``. ``None`` clears it.

    Call it once, at an entry point. Anything that already resolved a path
    against the previous answer keeps that path, which now points into a
    different project.
    """
    global _project
    _project = None if path is None else Path(path).expanduser().resolve()


def instance_id() -> str:
    """This project's instance id, as written when it was created.

    The name Docker objects and the keychain store are scoped by, so two
    projects on one machine — or two users on one Docker daemon — never share
    a proxy, a network or a store.
    """
    path = semagentic_home() / INSTANCE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise RuntimeError(f"{project_root()} is not a semagentic project: cannot read {path} ({e})")
    value = data.get("id") if isinstance(data, dict) else None
    if not isinstance(value, str) or not value:
        raise RuntimeError(f"{path} names no instance id")
    return value


def current_instance_id() -> Optional[str]:
    """The instance id, or ``None`` when this process has no project to read one from."""
    try:
        return instance_id()
    except RuntimeError:
        return None
