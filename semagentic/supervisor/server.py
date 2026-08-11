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
import json
import os
import subprocess
import sys
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict
from typing import Iterator, Optional

from ..config import AppConfig
from ..logger import clear_log, log_fatal, log_message, write_entry
from ..runtime.agent import Approver
from ..runtime.errors import EXIT_FATAL, EXIT_OK, EigenError, FatalError
from ..runtime.server import RuntimeServer, SessionStatus
from ..runtime.socket_gateway_link import GatewayEndpoint, SocketGatewayLink
from .backends import BACKEND_NAMES, CONTAINER, DEFAULT_BACKEND, LOCAL, SUBPROCESS
from .gateway_process import GatewayProcess
from .launcher import LocalProcessLauncher, SandboxLauncher
from .log_drain import LogDrain
from .transport import ServerSideLocalTransport, Transport

_SUPERVISOR = "super"
_AGENT = "agent"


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
    told where the gateway is rather than making one, so no backend has the
    option of giving the runtime a gateway of its own — and coordinates rather
    than a live link, because a runtime in a container cannot be handed an
    object.
    """

    @abstractmethod
    def start_session(
        self, cfg: AppConfig, approver: Approver, endpoint: GatewayEndpoint, rid: int
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        raise NotImplementedError

    @abstractmethod
    def stop_session(self, rid: Optional[int]) -> None:
        """Stop the runtime. ``rid`` may be ``None``, and only here.

        Teardown can happen before any request arrived — a client that dies
        during startup — and there is then no turn to attribute it to. Every
        other verb runs inside one.
        """
        raise NotImplementedError

    @abstractmethod
    def clear_history(self, rid: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def update_config(self, cfg: AppConfig, rid: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def status(self, rid: int) -> SessionStatus:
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
        self._link: Optional[SocketGatewayLink] = None

    def start_session(
        self, cfg: AppConfig, approver: Approver, endpoint: GatewayEndpoint, rid: int
    ) -> None:
        self._link = endpoint.link()
        self.runtime.start_session(cfg, approver, self._link, rid)

    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        return self.runtime.run_turn(rid, prompt)

    def stop_session(self, rid: Optional[int]) -> None:
        self.runtime.stop_session()
        link, self._link = self._link, None
        if link is not None:
            link.close()

    def clear_history(self, rid: int) -> None:
        self.runtime.clear_history()

    def update_config(self, cfg: AppConfig, rid: int) -> None:
        self.runtime.update_config(cfg)

    def status(self, rid: int) -> SessionStatus:
        return self.runtime.status()

    def list_models(self, rid: int) -> list[str]:
        return self.runtime.list_models(rid)


class SubprocessSandboxBackend(SandboxBackend):
    """Runtime in its own process, driven over stdio.

    Holds no session logic of its own — it forwards each verb and reads the
    reply, so the runtime behaves the same here as it does in this process.
    Which launcher started that process is the only thing a container changes.
    """

    def __init__(self, launcher: Optional[SandboxLauncher] = None):
        self.launcher = launcher or LocalProcessLauncher()
        self._proc: Optional[subprocess.Popen] = None
        self._approver: Optional[Approver] = None
        self._log_drain: Optional[LogDrain] = None

    # -- lifecycle ---------------------------------------------------------

    def start_session(
        self, cfg: AppConfig, approver: Approver, endpoint: GatewayEndpoint, rid: int
    ) -> None:
        self._approver = approver
        self._proc = self.launcher.spawn(cfg, endpoint)
        self._log_drain = LogDrain(self._proc.stderr, name=_AGENT)
        self._log_drain.start()
        self._request(rid, "start_session", {"config": asdict(cfg), "gateway": endpoint.to_wire()})

    def stop_session(self, rid: Optional[int]) -> None:
        proc, self._proc = self._proc, None
        self._approver = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                self._write(proc, {"rid": rid, "method": "shutdown"})
        except EigenError:
            pass
        self.launcher.stop(proc)

        # After the process is gone, so the entries it wrote on the way out are
        # read rather than left in the pipe.
        if self._log_drain is not None:
            drain, self._log_drain = self._log_drain, None
            drain.join()

    # -- verbs -------------------------------------------------------------

    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        yield from self._stream(rid, "run_turn", {"prompt": prompt})

    def clear_history(self, rid: int) -> None:
        self._request(rid, "clear_history", {})

    def update_config(self, cfg: AppConfig, rid: int) -> None:
        self._request(rid, "set_config", {"config": asdict(cfg)})

    def status(self, rid: int) -> SessionStatus:
        return SessionStatus(**self._request(rid, "status", {}))

    def list_models(self, rid: int) -> list[str]:
        return list(self._request(rid, "models", {}))

    # -- wire --------------------------------------------------------------

    def _write(self, proc: subprocess.Popen, frame: dict) -> None:
        if proc.stdin is None:
            raise EigenError("the agent runtime has no input stream")
        try:
            log_message(_SUPERVISOR, _AGENT, frame, "send")
            proc.stdin.write(json.dumps(frame, ensure_ascii=True) + "\n")
            proc.stdin.flush()
        except OSError as e:
            raise EigenError(f"failed to write to the agent runtime: {e}")

    def _read(self, proc: subprocess.Popen) -> dict:
        if proc.stdout is None:
            raise EigenError("the agent runtime has no output stream")
        line = proc.stdout.readline()
        if not line:
            raise EigenError(f"the agent runtime stopped unexpectedly (exit={proc.poll()})")
        try:
            frame = json.loads(line)
        except json.JSONDecodeError:
            raise EigenError("the agent runtime returned invalid JSON")
        log_message(_AGENT, _SUPERVISOR, frame, "receive")
        return frame

    def _proc_or_raise(self) -> subprocess.Popen:
        if self._proc is None:
            raise EigenError("no agent runtime is running")
        return self._proc

    def _stream(self, rid, method: str, params: dict) -> Iterator[dict]:
        """Send one request and yield its events until the result arrives.

        Approval arrives interleaved with those events and is answered here
        rather than surfacing to the caller, so the backend's contract stays
        "yields events" whichever side of the boundary the runtime is on.
        """
        proc = self._proc_or_raise()
        self._write(proc, {"rid": rid, "method": method, "params": params})

        while True:
            frame = self._read(proc)

            if frame.get("type") == "approval_request":
                approved = bool(
                    self._approver
                    and self._approver(rid, frame.get("tool_name", ""), frame.get("input") or {})
                )
                self._write(
                    proc,
                    {
                        "rid": rid,
                        "method": "approval_decision",
                        "params": {
                            "approval_id": frame.get("approval_id"),
                            "approved": approved,
                        },
                    },
                )
                continue

            if frame.get("type") == "event":
                yield frame.get("event", {})
                continue

            self._raise_for_status(frame)
            return

    def _request(self, rid, method: str, params: dict):
        proc = self._proc_or_raise()
        self._write(proc, {"rid": rid, "method": method, "params": params})
        frame = self._read(proc)
        self._raise_for_status(frame)
        return frame.get("result")

    @staticmethod
    def _raise_for_status(frame: dict) -> None:
        if frame.get("ok"):
            return
        error = str(frame.get("error", "the agent runtime failed"))
        if frame.get("fatal") is True:
            raise FatalError(error)
        raise EigenError(error)


class ContainerSandboxBackend(SubprocessSandboxBackend):
    """The same runtime, started in a container.

    Only the launcher differs, which is the claim the seam exists to make. The
    launcher itself is the next piece of work.
    """

    def __init__(self, launcher: Optional[SandboxLauncher] = None):
        if launcher is None:
            raise EigenError("the container launcher is not implemented yet")
        super().__init__(launcher)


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
            # Where the gateway listens and which session this is: the two
            # halves only the supervisor knows. Handed over as coordinates so
            # the backend can connect, pass them down a pipe, or put them in a
            # container's environment, depending on where its runtime lives.
            host, port = self.gateway.get_endpoint(rid)
            endpoint = GatewayEndpoint(host, port, session_id, token)
            self.backend.start_session(
                cfg, lambda _rid, n, i: self._approval_callback(_rid, n, i), endpoint, rid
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
            self.backend.stop_session(rid)
        except Exception:
            # Teardown should be best-effort and never mask the root failure.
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

        # Bound before the loop, because teardown reads it. A client that dies
        # during startup means no request ever arrived, and the ``None`` that
        # reaches the log then is the true one: there is no turn to attribute
        # the teardown to.
        rid = None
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
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": asdict(self.backend.status(rid))})
                    elif method == "run_turn":
                        prompt = str(params.get("prompt", ""))
                        for event in self.backend.run_turn(rid, prompt):
                            self.transport.send({"rid": rid, "type": "event", "event": event})
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": {"done": True}})
                    elif method == "clear_history":
                        self.backend.clear_history(rid)
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": {"cleared": True}})
                    elif method == "set_config":
                        cfg = self._cfg_from_payload(params.get("config") or {})
                        self.backend.update_config(cfg, rid)
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": asdict(self.backend.status(rid))})
                    elif method == "status":
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": asdict(self.backend.status(rid))})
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


_BACKENDS = {
    LOCAL: LocalSandboxBackend,
    SUBPROCESS: SubprocessSandboxBackend,
    CONTAINER: ContainerSandboxBackend,
}


def _build_backend(name: str) -> SandboxBackend:
    backend = _BACKENDS.get(name)
    if backend is None:
        raise EigenError(f"unknown supervisor backend: {name}")
    return backend()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="semagentic-supervisor")
    parser.add_argument("--stdio", action="store_true", help="run stdio JSONL supervisor server")
    parser.add_argument(
        "--backend", choices=list(BACKEND_NAMES), default=DEFAULT_BACKEND
    )
    args = parser.parse_args(argv)

    if not args.stdio:
        print("Use --stdio to start supervisor server", file=sys.stderr)
        return 2

    sup = Supervisor(_build_backend(args.backend))
    return sup.serve()


if __name__ == "__main__":
    main()
