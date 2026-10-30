"""A project folder: creating one, opening one, and keeping it to one server.

A project is a folder the user chose::

    <project>/
      workflow.yaml        the authored workflow; the editor saves here
      sources/<node>/      what each node is given, read-only, at /src
      system/              this project's settings and its known models list
      .semagentic/         what running it produces; ignored by git
        instance.json      the instance id, and the port it last served on
        serve.lock         held by the one server running this project

The layout below ``.semagentic/`` is :mod:`semagentic.graph.layout`'s. What is
here is the part a server needs before it can resolve any of that: which folder
it is, which instance it is, and that nothing else is serving it.

**The instance id names the project outside its folder.** Docker objects and
the keychain store are scoped by it, so it is minted once, when the project is
created, and kept for good: a reset leaves it, and so do moving the folder and
running ``init`` on it again.
It is a slug of the folder name plus random hex, because a folder name alone is
not unique — two projects called ``work``, or two users on one Docker daemon
who both called theirs ``gameday``.

**One server per project.** Two would share the instance id and with it every
Docker name, so the second would remove the first one's proxy and networks.
``serve.lock`` is held for the life of the process that serves the project.
"""

from __future__ import annotations

import json
import re
import secrets
import socket
import threading
from dataclasses import replace
from pathlib import Path
from typing import Optional

from ..constants import HOME_DIR_NAME
from ..graph.workflow_config import write_workflow
from ..home import INSTANCE_FILE, project_root, semagentic_home, set_project
from ..relay.spec import default_channel_spec
from ..runtime.errors import EigenError
from ..supervisor.channel_store import write_channel_config
from ..supervisor.models import seed_known_models
from ..mcp.store import write_server
from ..supervisor.transport import DEFAULT_SUPERVISOR_PORT
from ..supervisor.workspace import LOCK_FILE, SOURCES_DIR, WORKFLOW_FILE, delete_project_files
from .project_file import ProjectFile, load_project_file


# Written into ``.semagentic/`` rather than the project's own ``.gitignore``:
# it ignores the folder it sits in, so a project under git never commits its
# runtime state, and the user's own ignore file is left alone.
_STATE_GITIGNORE = "*\n"

_SLUG_UNSAFE = re.compile(r"[^a-z0-9_-]+")

# Held while ``instance.json`` is read and rewritten for the first-attach mark,
# because each client connection is attached on a thread of its own.
_instance_lock = threading.Lock()

# The descriptor ``serve.lock`` is held open on. Module-level because the lock
# lasts exactly as long as the process: it is released when the process exits,
# however it exits.
_lock_handle = None


def is_project(directory: Path) -> bool:
    """Whether ``directory`` has been made a project by :func:`init_project`."""
    return (Path(directory) / HOME_DIR_NAME / INSTANCE_FILE).is_file()


def init_project(directory, source=None) -> Path:
    """Make ``directory`` a project, from the project file at ``source`` if given.

    The folder may already exist and hold other files — a git repository, say.
    Those are left as they are.

    A folder that is already a project is cleared and made again: its workflow,
    sources, settings and state go, as in a reset, and what the project file
    holds is written in their place. Its instance id is kept, because the
    keychain store is named by it and a new id would orphan every key stored
    for the project.
    A project a server is running is refused instead, since that server is
    reading and writing the files this would delete.

    A folder that is not a project may not hold a ``workflow.yaml``: nothing
    says semagentic wrote it, and creating over it would replace a workflow
    somebody wrote.

    ``source`` is read before anything is deleted, so a file that is missing or
    does not load leaves the folder as it was.

    Each channel the file configures is stored with this build's own keychain
    entry and provider hosts, the file's admission, and nobody admitted. Each
    MCP server is stored as configured and unapproved.
    """
    root = Path(directory).expanduser().resolve()
    target = root / WORKFLOW_FILE
    existing = is_project(root)
    if not existing and target.exists():
        raise EigenError(f"{target} already exists. Move it aside, or choose another folder", code="root.project.already_exists_move_aside")

    project_file = ProjectFile()
    if source is not None:
        source_path = Path(source).expanduser()
        if not source_path.is_file():
            raise EigenError(f"there is no project file at {source_path}", code="root.project.no_project_file")
        project_file = load_project_file(source_path)
    graph = project_file.graph

    if existing:
        if _being_served(root):
            raise EigenError(f"{root} is being served. Stop its server before running init on it", code="root.project.being_served_stop_server")
        delete_project_files(root)

    state = root / HOME_DIR_NAME
    try:
        state.mkdir(parents=True, exist_ok=True)
        (state / ".gitignore").write_text(_STATE_GITIGNORE, encoding="utf-8")
        for name in sorted(graph.nodes):
            (root / SOURCES_DIR / name).mkdir(parents=True, exist_ok=True)
        (root / SOURCES_DIR).mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise EigenError(f"could not create the project at {root}: {e}", code="root.project.could_not_create_project")
    write_workflow(graph, target)
    seed_known_models(root)
    for channel in sorted(project_file.channels):
        settings = project_file.channels[channel]
        spec = replace(default_channel_spec(channel), admission=settings.admission, rendering=settings.rendering)
        write_channel_config(spec, home=state)
    for server in project_file.mcp_servers:
        write_server(server, home=state)
    if not existing:
        _write_instance(state, {"id": new_instance_id(root), "port": None})
    return root


