"""Supervisor process.

- The CLI runs as a client and talks to this process over JSON lines.
- The supervisor owns runtime lifecycle through a uniform backend interface.
- Runtime events are serialized and streamed back to the client.

 This module intentionally keeps transport simple (stdio JSONL) so container
swap only the backend implementation for container sandboxes.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from typing import Callable, Dict, Iterator, Optional

from .config import AppConfig
from .prompts import build_system_prompt
from .runtime.agent import (
    Agent,
    Notice,
    TextChunk,
    ThinkingChunk,
    ToolCallEvent,
    ToolResultEvent,
    TurnDone,
)
from .runtime.errors import EigenError
from .runtime.providers import Usage, build_provider, kind_from_model
from .runtime.tools import ToolRegistry
from .runtime.workspace_path import WorkspacePath


# ---------------- protocol ----------------


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()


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


# ---------------- backend abstraction ----------------


ApprovalHandler = Callable[[str, dict], bool]


@dataclass
class SessionStatus:
    model: str
    permissions: str
    provider_kind: str
    history_messages: int
    tool_names: list[str]


class SandboxBackend(ABC):
    @abstractmethod
    def start_session(self, cfg: AppConfig, approver: ApprovalHandler) -> None:
        raise NotImplementedError

    @abstractmethod
    def run_turn(self, prompt: str) -> Iterator[dict]:
        raise NotImplementedError

    @abstractmethod
    def stop_session(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def clear_history(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def update_config(self, cfg: AppConfig) -> None:
        raise NotImplementedError

    @abstractmethod
    def status(self) -> SessionStatus:
        raise NotImplementedError

    @abstractmethod
    def list_models(self) -> list[str]:
        raise NotImplementedError


class LocalSandboxBackend(SandboxBackend):
    """Non-container backend used for debugging and parity tests."""

    def __init__(self):
        self.cfg: Optional[AppConfig] = None
        self.agent: Optional[Agent] = None
        self.registry: Optional[ToolRegistry] = None
        self.gateway_registry: Optional[ToolRegistry] = None
        self._approver: Optional[ApprovalHandler] = None

    def start_session(self, cfg: AppConfig, approver: ApprovalHandler) -> None:
        self.cfg = cfg
        self._approver = approver
        WorkspacePath.set_root(cfg.working_dir)

        self.registry = ToolRegistry.default()
        self.gateway_registry = ToolRegistry.gateway_default()
        system = build_system_prompt(cfg, self.registry.names() + self.gateway_registry.names())
        self.agent = Agent.build(
            cfg,
            system,
            self.registry,
            approver=approver,
            gateway_registry=self.gateway_registry,
        )

    def run_turn(self, prompt: str) -> Iterator[dict]:
        if self.agent is None:
            raise EigenError("session not started")
        for ev in self.agent.run(prompt):
            yield serialize_agent_event(ev)

    def stop_session(self) -> None:
        if self.agent is not None:
            self.agent.close()
        self.agent = None
        self.registry = None
        self.gateway_registry = None

    def clear_history(self) -> None:
        if self.agent is None:
            raise EigenError("session not started")
        self.agent.history.clear()

    def update_config(self, cfg: AppConfig) -> None:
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

    def list_models(self) -> list[str]:
        if self.cfg is None:
            raise EigenError("session not started")
        provider = build_provider(self.cfg.model, self.cfg)
        return provider.list_models()


class ContainerSandboxBackend(SandboxBackend):
    """Container backend seam.

    The supervisor owns a uniform backend interface; this backend is where
    container runtime lifecycle will be implemented.
    """

    def start_session(self, cfg: AppConfig, approver: ApprovalHandler) -> None:
        raise EigenError("container backend is not implemented yet")

    def run_turn(self, prompt: str) -> Iterator[dict]:
        raise EigenError("container backend is not implemented yet")

    def stop_session(self) -> None:
        return None

    def clear_history(self) -> None:
        raise EigenError("container backend is not implemented yet")

    def update_config(self, cfg: AppConfig) -> None:
        raise EigenError("container backend is not implemented yet")

    def status(self) -> SessionStatus:
        raise EigenError("container backend is not implemented yet")

    def list_models(self) -> list[str]:
        raise EigenError("container backend is not implemented yet")


# ---------------- supervisor runtime ----------------


class Supervisor:
    def __init__(self, backend: SandboxBackend):
        self.backend = backend
        self._approval_wait: Optional[dict] = None

    def _approval_callback(self, req_id: int, tool_name: str, input_dict: dict) -> bool:
        approval_id = int.from_bytes(os.urandom(4), "big")
        _emit(
            {
                "id": req_id,
                "type": "event",
                "event": {
                    "type": "approval_request",
                    "approval_id": approval_id,
                    "tool_name": tool_name,
                    "input": input_dict,
                },
            }
        )

        # Block until client sends an approval_decision command for this id.
        while True:
            raw = sys.stdin.readline()
            if not raw:
                return False
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue

            if msg.get("method") != "approval_decision":
                _emit(
                    {
                        "id": msg.get("id"),
                        "type": "result",
                        "ok": False,
                        "error": "supervisor is waiting for approval_decision",
                    }
                )
                continue

            params = msg.get("params") or {}
            if int(params.get("approval_id", -1)) != approval_id:
                _emit(
                    {
                        "id": msg.get("id"),
                        "type": "result",
                        "ok": False,
                        "error": "approval_id mismatch",
                    }
                )
                continue

            approved = bool(params.get("approved", False))
            _emit({"id": msg.get("id"), "type": "result", "ok": True, "result": {"accepted": approved}})
            return approved

    def _cfg_from_payload(self, payload: dict) -> AppConfig:
        cfg = AppConfig.load(cwd=payload.get("working_dir") or os.getcwd())
        allowed_keys = {
            "model",
            "max_tokens",
            "permissions",
            "system_prompt",
            "thinking_budget",
            "temperature",
            "max_iterations",
            "context_management",
            "max_history_messages",
            "max_history_chars",
            "context_overflow_retries",
            "allowed_tools",
            "disallowed_tools",
            "ollama_base_url",
            "stream_chunk_timeout_secs",
            "working_dir",
        }
        updates = {k: v for k, v in payload.items() if k in allowed_keys}
        for k, v in updates.items():
            setattr(cfg, k, v)
        return cfg

    def serve_stdio(self) -> int:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                _emit({"id": None, "type": "result", "ok": False, "error": "invalid JSON request"})
                continue

            rid = req.get("id")
            method = req.get("method")
            params = req.get("params") or {}

            try:
                if method == "start_session":
                    cfg = self._cfg_from_payload(params.get("config") or {})
                    self.backend.start_session(cfg, lambda n, i, _rid=rid: self._approval_callback(_rid, n, i))
                    _emit({"id": rid, "type": "result", "ok": True, "result": asdict(self.backend.status())})
                elif method == "run_turn":
                    prompt = str(params.get("prompt", ""))
                    for event in self.backend.run_turn(prompt):
                        _emit({"id": rid, "type": "event", "event": event})
                    _emit({"id": rid, "type": "result", "ok": True, "result": {"done": True}})
                elif method == "clear_history":
                    self.backend.clear_history()
                    _emit({"id": rid, "type": "result", "ok": True, "result": {"cleared": True}})
                elif method == "set_config":
                    cfg = self._cfg_from_payload(params.get("config") or {})
                    self.backend.update_config(cfg)
                    _emit({"id": rid, "type": "result", "ok": True, "result": asdict(self.backend.status())})
                elif method == "status":
                    _emit({"id": rid, "type": "result", "ok": True, "result": asdict(self.backend.status())})
                elif method == "models":
                    _emit({"id": rid, "type": "result", "ok": True, "result": self.backend.list_models()})
                elif method == "approval_decision":
                    _emit({"id": rid, "type": "result", "ok": False, "error": "no pending approval"})
                elif method == "shutdown":
                    self.backend.stop_session()
                    _emit({"id": rid, "type": "result", "ok": True, "result": {"bye": True}})
                    return 0
                else:
                    _emit({"id": rid, "type": "result", "ok": False, "error": f"unknown method: {method}"})
            except Exception as e:
                _emit({"id": rid, "type": "result", "ok": False, "error": str(e)})

        return 0


def _build_backend(name: str) -> SandboxBackend:
    if name == "local":
        return LocalSandboxBackend()
    if name == "container":
        return ContainerSandboxBackend()
    raise EigenError(f"unknown supervisor backend: {name}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="semagentic-supervisor")
    parser.add_argument("--stdio", action="store_true", help="run stdio JSONL supervisor server")
    parser.add_argument("--backend", choices=["container", "local"], default="container")
    args = parser.parse_args(argv)

    if not args.stdio:
        print("Use --stdio to start supervisor server", file=sys.stderr)
        return 2

    sup = Supervisor(_build_backend(args.backend))
    return sup.serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
