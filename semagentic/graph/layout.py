"""Every folder this system keeps, and what is in each one.

**This docstring is the canonical layout.** Anything that creates, reads or
documents one of these paths should agree with it, and a change to the shape of
the tree belongs here first.

```
<project>/                      A folder the user chose, made a project by
                                `semagentic init` and served by
                                `semagentic serve`. Root is not sandboxed and
                                owns all paths here; no node sandbox is given
                                this level.

    workflow.yaml               USER-AUTHORED. A versioned, complete workflow
                                document containing defaults, graph settings,
                                edges, and every node's structure and prompt.
                                The editor saves here.

    sources/<name>/             AUTHOR-FILLED sources for node <name>: code it
                                runs, data it reads, anything prepared before
                                the run. Created empty when the graph is saved
                                and filled by hand. Never copied anywhere: this
                                one folder serves every run of the node.

                                Bind-mounted READ-ONLY into that node's sandbox,
                                where it appears as /src, and only when it has
                                something in it — an empty one is not mounted,
                                so a node with no sources has no /src at all.

    system/settings.yaml        The project's server settings: history
                                policy, egress proxy URL, log destination,
                                autosave interval, and run-history limit. Not a
                                node's config: these describe how the project is
                                served, not any agent in it. Configuration, not
                                runtime state. A reset deletes it, as it does
                                workflow.yaml and sources/.

    system/last_models.json     NOTICED, not authored. The model ids this
                                project has been asked to run, most recent
                                first, so a client can offer the ids it could
                                not have been built knowing. Nothing reads it to
                                decide anything.

<project>/.semagentic/          What running the project produces. Ignored by
                                git through its own .gitignore. A reset empties
                                it apart from the three files below.

    instance.json               The project's instance id, which scopes its
                                Docker names and labels and names its keychain
                                store, and the port it last served on.
    serve.lock                  Held by the one server running the project.
    .gitignore                  Ignores this folder.

    channels/<channel>/         ROOT-MANAGED channel configuration and state.

        config.json             secret_key, allow_from and provider hosts.
        state.json              cursor and last channel state.
        invites.json            pending participant invite hashes.

    mcp/<server>/               ROOT-MANAGED MCP server configuration.

        config.json             name, url, and the secret name and header sent.
        tools.json              the tools the user approved, their fingerprint,
                                and the url and secret they were approved for.

    conv/<id>/                  One conversation's private execution root.
                                Root chooses an opaque id and copies its
                                authored workflow to workflow.yaml here before
                                starting each child. Root keeps this directory
                                while the conversation runs, and after it is
                                frozen or ended, and removes it only past the
                                workflow's saved-conversations limit.

        workflow.yaml           SUPERVISOR-READ snapshot for this execution.

        conversation.json       ROOT-ONLY. Which conversation this is, and
                                whether it is frozen or ended, read back when
                                the server starts.

        transcript.jsonl        ROOT-ONLY. The conversation's events.

        queue/<name>/<port>/    SUPERVISOR-ONLY pending envelopes. It stays
                                outside every mount so a node cannot read,
                                edit or delete work before scheduling.

        publishing/<task>/      ROOT-PREPARED, written by the node. What <task>,
                                whose `publishes` is on, is writing in this
                                conversation, started as a copy of its current
                                version. Bind-mounted read-write at /publish
                                into that node's sandbox. After each pass that
                                succeeds, root copies it into the next version
                                if it changed. After one that fails, and before
                                each pass, root refills it in place with the
                                current version.

        mount/<name>/           <<< THE MOUNT. This folder, and nothing else in
                                its run tree, is bind-mounted into node <name>'s
                                sandbox, where it appears as /workspace. The
                                only other host path a sandbox can reach is its
                                own sources/<name>/ at /src, read-only. A node
                                cannot see the project's other paths, cannot
                                read the authored workflow, and cannot reach
                                another node's mount point or another node's
                                sources.

            spec/               WRITTEN BY THE SUPERVISOR, READ BY THE NODE.
                                node.json and prompt.md — the same pair as the
                                active node's structure and prompt, copied here
                                because reading them is how the runtime learns
                                its own ports and objective. File tools refuse
                                to write here, so a node does not rewrite its
                                objective while carrying it out.

            inbox/<port>/       WRITTEN BY THE SUPERVISOR, READ BY THE NODE.
                                One directory per input port, holding the
                                envelopes delivered for this run — from upstream
                                nodes, or supplied by the run itself.

            outbox/<port>/      WRITTEN BY THE NODE, READ BY THE SUPERVISOR.
                                One directory per output port. The Emit tool
                                writes envelopes here; any other file the node
                                leaves here is harvested into one, so output does
                                not depend on which tool produced it. The
                                supervisor copies from here along outgoing edges.

            state/              THE NODE'S. Whatever it wants to survive its next
                                run — notes, a checklist, anything it chooses to
                                keep. Nothing here is read by the system.

    proxy/                      ROOT-OWNED, generated state for the
                                managed egress proxy. It is not workflow
                                configuration and is never mounted into a node.

        squid.conf              Rendered proxy configuration, rebuilt from the
                                project's proxy settings when the proxy starts.

        state/                  The directory mounted into the proxy container
                                so session grants can be revoked by replacing
                                the state file atomically.

            sessions.json       SUPERVISOR-WRITTEN, PROXY-READ. The active
                                per-session proxy credentials and node labels.

    published/<task>/           ROOT-WRITTEN. What task <task>, whose
                                `publishes` is on, last published from any
                                conversation. One folder per version, named by
                                its UTC publish time, and `current`, a relative
                                link to the newest. Bind-mounted READ-ONLY at
                                /published/<task> into each node whose
                                uses_files_from names <task>. Root switches
                                `current` to publish, which a sandbox already
                                running sees through its mount.

    index/<name>/<source>.sqlite
                                ROOT-WRITTEN, GATEWAY-READ. The search index of
                                the folder <source> of node <name>'s sources,
                                when its `sources` lists that folder with an
                                index. Never mounted: the gateway answers the
                                node's searches of it.

    logs/<id>_log.jsonl         ROOT-WRITTEN execution audit log. The root
                                routes the child supervisor's stream and its
                                own workflow frames here, outside the ephemeral
                                run root.
```

**Who owns which half.** This module owns everything below
`conv/<id>/mount/<name>/` and is handed that path. `sources/<name>/`
is the author's and is resolved by the supervisor, which is what decides whether
it is mounted at all. Root turns the
project into authored and execution roots; a child supervisor receives exactly
one execution root. Nothing importable from a sandbox can work out where any
other host path is.

**A run clears the mailboxes and nothing else.** ``prepare_workspace`` empties
``inbox`` and ``outbox`` because they describe one run: a node re-run against a
second set of inputs must not read the first set's, and its outbox must not
report last run's work as this run's. ``spec/`` is rewritten from the authored
file at the same moment. ``state/`` and the working area are left alone, which
is the whole difference between them.

**One mount, so parts of this are a layout rather than a boundary.** Everything
under ``mount/<name>/`` is inside the single bind mount and therefore
visible to the node, including ``spec/``. ``WorkspacePath`` refuses file-tool
writes into ``spec/``, but ``Bash`` is not path-guarded, so a determined node
can write anywhere under its own mount point. Two things make that acceptable
rather than a hole:

* **Nothing there is a secret.** A node's spec and prompt are its own, and it is
    about to be given the prompt anyway. No credential is ever written into a
    mount point.
* **Nothing there is authoritative.** The node snapshot in ``spec/`` is a copy;
    the authored workflow lives outside every workspace and is copied in again
    before every run, so a node that rewrites its copy has changed nothing about
    the next one. The same is true of its inbox: what arrives next is whatever
    the supervisor delivers after clearing it.

What the node cannot do with its mount is make the supervisor act through a
link it left there. Everything the supervisor reads or writes below
``mount/<name>/`` goes through :mod:`semagentic.graph.confined`, which follows
no symlink and opens only regular files.

**``sources/<name>/`` gets a read-only mount of its own, at ``/src``.** The
files there are the author's originals. Nothing rewrites them before a run, and
every run of the node gets that same folder — two conversations can be running
the node at once. A node that edited a script there would change what it runs
next time, and what the other conversation is running now. Read-only stops that,
and it takes a separate mount: anything inside ``mount/<name>/`` belongs to that
folder's read-write mount. The kernel does the refusing, so ``Bash`` cannot get
around it either.

A node cannot reach another node's mount point or another node's sources. Those
are other mounts, and it was never given them. ``spec/`` and ``inbox/`` could be
protected the same way, each with a read-only mount of its own.

**A run's result is not stored.** The outputs no edge carries away are read out
of the producing nodes' outboxes and returned to whoever asked for the run. There
is no archive directory: it would be a second copy of something the run already
reported, going stale as soon as that node ran again.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from ..runtime.errors import GraphError
from ..runtime.workspace_path import RESERVED_DIR as SPEC_DIR
from . import confined
from .spec import NodeSpec
from .workflow_settings import WorkflowSettings

NODE_FILE = "node.json"
PROMPT_FILE = "prompt.md"
WORKFLOW_SETTINGS_FILE = "workflow.json"
INBOX = "inbox"
OUTBOX = "outbox"
STATE = "state"
MEMORY_FILE = "memory.json"


def spec_dir(workspace: Path) -> Path:
    return Path(workspace) / SPEC_DIR


def node_file(workspace: Path) -> Path:
    return spec_dir(workspace) / NODE_FILE


def prompt_file(workspace: Path) -> Path:
    return spec_dir(workspace) / PROMPT_FILE


def workflow_settings_file(workspace: Path) -> Path:
    return spec_dir(workspace) / WORKFLOW_SETTINGS_FILE


def inbox_dir(workspace: Path, port: Optional[str] = None) -> Path:
    base = Path(workspace) / INBOX
    return base if port is None else base / port


def outbox_dir(workspace: Path, port: Optional[str] = None) -> Path:
    base = Path(workspace) / OUTBOX
    return base if port is None else base / port


def memory_file(workspace: Path) -> Path:
    """Where a node's conversation is kept between turns.

    Beside the mailboxes rather than in ``state/``, because it has a lifetime of
    its own: ``state/`` is what the node made and outlives everything, the
    mailboxes are one turn, and this is one conversation. It survives a
    turn. A session ended on its own drops it; a workflow conversation keeps
    it, frozen or ended, until root deletes the conversation's folder.
    """
    return Path(workspace) / MEMORY_FILE


def read_memory(workspace: Path) -> List[dict]:
    """The messages a node has exchanged so far in this conversation.

    An unreadable file reads as no memory rather than as a failure. A node that
    has lost its history can still answer what is in front of it, which is a
    better outcome than a conversation that cannot continue at all.
    """
    path = memory_file(workspace)
    if not path.is_file():
        return []
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return held if isinstance(held, list) else []


def write_memory(workspace: Path, messages: List[dict]) -> None:
    """Keep what the node has said, for the next turn to carry on from."""
    try:
        memory_file(workspace).write_text(
            json.dumps(messages, indent=2) + "\n", encoding="utf-8"
        )
    except (OSError, ValueError):
        # A node that could not save its memory has still done its work. The
        # next turn starts cold, which is the behaviour without any of this.
        pass


def clear_memory(workspace: Path) -> None:
    """Forget the conversation. Called when one ends, and never between turns."""
    memory_file(workspace).unlink(missing_ok=True)


def state_dir(workspace: Path) -> Path:
    return Path(workspace) / STATE


def prepare_workspace(
    workspace: Path,
    spec: NodeSpec,
    settings: Optional[WorkflowSettings] = None,
) -> Path:
    """Make the workspace ready for one run of ``spec``, and return it.

    Done by the supervisor before the runtime starts, for the same reason the
    folder itself is: the container backend bind-mounts this path, and a
    directory the daemon finds missing it creates as root, leaving the node a
    workspace it cannot write in.

    ``settings`` is the graph-wide configuration this node may read at runtime.
    It is copied in rather than looked up at runtime, because the runtime may
    be in a container that cannot reach the workflow document.

    Everything below ``workspace`` is written through :mod:`confined`, because
    the node may have left a link anywhere in it since its last run.
    """
    workspace = Path(workspace)
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        # spec/ holds only what is written below, so it is made afresh, which
        # also drops anything the node left in its place.
        confined.empty_dir(workspace, spec_dir(workspace))
        # state/ is the node's. It is created once and never written in here,
        # so whatever the node has put at that name instead is left alone.
        if not os.path.lexists(state_dir(workspace)):
            confined.make_dirs(workspace, state_dir(workspace))

        confined.empty_dir(workspace, inbox_dir(workspace))
        confined.empty_dir(workspace, outbox_dir(workspace))
        for port in spec.input_names():
            confined.make_dirs(workspace, inbox_dir(workspace, port))
        for port in spec.output_names():
            confined.make_dirs(workspace, outbox_dir(workspace, port))

        confined.write_text(
            workspace,
            node_file(workspace),
            json.dumps(spec.to_workspace_dict(), indent=2, sort_keys=True) + "\n",
        )
        confined.write_text(workspace, prompt_file(workspace), spec.prompt)
        confined.write_text(
            workspace,
            workflow_settings_file(workspace),
            json.dumps((settings or WorkflowSettings()).to_dict(), indent=2, sort_keys=True) + "\n",
        )
    except OSError as e:
        raise GraphError(f"could not prepare the workspace for node '{spec.name}' at {workspace}: {e}", code="graph.layout.could_not_prepare_workspace")
    return workspace


def empty_inbox(workspace: Path) -> None:
    """Drop everything waiting in a node's inbox.

    A turn reads what it was handed rather than
    that and everything handed over before it.
    """
    confined.empty_dir(Path(workspace), inbox_dir(workspace))


def empty_outbox(workspace: Path) -> None:
    """Drop everything a node produced. Paired with :func:`empty_inbox`.

    What a node said in one turn is that turn's answer. Left in place it would
    be read again as the next turn's, which is how one reply becomes two.
    """
    confined.empty_dir(Path(workspace), outbox_dir(workspace))


def read_node_spec(workspace: Path) -> NodeSpec:
    """What this workspace's node is, read from inside it.

    This is how the runtime learns what it is running. It reads its own
    workspace and is told nothing about any other node, which is what keeps a
    node's scope and objective private to it: there is no payload carrying every
    node's prompt that a single sandbox could read.

    Both halves, because the pair here mirrors the authored one exactly:
    ``node.json`` is the structure and ``prompt.md`` is the prose, and neither
    file holds the other's half.
    """
    path = node_file(workspace)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise GraphError(f"this workspace has no node spec at {path}: {e}", code="graph.layout.workspace_no_node_spec")
    except json.JSONDecodeError as e:
        raise GraphError(f"the node spec at {path} is not valid JSON ({e})", code="graph.layout.node_spec_not_valid")
    if not isinstance(data, dict):
        raise GraphError(f"the node spec at {path} must be a JSON object", code="graph.layout.node_spec_must_json")
    spec = NodeSpec.from_dict(str(data.get("name") or Path(workspace).name), data)
    spec.prompt = read_prompt(workspace)
    return spec


def read_workflow_settings(workspace: Path) -> WorkflowSettings:
    """Read the graph-wide settings the supervisor copied into this workspace."""
    path = workflow_settings_file(workspace)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise GraphError(f"could not read workflow settings at {path}: {e}", code="graph.layout.could_not_read_workflow")
    except json.JSONDecodeError as e:
        raise GraphError(f"workflow settings at {path} are not valid JSON ({e})", code="graph.layout.workflow_settings_not_valid")
    if not isinstance(data, dict):
        raise GraphError(f"workflow settings at {path} must be a JSON object", code="graph.layout.workflow_settings_must_json")
    return WorkflowSettings.from_data(data, str(path))


# A published folder holds one folder per version, named by the UTC time it was
# published, and a link called ``current`` to the newest. Readers mount the
# whole folder, so switching the link is what publishes a version to sandboxes
# that are already running.
PUBLISHED_CURRENT = "current"
_PUBLISHED_VERSION = "%Y%m%dT%H%M%SZ"
# How long a version's name is before any suffix that keeps two in one second apart.
_PUBLISHED_VERSION_CHARS = len("20000101T000000Z")


def published_version_name(moment: datetime) -> str:
    """The folder name of a version published at ``moment``."""
    return moment.astimezone(timezone.utc).strftime(_PUBLISHED_VERSION)


def published_at(folder: Path) -> Optional[datetime]:
    """When the version ``folder``'s ``current`` link names was published. ``None`` before the first.

    Read from the link's target, which root names by the time, so a reader in a
    sandbox needs no clock of its own and no file but the link.
    """
    try:
        name = os.readlink(Path(folder) / PUBLISHED_CURRENT)
    except OSError:
        return None
    try:
        return datetime.strptime(name[:_PUBLISHED_VERSION_CHARS], _PUBLISHED_VERSION).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def read_prompt(workspace: Path) -> str:
    """This node's own prompt. Empty when it has none, which is not this layer's to judge."""
    try:
        return prompt_file(workspace).read_text(encoding="utf-8")
    except OSError:
        return ""
