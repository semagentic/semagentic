"""The project file: authored configuration and source files for one project.

``semagentic init --from`` reads one, and ``semagentic export`` writes one. It
is an import and export format, not a file a project keeps. In a ZIP,
``project.yaml`` holds the configuration, ``code/<task>/`` holds its code files,
and ``docs/<task>/<source>/`` holds its documents. Light exports use standalone
YAML without task code bundles or document files. The manifest has these sections::

    format: semagentic.project
    version: "0.1.0"
    workflow:              the workflow document with relative paths for code files
      format: semagentic.workflow
      version: "0.1.0"
      ...
    channels:              what the admin set for the workflow's input channel
      telegram:
        admission: invited
        rendering: static
    mcp_servers:           each MCP server as configured
      acme:
        url: https://mcp.acme.com/mcp
        secret: ACME_API_KEY

**An export holds the one channel the workflow takes its input from**, the
``input`` in the workflow's settings. A project that used another channel earlier still has that channel's
settings in its store, and they are not part of the project it is now.

**A channel carries only what an admin sets in the editor.** The keychain
entry its token is read from and the hosts its relay may reach are not read
from the file: an imported channel gets this build's own. A file therefore
cannot point a channel's token at another keychain entry, or widen where the
relay holding that token may connect.

**What belongs to one install is never written.** ``allow_from``, pending
invites and the channel cursor record who was admitted on the install that
exported the file. An importing install admits nobody until its own admin
does.

**An MCP server carries its address and the name of its secret, and never its
approval.** The approval of a server's tools is one install's, made by a person
who read them there. A project made from a file starts with every server
unapproved, so a file cannot put a server's tools in front of a model, or have
a stored secret sent to an address, without somebody on that install agreeing
to it. The secret's value is in no file.

**A top-level key this build does not know is refused.** Skipping it would
start a project without configuration its file declares.
"""

from __future__ import annotations

import os
import stat
import tempfile
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Tuple

import yaml

from .. import __version__, protocol_major
from ..graph import confined
from ..graph.rendering import RENDERINGS
from ..graph.spec import GraphSpec, NodeSpec, valid_node_name
from ..graph.task_code import CODE_TOOL, MAX_CODE_BYTES, MAX_CODE_FILES
from ..graph.workflow_config import document_from_graph, graph_from_document
from ..home import project_root
from ..index.store import MAX_FILE_BYTES, source_files
from ..mcp.spec import McpServerSpec
from ..mcp.store import read_servers
from ..relay.spec import (
    ADMISSIONS,
    DEFAULT_MAX_OPEN_CHATS,
    DEFAULT_SECRET_KEYS,
    CHAT_SERVER,
    MemoryConfig,
    check_channel_rendering,
    check_service_url,
    default_channel_spec,
    stored_max_open_chats,
)
from ..runtime.errors import EigenError, error_code
from ..supervisor.channel_store import read_channel_config
from ..supervisor.workspace import CODE_DIR, DOCS_DIR, read_graph
from .sources import _file_parts, _plain_file_parts

FORMAT = "semagentic.project"
MANIFEST = "project.yaml"

_KEYS = ("format", "version", "workflow", "channels", "mcp_servers")
_CHANNEL_KEYS = ("admission", "rendering", "service_url", "max_open_chats", "memory", "builtin")


@dataclass(frozen=True)
class ChannelSettings:
    """What a project file holds for one channel: the settings an admin chooses."""

    admission: str
    rendering: str
    # The chat server channel's chat server address. Not secret: its token is.
    service_url: str = ""
    max_open_chats: int = DEFAULT_MAX_OPEN_CHATS
    # The chat server channel's per-visitor memory settings, the switch included.
    # A visitor's memory itself is never in a project file.
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    builtin: bool = False


@dataclass(frozen=True)
class ProjectFile:
    """What one project file holds."""

    graph: GraphSpec = field(default_factory=GraphSpec)
    # Channel name to its settings, for each channel the file configures.
    channels: Dict[str, ChannelSettings] = field(default_factory=dict)
    # Each MCP server the file configures, by name.
    mcp_servers: Tuple[McpServerSpec, ...] = ()


