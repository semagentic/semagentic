"""The agent runtime as a service.

Everything reachable from this module is what runs *inside* the sandbox once
the runtime is containerized: the agent loop, the provider adapters, and the
workspace tools. Nothing here reads a secret, starts a process, or decides a
policy — those live outside the boundary, in the gateway and the supervisor
(architecture §1.1).

The point of it being a class with a method per verb is that the seam is
already drawn. A :class:`RuntimeServer` is driven identically whether it is
called directly in the supervisor's process, as it is today, or across a pipe
into a container, as it will be. Both ends speak this method set, so
containerizing the runtime is a change of transport rather than a change of
contract — and the same golden transcript has to come out either way.

Two things it deliberately does not do:

* **It does not create its gateway.** ``start_session`` is handed one. The
  runtime is the half of the system the model steers, so it gets the ability
  to call the gateway and no ability to start, stop or re-point one.
* **It does not stop its gateway.** ``stop_session`` unbinds the link and drops
  the session's own objects. The gateway outlives every session and belongs to
  the supervisor.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Iterator, List, Optional

from ..config import AgentConfig
from ..graph.layout import PUBLISHED_CURRENT, read_memory, read_node_spec, write_memory
from ..graph.mailbox import Mailbox
from ..graph.rendering import RENDER_HTML, RENDER_STATIC
from ..graph.spec import NodeKind, NodeSpec
from . import gateway_link
from .agent import (
    Agent,
    Approver,
    Notice,
    TextChunk,
    ThinkingChunk,
    ToolCallEvent,
    ToolResultEvent,
    TurnDone,
)
from .errors import EigenError
from .gateway_catalog import GatewayToolCatalog
from .gateway_link import GatewayLink
from .nodes import AgentNode, Node, build_node
from .providers import Usage, build_provider, kind_from_model
from .tools import ToolRegistry
from .tools.emit import EmitTool
from .workspace_path import WorkspacePath


@dataclass
class SessionStatus:
    model: str
    permissions: str
    provider_kind: str
    history_messages: int
    tool_names: List[str]
    node: str = ""
    kind: str = ""


def _usage_to_dict(usage: Usage) -> dict:
    return {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_creation_input_tokens": usage.cache_creation_input_tokens,
        "cache_read_input_tokens": usage.cache_read_input_tokens,
        "reasoning_output_tokens": usage.reasoning_output_tokens,
        "summary": usage.summary(),
    }


def serialize_agent_event(ev) -> dict:
    """Turn one :class:`~semagentic.runtime.agent.AgentEvent` into wire data.

    This lives with the runtime rather than the supervisor because the runtime
    is where the events are produced, and because it is the one end that will
    be inside the container: the supervisor must receive plain data, not
    objects it could only rebuild by importing the agent loop.
    """
    if isinstance(ev, TextChunk):
        return {"type": "text_chunk", "text": ev.text}
    if isinstance(ev, ThinkingChunk):
        return {"type": "thinking_chunk", "text": ev.text}
    if isinstance(ev, ToolCallEvent):
        return {"type": "tool_call", "id": ev.id, "name": ev.name, "input": ev.input}
    if isinstance(ev, ToolResultEvent):
        return {
            "type": "tool_result",
            "id": ev.id,
            "name": ev.name,
            "output": ev.output,
            "is_error": ev.is_error,
            **({"app": ev.app} if ev.app is not None else {}),
        }
    if isinstance(ev, Notice):
        return {"type": "notice", "text": ev.text}
    if isinstance(ev, TurnDone):
        return {
            "type": "turn_done",
            "stop_reason": ev.stop_reason,
            "usage": _usage_to_dict(ev.usage),
        }
    return {"type": "unknown", "repr": repr(ev)}


# What a node is told about showing visuals, by rendering mode. Some tools can
# return the same map or chart either as an interactive HTML view or as a
# static image; this says which kind to make.
_VISUALS = {
    RENDER_HTML: (
        "Show maps and charts as interactive views. "
        "Use the tool that returns an interactive view, not a static image. "
        "The user sees the view beside that tool's result. "
        "Do not attach the view, or a reference to it, as an image. "
        "If no tool returns an interactive view, use a tool that returns an image."
    ),
    # Overrides a tool result's own advice by name, because Mapbox's results
    # tell the model to use its interactive tool.
    RENDER_STATIC: (
        "Show maps and charts as static images. The user cannot see interactive views. "
        "Use the tool that returns an image. Never call a tool that returns an "
        "interactive view, even if a tool result tells you to."
    ),
}


def build_system_prompt(
    node_prompt: str,
    tool_names: List[str],
    node_spec: Optional[NodeSpec] = None,
    source_dir: str = "",
    rendering: str = "",
    published_dirs: Optional[Dict[str, str]] = None,
    publish_dir: str = "",
) -> str:
    """A node's system prompt: its objective, plus context about this run.

    The node's prompt is its own objective. There is no shared base text
    underneath it because a base prompt describes one agent and this system
    runs several with different scopes — a bookkeeping node told it is a coding
    assistant is being told something false, and every node would carry
    instructions about work that is not theirs.

    What is added is context rather than instruction: the date, the tools this
    node actually has, and where its sources are when it was given any. All are
    facts about the run that the node cannot look up and that change between
    runs, and none says anything about what the node is for.

    ``source_dir`` is named here rather than left to the author to write into the
    prompt, because whether there is one is decided per run — an empty folder is
    not mounted — and a prompt naming a directory that is not there would be
    telling the node something false.

    ``published_dirs`` and ``publish_dir`` are the published folders this node
    reads and the one it publishes in. Like ``source_dir``, whether there are
    any is decided per run, by the supervisor.

    ``rendering`` is how the conversation's channel shows visuals, which the
    supervisor reads from the workflow's input. It is said here so the author
    of a workflow does not have to: the node can be given every tool a server
    has, and is told which kind of visual to make with them.

    The prompt itself comes from the node's own workspace, put there by the
    supervisor before this process started. A node is never handed anybody
    else's.
    """
    parts = []

    # Node-specific objective
    objective = (node_prompt or "").strip()
    if objective:
        parts.append(objective)

    now = datetime.now().astimezone()
    parts.append(
        "# Runtime context\n\n"
        f"Current local date: {now.date().isoformat()}\n"
        f"Current local datetime: {now.isoformat()}"
    )

    if tool_names:
        parts.append("# Available tools\n\n" + ", ".join(tool_names))

    if source_dir:
        parts.append(
            "# Sources\n\n"
            f"{source_dir} holds files prepared for this work: read them, and run them "
            "when the task calls for it. It is read-only. Anything you need to write goes "
            "in your working directory instead."
        )

    if published_dirs:
        listed = "\n".join(
            f"- {path}/{PUBLISHED_CURRENT}/: published by the node `{task}`"
            for task, path in sorted(published_dirs.items())
        )
        parts.append(
            "# Published files\n\n"
            "Other nodes in this workflow publish files, and you may "
            f"read them:\n\n{listed}\n\n"
            "These folders are read-only. A node publishes by replacing its whole folder, so "
            "read a file again when you need its latest version. Each message you are given "
            "says when each folder was last published."
        )

    if publish_dir:
        parts.append(
            "# Publishing\n\n"
            f"{publish_dir} holds the files you publish. Other nodes in this workflow read "
            "them. Each message you are given finds it holding the latest version published. "
            "When the work that message started has finished without an error, yours and that "
            f"of every node it reached, what is in {publish_dir} is published in place of the "
            "latest version, if it changed. If any of those nodes fails, nothing is published, "
            f"and {publish_dir} goes back to the latest version. Keep in {publish_dir} "
            "everything other nodes should read, and delete what they no longer should."
        )

    visuals = _VISUALS.get(rendering)
    if visuals:
        parts.append("# Showing visuals\n\n" + visuals)

    if node_spec is not None and node_spec.outputs:
        parts.append(_node_communication(node_spec))

    return "\n\n---\n\n".join(parts)


def _node_communication(spec: NodeSpec) -> str:
    """How this node exchanges messages, as the node sees it: its ports and Emit.

    Only the mechanism. What the node should say, to whom and when is its
    role, and that is the author's prompt above this section. Every term used
    here is one the node can observe: a message arriving as a user message, a
    port it can name, a tool call it makes.
    """
    open_inputs = {port.name for port in spec.open_inputs()}
    open_outputs = {port.name for port in spec.open_outputs()}
    lines = [
        "# Node communication",
        "",
        "This node is one of the nodes in a workflow. It exchanges messages only through "
        "its ports, and each port either connects to another node or leads outside the "
        "workflow.",
        "",
        "Messages that arrive on your input ports are given to you as a new user message. "
        "The port list below says which ports come from another node and which from outside "
        "this workflow. To send a message, call the Emit tool with one of your output ports "
        "as `port` and the complete message as `content`. Text you write outside an Emit "
        "call is not sent anywhere.",
        "",
        "You must answer every message you receive. Every message you are given needs an "
        "answer sent with the Emit tool, even when the answer is that you have nothing else to add. "
        "Calling Emit finishes your work on the messages you were given.",
        "",
    ]
    if spec.inputs:
        lines.append("Input ports:")
        for port in spec.inputs:
            where = "from outside this workflow" if port.name in open_inputs else "from another node"
            lines.append(f"- `{port.name}`: {where}")
    else:
        lines.append("This node has no input ports.")

    lines.extend(["", "Output ports, the only valid values of `port`:"])
    for port in spec.outputs:
        if port.name in open_outputs:
            where = "to outside this workflow"
        elif port.returns:
            where = "to another node, whose reply arrives later on " + ", ".join(
                f"`{name}`" for name in port.returns
            )
        else:
            where = "to another node"
        lines.append(f"- `{port.name}`: {where}")

    lines.append("")
    if open_inputs or open_outputs:
        outside = " and ".join(f"`{name}`" for name in [*sorted(open_inputs), *sorted(open_outputs)])
        lines.append(
            f"Only {outside} connect to outside this workflow; every other port connects to "
            "another node."
        )
    else:
        lines.append(
            "This node has no ports to or from outside this workflow: everything it receives "
            "comes from other nodes, and everything it sends goes to other nodes."
        )
    return "\n".join(lines)


class RuntimeServer:
    """One node's session and the verbs that drive it."""

    def __init__(self):
        self.cfg: Optional[AgentConfig] = None
        self.spec: Optional[NodeSpec] = None
        self.node: Optional[Node] = None
        self.registry: Optional[ToolRegistry] = None
        self.gateway_catalog: Optional[GatewayToolCatalog] = None
        self._gateway: Optional[GatewayLink] = None

    def start_session(self, cfg: AgentConfig, approver: Approver, gateway: GatewayLink, rid: int) -> None:
        self.cfg = cfg
        self._gateway = gateway
        WorkspacePath.set_root(cfg.working_dir)
        WorkspacePath.set_source(cfg.source_dir or None)
        WorkspacePath.set_published(cfg.published_dirs)
        WorkspacePath.set_publish(cfg.publish_dir or None)

        # Which node this is, read from the workspace rather than received in
        # the config. A node is told what it is inside the one folder it can
        # see, so no frame carries every node's prompt past a sandbox that
        # should only know its own (§1.5).
        self.spec = read_node_spec(cfg.working_dir)
        mailbox = Mailbox(cfg.working_dir, self.spec.name)

        # Providers reach the gateway through this binding; they are module
        # singletons with no constructor to inject into. Bind before building
        # the agent, because building a provider is already enough to want it.
        gateway_link.bind(gateway)

        self.registry = ToolRegistry.default()
        if self.spec.outputs:
            self.registry.register(EmitTool(self.spec, mailbox))

        # The gateway is the only process allowed to read the user's secrets,
        # which also makes it the authority on which credentialed tools exist.
        # Ask it before building the agent; if it cannot answer, the session
        # does not start (GatewayCatalogError) rather than starting without its
        # credentialed half.
        self.gateway_catalog = GatewayToolCatalog.fetch(gateway, rid)

        agent = None
        if self.spec.kind is NodeKind.AGENT:
            system = build_system_prompt(
                self.spec.prompt,
                self.registry.names(cfg.allowed_tools, cfg.disallowed_tools)
                + self.gateway_catalog.names(cfg.allowed_tools, cfg.disallowed_tools),
                node_spec=self.spec,
                source_dir=cfg.source_dir,
                rendering=cfg.rendering,
                published_dirs=cfg.published_dirs,
                publish_dir=cfg.publish_dir,
            )
            agent = Agent.build(
                cfg,
                system,
                self.registry,
                self.gateway_catalog,
                gateway,
                approver=approver,
            )
        self.node = build_node(self.spec, mailbox, agent)
        # Restore the conversation when a node runtime is starting after a
        # workflow restart or later resource-driven resurrection.
        self.node.remember(read_memory(cfg.working_dir))

    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        if self.node is None:
            raise EigenError("session not started", code="runtime.server.session_not_started")
        try:
            for ev in self.node.run(rid, prompt):
                yield serialize_agent_event(ev)
        finally:
            # Written even when the turn ends badly. What the node said before
            # it failed is still what it said, and the turn that follows a
            # failure is the one that most needs to know how it got here.
            if self.cfg is not None and self.cfg.working_dir:
                write_memory(self.cfg.working_dir, self.node.memory())

    def stop_session(self) -> None:
        """Drop the session's own state.

        Nothing here stops the gateway: this process never owned it. Unbinding
        is the whole of the runtime's obligation, and it is what keeps a stale
        link from serving a session that has ended.
        """
        gateway_link.unbind()
        self.node = None
        self.spec = None
        self.registry = None
        self.gateway_catalog = None
        self._gateway = None

    def clear_history(self) -> None:
        if self.node is None:
            raise EigenError("session not started", code="runtime.server.session_not_started")
        self.node.clear_history()

    def update_config(self, cfg: AgentConfig) -> None:
        if self.node is None:
            raise EigenError("session not started", code="runtime.server.session_not_started")

        model_changed = cfg.model != self.cfg.model
        self.cfg = cfg
        self.node.apply_config(cfg)

        if model_changed and isinstance(self.node, AgentNode):
            self.node.agent.provider = build_provider(cfg.model, cfg)

    def status(self) -> SessionStatus:
        if self.node is None or self.cfg is None or self.spec is None:
            raise EigenError("session not started", code="runtime.server.session_not_started")
        tool_names = self.node.tool_names()
        if self.spec.voice_model:
            # A call has nobody to ask for an approval, so this says what a call has.
            tool_names = [name for name in tool_names if self.node.agent.can_run_unattended(name, {})]
        return SessionStatus(
            model=self.cfg.model,
            permissions=self.cfg.permissions,
            provider_kind=kind_from_model(self.cfg.model).value,
            history_messages=self.node.history_length(),
            tool_names=tool_names,
            node=self.spec.name,
            kind=self.spec.kind.value,
        )

    def list_models(self, rid: int) -> List[str]:
        if self.cfg is None:
            raise EigenError("session not started", code="runtime.server.session_not_started")
        provider = build_provider(self.cfg.model, self.cfg)
        return provider.list_models(rid=rid)
