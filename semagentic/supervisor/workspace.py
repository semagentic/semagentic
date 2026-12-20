"""Where root keeps the authored workflow and a supervisor keeps one execution.

This module is what turns a project folder into paths. It is deliberately the
only place that does: :mod:`semagentic.graph` holds the shapes and the rules but
is handed every path, because deciding what a node can reach is the supervisor's
job and never the sandbox's.

The whole tree, and what is in each folder, is written out once in
:mod:`semagentic.graph.layout` — that docstring is the canonical layout, and
this module is the half of it that resolves the project into paths. What
follows is only what is particular to this end of it.

**A workflow is one portable document**, ``workflow.yaml``. It contains the
version, defaults, graph settings, edges, and every complete node including its
prompt. A node's name remains its identity and names its workspace, but there
are no authored node or prompt sidecar files.

**The spec lives outside the workspace, and a copy goes in.** A node can write in
its workspace, so a spec it could rewrite is a scope it could widen: the authored
file stays where the node cannot reach it, and
:func:`semagentic.graph.layout.prepare_workspace` puts a copy inside for the
runtime to read. The copy is rewritten from the authored file before every run,
so editing the copy achieves nothing.

**Document sources live under ``docs/<name>/`` on the host.** Root indexes
those files, and the gateway returns passages from the indexes to each task.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Callable, List, Optional

from ..constants import HOME_DIR_NAME, QUEUE_DIR, WORKSPACE_DIR
from ..logger import process_log_path, remove_log_dir
from ..system_settings import SYSTEM_DIR, set_system_settings
from ..graph import confined
from ..graph.events import EventRef
from ..graph.layout import prepare_workspace
from ..graph.media import MEDIA_DIR
from ..graph.problems import Problem, problem_details
from ..graph.spec import (
    Edge,
    GraphSpec,
    NodeKind,
    NodeSpec,
    valid_node_name,
)
from ..graph.workflow_config import read_workflow, write_workflow
from ..graph.workflow_settings import WorkflowSettings
from ..index.store import index_path, index_root
from ..mcp.spec import TOOL_PREFIX
from ..relay.spec import CHAT_SERVER
from ..runtime.errors import EigenError, GraphError
from ..home import INSTANCE_FILE, project_root
from .channel_store import read_channel_config
from .models import seed_known_models
from .settings import semagentic_home

# The running server's lock in the state folder. Named here rather than in
# :mod:`semagentic.root.project`, which imports this module.
LOCK_FILE = "serve.lock"

WORKFLOW_FILE = "workflow.yaml"
DOCS_DIR = "docs"
CODE_DIR = "code"
CONVERSATIONS_DIR = "conv"
PUBLISHED_DIR = "published"
PUBLISHING_DIR = "publishing"
_execution_root: Optional[Path] = None
_code_lock = threading.Lock()


def conversations_root() -> Path:
    """Where root creates an opaque directory for each conversation."""
    return semagentic_home() / CONVERSATIONS_DIR


def execution_root() -> Optional[Path]:
    """The root of this supervisor's execution, if it has one."""
    return _execution_root


def set_execution_root(path: Optional[str | Path]) -> None:
    """Bind this process to one execution root chosen by root.

    A child supervisor receives this once at startup. Root itself leaves it
    unset, so its graph editing APIs continue to resolve the authored workflow
    under the install root.
    """
    global _execution_root
    _execution_root = Path(path).resolve() if path is not None else None


def workspace_root() -> Path:
    """The folder the per-node workspaces sit under."""
    root = execution_root()
    return (root if root is not None else semagentic_home()) / WORKSPACE_DIR


def node_workspace(name: str) -> Path:
    """The folder node ``name`` works in. Does not create it."""
    return workspace_root() / name


def node_source_dir(name: str) -> Path:
    """The folder an author puts node ``name``'s sources in. Does not create it.

    Root reads this folder when preparing document indexes for the task.
    """
    return project_root() / DOCS_DIR / name