def load_project_file(path) -> ProjectFile:
    """Read a standalone YAML project file."""
    try:
        raw = _load_yaml(Path(path).read_bytes(), str(path))
    except OSError as e:
        raise EigenError(f"could not read the project file at {path}: {e}", code="root.project_file.could_not_read_project")
    _check_manifest(raw, str(path))
    return _project_from_manifest(raw, str(path))


def _load_yaml(data: bytes, where: str):
    try:
        return yaml.safe_load(data.decode("utf-8"))
    except (yaml.YAMLError, UnicodeError) as e:
        raise EigenError(f"{where} is not valid YAML ({e})", code="root.project_file.not_valid_yaml") from e


def _check_manifest(raw, where: str) -> None:
    if not isinstance(raw, dict):
        raise EigenError(f"{where} must hold a YAML object", code="root.project_file.must_hold_yaml_object")
    if raw.get("format") != FORMAT:
        raise EigenError(f"{where}: 'format' must be '{FORMAT}'", code="root.project_file.format_must")
    version = raw.get("version")
    if protocol_major(version) != protocol_major(__version__):
        raise EigenError(
            f"{where}: unsupported project file version {version!r}; expected a full version "
            f"with the same major number as Semagentic {__version__}",
            code="root.project_file.unsupported_project_file_version",
        )
    unknown = sorted(str(key) for key in raw if key not in _KEYS)
    if unknown:
        raise EigenError(f"{where}: this version does not know {', '.join(unknown)}", code="root.project_file.version_does_not_know")
    if "workflow" not in raw:
        raise EigenError(f"{where}: a project file needs a 'workflow'", code="root.project_file.project_file_needs_workflow")


def _project_from_manifest(raw: dict, where: str) -> ProjectFile:
    return ProjectFile(
        graph=graph_from_document(raw["workflow"], f"{where}: workflow"),
        channels=_channels_from_document(raw.get("channels", {}), where),
        mcp_servers=_servers_from_document(raw.get("mcp_servers", {}), where),
    )


def _without_code(node: NodeSpec) -> NodeSpec:
    if node.code is None:
        return node
    config = node.config
    allowed = config.get("allowed_tools")
    if node.code.entrypoint and isinstance(allowed, list) and CODE_TOOL in allowed:
        config = {**config, "allowed_tools": [tool for tool in allowed if tool != CODE_TOOL]}
    return replace(node, code=None, config=config)


def _project_manifest(project: ProjectFile, *, include_code: bool = True) -> dict:
    graph = project.graph
    if not include_code:
        graph = replace(graph, nodes={name: _without_code(node) for name, node in graph.nodes.items()})
    return {
        "format": FORMAT,
        "version": __version__,
        "workflow": document_from_graph(graph),
        "channels": {
            channel: _channel_document(project.channels[channel])
            for channel in sorted(project.channels)
        },
        "mcp_servers": {
            spec.name: {key: value for key, value in spec.to_dict().items() if key != "name" and value}
            for spec in sorted(project.mcp_servers, key=lambda spec: spec.name)
        },
    }


def _channel_document(settings: ChannelSettings) -> dict:
    """One channel's section: what the admin chose, leaving out a value that is the channel's default."""
    document = {"admission": settings.admission, "rendering": settings.rendering}
    if settings.builtin:
        document["builtin"] = True
    if settings.service_url:
        document["service_url"] = settings.service_url
    if settings.max_open_chats != DEFAULT_MAX_OPEN_CHATS:
        document["max_open_chats"] = settings.max_open_chats
    if settings.memory != MemoryConfig():
        document["memory"] = settings.memory.to_dict()
    return document


def dump_project_file(project: ProjectFile, *, include_code: bool = True) -> str:
    """The standalone YAML project file."""
    manifest = _project_manifest(project, include_code=include_code)
    return yaml.safe_dump(manifest, sort_keys=False, allow_unicode=False, width=100)


