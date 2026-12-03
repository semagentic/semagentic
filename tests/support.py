"""Shared test scaffolding."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.socket_gateway_link import SocketGatewayLink  # noqa: E402
from semagentic.supervisor.gateway_process import GatewayProcess  # noqa: E402
from semagentic.supervisor.settings import config_path  # noqa: E402


def request_with_model_capabilities(request):
    """Attach the catalog data a provider receives when the supervisor starts an agent."""
    from semagentic.runtime.providers import ThinkingCapabilities
    from semagentic.supervisor.models import resolve_known_model, unlisted_model_capabilities

    model = resolve_known_model(request.model)
    capabilities = model.capabilities if model else unlisted_model_capabilities(request.model)
    request.thinking_capabilities = ThinkingCapabilities.from_wire(capabilities.get("thinking"))
    request.supports_temperature = capabilities.get("supports_temperature")
    return request


def declare_settings(**values) -> None:
    """Put system settings where a process this suite starts will read them.

    Written to the file rather than set on this process, because the reader is
    often elsewhere: a supervisor started as a subprocess loads the file at its
    own entry point and inherits nothing from here. The home fixture points that
    file at a temporary install.

    This process is pointed at them too, so a test that declares a setting and
    reads it in-process gets the same answer the child would.
    """
    import yaml

    from semagentic.system_settings import load, set_system_settings

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if not isinstance(data, dict):
        data = {}
    data.update(values)
    path.write_text(yaml.safe_dump(data, sort_keys=True), encoding="utf-8")
    set_system_settings(load())


def log_into(monkeypatch, directory=None, name=None, output_type="file") -> None:
    """Point this process's log at ``directory``, for a test that reads it.

    The suite logs nowhere by default (see ``conftest``), so a test asserting on
    the log has to ask for one. Two things decide where entries land: the
    settings say which file, and the output type says whether it is written.
    """
    from semagentic import logger, system_settings as settings_mod
    from semagentic.constants import DEFAULT_LOG_OUTPUT_TYPE

    settings = settings_mod.SystemSettings.from_dict(
        {"log_path": "logs" if directory is None else str(directory)}
    )
    monkeypatch.setattr(settings_mod, "_settings", settings)
    # Production derives fixed root/instance names. Tests often need an
    # isolated arbitrary file name so several cases can assert its contents.
    if directory is not None:
        path = Path(directory) / (name or "log.jsonl")
        monkeypatch.setattr(logger, "process_log_path", lambda: path)
    # ``None`` asks for the compiled default, which is what a supervisor
    # nobody has configured writes with.
    monkeypatch.setattr(
        logger, "_OUTPUT_TYPE", DEFAULT_LOG_OUTPUT_TYPE if output_type is None else output_type
    )


def declare_graph(nodes: dict, edges=None, **graph) -> None:
    """Write a graph and its node specs where the supervisor will read them.

    Most of this suite drives a session, and a session is a node's — so a test
    that wants one has to declare the node first, the same way a user does.
    ``nodes`` maps a name to the spec's own keys; anything a node spec needs and
    this leaves out is filled in with something runnable.
    """
    from semagentic.graph.spec import GraphSpec
    from semagentic.graph.workflow_config import write_workflow
    from semagentic.supervisor.workspace import graph_file

    authored = []
    for name, spec in nodes.items():
        spec = dict(spec)
        spec.setdefault("kind", "agent")
        prompt = spec.pop("prompt", f"You are the {name} node." if spec["kind"] == "agent" else "")
        authored.append({"name": name, "spec": spec, "prompt": prompt})

    write_workflow(
        GraphSpec.from_authored({"nodes": authored, "edges": edges or [], **graph}),
        graph_file(),
    )


def declare_workspace(path, name: str = "solo", **spec):
    """Make ``path`` a node's workspace, the way the supervisor does.

    A runtime reads what it is from inside its own workspace, so a test that
    starts one directly has to lay that out first — the folder alone is not a
    workspace any more.
    """
    from semagentic.graph.layout import prepare_workspace
    from semagentic.graph.spec import NodeSpec

    spec.setdefault("kind", "agent")
    prompt = spec.pop("prompt", f"You are the {name} node." if spec["kind"] == "agent" else "")
    node = NodeSpec.from_dict(name, spec)
    node.prompt = prompt
    return prepare_workspace(path, node)


ONE_NODE = "solo"


def declare_one_node(**spec) -> str:
    """The smallest graph there is: one node, no edges. Returns its name.

    Interactive unless a test says otherwise, because this is the node the
    session tests talk to and only an interactive node can be talked to — the
    flag is what gives it the port a typed turn arrives on.
    """
    spec.setdefault("can_interact", True)
    declare_graph({ONE_NODE: spec})
    return ONE_NODE


SESSION_ID = "session-under-test"
TOKEN = "token-under-test"


class RunningGateway:
    """A gateway process and a runtime's connection to it.

    Both halves, because they are two different objects reaching the same
    process by two different routes — the supervisor's pipe for lifecycle, the
    runtime's socket for anything that spends a credential. A test that wants
    to call a tool needs ``link``; one that wants to register or stop needs
    ``process``. Nothing offers both, which is the property under test.
    """

    def __init__(
        self,
        session_id: str = SESSION_ID,
        token: str = TOKEN,
        *,
        register: bool = True,
        bind_host: str = "127.0.0.1",
    ):
        self.session_id = session_id
        self.token = token
        self.process = GatewayProcess()
        # Loopback suits a test whose runtime is on this machine. One in a
        # container needs an address it can reach, which only its backend knows.
        self.process.start(bind_host=bind_host)
        if register:
            self.process.register_session(session_id, token, rid=1)
        host, port = self.process.get_endpoint(rid=1)
        self.link = SocketGatewayLink(host, port, session_id, token)

    def link_with(self, session_id: str, token: str) -> SocketGatewayLink:
        """A second link presenting different credentials."""
        return SocketGatewayLink(self.link.host, self.link.port, session_id, token)

    def close(self, rid: int) -> None:
        self.link.close()
        self.process.close(rid)
