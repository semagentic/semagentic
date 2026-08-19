"""The agent runtime as a process of its own.

The runtime is the half the model steers, so it is the half that will end up
inside a container. These cover the seam that makes that possible: the same
verbs, driven over a pipe instead of a call stack, with the three things that
used to be live Python objects — the config, the approver, the gateway link —
crossing as data.

A container changes which launcher starts the process and nothing above it, so
what is proven here is what will be true there.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.config import AgentConfig  # noqa: E402
from semagentic.runtime.errors import EigenError, FatalError  # noqa: E402
from semagentic.runtime.socket_gateway_link import GatewayEndpoint  # noqa: E402
from semagentic.supervisor.launcher import LocalProcessLauncher  # noqa: E402
from semagentic.supervisor.backends import (  # noqa: E402
    LocalSandboxBackend,
    SubprocessSandboxBackend,
)
from support import RunningGateway, declare_workspace  # noqa: E402


def _endpoint(gw: RunningGateway) -> GatewayEndpoint:
    return GatewayEndpoint(gw.link.host, gw.link.port, gw.session_id, gw.token)


def _no_approval(rid, tool_name, input_dict) -> bool:  # pragma: no cover - never called
    raise AssertionError("nothing in these tests needs approval")


# -- parity -----------------------------------------------------------------

def test_both_backends_report_the_same_session(tmp_path):
    """The claim the seam exists to make.

    One runtime driven two ways — in this process and over a pipe — has to
    describe itself identically, or every later stage is comparing two systems.
    """
    declare_workspace(tmp_path)
    cfg = AgentConfig(working_dir=str(tmp_path))

    statuses = []
    for backend in (LocalSandboxBackend(), SubprocessSandboxBackend()):
        gw = RunningGateway()
        try:
            backend.start_session(cfg, _no_approval, _endpoint(gw), rid=1)
            statuses.append(asdict(backend.status(rid=2)))
        finally:
            backend.stop_session(rid=3)
            gw.close(rid=4)

    assert statuses[0] == statuses[1]
    assert "Bash" in statuses[0]["tool_names"]      # workspace tools, in-sandbox
    assert "WebSearch" in statuses[0]["tool_names"]  # credentialed, from the gateway


def test_the_runtime_process_is_a_different_process(tmp_path):
    declare_workspace(tmp_path)
    cfg = AgentConfig(working_dir=str(tmp_path))
    backend = SubprocessSandboxBackend()
    gw = RunningGateway()
    try:
        backend.start_session(cfg, _no_approval, _endpoint(gw), rid=1)
        assert backend._proc.pid != __import__("os").getpid()
        assert backend._proc.poll() is None
    finally:
        backend.stop_session(rid=3)
        gw.close(rid=4)


def test_the_runtime_reaches_the_gateway_over_its_own_connection(tmp_path):
    """It was handed coordinates, not a link, and connected on its own.

    Proof is that its catalog came back populated: ``describe`` is a gateway
    call, and the gateway refuses one without the registered token.
    """
    declare_workspace(tmp_path)
    cfg = AgentConfig(working_dir=str(tmp_path))
    backend = SubprocessSandboxBackend()
    gw = RunningGateway()
    try:
        backend.start_session(cfg, _no_approval, _endpoint(gw), rid=1)
        assert "WebSearch" in backend.status(rid=2).tool_names
    finally:
        backend.stop_session(rid=3)
        gw.close(rid=4)


def test_a_runtime_given_a_bad_token_cannot_start_a_session(tmp_path):
    declare_workspace(tmp_path)
    cfg = AgentConfig(working_dir=str(tmp_path))
    backend = SubprocessSandboxBackend()
    gw = RunningGateway()
    bad = GatewayEndpoint(gw.link.host, gw.link.port, gw.session_id, "not-the-token")
    try:
        with pytest.raises(EigenError) as excinfo:
            backend.start_session(cfg, _no_approval, bad, rid=1)
        assert "not valid" in str(excinfo.value)
    finally:
        backend.stop_session(rid=3)
        gw.close(rid=4)


# -- teardown ---------------------------------------------------------------

def test_shutdown_ends_the_session_before_the_process(tmp_path, capfd):
    """Otherwise the gateway connection is reset rather than closed.

    A process that exits holding an open socket leaves the gateway's connection
    thread reading a peer that vanished. That is survivable, and it is also
    noise on every single teardown, which is how real failures get missed.
    """
    declare_workspace(tmp_path)
    cfg = AgentConfig(working_dir=str(tmp_path))
    backend = SubprocessSandboxBackend()
    gw = RunningGateway()
    try:
        backend.start_session(cfg, _no_approval, _endpoint(gw), rid=1)
    finally:
        backend.stop_session(rid=3)
        gw.close(rid=4)

    assert "Exception in thread" not in capfd.readouterr().err


def test_the_gateway_survives_a_runtime_that_vanishes(tmp_path):
    """A container being stopped is ordinary, not exceptional."""
    import socket as socket_mod

    gw = RunningGateway()
    try:
        conn = socket_mod.create_connection((gw.link.host, gw.link.port), timeout=5)
        frame = {
            "rid": 1,
            "method": "describe",
            "session_id": gw.session_id,
            "token": gw.token,
        }
        conn.sendall((json.dumps(frame) + "\n").encode("utf-8"))
        conn.recv(65536)
        # Reset rather than close, which is what a killed process produces.
        conn.setsockopt(socket_mod.SOL_SOCKET, socket_mod.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
        conn.close()

        # Still serving afterwards, on a fresh connection.
        assert [row["name"] for row in gw.link.describe(rid=2)][:1] == ["WebSearch"]
    finally:
        gw.close(rid=3)


# -- the approval round-trip, both halves -----------------------------------

class _FakeProc:
    """A runtime that says whatever the test scripted."""

    def __init__(self, replies: str):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO(replies)
        self.stderr = None

    def poll(self):
        return None

    def wait(self, timeout=None):
        """Never exits, so teardown reads nothing back.

        The real runtime answers ``shutdown`` and exits, and the supervisor
        waits for that before reading its reply. A double that pretends to keep
        running exercises the other branch: the timeout, after which the reply
        is left unread rather than blocking teardown on a wedged runtime.
        """
        raise subprocess.TimeoutExpired(cmd="fake-runtime", timeout=timeout)

    def sent(self) -> list[dict]:
        return [json.loads(line) for line in self.stdin.getvalue().splitlines() if line.strip()]


def test_the_backend_answers_approval_without_surfacing_it():
    """Approval is interleaved with the event stream and absorbed here.

    The supervisor's ``run_turn`` loop must keep seeing a plain sequence of
    events whichever side of a process boundary the runtime is on, so the
    backend answers the question itself rather than handing it upwards.
    """
    asked = []

    def approver(rid, tool_name, input_dict):
        asked.append((rid, tool_name, input_dict))
        return True

    proc = _FakeProc(
        json.dumps({"rid": 5, "type": "approval_request", "approval_id": 99,
                    "tool_name": "Bash", "input": {"command": "ls"}}) + "\n"
        + json.dumps({"rid": 5, "type": "event", "event": {"type": "notice", "text": "ran"}}) + "\n"
        + json.dumps({"rid": 5, "ok": True, "result": {"done": True}}) + "\n"
    )

    backend = SubprocessSandboxBackend()
    backend._proc = proc
    backend._approver = approver

    events = list(backend.run_turn(5, "go"))

    assert events == [{"type": "notice", "text": "ran"}]
    assert asked == [(5, "Bash", {"command": "ls"})]

    decision = [f for f in proc.sent() if f.get("method") == "approval_decision"]
    assert decision == [
        {"rid": 5, "method": "approval_decision",
         "params": {"approval_id": 99, "approved": True}}
    ]


class _AnsweringReader:
    """Answers the question that was just asked.

    Built lazily because the approval id is random: the answer cannot be
    scripted until the question exists.
    """

    def __init__(self, writer: io.StringIO, *, approved: bool, mismatch_first: bool = False):
        self._writer = writer
        self._approved = approved
        self._mismatch_first = mismatch_first
        self._lines = None
        self.question = None

    def readline(self) -> str:
        if self._lines is None:
            self.question = json.loads(self._writer.getvalue().splitlines()[-1])
            replies = []
            if self._mismatch_first:
                replies.append({"approval_id": self.question["approval_id"] + 1,
                                "approved": not self._approved})
            replies.append({"approval_id": self.question["approval_id"],
                            "approved": self._approved})
            self._lines = iter(
                json.dumps({"method": "approval_decision", "params": r}) + "\n" for r in replies
            )
        return next(self._lines, "")


def test_the_runtime_waits_for_the_answer_to_its_own_question():
    """A decision carrying a different id is not this question's answer.

    Taking one would approve a call the user was never shown — the id is the
    only thing tying an answer to what was asked.
    """
    from semagentic.runtime.__main__ import _Session

    writer = io.StringIO()
    session = _Session(io.StringIO(), writer)
    reader = _AnsweringReader(writer, approved=True, mismatch_first=True)
    session.reader = reader

    assert session.approve(7, "Bash", {"command": "ls"}) is True

    assert reader.question["type"] == "approval_request"
    assert reader.question["rid"] == 7
    assert reader.question["tool_name"] == "Bash"


def test_a_runtime_whose_parent_is_gone_approves_nothing():
    from semagentic.runtime.__main__ import _Session

    session = _Session(io.StringIO(""), io.StringIO())

    assert session.approve(1, "Bash", {"command": "rm -rf /"}) is False


# -- every frame belongs to a turn ------------------------------------------

def test_no_verb_sends_a_frame_without_a_turn_id():
    """``rid`` is what ties an entry to the turn that caused it.

    Every one of these runs inside a request the supervisor is serving, so a
    null here is not "no turn" — it is a turn id dropped at the boundary, and
    the entry files itself under the log's no-rid group, detached from the work
    that produced it.
    """
    cfg = AgentConfig()
    backend = SubprocessSandboxBackend()

    ok = json.dumps({"rid": 4, "ok": True, "result": {}}) + "\n"
    status = json.dumps(
        {"rid": 4, "ok": True, "result": {"model": "m", "permissions": "ask",
                                          "provider_kind": "openai",
                                          "history_messages": 0, "tool_names": []}}
    ) + "\n"

    for drive, replies in (
        (lambda: backend.clear_history(rid=4), ok),
        (lambda: backend.update_config(cfg, rid=4), ok),
        (lambda: backend.status(rid=4), status),
    ):
        proc = _FakeProc(replies)
        backend._proc = proc
        drive()
        assert [f["rid"] for f in proc.sent()] == [4]

    # Teardown too, which is called with the rid of the request that ended it.
    proc = _FakeProc("")
    backend._proc = proc
    backend.stop_session(rid=9)
    assert [f["rid"] for f in proc.sent()] == [9]


def test_teardown_does_not_ask_a_runtime_that_has_already_left():
    """A fatal frame is the runtime saying it is on its way out.

    It sends that frame and then returns, so by teardown there is nothing left
    reading its stdin. ``poll()`` does not show this — the process is often not
    reaped yet, so the guard passes and ``shutdown`` goes into a pipe with no
    reader. It reaches nobody, and it reaches the log as a send with no
    matching receive, which reads as a lost message rather than an unnecessary
    one.
    """
    backend = SubprocessSandboxBackend()
    proc = _FakeProc(json.dumps({"rid": 1, "ok": False, "fatal": True, "error": "boom"}) + "\n")
    backend._proc = proc

    with pytest.raises(FatalError):
        backend.status(rid=1)

    backend.stop_session(rid=2)

    assert proc.poll() is None, "the double must still look alive, or this proves nothing"
    assert [f.get("method") for f in proc.sent()] == ["status"]


def test_teardown_before_any_request_is_the_one_honest_null():
    """A client that dies during startup leaves no turn to attribute to.

    Distinguishable from a dropped id because it is the only place the type
    allows ``None`` at all.
    """
    backend = SubprocessSandboxBackend()
    proc = _FakeProc("")
    backend._proc = proc

    backend.stop_session(rid=None)

    assert [f["rid"] for f in proc.sent()] == [None]


# -- the entrypoint itself --------------------------------------------------

def test_the_runtime_entrypoint_refuses_to_run_without_stdio():
    proc = subprocess.run(
        [sys.executable, "-m", "semagentic.runtime"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=60,
    )
    assert proc.returncode == 2
    assert "--stdio" in proc.stderr


def test_the_runtime_process_holds_no_secret(tmp_path):
    """Started with a scrubbed environment, it still runs.

    Everything it needs arrives as data — the config on the wire, the gateway's
    address and this session's token in the frame that starts it. Nothing is
    read from the environment, which is what lets §4.3's list stay as short as
    it does.
    """
    launcher = LocalProcessLauncher()
    declare_workspace(tmp_path)
    cfg = AgentConfig(working_dir=str(tmp_path))
    backend = SubprocessSandboxBackend(launcher)
    gw = RunningGateway()
    try:
        backend.start_session(cfg, _no_approval, _endpoint(gw), rid=1)
        assert backend.status(rid=2).model == cfg.model
    finally:
        backend.stop_session(rid=3)
        gw.close(rid=4)


def test_config_crosses_as_data_and_is_not_re_read(tmp_path):
    """A sandbox must not re-read settings files.

    It may not have them, and if it does they may not be the ones the user's
    session was resolved from.
    """
    declare_workspace(tmp_path)
    cfg = AgentConfig(working_dir=str(tmp_path))
    cfg.max_iterations = 7
    cfg.permissions = "plan"

    rebuilt = AgentConfig.from_dict(asdict(cfg))

    assert rebuilt.max_iterations == 7
    assert rebuilt.permissions == "plan"
    assert rebuilt.working_dir == cfg.working_dir
