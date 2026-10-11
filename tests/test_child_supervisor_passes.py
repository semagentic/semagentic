"""A child supervisor runs each pass under the rid root gave its message."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.supervisor import server as server_mod  # noqa: E402


class FakeDispatcher:
    def __init__(self, session):
        self.session = session
        self.submitted = []
        self.started = False

    def add_workflow_sink(self, sink):
        self.sink = sink

    def start(self):
        self.started = True

    def submit(self, request):
        self.submitted.append(request)

    def cancel(self):
        pass

    def finish(self, forget=True, rid=None):
        self.finished_rid = rid


def _run(monkeypatch, tmp_path, frames):
    """Drive the child's frame loop over ``frames``, returning it and its output."""
    monkeypatch.setattr(server_mod, "build_backend", lambda _kind: object())
    monkeypatch.setattr(server_mod, "Session", lambda *a, **k: object())
    dispatchers = []

    def make(session):
        dispatchers.append(FakeDispatcher(session))
        return dispatchers[-1]

    monkeypatch.setattr(server_mod, "Dispatcher", make)
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(f) + "\n" for f in frames)))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)

    server_mod.main()
    return dispatchers[0], [json.loads(line) for line in out.getvalue().splitlines()]


def _configure(tmp_path):
    from semagentic.home import project_root

    return {
        "type": "configure",
        "project": str(project_root()),
        "execution_root": str(tmp_path),
        "log_path": str(tmp_path),
    }


def _pass(text, rid):
    return {"type": "run_graph", "rid": rid,
            "request": {"method": "run_graph", "params": {"inputs": {"operator:input": [text]}}}}


def test_each_pass_runs_under_the_rid_root_gave_its_message(monkeypatch, tmp_path):
    """The child does not number passes. A rid is root's, given when the message arrived.

    Numbers counted here would start again at 1 every time the conversation
    thaws, so one log would hold the same rid for different messages.
    """
    dispatcher, _ = _run(monkeypatch, tmp_path, [
        _configure(tmp_path), _pass("first", 7), _pass("second", 12), {"type": "stop"},
    ])

    assert [request["rid"] for request in dispatcher.submitted] == [7, 12]


def test_the_teardown_runs_under_the_rid_of_the_stop(monkeypatch, tmp_path):
    """A conversation stopped by a request is torn down as part of that request."""
    dispatcher, out = _run(monkeypatch, tmp_path, [
        _configure(tmp_path), _pass("first", 7), {"type": "stop", "rid": 9, "forget": False},
    ])

    assert dispatcher.finished_rid == 9
    assert out[-1] == {"type": "stopped", "rid": 9}


def test_a_stop_no_request_asked_for_has_no_rid(monkeypatch, tmp_path):
    """A conversation that went idle is stopped by nobody, so its teardown names no request."""
    dispatcher, out = _run(monkeypatch, tmp_path, [
        _configure(tmp_path), _pass("first", 7), {"type": "stop", "forget": False},
    ])

    assert dispatcher.finished_rid is None
    assert out[-1] == {"type": "stopped", "rid": None}


def test_a_workflow_event_carries_the_rid_of_its_request(monkeypatch, tmp_path):
    """What the child streams up is grouped by request in the conversation's log."""
    dispatcher, _ = _run(monkeypatch, tmp_path, [
        _configure(tmp_path), _pass("first", 1), {"type": "stop"},
    ])

    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    dispatcher.sink({"rid": 1, "type": "event", "event": {"type": "output"}})

    frame = json.loads(out.getvalue().strip())
    assert frame["type"] == "workflow_event"
    assert frame["rid"] == 1


def test_an_event_with_no_rid_is_not_given_one(monkeypatch, tmp_path):
    """A default here would claim the event belonged to some request.

    An event that lost its rid on the way shows up as that, rather than being
    filed under a request it may have nothing to do with.
    """
    dispatcher, _ = _run(monkeypatch, tmp_path, [_configure(tmp_path), {"type": "stop"}])

    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    dispatcher.sink({"type": "event", "event": {"type": "output"}})

    assert json.loads(out.getvalue().strip())["rid"] is None
