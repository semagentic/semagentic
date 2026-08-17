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
import os
import signal
import sys
import threading
import uuid
from dataclasses import asdict
from typing import Callable, Optional

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - not a POSIX terminal
    # Windows, where this runs inside a WSL2 distribution and therefore has
    # these anyway. Absent means the quit key is simply not offered.
    termios = tty = None

from ..config import AgentConfig
from ..logger import clear_log, log_fatal, write_entry
from ..runtime.errors import (
    EXIT_ERROR,
    EXIT_FATAL,
    EXIT_OK,
    EigenError,
    PeerGoneError,
)
from ..runtime.socket_gateway_link import GatewayEndpoint
from .backends import (
    BACKEND_ENV,
    BACKEND_NAMES,
    DEFAULT_BACKEND,
    SandboxBackend,
    build_backend,
    gateway_bind_host_for,
)
from .gateway_process import GatewayProcess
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

def mint_session_id() -> str:
    return uuid.uuid4().hex


def mint_session_token() -> str:
    """A bearer token for one session.

    Opaque and unguessable, because it is the only thing that will distinguish
    one sandbox's calls from another's once the gateway is reachable over a
    socket rather than a pipe whose only writer is this process.
    """
    return os.urandom(32).hex()


class Supervisor:
    def __init__(
        self,
        backend: SandboxBackend,
        transport: Optional[Transport] = None,
        gateway: Optional[GatewayProcess] = None,
        owns_gateway: bool = True,
    ):
        self.backend = backend
        self.transport = transport or ServerSideLocalTransport()
        self.gateway = gateway or GatewayProcess()
        # Whether starting and stopping the gateway is this supervisor's to do.
        #
        # True for a supervisor that is the whole of its process's serving: the
        # gateway is install-lifetime, and for that process the install and the
        # session end together. False for one session among many on a server,
        # where the gateway was started before any client arrived and outlives
        # this one — stopping it there would take the keychain, the egress
        # proxy and the unlocked store away from the next client.
        #
        # It also decides who clears the log, for the same reason: the log
        # covers the run of the process that writes it, and on a server that
        # run is the server's rather than one session's.
        self.owns_gateway = owns_gateway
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
        if self.owns_gateway:
            # This process writes the log, so this process starts it. Before
            # the transport, because opening one is the first thing worth
            # recording. A session on a server does not do this: the log there
            # was started with the server, and truncating it per client would
            # throw away the record of the gateway they all share.
            clear_log()
        self.transport.open()
        if self.owns_gateway:
            # Install-lifetime, and started before a single session exists: a
            # gateway that cannot start is a supervisor that cannot serve, said
            # once here rather than as a puzzling tool failure later. A server
            # started its own before it began accepting.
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
                        # A client that has asked to end has said everything it
                        # was going to. The drain on the way out reads until the
                        # end of the input, and waiting for a client to close
                        # its own connection makes this session's exit depend on
                        # a client that has already been answered — a browser
                        # tab that keeps its socket open would hold the server
                        # here, where not even a signal reaches. Ending the read
                        # is what makes the exit this end's own.
                        self.transport.interrupt()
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
            # A gateway this supervisor did not start is left running — it
            # belongs to the server, and the next client is about to need it.
            if self.owns_gateway:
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

    def request_stop(self) -> None:
        """Ask the server to stop, whatever asked. Safe to call more than once.

        The two conditions the loops above already own, and nothing else: the
        listener is closed so the accept loop learns there are no more clients,
        and the supervisor is asked to stop so a session learns it is the last.
        No teardown happens here.

        Called from a signal handler and from the quit-key thread, so it takes
        no lock: both callers may pass the flag at once, and the cost of that
        is closing an already-closed listener and setting a flag twice. A lock
        held by a signal handler would be a worse trade.
        """
        if self._signalled:
            return
        self._signalled = True
        self._listener.close()
        supervisor = self._supervisor
        if supervisor is not None:
            supervisor.request_stop()

    def _stop(self, signum, frame) -> None:
        if self._signalled:
            self._restore()
            os.write(2, _FORCE_NOTICE)
            return
        os.write(2, _STOPPING_NOTICE)
        self.request_stop()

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