def node_code_dir(name: str) -> Path:
    """The task's shared code beside the authored workflow. Does not create it."""
    return project_root() / CODE_DIR / name


def _is_prepared_code(root: Path, folder: Path) -> bool:
    return {".fingerprint", ".tools.json"}.issubset(confined.regular_files(root, folder))


def _prepared_code_folders(root: Path, directory: Path) -> list[Path]:
    if not confined.is_dir(root, directory):
        return []
    return [folder for folder in sorted(directory.iterdir())
            if valid_node_name(folder.name) and _is_prepared_code(root, folder)]


def _code_folder_conflict(folder: Path) -> GraphError:
    return GraphError(f"{folder} already exists. Move it to make room for the task's code.",
                      code="supervisor.workspace.code_folder_conflict")


def code_mount(spec: NodeSpec) -> Optional[Path]:
    """Resolve the task's shared code folder, preparing it for an authored task."""
    code = spec.code
    if not spec.shared_code and not (code and code.entrypoint):
        return None
    if not valid_node_name(spec.name):
        raise GraphError(f"invalid task name for code: {spec.name!r}", code="supervisor.workspace.code_task_name")
    root = project_root()
    folder = node_code_dir(spec.name)
    if spec.shared_code:
        if _is_prepared_code(root, folder):
            return folder
        raise GraphError(f"task '{spec.name}': shared code is missing", code="supervisor.workspace.shared_code_missing")
    payload = json.dumps(code.to_dict(), sort_keys=True).encode("utf-8")
    fingerprint = hashlib.sha256(payload).hexdigest().encode("ascii")
    try:
        with _code_lock:
            prepared = _is_prepared_code(root, folder)
            if prepared and confined.read_bytes(root, folder / ".fingerprint", limit=64) == fingerprint:
                return folder
            if not prepared and (folder.exists() or folder.is_symlink()):
                raise _code_folder_conflict(folder)
            tools = code.validate()
            confined.make_dirs(root, folder.parent)
            with tempfile.TemporaryDirectory(prefix=".code-", dir=folder.parent) as temporary:
                staged = Path(temporary) / "bundle"
                staged.mkdir()
                for relative, source in code.files.items():
                    path = staged / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(source.encode("utf-8"))
                manifest = {"entrypoint": code.entrypoint, "description": code.description, "tools": tools}
                (staged / ".tools.json").write_bytes(json.dumps(manifest).encode("utf-8"))
                (staged / ".fingerprint").write_bytes(fingerprint)
                previous = Path(temporary) / "previous"
                if prepared:
                    folder.rename(previous)
                try:
                    staged.rename(folder)
                except OSError:
                    if previous.exists() or previous.is_symlink():
                        previous.rename(folder)
                    raise
    except OSError as error:
        raise GraphError(f"could not prepare code for task '{spec.name}': {error}",
                         code="supervisor.workspace.could_not_prepare_code") from error
    return folder


def prepare_workflow_code(graph: GraphSpec) -> None:
    """Materialize the source shared by the workflow's conversation runtimes."""
    mounted = set()
    for spec in graph.nodes.values():
        folder = code_mount(spec)
        if folder is not None:
            mounted.add(folder)
    root = project_root()
    try:
        unused = set(_prepared_code_folders(root, root / CODE_DIR)) - mounted
        for folder in sorted(unused):
            shutil.rmtree(folder)
    except OSError as error:
        raise GraphError(f"could not clear unused task code: {error}",
                         code="supervisor.workspace.could_not_clear_code") from error


def published_dir(name: str) -> Path:
    """Where what task ``name`` last published is kept, beside its earlier versions. Does not create it.

    In the project's state folder rather than in any conversation's, because
    every conversation reads it and none owns it. Root writes it; a sandbox
    reading it has it mounted read-only.
    """
    return semagentic_home() / PUBLISHED_DIR / name