@contextmanager
def open_project_import(source=None) -> Iterator[tuple[ProjectFile, Path | None]]:
    """Read the manifest and stage any archived documents before initialization."""
    if source is None:
        yield ProjectFile(), None
        return
    path = Path(source).expanduser()
    if not path.is_file():
        raise EigenError(f"there is no project file at {path}", code="root.project.no_project_file")
    if path.suffix.lower() != ".zip":
        yield load_project_file(path), None
        return
    try:
        staging = tempfile.TemporaryDirectory(prefix="semagentic-import-")
    except OSError as e:
        raise EigenError(f"could not stage the project archive at {path}: {e}",
                         code="root.project_file.could_not_stage_archive") from e
    with staging as temporary:
        documents = Path(temporary)
        project = _read_project_archive(path, documents)
        yield project, documents


def _archive_members(archive: zipfile.ZipFile, where: str) -> dict[str, zipfile.ZipInfo]:
    members = {}
    seen = set()
    for member in archive.infolist():
        name = member.orig_filename
        directory = member.is_dir()
        if directory:
            name = name.removesuffix("/")
        mode = stat.S_IFMT(member.external_attr >> 16)
        parts = name.split("/")
        if (name in seen or mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG) or
                (directory and (parts[0] not in (CODE_DIR, DOCS_DIR) or member.file_size)) or
                any(part in ("", ".", "..") for part in parts) or
                any(char in name for char in ("\0", "\\", ":"))):
            raise EigenError(f"{where}: invalid or duplicate archive entry {name!r}",
                             code="root.project_file.invalid_archive_entry")
        seen.add(name)
        if not directory:
            members[name] = member
    return members


def _restore_code(workflow, archive: zipfile.ZipFile, members: dict[str, zipfile.ZipInfo], where: str) -> None:
    nodes = workflow.get("nodes") if isinstance(workflow, dict) else None
    if not isinstance(nodes, list):
        return
    for node in nodes:
        code = node.get("code") if isinstance(node, dict) else None
        if code is None:
            continue
        task = node.get("name")
        paths = code.get("files") if isinstance(code, dict) else None
        if not valid_node_name(task) or not isinstance(paths, list) or not 0 < len(paths) <= MAX_CODE_FILES:
            raise EigenError(f"{where}: task {task!r} needs a list of code paths",
                             code="root.project_file.invalid_code_paths")
        files = {}
        size = 0
        for relative in paths:
            member = members.pop(f"{CODE_DIR}/{task}/{relative}", None) if isinstance(relative, str) else None
            if member is None:
                raise EigenError(f"{where}: missing or repeated code file {relative!r} for task {task}",
                                 code="root.project_file.missing_code_file")
            size += member.file_size
            if size > MAX_CODE_BYTES:
                raise EigenError(f"{where}: the code folder for {task} exceeds {MAX_CODE_BYTES} bytes",
                                 code="root.project_file.archive_code_too_large")
            files[relative] = archive.read(member).decode("utf-8")
        node["code"] = {**code, "files": files}