class _QuitKey:
    """Stop the server when the terminal it was started in says ``q``.

    A convenience for the case where somebody is looking at the process they
    started, and nothing more: it converts a keystroke into the same
    ``request_stop`` a signal converts to, so there is still one way to stop
    and one teardown. A server with no terminal — under a service manager, or
    with its input piped — arms nothing and is stopped by SIGTERM as before.

    **cbreak, not raw.** cbreak leaves ``ISIG`` set, so Ctrl-C still raises
    SIGINT rather than arriving here as the byte ``0x03``. That is what keeps
    the two ways to stop independent: adding this one must not quietly take
    the other one away.

    The terminal's settings are restored on the way out. The reader thread is
    a daemon and may still be blocked in its read when that happens, which is
    why it never touches them itself — the thread that changed them is the one
    that puts them back.
    """

    def __init__(self, stop: Callable[[], None]):
        self._stop = stop
        self._fd: Optional[int] = None
        self._saved = None

    @property
    def armed(self) -> bool:
        """Whether a key will actually be read, and so worth telling a user about."""
        return self._saved is not None

    def __enter__(self) -> "_QuitKey":
        if termios is None or tty is None:
            return self
        try:
            if not sys.stdin.isatty():
                return self
            fd = sys.stdin.fileno()
            saved = termios.tcgetattr(fd)
            tty.setcbreak(fd)
        except Exception:
            # No terminal to put in cbreak, or one that will not have it. Not
            # a reason to fail a server whose other way to stop is unaffected.
            return self
        self._fd, self._saved = fd, saved
        threading.Thread(target=self._watch, name="quit-key", daemon=True).start()
        return self

    def _watch(self) -> None:
        while True:
            try:
                key = os.read(self._fd, 1)
            except (OSError, ValueError):
                return  # the terminal went, or its settings were put back
            if not key:
                return  # end of input: nothing more will be typed
            if key in (b"q", b"Q"):
                os.write(2, _STOPPING_NOTICE)
                self._stop()
                return

    def __exit__(self, *exc) -> None:
        fd, saved = self._fd, self._saved
        self._fd, self._saved = None, None
        if fd is None or saved is None:
            return
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        except Exception:
            pass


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

    **The gateway is the server's, not the session's** (architecture §3.4). It
    is started here, before the first client can connect, and stopped when this
    loop is done — so it is one process behind every session rather than one
    per client. That is what the gateway was always documented to be, and it
    buys three things a per-client gateway cannot:

    * **The keychain is unlocked once per server run.** The passphrase opens
      the store inside the gateway process, so a gateway that outlives the
      client outlives the unlock, and the second client is not asked again.
    * **Starting it is a startup failure.** A broken install says so before it
      says it is listening, rather than once per client at their first tool
      call.
    * **A session costs a session.** Ending one no longer takes the egress
      proxy and the secret store down with it.

    Stopping is a signal, handled by ``_StopSignals``, or the ``q`` key when
    there is a terminal to type it on (``_QuitKey``). Both reach the same
    ``request_stop``, so there is one way to stop however it was asked for.
    This loop ends when its listener says there are no more clients, which is
    the same ending whether the listener was closed by a signal, a keystroke,
    or the caller.
    """
    listener = SupervisorListener(address)
    # Once, here, because the log covers the run of the process that writes it
    # and this process's run is the whole server's. Clearing it per session
    # instead would throw away the record of every earlier client each time a
    # new one connected, on the one deployment where there are earlier clients
    # to lose. It grows for as long as the server runs; ``LOG_OUTPUT_TYPE=none``
    # is how a long-lived one turns it off.
    clear_log()
    gateway = GatewayProcess()
    # Asked once, from the backend name, because the gateway binds its socket
    # at startup and every session here runs on the same kind of backend.
    bind_host = gateway_bind_host_for(backend)
    try:
        # Before the first client, so a gateway that cannot start is reported
        # by the process that failed to start it rather than by whoever
        # happened to connect first.
        gateway.start(bind_host=bind_host)
        with _StopSignals(listener) as signals, _QuitKey(signals.request_stop) as quit_key:
            # Printed from inside the contexts, so what it says about stopping
            # is what is actually armed rather than what was hoped for.
            print(f"supervisor listening on {listener.host}:{listener.port}", file=sys.stderr)
            # The token is in the URL because that is how it reaches a browser:
            # the user opens this, and the page hands it back on the socket it
            # opens. A client that was never given this address cannot have it.
            print(f"  open {listener.url}", file=sys.stderr)
            stop_key = "press q to stop, or Ctrl-C" if quit_key.armed else "press Ctrl-C to stop"
            print(f"  {stop_key}", file=sys.stderr)
            while True:
                transport = listener.accept()
                if transport is None:
                    return EXIT_OK
                # Idempotent while it is running, and a restart for one that
                # died under the previous client — which is the only thing that
                # makes a shared gateway safe to depend on. A restarted gateway
                # has a locked store again, and the next client is asked for
                # the passphrase, which is the truthful answer.
                gateway.start(bind_host=bind_host)
                supervisor = Supervisor(
                    build_backend(backend),
                    transport=transport,
                    gateway=gateway,
                    owns_gateway=False,
                )
                signals.serving(supervisor)
                try:
                    code = supervisor.serve()
                except PeerGoneError as e:
                    # This client left — mid-turn, most likely — and the
                    # supervisor serving it has already torn its session down
                    # on the way out. One client crashing must not take the
                    # next one's server with it.
                    print(f"session ended: {e}", file=sys.stderr)
                    code = EXIT_ERROR
                finally:
                    signals.serving(None)
                if code == EXIT_FATAL:
                    return code
    except KeyboardInterrupt:
        return EXIT_OK
    finally:
        # The gateway goes with the server that started it, after the last
        # session it served has ended.
        gateway.close(None)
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
        return Supervisor(build_backend(args.backend)).serve()

    try:
        return serve_clients(args.listen or DEFAULT_LISTEN_ADDRESS, args.backend)
    except EigenError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    main()
