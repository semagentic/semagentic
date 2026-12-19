"""One agent node's session: the runtime it runs in, and how it is configured.

A session is one node's. It is keyed by the node it runs — one node, one
session — and it belongs to the supervisor process rather than to any
connection: closing a tab does nothing to it, and the next client attaches to
the same one.

What is here is what a session *is*: the backend the node runs in, the identity
it is registered at the gateway under, the config chain that decides what it
runs with, and starting and ending it. What is deliberately **not** here is
everything a client can ask that is not one node's session — the keychain, the
authored files, a run of the whole graph, the transcript, the connection. Those
belong to :class:`~semagentic.supervisor.dispatcher.Dispatcher`, which holds a
session and routes to it.

Nothing here writes to a client. A session produces events and returns status;
who is watching, and whether anybody is, is not its business. That is what lets
a turn outlive the tab that started it.

The gateway is not this class's to start or stop. It is install-lifetime and
shared by every session (architecture §3.4), so a session registers its own
grant with it and revokes that on the way out, and nothing more.
"""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Callable, Iterator, List, Optional

from ..config import AgentConfig, validate_permissions
from ..egress import LIVE_HOSTS, effective_allowlist
from ..graph.envelope import Envelope
from ..graph.layout import delete_history, empty_inbox, empty_outbox, outbox_dir
from ..graph.mailbox import Mailbox
from ..graph.spec import COMM_IN, NodeKind, NodeSpec
from ..graph.workflow_settings import WorkflowSettings
from ..runtime.context_manager import history_chars_for
from ..runtime.errors import GraphError
from ..runtime.live_providers import live_provider_class
from ..runtime.providers import build_provider
from ..runtime.socket_gateway_link import GatewayEndpoint
from .backends import SandboxBackend
from .call import TestCall, VoiceEnabledRunner, allow_live_hosts
from .gateway_process import GatewayProcess
from .models import remember_model, resolve_known_model, unlisted_model_capabilities
from .proxy_process import apply_workflow_allowlist, provider_host
from .runner import GraphRunner, clear_queue, mint_session_id, mint_session_token, with_gateway_app
from .channel_store import rendering_for_input
from .workspace import (
    node_workspace,
    prepare_node_workspace,
    code_mount,
    read_graph,
)

# The node a session runs when the caller names none: one agent, its two
# communication ports, no edges. It is a graph of one, which is what an
# interactive session is.
INTERACTIVE_NODE = "session"

def interactive_node() -> NodeSpec:
    """The single-node graph a session with no node named runs.

    Constructed rather than looked up, so talking to one agent needs no authored
    graph — but it is an ordinary node in every respect, and that is the point.
    It is interactive, which is the whole of what gives it the two ports it
    receives and answers on; it has an Emit tool because it has an output port,
    the same way every other node does. A node built without ports would be a
    second kind of agent, answering in prose because nothing else was open to
    it, and the same prompt would behave one way in a session and another in a
    graph.

    If the user has included a node named ``session`` in ``workflow.yaml``, it
    is used like any other spec. That is how an interactive agent gets an
    authored objective and model. Absent that, it runs with no prompt: a node's
    prompt is the whole of its system prompt, so text invented here would be one
    every interactive session carried without anyone having written it.
    """
    try:
        graph = read_graph()
    except GraphError:
        graph = None
    if graph is not None and INTERACTIVE_NODE in graph.nodes:
        return graph.nodes[INTERACTIVE_NODE]
    spec = NodeSpec(name=INTERACTIVE_NODE, kind=NodeKind.AGENT, can_interact=True)
    spec.inputs = tuple(spec.open_inputs())
    spec.outputs = tuple(spec.open_outputs())
    return spec


