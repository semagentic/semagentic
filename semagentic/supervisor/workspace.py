"""Where an agent's files live on this machine.

Every agent works in a folder of its own under ``~/.semagentic/workspace``, and
that folder is the only host path its sandbox is given (architecture §1.1). The
directory the user happened to run the command from is not it: an agent's reach
is granted by the supervisor, not inherited from a shell's cwd, and two agents
that share a folder can read and overwrite each other's work.

Every id is minted the same way, and no id is special. Which agent a supervisor
runs is therefore not something it can work out from what is on disk — it is
remembered, in ``supervisor.json`` (see :mod:`.memory`). The folders are never
deleted, so an agent's work is where it left it the next time that agent runs.

An agent's *config* — the model it runs, what it may call — lives beside its
workspace rather than in it, at ``agents/<agent_id>.json``. Beside, because the
agent can write in its workspace, and a config an agent can rewrite is one it
can widen.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from ..runtime.errors import EigenError
from .memory import semagentic_home

WORKSPACE_ROOT_ENV = "AGENT_WORKSPACE_ROOT"


def workspace_root() -> Path:
    """The folder the per-agent workspaces sit under."""
    override = os.environ.get(WORKSPACE_ROOT_ENV)
    if override:
        return Path(override).expanduser()
    return semagentic_home() / "workspace"


def mint_agent_id() -> str:
    """A new agent's id.

    Unguessable rather than counted: an id names a workspace, so reusing one
    hands a new agent the last one's files.
    """
    return uuid.uuid4().hex


def agent_workspace(agent_id: str) -> Path:
    """The folder agent ``agent_id`` works in. Does not create it."""
    return workspace_root() / agent_id


def agent_config_path(agent_id: str) -> Path:
    """That agent's own settings file. Need not exist; absent means defaults."""
    return _agents_dir() / f"{agent_id}.json"


def agent_defaults_path() -> Path:
    """What every agent starts from, before its own file.

    Beside the per-agent files rather than in a config directory elsewhere:
    one install, one place. Agent ids are 32 hex characters, so the name
    cannot collide with one.
    """
    return _agents_dir() / "defaults.json"


def _agents_dir() -> Path:
    return semagentic_home() / "agents"


def prepare_agent_workspace(agent_id: str) -> Path:
    """Create the agent's folder if this is its first run, and return it.

    Done before the runtime starts rather than by the runtime itself. The
    container backend bind-mounts this path, and a path the daemon finds
    missing it creates as root, leaving the agent a workspace it cannot write
    to. A runtime started as a plain process needs the folder just as much: it
    roots its file tools there.
    """
    path = agent_workspace(agent_id)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise EigenError(f"could not create the agent's workspace at {path}: {e}")
    return path
