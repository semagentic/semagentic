"""Supervisor process.

- The CLI runs as a client and talks to this process over a transport.
- The supervisor owns runtime lifecycle through a uniform backend interface.
- The supervisor owns the tool gateway, which outlives every session.
- Runtime events are serialized and streamed back to the client.

This module keeps the protocol separate from the transport, so the same session
contract serves a client that started this process and speaks to it over pipes
(``--stdio``) and one that connected to it over a socket (``--listen``, and
``serve_clients`` below). Nothing here can tell which it is answering.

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
import signal
import subprocess
import sys
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict
from typing import Iterator, Optional

from ..config import AgentConfig
from ..logger import clear_log, log_fatal, log_message, write_entry
from ..runtime.agent import Approver
from ..runtime.errors import (
    EXIT_ERROR,
    EXIT_FATAL,
    EXIT_OK,
    EigenError,
    FatalError,
    PeerGoneError,
)
from ..runtime.server import RuntimeServer, SessionStatus
from ..runtime.socket_gateway_link import GatewayEndpoint, SocketGatewayLink
from .backends import (
    BACKEND_ENV,
    BACKEND_NAMES,
    CONTAINER,
    DEFAULT_BACKEND,
    LOCAL,
    SUBPROCESS,
)
from .gateway_process import SHUTDOWN_REPLY_TIMEOUT, GatewayProcess
from .launcher import (
    ContainerLauncher,
    Launcher,
    LocalProcessLauncher,
    docker_host_address,
)
from .log_drain import LogDrain
from .memory import SupervisorMemory, apply_settings_to_environment
from .transport import (
    DEFAULT_SUPERVISOR_PORT,
    ServerSideLocalTransport,
    SupervisorListener,
    Transport,
)
from .workspace import (
    agent_config_path,
    agent_defaults_path,
    agent_workspace,
    mint_agent_id,
    prepare_agent_workspace,
)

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
        raise EigenError(error)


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
        # Which agent this supervisor runs. Resolved on first use rather than
        # here, because the answer is in a file and constructing a supervisor
        # should not depend on reading one.
        self._agent_id: Optional[str] = None
        # What this run asked for, on top of the files. Kept across the
        # session: each ``set_config`` names only what it changes, and a config
        # is rebuilt from the files every time, so a model chosen earlier would
        # be lost by a later change of permissions if it were not held here.
        self._overrides: dict = {}
        # Whether something has asked this supervisor to stop, and whether it
        # is idle between requests when the asking happens. See
        # :meth:`request_stop`.
        self._stopping = False
        self._awaiting_request = False

    def request_stop(self) -> None:
        """Ask this supervisor to stop once the work in hand is done.

        The one way to end a session from outside it. What it does *not* do is
        any part of the ending: no child is signalled here, no session is torn
        down, no gateway is stopped. It arranges for :meth:`serve` to return,
        and returning is what runs the teardown that has always run.

        Two states to end from, and they differ:

        * **Waiting for the next request.** There is nothing to finish, so the
          wait is ended — the transport is asked to interrupt it and the read
          comes back as end-of-input.
        * **In the middle of a turn.** The turn is left alone to finish, and
          its events and result reach the client as they would have. This flag
          is read at the top of the loop, so the next thing after that result
          is the stop rather than another request.

        The read is deliberately not ended in that second case. A turn may
        still need it: an approval round-trip asks the client and waits for
        the answer on this same connection, and a read cut short there is not
        a stop but a silent refusal of whatever the model asked to do.

        Safe to call from a signal handler, which is where it is called from:
        it sets a flag and makes at most one syscall, and touches no buffered
        object the interrupted thread might hold.
        """
        self._stopping = True
        if self._awaiting_request:
            self.transport.interrupt()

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

    def agent_id(self) -> str:
        """The agent this supervisor runs, decided once and then remembered.

        Read from ``supervisor.json`` rather than worked out from what is on
        disk. Ids are minted, so nothing about a folder says which agent a new
        supervisor should attach to — listing the workspaces and choosing one
        would be a guess, and a guess that changed as soon as another agent was
        created.

        Minting writes the id back before the agent is used, because an id that
        was never recorded is an orphaned folder: nothing can find it again.
        """
        if self._agent_id is None:
            memory = SupervisorMemory.load()
            agent_id = memory.agent_zero
            if agent_id is None:
                agent_id = mint_agent_id()
                memory.agent_zero = agent_id
                memory.save()
            self._agent_id = agent_id
        return self._agent_id

    def _cfg_from_payload(self, payload: dict) -> AgentConfig:
        """Resolve the session's config: the files, then what this run asked for.

        The whole chain lives here rather than half here and half in the client,
        because the middle layer is the running agent's own file and this is the
        process that knows which agent that is. The client sends only what it
        was told explicitly — a flag, or a ``/model`` — and this adds the rest.

        Where the agent works is not part of it. That is assigned below, so
        neither a file nor a payload can move an agent.
        """
        self._overrides.update(payload or {})

        cfg = AgentConfig()
        cfg.merge_file(agent_defaults_path())
        cfg.merge_file(agent_config_path(self.agent_id()))
        cfg.apply_overrides(self._overrides)
        cfg.working_dir = str(agent_workspace(self.agent_id()))
        return cfg

    def _start_session(self, cfg: AgentConfig, rid: int) -> None:
        """Register the session, then start the runtime. In that order.

        The gateway must know the session before anything can call it. Reverse
        these two and the runtime's first tool call races a gateway that has
        never heard of it.
        """
        # Before either, because both the mount and the runtime's file tools
        # need the folder to be there already.
        prepare_agent_workspace(self.agent_id())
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

    def _status_payload(self, rid: int) -> dict:
        """The runtime's status, plus the two facts only this process holds.

        The runtime cannot report which agent it is or where that agent's
        folder is on this machine: in a container it only ever sees
        ``/workspace``, and the host path behind that mount is deliberately
        never told to it.
        """
        payload = asdict(self.backend.status(rid))
        payload["agent_id"] = self.agent_id()
        payload["workspace"] = str(agent_workspace(self.agent_id()))
        return payload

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

    def _notify_stopping(self, rid) -> None:
        """Tell the client this end is going, while the connection still works.

        Sent before the teardown rather than after, so a dashboard can say the
        server is shutting down instead of showing a connection that stopped
        answering for no stated reason. It is why :meth:`Transport.interrupt`
        ends only the read: a session asked to stop can still speak.

        Best effort. A client that has already gone is the ordinary case here,
        not a failure worth ending a shutdown over.
        """
        try:
            self.transport.send({"rid": rid, "type": "shutdown", "reason": "supervisor is stopping"})
        except EigenError:
            pass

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
        self.gateway.start(bind_host=self.backend.gateway_bind_host())

        # Bound before the loop, because teardown reads it. A client that dies
        # during startup means no request ever arrived, and the ``None`` that
        # reaches the log then is the true one: there is no turn to attribute
        # the teardown to.
        rid = None
        try:
            while True:
                if self._stopping:
                    # Asked to stop, and whatever was in hand when the asking
                    # happened is now done — a turn ran to its end and its
                    # result has gone. Leaving the loop runs the teardown in
                    # the ``finally`` below, which is the only teardown there
                    # is.
                    break

                self._awaiting_request = True
                try:
                    req = self.transport.receive()
                except EigenError as e:
                    self.transport.send({"rid": None, "type": "result", "ok": False, "error": str(e)})
                    continue
                finally:
                    self._awaiting_request = False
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
                    elif method == "needs_unlock":
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": {"needed": self.gateway.needs_unlock(rid)}})
                    elif method == "unlock":
                        # Sent before the first session, once the gateway has
                        # reported a locked keychain. Forwarded, not held: this
                        # process has no use for the passphrase, and keeping one
                        # would put a key to every secret in a process that
                        # reads none.
                        self.gateway.unlock(str(params.get("passphrase") or ""), rid)
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": {"unlocked": True}})
                    elif method == "start_session":
                        cfg = self._cfg_from_payload(params.get("config") or {})
                        self._start_session(cfg, rid)
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": self._status_payload(rid)})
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
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": self._status_payload(rid)})
                    elif method == "status":
                        self.transport.send({"rid": rid, "type": "result", "ok": True, "result": self._status_payload(rid)})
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

            if self._stopping:
                # Both ways out of the loop above reach here when this end is
                # the one leaving: the read was interrupted while idle, or a
                # turn finished and the flag was seen at the top. Either way
                # the client is owed a reason, and gets it while the
                # connection can still carry one.
                self._notify_stopping(rid)
                # And then the read side goes. The drain below reads the
                # client's last entries until it sees the end of the input,
                # and on a connection this end is closing there is no end
                # coming — the client has not left, it is being left.
                self.transport.interrupt()
            return EXIT_OK
        finally:
            self._teardown_session(rid)
            # Strict reverse of startup: the session goes before the gateway it
            # was calling, and the gateway before this process's own transport.
            self.gateway.close(rid)
            self._drain_client_logs()
            self.transport.close()

    def _drain_client_logs(self) -> None:
        """Write the client's last entries before this process stops writing.

        The client records receiving the final result only after this process
        has answered it and left the request loop, so that entry arrives with
        nothing left to collect it — the one hop in the system logged as a send
        with no receive.

        Reading on to end-of-file is what collects it. The client closes this
        pipe before waiting for the exit, so the end always comes; a client that
        died instead closes it by dying, which is the same end.

        Entries only. A session that ended fatally leaves this process reading
        here while its client is still working through its own shutdown, and a
        client blocked waiting for an answer never reaches the close that would
        end this loop. So anything that is not an entry ends it instead: the
        transport closes, and the client reads the end of the pipe rather than
        an answer this process is no longer serving.
        """
        while True:
            try:
                msg = self.transport.receive()
            except Exception:
                return  # the pipe is gone, and with it anything still unread
            if msg is None or msg.get("method") != "log":
                return
            write_entry((msg.get("params") or {}).get("entry") or {})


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


_STOPPING_NOTICE = b"\nstopping: finishing the session in hand, then shutting down.\n"
_FORCE_NOTICE = b"interrupt again to stop without an orderly shutdown.\n"


class _StopSignals:
    """Turn SIGINT and SIGTERM into the two endings this process already has.

    A server is stopped by a signal — Ctrl-C at a shell, SIGTERM from a service
    manager — and Python's default for SIGTERM ends the process where it
    stands, leaving the gateway and the runtime with no parent.

    This handler performs no teardown. It converts a signal into the exit
    conditions the two layers already own, and each layer then ends the way it
    ends every other time:

    * the **listener** is closed, which is how the accept loop learns there
      are no more clients;
    * the **supervisor** is asked to stop through ``request_stop``, which is
      how a session learns it is the last one. What that costs, and when it
      takes effect, is the supervisor's business — this end does not know
      whether a turn is running and does not need to.

    Nothing here touches a transport, a child process or a session. That is
    the point: the teardown sequence in ``Supervisor.serve`` predates the
    accept loop, is the only teardown, and stays the only teardown.

    A second signal restores the default disposition, so a third ends the
    process the way an unhandled interrupt always would. Notices go out with
    ``os.write``, which is a syscall — ``print`` would touch a buffered writer
    the interrupted thread may be holding.
    """

    def __init__(self, listener: SupervisorListener):
        self._listener = listener
        self._supervisor: Optional["Supervisor"] = None
        self._signalled = False
        self._previous: dict = {}

    def serving(self, supervisor: Optional["Supervisor"]) -> None:
        """Note the supervisor to ask, if a signal arrives while it is serving."""
        self._supervisor = supervisor

    def _stop(self, signum, frame) -> None:
        if self._signalled:
            self._restore()
            os.write(2, _FORCE_NOTICE)
            return
        self._signalled = True
        os.write(2, _STOPPING_NOTICE)

        self._listener.close()
        supervisor = self._supervisor
        if supervisor is not None:
            supervisor.request_stop()

    def _restore(self) -> None:
        previous, self._previous = self._previous, {}
        for sig, handler in previous.items():
            signal.signal(sig, handler)

    def __enter__(self) -> "_StopSignals":
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                self._previous[sig] = signal.signal(sig, self._stop)
            except ValueError:
                # Not the main thread, so this process's signals are not ours
                # to take. A caller there is driving the loop itself.
                pass
        return self

    def __exit__(self, *exc) -> None:
        self._restore()


def serve_clients(address: str, backend: str) -> int:
    """Serve clients arriving on a listening socket, one at a time.

    This is the supervisor as a server: it is started by whoever runs the host
    — a service manager, or a shell in a WSL distribution — and clients come
    and go against it. Each gets a supervisor of its own, because a session's
    identity, its agent and the overrides it accumulated belong to the client
    that asked for them and must not be inherited by the next one.

    Sequential on purpose. The gateway registers one session at a time
    (architecture §1.5 defers concurrent per-agent grants), so a second client
    served in parallel would be a second session it would correctly refuse —
    better to wait in the backlog than to be told no.

    A **client** that goes is the end of its session and nothing more: the loop
    reports it and accepts the next one. Any other unrecoverable failure stops
    the server, because it says this process is in a state nobody reasoned
    about and the next client would be attaching to exactly that.

    Stopping is a signal, handled by ``_StopSignals``. This loop ends when its
    listener says there are no more clients, which is the same ending whether
    the listener was closed by a signal or by the caller.
    """
    listener = SupervisorListener(address)
    print(f"supervisor listening on {listener.host}:{listener.port}", file=sys.stderr)
    try:
        with _StopSignals(listener) as signals:
            while True:
                transport = listener.accept()
                if transport is None:
                    return EXIT_OK
                supervisor = Supervisor(_build_backend(backend), transport=transport)
                signals.serving(supervisor)
                try:
                    code = supervisor.serve()
                except PeerGoneError as e:
                    # This client left — mid-turn, most likely — and the
                    # supervisor serving it has already torn its session down
                    # and stopped its gateway on the way out. One client
                    # crashing must not take the next one's server with it.
                    print(f"session ended: {e}", file=sys.stderr)
                    code = EXIT_ERROR
                finally:
                    signals.serving(None)
                if code == EXIT_FATAL:
                    return code
    except KeyboardInterrupt:
        return EXIT_OK
    finally:
        listener.close()


# Where the supervisor listens when nothing says otherwise. Loopback, and only
# loopback, for the reason ``SupervisorListener`` refuses anything else.
DEFAULT_LISTEN_ADDRESS = f"127.0.0.1:{DEFAULT_SUPERVISOR_PORT}"


def main(argv=None) -> int:
    # Before the arguments are read, because the default backend below is one
    # of the settings the file carries, and before any child process is
    # started, because they are given this environment rather than the file.
    apply_settings_to_environment()

    parser = argparse.ArgumentParser(prog="semagentic-supervisor")

    # The two ways to serve, and a process does one or the other. Serving is
    # the whole of what this process is for, so one of them is what happens
    # when neither is asked for — and it is the server, because a client that
    # wants the other kind starts this process itself and says so.
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--stdio",
        action="store_true",
        help="serve one client over stdin/stdout, the way a client that started this process does",
    )
    mode.add_argument(
        "--listen",
        metavar="ADDRESS",
        nargs="?",
        const=DEFAULT_LISTEN_ADDRESS,
        # Absent rather than defaulted, and the address is filled in below.
        # ``argparse`` skips the mutual-exclusion check for a value that *is*
        # the action's default, so a bare ``--listen`` defaulted to the same
        # object would not count as given — and ``--stdio --listen`` would be
        # quietly accepted while ``--stdio --listen HOST`` was refused.
        default=None,
        help=(
            f"serve clients on a socket (default: {DEFAULT_LISTEN_ADDRESS}). "
            "Loopback only: clients elsewhere reach it through an SSH tunnel."
        ),
    )
    parser.add_argument(
        "--backend",
        choices=list(BACKEND_NAMES),
        default=os.environ.get(BACKEND_ENV) or DEFAULT_BACKEND,
    )
    args = parser.parse_args(argv)

    if args.stdio:
        return Supervisor(_build_backend(args.backend)).serve()

    try:
        return serve_clients(args.listen or DEFAULT_LISTEN_ADDRESS, args.backend)
    except EigenError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    main()
