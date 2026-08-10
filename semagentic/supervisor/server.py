"""Supervisor process.

- The CLI runs as a client and talks to this process over a transport.
- The supervisor owns runtime lifecycle through a uniform backend interface.
- The supervisor owns the tool gateway, which outlives every session.
- Runtime events are serialized and streamed back to the client.

This module keeps the protocol separate from the transport so local stdio and
future remote transports can share the same session contract.

Two lifetimes meet here, and keeping them apart is the design (architecture
§3.4). The **gateway** is install-lifetime: started once when this process
starts serving, shared by every session, stopped when this process exits. A
**session** is transient: the supervisor mints its identity, registers it with
the gateway *before* the runtime can make a single call, and revokes it on the
way out. Registering first is not tidiness — a runtime whose first tool call
reaches a gateway that has never heard of its session gets a correct refusal,
which presents as a permissions bug.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict
from typing import Iterator, Optional

from ..config import AppConfig
from ..logger import clear_log, log_fatal, write_entry
from ..runtime.agent import Approver
from ..runtime.errors import EXIT_FATAL, EXIT_OK, EigenError
from ..runtime.gateway_link import GatewayLink
from ..runtime.server import RuntimeServer, SessionStatus
from ..runtime.socket_gateway_link import SocketGatewayLink
from .gateway_process import GatewayProcess
from .transport import ServerSideLocalTransport, Transport


def mint_session_id() -> str:
    return uuid.uuid4().hex


def mint_session_token() -> str:
    """A bearer token for one session.

    Opaque and unguessable, because it is the only thing that will distinguish
    one sandbox's calls from another's once the gateway is reachable over a
    socket rather than a pipe whose only writer is this process.
    """
    return os.urandom(32).hex()


class SandboxBackend(ABC):
    """Where an agent runtime runs.

    The backends differ in one thing only: how far away the runtime is. Each is
    handed the gateway rather than making one, so no backend has the option of
    giving the runtime a gateway of its own.
    """

    @abstractmethod
    def start_session(self, cfg: AppConfig, approver: Approver, gateway: GatewayLink, rid: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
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
    def list_models(self, rid: int) -> list[str]:
        raise NotImplementedError


class LocalSandboxBackend(SandboxBackend):
    """Runtime in this process. Used for debugging and parity tests.

    A thin adapter over :class:`~semagentic.runtime.server.RuntimeServer` and
    nothing more. Every line of session logic lives in the runtime, so the
    containerized backend inherits behaviour instead of reimplementing it —
    which is what lets one golden transcript hold both backends to the same
    result.
    """

    def __init__(self):
        self.runtime = RuntimeServer()

    def start_session(self, cfg: AppConfig, approver: Approver, gateway: GatewayLink, rid: int) -> None:
        self.runtime.start_session(cfg, approver, gateway, rid)

    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        return self.runtime.run_turn(rid, prompt)

    def stop_session(self) -> None:
        self.runtime.stop_session()

    def clear_history(self) -> None:
        self.runtime.clear_history()

    def update_config(self, cfg: AppConfig) -> None:
        self.runtime.update_config(cfg)

    def status(self) -> SessionStatus:
        return self.runtime.status()

    def list_models(self, rid: int) -> list[str]:
        return self.runtime.list_models(rid)


class ContainerSandboxBackend(SandboxBackend):
    """Container backend seam.

    The supervisor owns a uniform backend interface; this backend is where
    container runtime lifecycle will be implemented.
    """

    def start_session(self, cfg: AppConfig, approver: Approver, gateway: GatewayLink, rid: int) -> None:
        raise EigenError("container backend is not implemented yet")

    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        raise EigenError("container backend is not implemented yet")

    def stop_session(self) -> None:
        return None

    def clear_history(self) -> None:
        raise EigenError("container backend is not implemented yet")

    def update_config(self, cfg: AppConfig) -> None:
        raise EigenError("container backend is not implemented yet")

    def status(self) -> SessionStatus:
        raise EigenError("container backend is not implemented yet")

    def list_models(self, rid: int) -> list[str]:
        raise EigenError("container backend is not implemented yet")


class Supervisor:
    def __init__(
        self,
        backend: SandboxBackend,
        transport: Optional[Transport] = None,
        gateway: Optional[GatewayProcess] = None,
    ):
        self.backend = backend
        self.transport = transport or ServerSideLocalTransport()
        self.gateway = gateway or GatewayProcess()
        self.session_id: Optional[str] = None
        self.session_link: Optional[SocketGatewayLink] = None

    def _approval_callback(self, rid: int, tool_name: str, input_dict: dict) -> bool:
        approval_id = int.from_bytes(os.urandom(4), "big")
        self.transport.send(
            {
                "rid": rid,
                "type": "event",
                "event": {
                    "type": "approval_request",
                    "approval_id": approval_id,
                    "tool_name": tool_name,
                    "input": input_dict,
                },
            }
        )

        while True:
            try:
                msg = self.transport.receive()
            except EigenError as e:
                if not e.recoverable:
                    raise
                # A malformed frame is recoverable: skip it and keep waiting
                # for the decision. Anything unrecoverable must not be spun on.
                continue
            if msg is None:
                return False

            if msg.get("method") == "log":
                # Accepted while waiting, and answered with nothing. A log line
                # is not a decision, so refusing it here would turn an entry
                # into an error the client has to explain away.
                write_entry((msg.get("params") or {}).get("entry") or {})
                continue

            if msg.get("method") != "approval_decision":
                self.transport.send(
                    {
                        "rid": msg.get("rid"),
                        "type": "result",
                        "ok": False,
                        "error": "supervisor is waiting for approval_decision",
                    }
                )
                continue

            params = msg.get("params") or {}
            if int(params.get("approval_id", -1)) != approval_id:
                self.transport.send(
                    {
                        "rid": msg.get("rid"),
                        "type": "result",
                        "ok": False,
                        "error": "approval_id mismatch",
                    }
                )
                continue

            approved = bool(params.get("approved", False))
            self.transport.send({"rid": msg.get("rid"), "type": "result", "ok": True, "result": {"accepted": approved}})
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

    def _start_session(self, cfg: AppConfig, rid: int) -> None:
        """Register the session, then start the runtime. In that order.

        The gateway must know the session before anything can call it. Reverse
        these two and the runtime's first tool call races a gateway that has
        never heard of it.
        """
        session_id = mint_session_id()
        token = mint_session_token()
        self.gateway.register_session(session_id, token, rid)
        self.session_id = session_id
        try:
            # The runtime calls the gateway on its own connection, carrying the
            # token registered above. Built here because the supervisor is what
            # knows both halves — where the gateway listens, and which session
            # this is — and handed over as the narrow ABC, so the runtime gets
            # a way to call a gateway and no way to start or re-point one.
            host, port = self.gateway.get_endpoint(rid)
            self.session_link = SocketGatewayLink(host, port, session_id, token)
            self.backend.start_session(
                cfg, lambda _rid, n, i: self._approval_callback(_rid, n, i), self.session_link, rid
            )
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
            self._teardown_session(rid)
            raise

    def _end_session(self, rid: int) -> None:
        if self.session_id is None:
            return
        self.session_id = None
        try:
            self.gateway.end_session(rid)
        except Exception:
            # Teardown is best-effort and must never mask the root failure.
            pass

    def _teardown_session(self, rid: int) -> None:
        try:
            self.backend.stop_session()
        except Exception:
            # Teardown should be best-effort and never mask the root failure.
            pass

        # The runtime's connection, not the gateway behind it. Closed after the
        # runtime has stopped calling and before the grant is revoked, so no
        # frame is in flight when the token stops being valid.
        link, self.session_link = self.session_link, None
        if link is not None:
            try:
                link.close()
            except Exception:
                pass

        # Revoke after the runtime has stopped calling, but unconditionally:
        # a backend that failed to stop must not keep a usable grant.
        self._end_session(rid)

    def _fatal(self, rid, error: str) -> None:
        """End this process's life in the right order.

        Log it, tear down the session we created, then tell the client. The
        gateway is not torn down here — it belongs to ``serve``, which stops it
        once, on the way out, however this process ends.
        """
        log_fatal("super", error)
        self._teardown_session(rid)
        self.transport.send(
            {"rid": rid, "type": "result", "ok": False, "fatal": True, "error": error}
        )

    def serve(self) -> int:
        # This process writes the log, so this process starts it. Before the
        # transport, because opening one is the first thing worth recording.
        clear_log()
        self.transport.open()
        # Install-lifetime, and started before a single session exists: a
        # gateway that cannot start is a supervisor that cannot serve, said
        # once here rather than as a puzzling tool failure later.
        self.gateway.start()
        try:
            while True:
                try:
                    req = self.transport.receive()
                except EigenError as e:
                    self.transport.send({"rid": None, "type": "result", "ok": False, "error": str(e)})
                    continue
                if req is None:
                    break
                if not req:
                    continue

                rid = req.get("rid")
                method = req.get("method")
                params = req.get("params") or {}

                try:
                    if method == "log":
                        # Fire and forget. The client is not waiting on a
                        # reply, and a round trip per log line would put the
                        # log in the hot path of the thing it observes.
                        write_entry(params.get("entry") or {})
                    elif method == "start_session":
                        cfg = self._cfg_from_payload(params.get("config") or {})
                        self._start_session(cfg, rid)
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": asdict(self.backend.status())})
                    elif method == "run_turn":
                        prompt = str(params.get("prompt", ""))
                        for event in self.backend.run_turn(rid, prompt):
                            self.transport.send({"rid": rid, "type": "event", "event": event})
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": {"done": True}})
                    elif method == "clear_history":
                        self.backend.clear_history()
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": {"cleared": True}})
                    elif method == "set_config":
                        cfg = self._cfg_from_payload(params.get("config") or {})
                        self.backend.update_config(cfg)
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": asdict(self.backend.status())})
                    elif method == "status":
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": asdict(self.backend.status())})
                    elif method == "models":
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": self.backend.list_models(rid)})
                    elif method == "approval_decision":
                        self.transport.send({"rid": rid, "type": "result", "ok": False, "error": "no pending approval"})
                    elif method == "shutdown":
                        self._teardown_session(rid)
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": {"bye": True}})
                        return EXIT_OK
                    else:
                        self.transport.send({"rid": rid, "type": "result", "ok": False, "error": f"unknown method: {method}"})
                except EigenError as e:
                    if e.recoverable:
                        # A failed turn is not a failed session: report it and
                        # keep serving so the user can try again.
                        self.transport.send({"rid": rid, "type": "result", "ok": False, "error": str(e)})
                        continue
                    self._fatal(rid, str(e))
                    return EXIT_FATAL
                except Exception as e:
                    # Unknown, so unrecoverable by definition — this process is
                    # in a state nobody reasoned about.
                    self._fatal(rid, f"unknown: {e!r}")
                    return EXIT_FATAL

            return EXIT_OK
        finally:
            self._teardown_session(rid)
            # Strict reverse of startup: the session goes before the gateway it
            # was calling, and the gateway before this process's own transport.
            self.gateway.close(rid)
            self.transport.close()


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
    return sup.serve()


if __name__ == "__main__":
    main()
