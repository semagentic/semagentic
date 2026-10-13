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

**An export holds the one channel the workflow takes its input from**, the
``input`` in the workflow's settings, and none when that is the editor's
prompt. A project that used another channel earlier still has that channel's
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

**A top-level key this build does not know is refused.** Skipping it would
start a project without configuration its file declares.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict

import yaml

from ..graph.spec import GraphSpec
from ..graph.workflow_config import document_from_graph, graph_from_document
from ..relay.spec import ADMISSIONS, DEFAULT_SECRET_KEYS, default_channel_spec
from ..runtime.errors import EigenError
from ..supervisor.channel_store import read_channel_config
from ..supervisor.workspace import read_graph

FORMAT = "semagentic.project"
VERSION = 0.1

_KEYS = ("format", "version", "workflow", "channels")
_CHANNEL_KEYS = ("admission",)


@dataclass(frozen=True)
class ProjectFile:
    """What one project file holds."""

    graph: GraphSpec = field(default_factory=GraphSpec)
    # Channel name to its admission, for each channel the file configures.
    channels: Dict[str, str] = field(default_factory=dict)


def load_project_file(path) -> ProjectFile:
    """Read the project file at ``path``, or say what is wrong with it."""
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise EigenError(f"could not read the project file at {path}: {e}")
    except yaml.YAMLError as e:
        raise EigenError(f"{path} is not valid YAML ({e})")
    where = str(path)
    if not isinstance(raw, dict):
        raise EigenError(f"{where} must hold a YAML object")
    if raw.get("format") != FORMAT:
        raise EigenError(f"{where}: 'format' must be '{FORMAT}'")
    version = raw.get("version")
    if version != VERSION:
        raise EigenError(f"{where}: unsupported project file version {version!r}; expected {VERSION}")
    unknown = sorted(str(key) for key in raw if key not in _KEYS)
    if unknown:
        raise EigenError(f"{where}: this version does not know {', '.join(unknown)}")
    if "workflow" not in raw:
        raise EigenError(f"{where}: a project file needs a 'workflow'")
    return ProjectFile(
        graph=graph_from_document(raw["workflow"], f"{where}: workflow"),
        channels=_channels_from_document(raw.get("channels", {}), where),
    )


def dump_project_file(project: ProjectFile) -> str:
    """The project file for ``project``, as YAML text."""
    document = {
        "format": FORMAT,
        "version": VERSION,
        "workflow": document_from_graph(project.graph),
        "channels": {
            channel: {"admission": project.channels[channel]} for channel in sorted(project.channels)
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
        channels[channel] = spec.admission
    return ProjectFile(graph=graph, channels=channels)


def write_project_file(project: ProjectFile, path) -> Path:
    """Write the project file for ``project`` at ``path``, replacing what is there."""
    destination = Path(path).expanduser()
    try:
        destination.write_text(dump_project_file(project), encoding="utf-8", newline="\n")
    except OSError as e:
        raise EigenError(f"could not write the project file at {destination}: {e}")
    return destination


def _channels_from_document(raw: Any, where: str) -> Dict[str, str]:
    if not isinstance(raw, dict):
        raise EigenError(f"{where}: 'channels' must be an object keyed by channel name")
    channels = {}
    for channel, settings in raw.items():
        if channel not in DEFAULT_SECRET_KEYS:
            raise EigenError(f"{where}: unknown channel: {channel}")
        if not isinstance(settings, dict):
            raise EigenError(f"{where}: channel {channel} must be an object")
        unknown = sorted(str(key) for key in settings if key not in _CHANNEL_KEYS)
        if unknown:
            raise EigenError(f"{where}: channel {channel}: this version does not know {', '.join(unknown)}")
        admission = settings.get("admission")
        if admission not in ADMISSIONS:
            raise EigenError(f"{where}: channel {channel}: admission must be one of {', '.join(ADMISSIONS)}")
        channels[channel] = admission
    return channels