def publishing_dir(name: str, root: Optional[Path] = None) -> Path:
    """Where task ``name`` writes what it publishes, in one conversation's folder. Does not create it.

    ``root`` is that conversation's folder, and defaults to this supervisor's
    execution root. A conversation has its own, because several conversations
    may run a task that publishes at once. Apart from :func:`published_dir`, so
    a reader never sees a file half-written: root makes it before the task
    starts and copies it into the next published version when the work it was
    part of finishes.
    """
    if root is None:
        root = execution_root()
    return (root if root is not None else semagentic_home()) / PUBLISHING_DIR / name


def published_mount(name: str) -> Path:
    """Task ``name``'s published folder, made if missing, for a reader's sandbox to mount.

    Made here, before Docker sees it, because Docker makes a missing bind-mount
    source owned by root. A folder made here holds nothing until the task first
    publishes.
    """
    path = published_dir(name)
    path.mkdir(parents=True, exist_ok=True)
    return path


def queue_root() -> Path:
    """The folder the supervisor parks undelivered messages under.

    A sibling of the mount points rather than a folder inside one, because no
    node may see another's queue and none may see its own: what is waiting for a
    node is the supervisor's account of the pass, not the node's to read ahead
    in or to edit.
    """
    root = execution_root()
    return (root if root is not None else semagentic_home()) / QUEUE_DIR


def media_root() -> Path:
    """The folder this conversation's images are stored in.

    A sibling of the mount points, like the queue: an image a node sent is the
    supervisor's to carry, and no node may reach the folder that holds every
    image in the conversation.
    """
    root = execution_root()
    return (root if root is not None else semagentic_home()) / MEDIA_DIR


def node_queue(name: str, port: str) -> Path:
    """Where messages wait for node ``name`` on ``port``. Does not create it."""
    return queue_root() / name / port


def graph_file() -> Path:
    """The authored workflow for root, or this supervisor's snapshot."""
    root = execution_root()
    if root is not None:
        return root / WORKFLOW_FILE
    return authored_graph_file()


def authored_graph_file() -> Path:
    """The workflow root owns and the editor is allowed to replace."""
    return project_root() / WORKFLOW_FILE


def graph_paths(graph_path: Optional[str] = None) -> Path:
    """Resolve the canonical workflow document.

    A caller may name a document elsewhere; otherwise it is the project's.
    """
    if graph_path:
        path = Path(graph_path).expanduser()
        return path
    return graph_file()


def read_graph(graph_path: Optional[str] = None) -> GraphSpec:
    """Load the project's graph, or one named explicitly.

    Workspaces are unaffected by which of the two it is: they are the
    supervisor's to hand out and stay under the project, whoever wrote the
    graph.
    """
    workflow = graph_paths(graph_path)
    if graph_path and not workflow.is_file():
        raise EigenError(f"there is no workflow at {workflow}", code="supervisor.workspace.no_workflow")
    if not workflow.is_file():
        return GraphSpec()
    root = execution_root()
    execution = root is not None and workflow.resolve() == root / WORKFLOW_FILE
    return read_workflow(workflow, execution=execution)[1]


def snapshot_graph(destination: Path) -> GraphSpec:
    """Snapshot task definitions with references to their shared code folders."""
    text, graph = read_workflow(authored_graph_file())
    if not any(spec.code is not None for spec in graph.nodes.values()):
        destination.write_text(text, encoding="utf-8", newline="\n")
        return graph
    write_workflow(graph, destination, execution=True)
    return graph


def check_graph(graph_path: Optional[str] = None) -> dict:
    """Read the graph and report what is wrong with it, without running it.

    Answered on this side rather than in the client because the client is not
    the process that knows where the project keeps its files — and because a
    graph checked by one process and run by another is two readings of it. The
    report itself is :meth:`~semagentic.graph.spec.GraphSpec.describe`'s; what
    is decided here is only which files the graph is read from.

    Nothing about a session: this is the authored files, which are there before
    any session starts and stay after every one has ended.
    """
    graph = read_graph(graph_path)
    described = graph.describe()
    missing = source_problems(graph) + chat_server_problems(graph)
    described["problems"] = list(described["problems"]) + missing
    described["problem_details"] = problem_details(described["problems"])
    return described


