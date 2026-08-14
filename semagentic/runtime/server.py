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
from typing import Iterator, List, Optional

from ..config import AgentConfig
from ..prompts import build_system_prompt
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
from .providers import Usage, build_provider, kind_from_model
from .tools import ToolRegistry
from .workspace_path import WorkspacePath


@dataclass
class SessionStatus:
    model: str
    permissions: str
    provider_kind: str
    history_messages: int
    tool_names: List[str]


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


class RuntimeServer:
    """One agent session and the verbs that drive it."""

    def __init__(self):
        self.cfg: Optional[AgentConfig] = None
        self.agent: Optional[Agent] = None
        self.registry: Optional[ToolRegistry] = None
        self.gateway_catalog: Optional[GatewayToolCatalog] = None
        self._gateway: Optional[GatewayLink] = None

    def start_session(self, cfg: AgentConfig, approver: Approver, gateway: GatewayLink, rid: int) -> None:
        self.cfg = cfg
        self._gateway = gateway
        WorkspacePath.set_root(cfg.working_dir)

        # Providers reach the gateway through this binding; they are module
        # singletons with no constructor to inject into. Bind before building
        # the agent, because building a provider is already enough to want it.
        gateway_link.bind(gateway)

        self.registry = ToolRegistry.default()

        # The gateway is the only process allowed to read the user's secrets,
        # which also makes it the authority on which credentialed tools exist.
        # Ask it before building the agent; if it cannot answer, the session
        # does not start (GatewayCatalogError) rather than starting without its
        # credentialed half.
        self.gateway_catalog = GatewayToolCatalog.fetch(gateway, rid)

        system = build_system_prompt(cfg, self.registry.names() + self.gateway_catalog.names())
        self.agent = Agent.build(
            cfg,
            system,
            self.registry,
            self.gateway_catalog,
            gateway,
            approver=approver,
        )

    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        if self.agent is None:
            raise EigenError("session not started")
        for ev in self.agent.run(rid, prompt):
            yield serialize_agent_event(ev)

    def stop_session(self) -> None:
        """Drop the session's own state.

        Nothing here stops the gateway: this process never owned it. Unbinding
        is the whole of the runtime's obligation, and it is what keeps a stale
        link from serving a session that has ended.
        """
        gateway_link.unbind()
        self.agent = None
        self.registry = None
        self.gateway_catalog = None
        self._gateway = None

    def clear_history(self) -> None:
        if self.agent is None:
            raise EigenError("session not started")
        self.agent.history.clear()

    def update_config(self, cfg: AgentConfig) -> None:
        if self.agent is None:
            raise EigenError("session not started")

        model_changed = cfg.model != self.cfg.model
        self.cfg = cfg

        self.agent.model = cfg.model
        self.agent.permissions = cfg.permissions
        self.agent.max_tokens = cfg.max_tokens
        self.agent.thinking_budget = cfg.thinking_budget
        self.agent.temperature = cfg.temperature
        self.agent.max_iterations = cfg.max_iterations
        self.agent.allowed_tools = cfg.allowed_tools
        self.agent.disallowed_tools = cfg.disallowed_tools
        self.agent.context_management = cfg.context_management
        self.agent.max_history_messages = cfg.max_history_messages
        self.agent.max_history_chars = cfg.max_history_chars
        self.agent.context_overflow_retries = cfg.context_overflow_retries

        if model_changed:
            self.agent.provider = build_provider(cfg.model, cfg)

    def status(self) -> SessionStatus:
        if self.agent is None or self.cfg is None:
            raise EigenError("session not started")
        return SessionStatus(
            model=self.cfg.model,
            permissions=self.cfg.permissions,
            provider_kind=kind_from_model(self.cfg.model).value,
            history_messages=len(self.agent.history),
            tool_names=self.agent.tool_names(),
        )

    def list_models(self, rid: int) -> List[str]:
        if self.cfg is None:
            raise EigenError("session not started")
        provider = build_provider(self.cfg.model, self.cfg)
        return provider.list_models(rid=rid)