def open_project(directory) -> Path:
    """Point this process at the project in ``directory``, or say why it is not one."""
    root = Path(directory).expanduser().resolve()
    if not is_project(root):
        raise EigenError(
            f"{root} is not a semagentic project. Create one with: semagentic init {root}", code="root.project.not_semagentic_project_create"
        )
    set_project(root)
    return root


def lock_project() -> None:
    """Hold this project's server lock until the process exits, or refuse."""
    global _lock_handle
    path = semagentic_home() / LOCK_FILE
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows, where this runs under WSL2
        return
    handle = open(path, "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise EigenError(f"another semagentic server is already serving {project_root()}", code="root.project.another_semagentic_server_already")
    _lock_handle = handle


def _being_served(root: Path) -> bool:
    """Whether a server holds the lock of the project at ``root``."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows, where this runs under WSL2
        return False
    try:
        handle = open(root / HOME_DIR_NAME / LOCK_FILE, "r+")
    except OSError:
        # No lock file is a project no server has ever locked.
        return False
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        # Closing the descriptor releases the lock this just took.
        handle.close()
    return False


def claim_first_attach() -> bool:
    """True for the first client ever to attach to this project, and never again.

    A new project's keychain store is empty, and a client that knows it is the
    first to arrive offers to fill it. Recorded in ``instance.json`` rather than
    in the browser, because it is a fact about the project: a second browser,
    or the same one on another port, is not attaching to a new project.
    """
    with _instance_lock:
        state = semagentic_home()
        data = _read_instance(state)
        if data.get("attached"):
            return False
        data["attached"] = True
        _write_instance(state, data)
        return True


def new_instance_id(root: Path) -> str:
    """A Docker-safe id: the folder name as a slug, and random hex after it."""
    slug = _SLUG_UNSAFE.sub("-", root.name.lower()).strip("-_")[:32] or "project"
    return f"{slug}-{secrets.token_hex(3)}"


def listen_address(explicit: Optional[str]) -> str:
    """Where to listen: the address asked for, else the port this project last used.

    A port that stays the same is worth keeping. The browser's saved job
    history is per origin, and an origin includes the port, so a new port
    every run would start every run with an empty history; and an SSH tunnel
    is written against a port. When the remembered port is taken — by another
    project, say — a free one is chosen and remembered instead.
    """
    if explicit:
        return explicit
    state = semagentic_home()
    data = _read_instance(state)
    remembered = data.get("port") if isinstance(data.get("port"), int) else DEFAULT_SUPERVISOR_PORT
    port = remembered if _port_free(remembered) else _free_port()
    if port != data.get("port"):
        data["port"] = port
        _write_instance(state, data)
    return f"127.0.0.1:{port}"


def _port_free(port: int) -> bool:
    try:
        with socket.create_server(("127.0.0.1", port)):
            return True
    except OSError:
        return False


def _free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as probe:
        return probe.getsockname()[1]


def _read_instance(state: Path) -> dict:
    try:
        data = json.loads((state / INSTANCE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_instance(state: Path, data: dict) -> None:
    path = state / INSTANCE_FILE
    temporary = path.with_suffix(".json.tmp")
    with open(temporary, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(data, indent=2) + "\n")
    temporary.replace(path)