def source_problems(graph: GraphSpec) -> List[Problem]:
    """What is missing on disk of the source folders the workflow's tasks need.

    A workflow lists each task's sources by name, and the files are the
    project's: a workflow brought in from a project file has the list and none
    of the files. A listed source with no file in it is a problem, and so is
    one the task searches whose index has not been built. Reported apart from
    :meth:`GraphSpec.problems`, which reads no disk.
    """
    found: List[Problem] = []
    for name in sorted(graph.nodes):
        for source in graph.nodes[name].sources:
            folder = node_source_dir(name) / source.name
            try:
                has_files = not folder.is_symlink() and any(
                    path.is_file() and not path.is_symlink() for path in folder.rglob("*")
                )
            except OSError:
                has_files = False
            if not has_files:
                found.append(Problem(
                    "source_missing",
                    f"task '{name}': its source '{source.name}' has no files. Put them in {folder}, "
                    "or upload them on the task's Documents tab",
                    task=name, source=source.name,
                ))
            elif source.indexed and not index_path(name, source.name).is_file():
                found.append(Problem(
                    "source_index_not_built",
                    f"task '{name}': the index of its source '{source.name}' has not been built. "
                    "Build it on the task's Documents tab",
                    task=name, source=source.name,
                ))
    return found


def chat_server_problems(graph: GraphSpec) -> List[Problem]:
    """Check the workflow against the project's hosting and memory settings."""
    if graph.settings.input != CHAT_SERVER:
        return []
    spec = read_channel_config(CHAT_SERVER)
    found = []
    if graph.voice_tasks():
        if spec is not None and not spec.builtin:
            found.append(Problem("voice_external", "voice calls need built-in Chat server hosting"))
        if len(graph.open_inputs()) != 1:
            found.append(Problem("voice_input", "visitor calls need exactly one interactive task"))
    if spec is None or not spec.memory.enabled:
        return found
    return found + [
        Problem(
            "memory_instructions_missing",
            f"task '{name}': memory is on, so the task needs memory instructions. "
            "Enter them on the task's Memory tab",
            task=name,
        )
        for name, node in sorted(graph.nodes.items())
        if node.can_interact and not node.memory_instructions.strip()
    ]


def open_graph(graph_path: Optional[str] = None) -> dict:
    """Read the whole authored graph back, in the shape :func:`save_graph` takes.

    What a client opens the editor on. Every node in full — its ports, its
    config and its prompt — because the client is about to change them, which is
    what makes this different from the summary :func:`check_graph` reports.

    A prompt comes back with the node it belongs to. A prompt is private to the
    node that runs it, and that is about what one *sandbox* can reach: the
    client that authors a graph is the one that wrote the prompts in it, and an
    editor that could not read them back could only ever write over them blind.
    """
    return read_graph(graph_path).to_authored()


def grants_needing_review(graph: GraphSpec) -> set[tuple[str, str]]:
    """Effective grants requiring author review, including inherited grants."""
    grants = set()
    for name, node in graph.nodes.items():
        if node.kind != NodeKind.AGENT:
            continue
        config = {**graph.defaults, **node.config}
        for key in ("allowed_tools", "disallowed_tools"):
            names = config.get(key)
            if names is not None and (not isinstance(names, list) or not all(isinstance(t, str) for t in names)):
                raise GraphError(f"Task '{name}' needs a list of tool names for {key}.",
                                 code="supervisor.workspace.invalid_tool_list")
        denied = config.get("disallowed_tools") or ()
        for tool in config.get("allowed_tools") or ():
            if (tool == "Bash" or tool.startswith(TOOL_PREFIX)) and tool not in denied:
                grants.add((name, tool))
    return grants


