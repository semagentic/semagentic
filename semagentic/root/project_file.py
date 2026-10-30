"""The project file: a project's authored configuration as one document.

``semagentic init --from`` reads one, and ``semagentic export`` writes one. It
is an import and export format, not a file a project keeps. Each section is
stored where the project already keeps that configuration::

    format: semagentic.project
    version: 0.1
    workflow:              the workflow document, as <project>/workflow.yaml holds it
      format: semagentic.workflow
      ...
    channels:              what the operator set for the workflow's input channel
      telegram:
        admission: invited
        rendering: static
    mcp_servers:           each MCP server as configured
      acme:
        url: https://mcp.acme.com/mcp
        secret: ACME_API_KEY

**An export holds the one channel the workflow takes its input from**, the
``input`` in the workflow's settings, and none when that is ``local``, the
browser client's chat. A project that used another channel earlier still has that channel's
settings in its store, and they are not part of the project it is now.

**A channel carries only what an operator sets in the editor.** The keychain
entry its token is read from and the hosts its relay may reach are not read
from the file: an imported channel gets this build's own. A file therefore
cannot point a channel's token at another keychain entry, or widen where the
relay holding that token may connect.

**What belongs to one install is never written.** ``allow_from``, pending
invites and the channel cursor record who was admitted on the install that
exported the file. An importing install admits nobody until its own operator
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

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Tuple

import yaml

from ..graph.spec import GraphSpec
from ..graph.workflow_config import document_from_graph, graph_from_document
from ..mcp.spec import McpServerSpec
from ..mcp.store import read_servers
from ..graph.rendering import RENDERINGS
from ..relay.spec import ADMISSIONS, DEFAULT_SECRET_KEYS, default_channel_spec
from ..runtime.errors import EigenError, error_code
from ..supervisor.channel_store import read_channel_config
from ..supervisor.workspace import read_graph

FORMAT = "semagentic.project"
VERSION = 0.1

_KEYS = ("format", "version", "workflow", "channels", "mcp_servers")
_CHANNEL_KEYS = ("admission", "rendering")


@dataclass(frozen=True)
class ChannelSettings:
    """What a project file holds for one channel: the settings an operator chooses."""

    admission: str
    rendering: str


@dataclass(frozen=True)
class ProjectFile:
    """What one project file holds."""

    graph: GraphSpec = field(default_factory=GraphSpec)
    # Channel name to its settings, for each channel the file configures.
    channels: Dict[str, ChannelSettings] = field(default_factory=dict)
    # Each MCP server the file configures, by name.
    mcp_servers: Tuple[McpServerSpec, ...] = ()


def load_project_file(path) -> ProjectFile:
    """Read the project file at ``path``, or say what is wrong with it."""
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise EigenError(f"could not read the project file at {path}: {e}", code="root.project_file.could_not_read_project")
    except yaml.YAMLError as e:
        raise EigenError(f"{path} is not valid YAML ({e})", code="root.project_file.not_valid_yaml")
    where = str(path)
    if not isinstance(raw, dict):
        raise EigenError(f"{where} must hold a YAML object", code="root.project_file.must_hold_yaml_object")
    if raw.get("format") != FORMAT:
        raise EigenError(f"{where}: 'format' must be '{FORMAT}'", code="root.project_file.format_must")
    version = raw.get("version")
    if version != VERSION:
        raise EigenError(f"{where}: unsupported project file version {version!r}; expected {VERSION}", code="root.project_file.unsupported_project_file_version")
    unknown = sorted(str(key) for key in raw if key not in _KEYS)
    if unknown:
        raise EigenError(f"{where}: this version does not know {', '.join(unknown)}", code="root.project_file.version_does_not_know")
    if "workflow" not in raw:
        raise EigenError(f"{where}: a project file needs a 'workflow'", code="root.project_file.project_file_needs_workflow")
    return ProjectFile(
        graph=graph_from_document(raw["workflow"], f"{where}: workflow"),
        channels=_channels_from_document(raw.get("channels", {}), where),
        mcp_servers=_servers_from_document(raw.get("mcp_servers", {}), where),
    )


def dump_project_file(project: ProjectFile) -> str:
    """The project file for ``project``, as YAML text."""
    document = {
        "format": FORMAT,
        "version": VERSION,
        "workflow": document_from_graph(project.graph),
        "channels": {
            channel: {
                "admission": project.channels[channel].admission,
                "rendering": project.channels[channel].rendering,
            }
            for channel in sorted(project.channels)
        },
        "mcp_servers": {
            spec.name: {key: value for key, value in spec.to_dict().items() if key != "name" and value}
            for spec in sorted(project.mcp_servers, key=lambda spec: spec.name)
        },
    }
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=False, width=100)


def read_project() -> ProjectFile:
    """The project file of the project this process serves, from what is on disk."""
    graph = read_graph()
    channels = {}
    channel = graph.settings.input
    if channel in DEFAULT_SECRET_KEYS:
        # A channel nobody has configured yet runs with its defaults, so those
        # are what the file says.
        spec = read_channel_config(channel) or default_channel_spec(channel)
        channels[channel] = ChannelSettings(admission=spec.admission, rendering=spec.rendering)
    return ProjectFile(graph=graph, channels=channels, mcp_servers=tuple(read_servers()))


def write_project_file(project: ProjectFile, path) -> Path:
    """Write the project file for ``project`` at ``path``, replacing what is there."""
    destination = Path(path).expanduser()
    try:
        destination.write_text(dump_project_file(project), encoding="utf-8", newline="\n")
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
        channels[channel] = ChannelSettings(admission=admission, rendering=rendering)
    return channels