def _seeds_from(raw) -> dict:
    """What a run supplies to the graph's open inputs, as ``node:port`` to values.

    A single string is taken as one value, because supplying one input is the
    ordinary case and making the caller wrap it in a list would be ceremony.
    """
    if not isinstance(raw, dict):
        raise GraphError("'inputs' must be an object keyed by 'node:port'", code="supervisor.session.inputs_must_object_keyed")
    seeds = {}
    for endpoint, value in raw.items():
        values = value if isinstance(value, list) else [value]
        seeds[str(endpoint)] = [str(item) for item in values]
    return seeds


# How long ending a session waits for its call to hang up before stopping the runtime anyway.
_TEST_CALL_JOIN_SECONDS = 5.0

class Session:
    """One node's session: the runtime it runs in, and what it runs with."""

    def __init__(
        self,
        backend: SandboxBackend,
        gateway: Optional[GatewayProcess] = None,
        backend_factory: Optional[Callable[[], SandboxBackend]] = None,
        graph_path: Optional[str] = None,
        proxy=None,
    ):
        self.backend = backend
        # The call this Test session has open, and what its status was when it started.
        self.test_call: Optional[TestCall] = None
        self._status_on_call: dict = {}
        # How a graph run gets a backend per node. A backend hosts one session,
        # so running nodes at the same time needs one each; without a factory
        # there is only the instance above, and a run is held to one node at a
        # time rather than quietly sharing a backend between two.
        self.backend_factory = backend_factory
        # Which graph this supervisor reads. ``None`` is the install's own; a
        # path is one the client named, so a graph can live with the project it
        # is for. Needed here to find the node this session runs; the client
        # seam is given the same value, to answer the verbs about the files.
        self.graph_path = graph_path
        self.gateway = gateway or GatewayProcess()
        # The other enforcer, when this install runs one. ``None`` leaves every
        # sandbox on the arrangement that predates it: no session network, and
        # no proxy address in its environment.
        self.proxy = proxy
        self.session_id: Optional[str] = None
        # This session's credential for the proxy, which is not the one it
        # presents to the gateway.
        self._proxy_token: Optional[str] = None
        # Which node this session is for, when there is one. A graph run has no
        # single answer to this and does not set it: every node it starts
        # carries its own name on every event it sends.
        self.node_name: Optional[str] = None
        # A workflow owns the runtimes for all nodes it has reached. Its
        # scheduler survives subsequent user inputs so those runtimes and their
        # in-memory conversations do too.
        self._graph_runner: Optional[GraphRunner] = None
        # Set by :meth:`cancel_workflow`. Never cleared: the session of a
        # stopped conversation runs no further pass.
        self._cancelled = False
        # The spec this session is on. Held because a typed turn is a message on
        # one of its ports, and which port that is is a fact about the node.
        self.node_spec: Optional[NodeSpec] = None
        # What this run asked for, on top of the files. Kept across the
        # session: each ``set_config`` names only what it changes, and a config
        # is rebuilt from the files every time, so a model chosen earlier would
        # be lost by a later change of permissions if it were not held here.
        self._overrides: dict = {}
        self._workflow_defaults: dict = {}
        self._testing = False

    @property
    def started(self) -> bool:
        """Whether a runtime is up and registered at the gateway."""
        return self.session_id is not None

    # -- what a client asks of one node's session ---------------------------

    def start_node(
        self, node: str, overrides: dict, rid: int, approver, test: bool = False
    ) -> None:
        """Run ``node``, with ``overrides`` on top of what its files say.

        Naming nothing asks for a session with no graph behind it, which is a
        graph of one node — see :func:`interactive_node`.
        """
        self._remember_overrides(overrides)
        spec = self._node(node)
        graph = read_graph(self.graph_path) if node else None
        settings = graph.settings if graph else WorkflowSettings()
        self._workflow_defaults = graph.defaults if graph else {}
        self._testing = test
        if test:
            delete_history(node_workspace(spec.name))
        self._start_session(spec, rid, approver, settings)

    def forget(self) -> None:
        """End the conversation: every task drops what it remembers of it.

        Every task in the graph, not only the one that held the counterpart. A
        worker remembers the conversation it worked on too, and a workflow whose
        front door started clean while its back room still held the last
        caller's case would be worse than one that forgot nothing.
        """
        try:
            graph = read_graph(self.graph_path)
        except GraphError:
            graph = None
        names = list(graph.nodes) if graph else []
        if self.node_name and self.node_name not in names:
            names.append(self.node_name)
        for name in names:
            delete_history(node_workspace(name))

    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        """One turn of the node this session is on, given what the user typed.

        **What arrives from outside is a message on a port, not a second way
        in.** A node has one way to receive anything, and it is its inbox; a
        prompt handed straight to the agent loop would be a channel no graph can
        wire and no other node has. So the text is delivered as an envelope and
        the turn itself is run with nothing, which is exactly what a graph pass
        does — the same agent behaves the same way in a session and in a pass.

        **Which port depends on what the node is.** An interactive node hears on
        the communication port the flag opened for it. That port is the
        workflow's way in, whether what comes through it is somebody typing, a
        scheduled run, or a message from another system; a chat is the channel
        bound to it here. A node that is not interactive has no way in from
        outside, and the only reason to type at one is to try it out — so the
        text arrives on the port its upstream would have used, which is the
        message it is missing rather than a conversation it cannot hold.
        """
        if self.node_spec is not None and self.node_spec.voice_model:
            raise GraphError(f"task '{self.node_spec.name}' works only on a call", code="supervisor.session.voice_task_call_only")
        self._refuse_during_call()
        if prompt.strip() and self.node_spec is not None:
            self._deliver_turn(self.node_spec, prompt)
        session_id = self.session_id
        return (
            with_gateway_app(event, self.gateway, session_id, rid)
            for event in self.backend.run_turn(rid, "")
        )

    def start_test_call(self, rid: int, on_event, audio, on_end) -> None:
        """Start a call on the task this Test session holds. Returns at once, and ``on_end`` is told when it is over.

        The session's runtime is reading its own stdin for the call's frames until
        then, so nothing else may ask it anything (:meth:`_refuse_during_call`).
        """
        spec = self.node_spec
        if spec is None or not self._testing or not spec.voice_model:
            raise GraphError("this session is not a test of a voice task", code="supervisor.session.not_voice_test")
        self._refuse_during_call()
        self._status_on_call = self.status(rid)

        def ended(failure) -> None:
            self.test_call = None
            on_end(failure)

        self.test_call = TestCall(self.backend, spec, rid, on_event, audio, ended)
        self.test_call.start()

    def _refuse_during_call(self) -> None:
        if self.test_call is not None:
            raise GraphError("this session has a call open", code="supervisor.session.call_open")

    def spoken(self) -> List[dict]:
        """What the node produced in the turn just run.

        A node's answer leaves it as an Emit, the same in a session as in a pass.
        Nothing else it does is an answer — the tool call that produced it is a
        step, and the text it may write alongside is thinking out loud — so this
        is what a client showing the exchange has to draw.
        """
        spec = self.node_spec
        if spec is None:
            return []
        workspace = node_workspace(spec.name)
        mailbox = Mailbox(workspace, spec.name)
        open_outputs = {port.name for port in spec.open_outputs()}
        ports = spec.output_names() if self._testing else list(open_outputs)
        said = []
        for port in ports:
            for envelope in mailbox.outbox(port):
                message = {
                    "node": spec.name,
                    "port": port,
                    "id": envelope.id,
                    "content_type": envelope.content_type,
                    "text": envelope.read_text(outbox_dir(workspace, port), workspace),
                }
                if port not in open_outputs:
                    message["unreachable"] = True
                said.append(message)
        return said

    def _deliver_turn(self, spec: NodeSpec, text: str) -> None:
        """Put one typed message in the node's inbox, on the port that suits it.

        The inbox is emptied first. A turn reads the
        messages it was given rather than those and everything said before.
        """
        port = self._turn_port(spec)
        if port is None:
            raise GraphError(
                f"task '{spec.name}' has no input port to be given anything on. "
                "Make it interactive, or open an input on it", code="supervisor.session.task_no_input_port"
            )
        workspace = node_workspace(spec.name)
        empty_inbox(workspace)
        empty_outbox(workspace)
        Mailbox(workspace, spec.name).deliver(
            Envelope.new(node="user", port=port, seq=1, text=text), port
        )

    @staticmethod
    def _turn_port(spec: NodeSpec) -> Optional[str]:
        if spec.can_interact:
            return COMM_IN
        return spec.input_names()[0] if spec.inputs else None

    def clear_history(self, rid: int) -> None:
        self._refuse_during_call()
        self.backend.clear_history(rid)

    def list_models(self, rid: int) -> list:
        self._refuse_during_call()
        return self.backend.list_models(rid)

    def set_config(self, overrides: dict, rid: int) -> dict:
        """Apply what a client changed to the session already running.

        Rebuilt from the files with every override this session has collected,
        rather than patched: each call names only what it changes, and the
        chain below it may have moved.
        """
        self._remember_overrides(overrides)
        cfg = self._cfg_for(self._node(self.node_name or ""))
        cfg.working_dir = str(node_workspace(self.node_name or ""))
        self._refuse_during_call()
        self.backend.update_config(cfg, rid)
        return self.status(rid)

    def _node(self, name: str) -> NodeSpec:
        """The spec for the node a session is on.

        Which node a session runs is the caller's to say: no node in a graph is
        the one a supervisor would otherwise pick.

        Naming nothing is not that question, though. It asks for a session with
        no graph behind it at all, which is a graph of one node: the interactive
        case, where a user is talking to a single agent rather than running
        something they wired up. That node is constructed here (see
        :func:`interactive_node`) rather than looked up, so it is not a node in
        anybody's graph and has no standing in one.
        """
        if not name:
            return interactive_node()

        graph = read_graph(self.graph_path)
        spec = graph.nodes.get(name)
        if spec is None:
            known = ", ".join(sorted(graph.nodes)) or "none"
            raise GraphError(f"this graph has no node called '{name}' (it has: {known})", code="supervisor.session.graph_no_node_called")
        return spec

    def _remember_overrides(self, overrides: dict) -> None:
        if "permissions" in overrides:
            validate_permissions(overrides["permissions"])
        self._overrides.update(overrides)

    def _cfg_for(self, spec: NodeSpec, defaults: Optional[dict] = None, *,
                 permissions: Optional[str] = None) -> AgentConfig:
        """Resolve a node's config: the files, then what this run asked for.

        The whole chain lives here rather than half here and half in the client,
        because the middle layer is the node's own spec and this is the process
        that reads it. The client sends only what it was told explicitly — a
        flag — and this adds the rest.

        Where the node works is not part of it. That is assigned by whoever
        starts the session, so neither a file nor a payload can move a node.
        """
        cfg = AgentConfig()
        cfg.apply_overrides(defaults if defaults is not None else self._workflow_defaults)
        cfg.apply_overrides(spec.config)
        if permissions is not None:
            cfg.permissions = permissions
        cfg.apply_overrides(self._overrides)
        model = resolve_known_model(cfg.model)
        if model is None:
            cfg.model_capabilities = unlisted_model_capabilities(cfg.model)
        else:
            cfg.model = model.model
            cfg.model_capabilities = model.capabilities
            if cfg.max_history_chars is None:
                cfg.max_history_chars = history_chars_for(model.context_window, cfg.max_tokens)
        return cfg

    def _start_session(
        self, spec: NodeSpec, rid: int, approver, settings: WorkflowSettings
    ) -> None:
        """Register the session, then start the runtime. In that order.

        The gateway must know the session before anything can call it. Reverse
        these two and the runtime's first tool call races a gateway that has
        never heard of it.

        A session already running is ended first. ``start_session`` names the
        node to run *now*, and this process holds one session; leaving the
        previous runtime up would keep a sandbox and a live gateway grant for a
        node nobody is watching. Its transcript goes with it, because the
        transcript is what a client attaching later is caught up from and turns
        belonging to a node that is no longer running are not a record of this
        session.
        """
        if self.session_id is not None:
            self.teardown(rid)

        # Before either, because the mount, the runtime's file tools and the
        # node's own copy of its spec all need the folder to be there already.
        cfg = self._cfg_for(spec)
        live = live_provider_class(spec.voice_model) if spec.voice_model else None
        proxy_options = {}
        if self.proxy is not None:
            url = f"https://{LIVE_HOSTS[live.name]}" if live else build_provider(cfg.model, cfg).base_url
            if self._testing:
                # Tests can run before the first graph pass and alongside other tests.
                # A session grant keeps their policies independent.
                allowlist = effective_allowlist(settings.egress_allowlist)
                host = provider_host(url)
                if host and host not in allowlist:
                    allowlist.append(host)
                proxy_options["allowlist"] = allowlist
            else:
                self.proxy.allow_provider_url(url)
        # Recorded here because this is where the chain ends: what a client
        # asked for, what the node's spec says and what the install defaults to
        # have all been applied, so this is the id the session will run with.
        remember_model(cfg.model)
        cfg.working_dir = str(prepare_node_workspace(spec, settings))
        cfg.code_dir = str(code_mount(spec) or "")
        cfg.rendering = rendering_for_input(settings.input)
        self.node_name = spec.name
        self.node_spec = spec
        session_id = mint_session_id()
        token = mint_session_token()
        proxy_token = mint_session_token()
        gateway_proxy = (
            self.proxy.gateway_proxy_url(session_id, proxy_token)
            if self.proxy is not None
            else ""
        )
        self.gateway.register_session(
            session_id, token, rid, proxy=gateway_proxy,
            allowed_tools=cfg.allowed_tools, disallowed_tools=cfg.disallowed_tools,
            node=spec.name, indexes=[source.name for source in spec.indexed_sources],
        )
        self.session_id = session_id
        self._proxy_token = proxy_token
        network = None
        try:
            if self.proxy is not None:
                self.proxy.register_session(session_id, proxy_token, node=spec.name, **proxy_options)
                # Allocate a session network for the containerized runtime.
                network = self.proxy.network_for(session_id)
            # Where the gateway listens and which session this is: the two
            # halves only the supervisor knows. Handed over as coordinates so
            # the backend can connect, pass them down a pipe, or put them in a
            # container's environment, depending on where its runtime lives.
            host, port = self.gateway.get_endpoint(rid)
            proxy_url = (
                self.proxy.proxy_url(session_id, proxy_token)
                if self.proxy is not None
                else ""
            )
            endpoint = GatewayEndpoint(
                host, port, session_id, token, proxy=proxy_url, tunnel=network is not None
            )
            self.backend.start_session(
                cfg, lambda _rid, n, i: approver(_rid, n, i), endpoint, rid, network
            )
            if live:
                self.gateway.grant_voice(session_id, live.name, rid)
        except Exception:
            # A session that never started must leave nothing behind: no live
            # grant at the gateway, and no link still bound in the runtime.
            #
            # This is here for the *recoverable* failure specifically. The
            # other two exits already revoke: an unrecoverable one goes through
            # ``_fatal``, and anything unwinding out of ``serve`` hits its
            # ``finally``. A recoverable one does neither — ``serve`` reports
            # it and carries on — so without this the supervisor would keep
            # serving while the gateway held a credential for a session that
            # does not exist.
            #
            # It unwinds and re-raises: nothing is classified here, and the
            # error reaches the same handler it would have reached anyway.
            self.teardown(rid)
            raise

    def _allow_model_hosts(self, graph, tasks) -> None:
        """Let the models of the agent tasks ``tasks`` through the egress proxy."""
        if self.proxy is None:
            return
        for task in sorted(tasks):
            spec = graph.nodes[task]
            if spec.kind is NodeKind.AGENT:
                cfg = self._cfg_for(spec, graph.defaults)
                self.proxy.allow_provider_url(build_provider(cfg.model, cfg).base_url)

    def run_graph(self, rid: int, params: dict, send, approver) -> dict:
        """Run every node in the graph, in dependency order, and collect the result.

        The whole of this end's part in a run: start it, and be told when each
        node is done so the next can be scheduled. Nothing here does a node's
        work — each one runs in its own sandbox, and this process holds only the
        two ends of each edge.

        **Not this session's run**, and it sets nothing on this object: a graph
        run has no single node to be the session of, and the nodes it starts get
        backends of their own from the factory. It is here because the two
        things a run needs — a way to make backends, and the config chain that
        decides what each node runs with — are here, and nowhere else. ``send``
        and ``approver`` come from the client seam for the same reason: who is
        watching a run is not a session's business.
        """
        # What the run named explicitly — a model, a permission mode — on top of
        # every node's own config. A run-wide flag is the outermost layer, so it
        # is applied to each node as its config is resolved.
        self._remember_overrides(params.get("config") or {})

        graph = read_graph(params.get("graph") or self.graph_path)
        self._workflow_defaults = graph.defaults
        seeds = _seeds_from(params.get("inputs") or {})
        # A scheduled pass names the task its schedule starts, and runs that
        # task's chain. Every other pass is a conversation's, and runs the rest.
        chain = str(params.get("chain") or "")
        if chain and chain not in graph.scheduled_tasks():
            raise GraphError(f"this workflow has no task called '{chain}' that runs on a schedule", code="supervisor.session.workflow_no_task_called")
        tasks = graph.chain(chain) if chain else graph.conversation_tasks()
        # The tasks the pass starts with a turn of their own, given ``opening``
        # as its text: the scheduled task, or a conversation's tasks woken by
        # a publish they listen to.
        opening = str(params.get("opening") or "")
        wake = [str(task) for task in params.get("wake") or []]
        for task in wake:
            if chain or task not in tasks:
                raise GraphError(f"'{task}' is not a conversation task this pass can wake", code="supervisor.session.not_conversation_task_pass")
        openings = {task: opening for task in ([chain] if chain else wake)}

        # A pass that is a voice call on this task.
        call = str(params.get("call") or "")
        if call and (chain or call not in graph.voice_tasks() & tasks):
            raise GraphError(f"'{call}' is not a task here that takes voice calls", code="supervisor.session.not_voice_task")

        # Before any node starts, so a node's first tool call is already under
        # this workflow's policy. Left until later, a node could egress under
        # the previous run's allowlist and reach a host this workflow does not
        # name.
        apply_workflow_allowlist(self.proxy, graph.settings)
        # After it, which replaces the list. Every pass sets the list again for
        # the whole install, and a call reconnects for as long as it lasts.
        voice_tasks = graph.voice_tasks() & tasks
        if voice_tasks:
            allow_live_hosts(self.proxy, [graph.nodes[task] for task in voice_tasks])
        # Also after it. A runtime from an earlier pass does not start again, so
        # the host allowed when it started has to be allowed again here.
        self._allow_model_hosts(graph, tasks - voice_tasks)

        if self.backend_factory is None:
            raise GraphError("running a workflow requires a backend factory for its node runtimes", code="supervisor.session.running_workflow_requires_backend")
        max_parallel = params.get("max_parallel") or graph.settings.max_parallel

        if self._graph_runner is None:
            runner_class = VoiceEnabledRunner if voice_tasks else GraphRunner
            self._graph_runner = runner_class(
                graph=graph,
                backend_factory=self.backend_factory,
                gateway=self.gateway,
                config_for=lambda spec: self._cfg_for(spec, graph.defaults, permissions=graph.settings.permissions),
                send=send,
                approver=approver,
                max_parallel=max_parallel,
                proxy=self.proxy,
                tasks=tasks,
            )
        else:
            # The runner retains node runtimes, but the client request that is
            # currently observing them changes every turn. Its callbacks close
            # over that request id, so keeping the first ones would stream later
            # node events under a stale id that the client correctly ignores.
            self._graph_runner.send = send
            self._graph_runner.approver = approver
        # After the runner exists, because a cancel that arrived first found
        # none to stop and left only the flag.
        if self._cancelled:
            self._graph_runner.cancel()
        if call:
            return self._graph_runner.run_call(rid, call)
        return self._graph_runner.run(rid, seeds, openings)

    def call_frame(self, frame: dict) -> None:
        """Pass one frame from the page to the voice call this session is running, if any."""
        runner = self._graph_runner
        if isinstance(runner, VoiceEnabledRunner):
            runner.call_frame(frame)

    def cancel_workflow(self) -> None:
        """Stop the running pass, and any pass after it, from another thread.

        For a conversation being stopped. The flag is set before the runner is read,
        and :meth:`run_graph` reads the flag after it makes a runner, so a pass
        whose runner is made at the same moment is cancelled by one or the
        other.
        """
        self._cancelled = True
        runner = self._graph_runner
        if runner is not None:
            runner.cancel()

    def end_workflow(self, rid: Optional[int], *, forget: bool = True) -> None:
        """Release retained graph runtimes and, unless told not to, end the conversation.

        Ending it discards what the tasks remember and the messages still
        queued for them. Not forgetting is a conversation being frozen, which
        keeps both for when it carries on.
        """
        if self._graph_runner is not None:
            self._graph_runner.close(rid)
            self._graph_runner = None
        if forget:
            self.forget()
            clear_queue()

    def workflow_open_inputs(self) -> List[str]:
        """The open inputs of the part of the workflow this session runs."""
        runner = self._graph_runner
        if runner is None:
            return []
        return [endpoint for endpoint in runner.graph.open_inputs() if endpoint.partition(":")[0] in runner.tasks]

    def status(self, rid: int) -> dict:
        """The runtime's status, plus the fact only this process holds.

        The runtime cannot report where its node's folder is on this machine:
        in a container it only ever sees ``/workspace``, and the host path
        behind that mount is deliberately never told to it.
        """
        if self.test_call is not None:
            return self._status_on_call
        payload = asdict(self.backend.status(rid))
        # The runtime names the provider its typed turns would use, and this task takes none.
        if self.node_spec is not None and self.node_spec.voice_model:
            payload["provider_kind"] = live_provider_class(self.node_spec.voice_model).name
        if self.node_name:
            payload["workspace"] = str(node_workspace(self.node_name))
        return payload

    def _end_session(self, rid: int) -> None:
        session_id, self.session_id = self.session_id, None
        self._proxy_token = None
        if session_id is None:
            return
        try:
            self.gateway.end_session(session_id, rid)
        except Exception:
            # Teardown is best-effort and must never mask the root failure.
            pass
        if self.proxy is not None:
            try:
                self.proxy.end_session(session_id)
                self.proxy.release_network(session_id)
            except Exception:
                pass

    def teardown(self, rid: Optional[int], *, forget: bool = True) -> None:
        call = self.test_call
        if call is not None:
            call.hang_up()
            call.join(_TEST_CALL_JOIN_SECONDS)
        if self._graph_runner is not None:
            self.end_workflow(rid, forget=forget)
        try:
            self.backend.stop_session(rid)
        except Exception:
            # Teardown should be best-effort and never mask the root failure.
            pass

        # Revoke after the runtime has stopped calling, but unconditionally:
        # a backend that failed to stop must not keep a usable grant.
        self._end_session(rid)
        # No node is running here now. Whoever starts the next one names it,
        # and a name left behind would be reported to a client as the node of a
        # session that has ended.
        self.node_name = None
        self.node_spec = None
        self._overrides = {}
        self._workflow_defaults = {}
        self._testing = False