def save_graph(params: dict, graph_path: Optional[str] = None, *, code_locked: bool = False) -> dict:
    """Write the authored graph: every node in it, and the file wiring them together.

    The unit a client authors is the graph, so it is the unit it saves. A graph
    of one node is still a graph, and a change to one node of twenty is still a
    changed graph — the write is the same either way, and there is no separate
    node-level verb to keep in step with this one.

    What arrives is read by the graph package, which knows what a graph is and
    what makes one writable; what is added here is where the project keeps
    one, resolved by the same ``graph_paths`` every reader uses so a save and a
    read cannot disagree about the folders.
    """
    graph = GraphSpec.from_authored(params)
    if code_locked:
        saved = read_graph(graph_path)
        incoming_code = {name: spec.code for name, spec in graph.nodes.items() if spec.code is not None}
        saved_code = {name: spec.code for name, spec in saved.nodes.items() if spec.code is not None}
        if incoming_code != saved_code:
            raise _code_read_only()
        if grants_needing_review(graph) - grants_needing_review(saved):
            raise GraphError("Stop the server before granting Bash or MCP tools.",
                             code="supervisor.workspace.review_required")
    path = graph_paths(graph_path)
    names = sorted(graph.nodes)
    sources = _make_source_dirs(names)
    problems = graph.problems() + source_problems(graph) + chat_server_problems(graph)
    return {
        "path": str(write_workflow(graph, path)),
        "nodes": names,
        "sources": sources,
        # What would stop it running, by the same check Start server makes, so
        # an editor saving as it goes can say so while the author is editing.
        "problems": problems,
        "problem_details": problem_details(problems),
    }


def withdraw_tools(withdrawn: Callable[[str], bool], graph_path: Optional[str] = None) -> List[str]:
    """Take each tool ``withdrawn`` picks out of every node's ``allowed_tools``, and name the nodes that had one.

    The workflow is written again only when a node changed. A node with no
    ``allowed_tools`` names no tool, so there is nothing to take out of it.
    """
    graph = read_graph(graph_path)
    changed = []
    for name, spec in graph.nodes.items():
        allowed = spec.config.get("allowed_tools")
        if not isinstance(allowed, (list, tuple)):
            continue
        kept = [tool for tool in allowed if not withdrawn(str(tool))]
        if len(kept) != len(allowed):
            spec.config = {**spec.config, "allowed_tools": kept}
            changed.append(name)
    if changed:
        write_workflow(graph, graph_paths(graph_path))
    return sorted(changed)


def _make_source_dirs(names: List[str]) -> List[str]:
    """Create each node's source folder and report where they are.

    Made when the graph is saved rather than when a node runs, because it is the
    author who fills them and they need somewhere to put the files. Made before
    the document is written, so a failure here leaves the saved graph alone.

    The reply tells the author where to put documents for indexing.
    """
    made = []
    for name in names:
        directory = node_source_dir(name)
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise GraphError(
                f"could not create the source folder for node '{name}' at {directory}: {e}", code="supervisor.workspace.could_not_create_source"
            )
        made.append(str(directory))
    return made


def _code_read_only() -> GraphError:
    return GraphError("Stop the server before changing task code.", code="supervisor.workspace.code_read_only")


