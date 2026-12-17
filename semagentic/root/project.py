"""A project folder: creating one, opening one, and keeping it to one server.

A project is a folder the user chose::

    <project>/
      workflow.yaml        the authored workflow; the editor saves here
      docs/<node>/         documents indexed on the host for the node
      system/              this project's settings and its known models list
      .semagentic/         what running it produces; ignored by git
        instance.json      the instance id, and the port it last served on
        serve.lock         held by the one server running this project

The layout below ``.semagentic/`` is :mod:`semagentic.graph.layout`'s. What is
here is the part a server needs before it can resolve any of that: which folder
it is, which instance it is, and that nothing else is serving it.

**The instance id names the project's Docker resources.** An empty init
creates a new id. Moving the folder and importing into it keep the id.
It is a slug of the folder name plus random hex, because a folder name alone is
not unique — two projects called ``work``, or two users on one Docker daemon
who both called theirs ``gameday``.

**One server per project.** Two would share the instance id and with it every
Docker name, so the second would remove the first one's proxy and networks.
``serve.lock`` is held for the life of the process that serves the project.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import threading
from contextlib import ExitStack, nullcontext
from pathlib import Path
from typing import Optional

from ..constants import HOME_DIR_NAME
from ..graph import confined
from ..graph.workflow_config import write_workflow
from ..home import INSTANCE_FILE, project_root, semagentic_home, set_project
from ..relay.spec import ChannelSpec, MemoryConfig, default_channel_spec
from ..runtime.errors import EigenError
from ..supervisor.channel_store import write_channel_config
from ..supervisor.models import seed_known_models
from ..mcp.store import write_server
from ..supervisor.transport import DEFAULT_SUPERVISOR_PORT
from ..supervisor.workspace import DOCS_DIR, LOCK_FILE, WORKFLOW_FILE, delete_project_files
from .project_file import ProjectFile, open_project_import


# This ignores the runtime state folder and its contents.
_STATE_GITIGNORE = "*\n"

_SLUG_UNSAFE = re.compile(r"[^a-z0-9_-]+")

# Held while ``instance.json`` is read and rewritten for the first-attach mark,
# because each client connection is attached on a thread of its own.
_instance_lock = threading.Lock()

# Descriptors held for the life of the server.
_lock_handle = None


def is_project(directory: Path) -> bool:
    """Whether ``directory`` has been made a project by :func:`init_project`."""
    return (Path(directory) / HOME_DIR_NAME / INSTANCE_FILE).is_file()


def init_project(directory, source=None) -> Path:
    """Make ``directory`` a project, from the project file at ``source`` if given.

    The source is read before initialization clears any existing project files.
    """
    with open_project_import(source) as (project, documents):
        return init_project_from_import(directory, project, documents, empty=source is None)


def init_project_from_import(
    directory, project_file: ProjectFile, documents: Path | None, *, empty: bool = False,
) -> Path:
    """Make ``directory`` a project with a loaded manifest and staged documents.

    A folder that is already a project is cleared and made again: its workflow,
    sources, settings and state go, as in a reset, and what the project file
    holds is written in their place. An empty init clears the entire directory
    and creates a new instance id.
    A project a server is running is refused instead, since that server is
    reading and writing the files this would delete.

    A folder that is not a project may not hold a ``workflow.yaml``: nothing
    says semagentic wrote it, and creating over it would replace a workflow
    somebody wrote.

    Each channel the file configures is stored with this build's own keychain
    entry and provider hosts, the file's admission, and nobody admitted. Each
    MCP server is stored as configured and unapproved.
    """
    root = Path(directory).expanduser().resolve()
    target = root / WORKFLOW_FILE
    existing = is_project(root)
    if not existing and target.exists():
        raise EigenError(f"{target} already exists. Move it aside, or choose another folder", code="root.project.already_exists_move_aside")

    graph = project_file.graph
    docs = root / DOCS_DIR
    files = [] if documents is None else sorted(path for path in documents.rglob("*") if path.is_file())
    if not existing:
        for path in files:
            destination = docs / path.relative_to(documents)
            parents = (parent for parent in destination.parents if parent.is_relative_to(docs))
            if destination.exists() or destination.is_symlink() or any(
                parent.is_symlink() or (parent.exists() and not parent.is_dir()) for parent in parents
            ):
                raise EigenError(f"could not restore {destination}: an existing file or link is in the way",
                                 code="root.project.document_conflict")

    state = root / HOME_DIR_NAME
    with _project_lock(root, serving=False) if existing else nullcontext():
        if existing:
            if empty:
                _clear_project_directory(root)
            else:
                delete_project_files(root)
        try:
            root.mkdir(parents=True, exist_ok=True)
            confined.make_dirs(root, docs)
            confined.make_dirs(root, state)
            (state / ".gitignore").write_text(_STATE_GITIGNORE, encoding="utf-8")
            for name in sorted(graph.nodes):
                confined.make_dirs(root, docs / name)
            for path in files:
                confined.write_bytes(root, docs / path.relative_to(documents), path.read_bytes())
        except OSError as e:
            raise EigenError(f"could not create the project at {root}: {e}", code="root.project.could_not_create_project")
        write_workflow(graph, target)
        seed_known_models(root)
        for channel in sorted(project_file.channels):
            settings = project_file.channels[channel]
            # Through ``from_dict``, which takes a chat server channel's one host from its address.
            spec = ChannelSpec.from_dict({
                **default_channel_spec(channel).to_dict(),
                "admission": settings.admission,
                "rendering": settings.rendering,
                "service_url": settings.service_url,
                "builtin": settings.builtin,
                "max_open_chats": settings.max_open_chats,
                **({"memory": settings.memory.to_dict()} if settings.memory != MemoryConfig() else {}),
            })
            write_channel_config(spec, home=state)
        for server in project_file.mcp_servers:
            write_server(server, home=state)
        if empty or not existing:
            _write_instance(state, {"id": new_instance_id(root), "port": None})
    return root


def _clear_project_directory(root: Path) -> None:
    """Remove all project contents, treating symlinks as entries to unlink."""
    try:
        for entry in sorted(root.iterdir(), key=lambda entry: (entry.name == HOME_DIR_NAME, entry.name)):
            if entry.is_symlink() or not entry.is_dir():
                entry.unlink(missing_ok=True)
            else:
                shutil.rmtree(entry)
    except OSError as e:
        raise EigenError(f"could not clear the project directory {root}: {e}",
                         code="root.project.could_not_clear_directory") from e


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
    _lock_handle = _project_lock(project_root(), serving=True)


def _project_lock(root: Path, *, serving: bool) -> ExitStack:
    """Lock the directory inode so the lock spans replacement of its contents."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows, where this runs under WSL2
        return ExitStack()
    try:
        with ExitStack() as stack:
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Also coordinate with servers that flock the state file.
            try:
                handle = stack.enter_context(open(root / HOME_DIR_NAME / LOCK_FILE, "a+" if serving else "r+"))
            except FileNotFoundError:
                if serving:
                    raise
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return stack.pop_all()
    except BlockingIOError as e:
        if serving:
            raise EigenError(f"another semagentic server is already serving {root}",
                             code="root.project.another_semagentic_server_already") from e
        raise EigenError(f"{root} is being served or initialized. Stop its server before running init on it",
                         code="root.project.being_served_stop_server") from e
    except OSError as e:
        raise EigenError(f"could not lock the project at {root}: {e}",
                         code="root.project.could_not_lock_project") from e


def claim_first_attach() -> bool:
    """True for the first client ever to attach to this project, and never again.

    The first client checks whether the shared store has any credentials.
    Recorded in ``instance.json`` rather than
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
