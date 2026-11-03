"""The container sandbox where an agent runtime runs.

The container is the isolation the architecture targets. It starts and stops
the runtime process, forwards messages over stdio, and drains its logs.
Every line of session logic lives in the runtime itself; this backend is
simply how the supervisor reaches it.
"""

from __future__ import annotations

import json
import subprocess
import threading
from abc import ABC, abstractmethod
from dataclasses import asdict
from typing import Callable, Iterator, Optional

from ..config import AgentConfig
from ..logger import log_message
from ..runtime.agent import Approver
from ..runtime.errors import EigenError, FatalError, ReportedError, reply_code
from ..runtime.server import RuntimeServer, SessionStatus
from ..runtime.socket_gateway_link import GatewayEndpoint, SocketGatewayLink
from .gateway_process import SHUTDOWN_REPLY_TIMEOUT
from .launcher import ContainerLauncher, docker_host_address, gateway_bind_address
from .log_drain import LogDrain

# The labels ``logger`` uses for the hops between this process and the runtime.
_SUPERVISOR = "super"
_AGENT = "agent"

# The only supported backend.
CONTAINER = "container"


class SandboxBackend(ABC):
    """Where an agent runtime runs.

    The container is the only supported backend. It starts and stops the runtime
    process, forwards messages over stdio, and drains its logs.
    """

    def gateway_bind_host(self) -> str:
        """The address the gateway should listen on for this backend's runtime.

        The supervisor calls this before it starts the gateway. The gateway
        binds its socket once at startup, so the address has to be chosen
        before any runtime is started.
        """
        raise NotImplementedError

    @abstractmethod
    def start_session(
        self,
        cfg: AgentConfig,
        approver: Approver,
        endpoint: GatewayEndpoint,
        rid: int,
        network: Optional[str] = None,
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        raise NotImplementedError

    def call(self, rid: int, audio: Callable[[dict], None]) -> Iterator[dict]:
        """Start a voice call, and yield its events until it ends. ``audio`` gets each audio frame."""
        raise NotImplementedError

    def call_write(self, frame: dict) -> None:
        """Send one frame to the runtime during a call, from any thread."""
        raise NotImplementedError

    @abstractmethod
    def stop_session(self, rid: Optional[int]) -> None:
        """Stop the runtime. ``rid`` may be ``None``, and only here.

        Teardown can happen before any request arrived — a client that dies
        during startup — and there is then no turn to attribute it to. Every
        other verb runs inside one.
        """
        raise NotImplementedError

    def ended(self) -> bool:
        """Whether the runtime has gone, so nothing more can be sent to it.

        A runtime that reported a fatal error, or whose process exited, has.
        """
        return False

    def cancel(self) -> None:
        """Stop the runtime where it stands, from another thread.

        For a turn that must not run to its end. The thread reading the turn
        then reads the end of the runtime's output and fails the turn.
        :meth:`stop_session` is still what releases the runtime afterwards.
        """
        raise NotImplementedError

    @abstractmethod
    def clear_history(self, rid: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def update_config(self, cfg: AgentConfig, rid: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def status(self, rid: int) -> SessionStatus:
        raise NotImplementedError

    @abstractmethod
    def list_models(self, rid: int) -> list[str]:
        raise NotImplementedError


class ContainerSandboxBackend(SandboxBackend):
    """Runtime in a container, driven over stdio.

    Starts the runtime in a container via the launcher and forwards each verb
    over stdio. The launcher handles all container-specific concerns; this
    backend simply manages the process lifecycle and message flow.
    """

    def __init__(self):
        self.launcher = ContainerLauncher()
        self._proc: Optional[subprocess.Popen] = None
        self._approver: Optional[Approver] = None
        self._log_drain: Optional[LogDrain] = None
        # Whether the runtime has said it is leaving, or already gone. Set from
        # what it sent rather than from ``poll()``, which reports the process
        # and not the loop inside it.
        self._runtime_ended = False
        # During a call the runtime is written to from several threads.
        self._call_write_lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------

    def start_session(
        self,
        cfg: AgentConfig,
        approver: Approver,
        endpoint: GatewayEndpoint,
        rid: int,
        network: Optional[str] = None,
    ) -> None:
        self._approver = approver
        self._runtime_ended = False
        self._proc = self.launcher.spawn(cfg, endpoint, network)
        self._log_drain = LogDrain(self._proc.stderr, name=_AGENT)
        self._log_drain.start()

        # The launcher decides what these should be. A runtime in a container
        # reaches its workspace and the gateway at different addresses than the
        # ones this process holds.
        inner_cfg, inner_endpoint = self.launcher.as_seen_by_runtime(cfg, endpoint, network)
        self._request(
            rid,
            "start_session",
            {"config": asdict(inner_cfg), "gateway": inner_endpoint.to_wire()},
        )

    def ended(self) -> bool:
        proc = self._proc
        return self._runtime_ended or proc is None or proc.poll() is not None

    def stop_session(self, rid: Optional[int]) -> None:
        proc, self._proc = self._proc, None
        self._approver = None
        if proc is None:
            return
        try:
            # ``poll()`` alone is not enough to decide this. A runtime that
            # reported a fatal is already returning from its loop, and it is
            # routinely still unreaped when this runs — so the check passes and
            # the frame goes into a pipe that will never be read. Asking it to
            # stop is only meaningful while something is listening.
            if not self._runtime_ended and proc.poll() is None and proc.stdin is not None:
                self._write(proc, {"rid": rid, "method": "shutdown"})
                # The runtime answers and then exits, so waiting for the exit
                # leaves the reply in the pipe where reading it cannot block on
                # a runtime still busy with a turn. Read rather than discarded,
                # so the last frame of a session is a pair in the log like every
                # other frame — see ``read_last_reply``.
                try:
                    proc.wait(timeout=SHUTDOWN_REPLY_TIMEOUT)
                except subprocess.TimeoutExpired:
                    pass
                else:
                    self._read(proc)
        except EigenError:
            pass
        self.launcher.stop(proc)

        # After the process is gone, so the entries it wrote on the way out are
        # read rather than left in the pipe.
        if self._log_drain is not None:
            drain, self._log_drain = self._log_drain, None
            drain.join()

    def cancel(self) -> None:
        # Killed without the shutdown handshake: a runtime in a turn does not
        # read its input until the turn ends, so it would never see the frame.
        proc = self._proc
        if proc is not None:
            self.launcher.kill(proc)

    # -- verbs -------------------------------------------------------------

    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        yield from self._stream(rid, "run_turn", {"prompt": prompt})

    def call(self, rid: int, audio: Callable[[dict], None]) -> Iterator[dict]:
        # Sent here rather than when the events are first read, so that whatever
        # the caller sends next arrives after it.
        self.call_write({"rid": rid, "method": "call", "params": {}})
        return self._call_events(self._proc_or_raise(), audio)

    def _call_events(self, proc: subprocess.Popen, audio: Callable[[dict], None]) -> Iterator[dict]:
        while True:
            frame = self._read(proc)
            kind = frame.get("type")
            if kind == "call_audio":
                audio(frame)
            elif kind == "event":
                yield frame.get("event", {})
            else:
                self._raise_for_status(frame)
                return

    def call_write(self, frame: dict) -> None:
        with self._call_write_lock:
            self._write(self._proc_or_raise(), frame)

    def clear_history(self, rid: int) -> None:
        self._request(rid, "clear_history", {})

    def update_config(self, cfg: AgentConfig, rid: int) -> None:
        self._request(rid, "set_config", {"config": asdict(cfg)})

    def status(self, rid: int) -> SessionStatus:
        return SessionStatus(**self._request(rid, "status", {}))

    def list_models(self, rid: int) -> list[str]:
        return list(self._request(rid, "models", {}))

    # -- gateway -----------------------------------------------------------

    def gateway_bind_host(self) -> str:
        docker = getattr(self.launcher, "docker", "docker")
        return gateway_bind_address(docker_host_address(docker))

    # -- wire --------------------------------------------------------------

    def _write(self, proc: subprocess.Popen, frame: dict) -> None:
        if proc.stdin is None:
            raise EigenError("the agent runtime has no input stream", code="supervisor.backends.agent_runtime_no_input")
        try:
            log_message(_SUPERVISOR, _AGENT, frame, "send")
            proc.stdin.write(json.dumps(frame, ensure_ascii=True) + "\n")
            proc.stdin.flush()
        except OSError as e:
            raise EigenError(f"failed to write to the agent runtime: {e}", code="supervisor.backends.failed_write_agent_runtime")

    def _read(self, proc: subprocess.Popen) -> dict:
        if proc.stdout is None:
            raise EigenError("the agent runtime has no output stream", code="supervisor.backends.agent_runtime_no_output")
        line = proc.stdout.readline()
        if not line:
            # End of its output: the runtime is gone, however it went.
            self._runtime_ended = True
            raise EigenError(f"the agent runtime stopped unexpectedly (exit={proc.poll()})", code="supervisor.backends.agent_runtime_stopped_unexpectedly")
        try:
            frame = json.loads(line)
        except json.JSONDecodeError:
            raise EigenError("the agent runtime returned invalid JSON", code="supervisor.backends.agent_runtime_returned_invalid")
        log_message(_AGENT, _SUPERVISOR, frame, "receive")
        return frame

    def _proc_or_raise(self) -> subprocess.Popen:
        if self._proc is None:
            raise EigenError("no agent runtime is running", code="supervisor.backends.no_agent_runtime_running")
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

    def _raise_for_status(self, frame: dict) -> None:
        if frame.get("ok"):
            return
        error = str(frame.get("error", "the agent runtime failed"))
        if frame.get("fatal") is True:
            # A runtime reports a fatal on its way out — it sends this frame and
            # then returns. Taking it at its word here is what stops teardown
            # asking a runtime that is already leaving to leave.
            self._runtime_ended = True
            raise FatalError(error, code=reply_code(frame))
        # Everything else the runtime says it can continue from, and this end
        # has to say so too: recoverability travels on the frame, not with the
        # class, so raising anything unrecoverable here would end a session over
        # a failure the runtime already handled.
        raise ReportedError(error, code=reply_code(frame))


def build_backend(name: str) -> SandboxBackend:
    """The backend a name asks for.

    Public, unlike most of what a supervisor calls, because the name arrives
    from outside — a flag, or the environment — and this is the one place that
    turns it into something that can run a session.
    """
    if name != CONTAINER:
        raise EigenError(f"unknown supervisor backend: {name}", code="supervisor.backends.unknown_supervisor_backend")
    return ContainerSandboxBackend()


def gateway_bind_host_for(name: str) -> str:
    """Where the gateway should listen for a runtime this backend will run.

    A property of the backend *kind* rather than of any one session's backend,
    which is why it can be asked before a session exists. A server starting its
    gateway up front needs exactly that: the gateway binds its socket once at
    startup, so the address has to be chosen before the first client arrives.
    """
    return build_backend(name).gateway_bind_host()