def rename_node(params: dict, graph_path: Optional[str] = None, *, code_locked: bool = False) -> dict:
    """Rename a saved node, its graph references, and its folders.

    A node's name is its identity. Several paths on disk are keyed by it —
    the entry in ``workflow.yaml`` that both ends of every edge and every
    ``uses_files_from`` and ``listens_to`` name, ``mount/<name>/``, which
    holds whatever the node kept between runs, ``docs/<name>/``, which holds
    what an author prepared for it to run, ``code/<name>/`` for shared code,
    and ``published/<name>/`` for what it published.
    Moving one without the others leaves an edge pointing at a node that is not
    there, or a node running against an empty workspace beside its own, so all
    of them move here or none does.

    Everything that can refuse the rename is checked before anything is written,
    because there is no single operation that moves a document and several
    directories together: a name already taken, or a folder already standing
    where one of these is going, has to stop the rename rather than
    half-complete it. A folder can already exist for a name the graph does
    not use, so the graph is not on its own proof the folders are free too.
    """
    from_name = str(params.get("from") or "")
    to_name = str(params.get("to") or "")
    if not from_name or not to_name:
        raise GraphError("rename_node needs both 'from' and 'to' names", code="supervisor.workspace.rename_node_needs_both")
    if from_name == to_name:
        return {"from": from_name, "to": to_name, "renamed": False}

    path = graph_paths(graph_path)
    graph = read_graph(graph_path)
    if from_name not in graph.nodes:
        raise GraphError(f"this graph has no node called '{from_name}'", code="supervisor.workspace.graph_no_node_called")
    if code_locked and graph.nodes[from_name].code is not None:
        raise _code_read_only()
    if not valid_node_name(to_name):
        raise GraphError(
            f"'{to_name}' is not a node name. A name is lowercase letters, digits, '-' or "
            "'_', starting with a letter or digit", code="supervisor.workspace.not_node_name_name"
        )
    if to_name in graph.nodes:
        raise GraphError(f"this graph already has a node called '{to_name}'", code="supervisor.workspace.graph_already_node_called")

    old_workspace = node_workspace(from_name)
    new_workspace = node_workspace(to_name)
    if old_workspace.exists() and new_workspace.exists():
        raise GraphError(
            f"'{to_name}' already has a workspace at {new_workspace}, left by a node of that "
            f"name. Move or delete it before renaming '{from_name}' into it", code="supervisor.workspace.already_workspace_left_node"
        )

    old_source = node_source_dir(from_name)
    new_source = node_source_dir(to_name)
    if old_source.exists() and new_source.exists():
        raise GraphError(
            f"'{to_name}' already has a source folder at {new_source}, left by a node of that "
            f"name. Move or delete it before renaming '{from_name}' into it", code="supervisor.workspace.already_source_folder_left"
        )

    old_published = published_dir(from_name)
    new_published = published_dir(to_name)
    if old_published.exists() and new_published.exists():
        raise GraphError(
            f"'{to_name}' already has published files at {new_published}, left by a node of "
            f"that name. Move or delete them before renaming '{from_name}' into it", code="supervisor.workspace.already_published_files_left"
        )

    old_code = node_code_dir(from_name)
    new_code = node_code_dir(to_name)
    move_code = _is_prepared_code(project_root(), old_code)
    if move_code and (new_code.exists() or new_code.is_symlink()):
        raise _code_folder_conflict(new_code)

    renamed = {}
    for name, spec in graph.nodes.items():
        if name == from_name:
            renamed[to_name] = NodeSpec.from_dict(to_name, spec.to_dict())
            renamed[to_name].prompt = spec.prompt
        else:
            renamed[name] = spec
    for spec in renamed.values():
        spec.uses_files_from = tuple(
            to_name if source == from_name else source for source in spec.uses_files_from
        )
        spec.listens_to = tuple(
            EventRef(to_name, ref.event) if ref.task == from_name else ref for ref in spec.listens_to
        )

    edges = []
    for edge in graph.edges:
        src = to_name if edge.source == from_name else edge.source
        tgt = to_name if edge.target == from_name else edge.target
        edges.append(
            Edge(name=edge.name, source=src, target=tgt)
        )

    rewritten = GraphSpec(
        nodes=renamed,
        edges=tuple(edges),
        settings=graph.settings,
        defaults=graph.defaults,
    ).derive_ports()
    write_workflow(rewritten, path)

    if old_workspace.exists():
        old_workspace.rename(new_workspace)
    if old_source.exists():
        old_source.rename(new_source)
    else:
        _make_source_dirs([to_name])
    if old_published.exists():
        old_published.rename(new_published)
    if move_code:
        old_code.rename(new_code)
    # The indexes of its source folders are filed under its name too. An index
    # left behind is only one to build again, so a stale one at the new name
    # is replaced.
    old_indexes = index_root() / from_name
    if old_indexes.exists():
        shutil.rmtree(index_root() / to_name, ignore_errors=True)
        old_indexes.rename(index_root() / to_name)

    return {
        "from": from_name,
        "to": to_name,
        "renamed": True,
        "workspace": str(new_workspace),
        "source": str(new_source),
    }


