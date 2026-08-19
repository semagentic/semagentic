"""Where an agent runtime runs: the names, and the backends behind them.

Both halves belong together because they are two views of one choice. The
names are what a user types and what two processes agree on — the client
accepts one on its command line and passes it through, the supervisor builds a
backend from it, and a name one end knows and the other does not becomes a
startup failure the user reads as a typo they did not make.

* ``container`` — its own container, the isolation the architecture targets.
* ``subprocess`` — its own process on this machine. No isolation; what it buys
  is the boundary being real and a runtime driven exactly as a container's is.
* ``local`` — in the supervisor's own process. Debugging and parity tests.

The classes those names build sit here with them, because what a name *means*
is which class it builds, and ``build_backend`` is where the two meet. What
does not live here is any part of a session: every line of that is in the
runtime, and a backend is a way of reaching one rather than a second
implementation of one — which is what lets a single golden transcript hold all
three to the same result.
"""

from __future__ import annotations

import json
import subprocess
from abc import ABC, abstractmethod
from dataclasses import asdict
from typing import Iterator, Optional

from ..config import AgentConfig
from ..logger import log_message
from ..runtime.agent import Approver
from ..runtime.errors import EigenError, FatalError, ReportedError
from ..runtime.server import RuntimeServer, SessionStatus
from ..runtime.socket_gateway_link import GatewayEndpoint, SocketGatewayLink
from .gateway_process import SHUTDOWN_REPLY_TIMEOUT
from .launcher import (
    ContainerLauncher,
    Launcher,
    LocalProcessLauncher,
    docker_host_address,
)
from .log_drain import LogDrain

# The labels ``logger`` uses for the hops between this process and the runtime.
_SUPERVISOR = "super"
_AGENT = "agent"

CONTAINER = "container"
SUBPROCESS = "subprocess"
LOCAL = "local"

# Ordered as they are reached for: the one the design targets first.
BACKEND_NAMES = (CONTAINER, SUBPROCESS, LOCAL)

DEFAULT_BACKEND = CONTAINER

# The variable both ends read when no flag was given, named here for the same
# reason the names above are: two processes refer to it.
#
# ``DEBUG_`` marks it as outside the configuration surface. Where the runtime
# runs is not a preference — ``container`` is the isolation the design is for,
# and the other two exist to be debugged against, so a variable that moves a
# session off the container tier should read as one.
BACKEND_ENV = "DEBUG_AGENT_RUNTIME_BACKEND"


class SandboxBackend(ABC):
    """Where an agent runtime runs.

    The backends differ in one thing only: how far away the runtime is. Each is
    told where the gateway is rather than making one, so no backend has the
    option of giving the runtime a gateway of its own — and coordinates rather
    than a live link, because a runtime in a container cannot be handed an
    object.
    """

    def gateway_bind_host(self) -> str:
        """The address the gateway should listen on for this backend's runtime.

        A runtime running on this machine reaches the gateway at 127.0.0.1. One
        running in a container cannot, because a container's 127.0.0.1 is the
        container itself, so the container backend overrides this.

        The supervisor calls this before it starts the gateway. The gateway
        binds its socket once at startup, so the address has to be chosen
        before any runtime is started.
        """
        return "127.0.0.1"

    @abstractmethod
    def start_session(
        self, cfg: AgentConfig, approver: Approver, endpoint: GatewayEndpoint, rid: int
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
    def update_config(self, cfg: AgentConfig, rid: int) -> None:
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
        self, cfg: AgentConfig, approver: Approver, endpoint: GatewayEndpoint, rid: int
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

    def update_config(self, cfg: AgentConfig, rid: int) -> None:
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

    def __init__(self, launcher: Optional[Launcher] = None):
        self.launcher = launcher or LocalProcessLauncher()
        self._proc: Optional[subprocess.Popen] = None
        self._approver: Optional[Approver] = None
        self._log_drain: Optional[LogDrain] = None
        # Whether the runtime has said it is leaving, or already gone. Set from
        # what it sent rather than from ``poll()``, which reports the process
        # and not the loop inside it.
        self._runtime_ended = False

    # -- lifecycle ---------------------------------------------------------

    def start_session(
        self, cfg: AgentConfig, approver: Approver, endpoint: GatewayEndpoint, rid: int
    ) -> None:
        self._approver = approver
        self._runtime_ended = False
        self._proc = self.launcher.spawn(cfg, endpoint)
        self._log_drain = LogDrain(self._proc.stderr, name=_AGENT)
        self._log_drain.start()

        # The launcher decides what these should be. A runtime in a container
        # reaches its workspace and the gateway at different addresses than the
        # ones this process holds; one started here uses them unchanged.
        inner_cfg, inner_endpoint = self.launcher.as_seen_by_runtime(cfg, endpoint)
        self._request(
            rid,
            "start_session",
            {"config": asdict(inner_cfg), "gateway": inner_endpoint.to_wire()},
        )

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

    # -- verbs -------------------------------------------------------------

    def run_turn(self, rid: int, prompt: str) -> Iterator[dict]:
        yield from self._stream(rid, "run_turn", {"prompt": prompt})

    def clear_history(self, rid: int) -> None:
        self._request(rid, "clear_history", {})

    def update_config(self, cfg: AgentConfig, rid: int) -> None:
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
            # End of its output: the runtime is gone, however it went.
            self._runtime_ended = True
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

    def _raise_for_status(self, frame: dict) -> None:
        if frame.get("ok"):
            return
        error = str(frame.get("error", "the agent runtime failed"))
        if frame.get("fatal") is True:
            # A runtime reports a fatal on its way out — it sends this frame and
            # then returns. Taking it at its word here is what stops teardown
            # asking a runtime that is already leaving to leave.
            self._runtime_ended = True
            raise FatalError(error)
        # Everything else the runtime says it can continue from, and this end
        # has to say so too: recoverability travels on the frame, not with the
        # class, so raising anything unrecoverable here would end a session over
        # a failure the runtime already handled.
        raise ReportedError(error)


class ContainerSandboxBackend(SubprocessSandboxBackend):
    """The same runtime as above, started in a container instead of a process.

    It inherits every verb, frame and failure path from
    :class:`SubprocessSandboxBackend` and changes two things: the launcher it
    defaults to, and the address it asks the gateway to listen on. Everything
    that differs about running in a container lives in the launcher.
    """

    def __init__(self, launcher: Optional[Launcher] = None):
        super().__init__(launcher or ContainerLauncher())

    def gateway_bind_host(self) -> str:
        docker = getattr(self.launcher, "docker", "docker")
        return docker_host_address(docker)


_BACKENDS = {
    LOCAL: LocalSandboxBackend,
    SUBPROCESS: SubprocessSandboxBackend,
    CONTAINER: ContainerSandboxBackend,
}


def build_backend(name: str) -> SandboxBackend:
    """The backend a name asks for.

    Public, unlike most of what a supervisor calls, because the name arrives
    from outside — a flag, or the environment — and this is the one place that
    turns it into something that can run a session.
    """
    backend = _BACKENDS.get(name)
    if backend is None:
        raise EigenError(f"unknown supervisor backend: {name}")
    return backend()


def gateway_bind_host_for(name: str) -> str:
    """Where the gateway should listen for a runtime this backend will run.

    A property of the backend *kind* rather than of any one session's backend,
    which is why it can be asked before a session exists. A server starting its
    gateway up front needs exactly that: the gateway binds its socket once at
    startup, so the address has to be chosen before the first client arrives.
    """
    return build_backend(name).gateway_bind_host()