def _read_project_archive(path: Path, documents: Path) -> ProjectFile:
    where = str(path)
    try:
        with zipfile.ZipFile(path) as archive:
            members = _archive_members(archive, where)
            manifest = members.pop(MANIFEST, None)
            if manifest is None:
                raise EigenError(f"{where}: the archive needs {MANIFEST}", code="root.project_file.missing_manifest")
            raw = _load_yaml(archive.read(manifest), f"{where}/{MANIFEST}")
            _check_manifest(raw, where)
            _restore_code(raw["workflow"], archive, members, where)
            project = _project_from_manifest(raw, where)
            document_from_graph(project.graph)
            for name, member in members.items():
                parts = name.split("/", 3)
                if (len(parts) != 4 or parts[0] != DOCS_DIR or parts[1] not in project.graph.nodes
                        or not valid_node_name(parts[2])):
                    raise EigenError(f"{where}: unexpected archive entry {name!r}",
                                     code="root.project_file.unexpected_archive_entry")
                _, task, source, relative = parts
                file_parts = _file_parts(relative)
                if member.file_size > MAX_FILE_BYTES:
                    raise EigenError(f"{where}: {name} exceeds {MAX_FILE_BYTES} bytes",
                                     code="root.project_file.archive_document_too_large")
                destination = documents.joinpath(task, source, *file_parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("xb") as stream:
                    stream.write(archive.read(member))
            return project
    except (OSError, EOFError, zipfile.BadZipFile, zlib.error, UnicodeError, RuntimeError) as e:
        raise EigenError(f"could not read the project archive at {path}: {e}",
                         code="root.project_file.could_not_read_archive") from e


def read_project() -> ProjectFile:
    """The project file of the project this process serves, from what is on disk."""
    graph = read_graph()
    channels = {}
    channel = graph.settings.input
    if channel in DEFAULT_SECRET_KEYS:
        # A channel nobody has configured yet runs with its defaults, so those
        # are what the file says.
        spec = read_channel_config(channel) or default_channel_spec(channel)
        channels[channel] = ChannelSettings(
            admission=spec.admission, rendering=spec.rendering,
            service_url="" if spec.builtin else spec.service_url, builtin=spec.builtin,
            max_open_chats=spec.max_open_chats, memory=spec.memory,
        )
    return ProjectFile(graph=graph, channels=channels, mcp_servers=tuple(read_servers()))


def _document_paths(root: Path, graph: GraphSpec) -> Iterator[Path]:
    for node in sorted(graph.nodes):
        directory = root / DOCS_DIR / node
        if not confined.is_dir(root, directory):
            continue
        for folder in sorted(directory.iterdir()):
            if not valid_node_name(folder.name) or not confined.is_dir(root, folder):
                continue
            files, _ = source_files(folder)
            for relative, path in sorted(files.items()):
                if _plain_file_parts(relative.split("/")):
                    yield path


def _write_project_archive(
    project: ProjectFile,
    destination: Path,
    progress: Callable[[int, int], None] | None,
) -> None:
    manifest = _project_manifest(project)
    code_files = {}
    for node in manifest["workflow"]["nodes"]:
        code = node.get("code")
        if code is not None:
            files = code["files"]
            code["files"] = sorted(files)
            for relative in code["files"]:
                code_files[f"{CODE_DIR}/{node['name']}/{relative}"] = files[relative]
    temporary = None
    root = project_root()
    try:
        documents = list(_document_paths(root, project.graph))
        total = len(code_files) + len(documents) + 1
        written = 0
        if progress is not None:
            progress(written, total)
        with tempfile.NamedTemporaryFile(prefix=f".{destination.name}.", dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
            with zipfile.ZipFile(stream, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name, source in code_files.items():
                    archive.writestr(name, source.encode("utf-8"))
                    written += 1
                    if progress is not None:
                        progress(written, total)
                for path in documents:
                    archive.writestr(path.relative_to(root).as_posix(), confined.read_bytes(root, path, limit=MAX_FILE_BYTES))
                    written += 1
                    if progress is not None:
                        progress(written, total)
                archive.writestr(MANIFEST, yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True, width=100))
        os.replace(temporary, destination)
    except (OSError, zipfile.LargeZipFile, zlib.error) as e:
        raise EigenError(f"could not write the project archive at {destination}: {e}",
                         code="root.project_file.could_not_write_archive") from e
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    if progress is not None:
        progress(total, total)


def write_project_file(
    project: ProjectFile,
    path,
    *,
    light: bool = False,
    progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Write the export, creating missing parent directories and adding its extension."""
    destination = Path(path).expanduser()
    if not destination.name:
        raise EigenError(f"choose a file name for the project export at {destination}",
                         code="root.project_file.destination_needs_name")
    extensions = (".yaml", ".yml") if light else (".zip",)
    if destination.suffix.lower() not in extensions:
        destination = destination.with_name(destination.name + extensions[0])
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise EigenError(f"could not create the project export folder {destination.parent}: {e}",
                         code="root.project_file.could_not_create_export_folder") from e
    if not light:
        _write_project_archive(project, destination, progress)
        return destination
    try:
        destination.write_text(dump_project_file(project, include_code=False), encoding="utf-8", newline="\n")
    except OSError as e:
        raise EigenError(f"could not write the project file at {destination}: {e}", code="root.project_file.could_not_write_project")
    return destination


def _servers_from_document(raw: Any, where: str) -> Tuple[McpServerSpec, ...]:
    if not isinstance(raw, dict):
        raise EigenError(f"{where}: 'mcp_servers' must be an object keyed by server name", code="root.project_file.mcp_servers_must_object")
    servers = []
    for name, settings in raw.items():
        if not isinstance(settings, dict):
            raise EigenError(f"{where}: MCP server {name} must be an object", code="root.project_file.mcp_server_must_object")
        if "name" in settings:
            raise EigenError(f"{where}: MCP server {name}: the name is the key it is listed under", code="root.project_file.mcp_server_name_key")
        try:
            servers.append(McpServerSpec.from_dict({"name": name, **settings}))
        except EigenError as e:
            raise EigenError(f"{where}: {e}", code=error_code(e))
    return tuple(servers)


def _channels_from_document(raw: Any, where: str) -> Dict[str, ChannelSettings]:
    if not isinstance(raw, dict):
        raise EigenError(f"{where}: 'channels' must be an object keyed by channel name", code="root.project_file.channels_must_object_keyed")
    channels = {}
    for channel, settings in raw.items():
        if channel not in DEFAULT_SECRET_KEYS:
            raise EigenError(f"{where}: unknown channel: {channel}", code="root.project_file.unknown_channel")
        if not isinstance(settings, dict):
            raise EigenError(f"{where}: channel {channel} must be an object", code="root.project_file.channel_must_object")
        unknown = sorted(str(key) for key in settings if key not in _CHANNEL_KEYS)
        if unknown:
            raise EigenError(f"{where}: channel {channel}: this version does not know {', '.join(unknown)}", code="root.project_file.channel_version_does_not")
        admission = settings.get("admission")
        if admission not in ADMISSIONS:
            raise EigenError(f"{where}: channel {channel}: admission must be one of {', '.join(ADMISSIONS)}", code="root.project_file.channel_admission_must")
        # Optional, so a file written before the setting existed still loads,
        # with the channel's default.
        rendering = settings.get("rendering", default_channel_spec(channel).rendering)
        if rendering not in RENDERINGS:
            raise EigenError(f"{where}: channel {channel}: rendering must be one of {', '.join(RENDERINGS)}", code="root.project_file.channel_rendering_must")
        builtin = settings.get("builtin", False)
        if type(builtin) is not bool or (builtin and channel != CHAT_SERVER):
            raise EigenError(f"{where}: invalid chat hosting", code="root.project_file.invalid_hosting")
        service_url = settings.get("service_url", "")
        if service_url and channel != CHAT_SERVER:
            raise EigenError(f"{where}: channel {channel}: only the chat server channel has a service_url",
                             code="root.project_file.channel_service_url")
        if "memory" in settings and channel != CHAT_SERVER:
            raise EigenError(f"{where}: channel {channel}: only the chat server channel has memory",
                             code="root.project_file.channel_memory")
        try:
            check_channel_rendering(channel, rendering, builtin=builtin)
            if service_url:
                service_url = check_service_url(service_url)
            max_open_chats = stored_max_open_chats(settings)
            memory = MemoryConfig.from_data(settings.get("memory"))
        except EigenError as e:
            raise EigenError(f"{where}: channel {channel}: {e}", code=error_code(e)) from e
        channels[channel] = ChannelSettings(admission=admission, rendering=rendering, builtin=builtin,
                                            service_url=service_url, max_open_chats=max_open_chats,
                                            memory=memory)
    return channels