def remove_node(params: dict, graph_path: Optional[str] = None, *, code_locked: bool = False) -> dict:
    """Delete a named node, its source folder, indexes, and shared code.

    The workspace and published files are kept and reported. Edges and task
    references to the removed node are cleared from the authored workflow.
    """
    path = graph_paths(graph_path)
    name = str(params.get("name") or "")
    if not valid_node_name(name):
        raise GraphError(
            f"'{name}' is not a node name. A name is lowercase letters, digits, '-' or '_', "
            "starting with a letter or digit", code="supervisor.workspace.not_node_name_name"
        )
    graph = read_graph(graph_path)
    if name not in graph.nodes:
        result = {"name": name, "removed": [], "edges_removed": 0}
    else:
        if code_locked and graph.nodes[name].code is not None:
            raise _code_read_only()
        kept_edges = tuple(
            edge for edge in graph.edges if edge.source != name and edge.target != name
        )
        result = {
            "name": name,
            "removed": [str(path)],
            "edges_removed": len(graph.edges) - len(kept_edges),
        }
        kept = {key: value for key, value in graph.nodes.items() if key != name}
        for spec in kept.values():
            spec.uses_files_from = tuple(source for source in spec.uses_files_from if source != name)
            spec.listens_to = tuple(ref for ref in spec.listens_to if ref.task != name)
        rewritten = GraphSpec(nodes=kept, edges=kept_edges, settings=graph.settings, defaults=graph.defaults)
        try:
            cleanup_errors = _remove_node_files(name, lambda: write_workflow(rewritten, path))
        except OSError as error:
            raise GraphError(
                f"could not remove the files for task '{name}': {error}",
                code="supervisor.workspace.could_not_remove_node_sources",
            ) from error
        if cleanup_errors:
            result["cleanup_errors"] = cleanup_errors
    result["workspace"] = str(node_workspace(name))
    result["source"] = str(node_source_dir(name))
    result["published"] = str(published_dir(name))
    return result


def _remove_node_files(name: str, commit: Callable[[], Path]) -> List[dict]:
    """Detach the task's folders before saving, and put them back if the save fails."""
    staged = []
    committed = False
    root = project_root()
    code = node_code_dir(name)
    folders = [node_source_dir(name), index_root() / name]
    if _is_prepared_code(root, code):
        folders.append(code)
    try:
        for folder in folders:
            try:
                folder.lstat()
            except FileNotFoundError:
                continue
            if not confined.is_dir(root, folder.parent):
                raise OSError(f"{folder.parent} is not a directory inside the project")
            hidden = folder.with_name(f".{name}.{uuid.uuid4().hex}.deleted")
            folder.rename(hidden)
            staged.append((folder, hidden))
        commit()
        committed = True
    finally:
        if not committed:
            for folder, hidden in reversed(staged):
                hidden.rename(folder)

    errors = []
    for _, hidden in staged:
        try:
            if not hidden.is_symlink() and hidden.is_dir():
                shutil.rmtree(hidden)
            else:
                hidden.unlink()
        except OSError as error:
            errors.append({
                "error": f"could not remove the deleted task's files at {hidden}: {error}",
                "code": "supervisor.workspace.could_not_clean_deleted_node",
            })
    return errors


# What a reset leaves in the state folder: the project's identity, the lock the
# running server holds, and the file that keeps the folder out of git. The
# instance id names the running server's Docker resources.
_KEPT_BY_RESET = frozenset({INSTANCE_FILE, LOCK_FILE, ".gitignore"})


def delete_project_files(root: Path, log_dir: Optional[Path] = None) -> List[str]:
    """Delete what semagentic keeps in the project at ``root``, and say what went.

    Under ``.semagentic/`` that is everything but the project's identity. At the
    top of the project it is ``workflow.yaml``, ``docs/``, ``system/`` and
    the prepared task folders under ``code/``.
    Any other file in the folder is left: ``init`` accepts a folder that already
    holds a git repository or the user's own files, and those were never
    semagentic's to delete.

    Takes the folder rather than resolving it, because ``semagentic init``
    clears a project this process was never pointed at. ``log_dir`` is where
    this process is writing its log, when it is writing one into this project.

    The state is emptied before the authored files, so a failure on a file that
    cannot be deleted has not yet taken the workflow.

    Paths relative to the project go back, not full ones: the caller already
    knows the folder.
    """
    home = root / HOME_DIR_NAME
    entries = []
    if home.is_dir():
        entries += [entry for entry in sorted(home.iterdir()) if entry.name not in _KEPT_BY_RESET]
    try:
        entries += _prepared_code_folders(root, root / CODE_DIR)
    except OSError as error:
        raise GraphError(f"could not list task code in {root}: {error}",
                         code="supervisor.workspace.could_not_list_code") from error
    entries += [root / SYSTEM_DIR, root / DOCS_DIR, root / WORKFLOW_FILE]
    removed = []
    for entry in entries:
        if not entry.is_symlink() and not entry.exists():
            continue
        name = entry.relative_to(root).as_posix()
        try:
            # The log directory is removed under the lock its own writers use
            # (:func:`~semagentic.logger.remove_log_dir`): a drain thread may
            # still be mid-write when this runs, and an unlink outside that
            # lock would leave it appending to a file no directory entry
            # points at.
            if entry == log_dir:
                remove_log_dir(entry)
            # A symlinked directory is unlinked rather than walked: what is in
            # the project is what goes, and following one out of it would
            # delete files the project does not own.
            elif entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        except OSError as e:
            raise GraphError(f"could not clear {root}: {name}: {e}", code="supervisor.workspace.could_not_clear")
        removed.append(name)
    return removed


def reset_project() -> dict:
    """Clear managed project files while the server continues running.

    Everything :func:`delete_project_files` names goes: under ``.semagentic/``
    each node's mount point and what it wrote there, the job directories, the
    logs, channel state and the proxy's files, and at the top of the project
    ``workflow.yaml``, ``docs/``, ``system/`` and prepared folders under
    ``code/``. An empty ``workflow.yaml``,
    a new ``docs/`` and this build's ``system/known_models.yaml`` are
    then written back, as ``init`` writes them.
    A caller that only wants one node gone has :func:`remove_node`.

    The runtime instance id stays for the running server. The state folder
    stays, because every state path in this module is resolved against it. The
    logs go with the state folder and not from wherever a setting points away
    from it.
    """
    if execution_root() is not None:
        raise GraphError("only root may reset the project", code="supervisor.workspace.root_may_reset_project")
    root = project_root()
    log_dir = process_log_path().parent if semagentic_home().is_dir() else None
    try:
        removed = delete_project_files(root, log_dir)
    finally:
        # The settings file is one of the things deleted, so this process
        # reads it again rather than keep running on what the file said.
        set_system_settings(None)
    try:
        (root / DOCS_DIR).mkdir(exist_ok=True)
    except OSError as error:
        raise GraphError(f"could not reset {root}: {DOCS_DIR}: {error}",
                         code="supervisor.workspace.could_not_reset") from error
    write_workflow(GraphSpec(), root / WORKFLOW_FILE)
    seed_known_models(root)
    return {"project": str(root), "removed": removed}


def prepare_node_workspace(spec: NodeSpec, settings: Optional[WorkflowSettings] = None) -> Path:
    """Create and fill in the workspace ``spec``'s node will run in.

    Done before the runtime starts rather than by the runtime itself. The
    container backend bind-mounts this path, and a path the daemon finds missing
    it creates as root, leaving the node a workspace it cannot write to. A
    runtime started as a plain process needs the folder just as much: it roots
    its file tools there.

    ``settings`` is the graph-wide configuration this node may read.
    """
    path = node_workspace(spec.name)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise EigenError(f"could not create the workspace for node '{spec.name}' at {path}: {e}", code="supervisor.workspace.could_not_create_workspace")
    return prepare_workspace(path, spec, settings)
