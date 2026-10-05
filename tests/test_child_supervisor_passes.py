"""A child supervisor numbers the passes of the one conversation it owns."""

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

    def finish(self):
        pass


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


def _pass(text):
    return {"type": "run_graph", "request": {"method": "run_graph", "params": {"inputs": {"operator:input": [text]}}}}


def test_the_child_numbers_its_passes_from_one(monkeypatch, tmp_path):
    """Root sends no id, so the child gives each pass one as it takes it.

    Ascending from 1 rather than root's decreasing counter: the id only has to
    be unique within this conversation's own audit log, which is the only log it
    appears in.
    """
    dispatcher, _ = _run(monkeypatch, tmp_path, [
        _configure(tmp_path), _pass("first"), _pass("second"), {"type": "stop"},
    ])

    assert [request["rid"] for request in dispatcher.submitted] == [1, 2]


def test_two_conversations_number_their_passes_the_same_way(monkeypatch, tmp_path):
    """Two children running at once both call their first pass 1.

    Nothing routes on the id any more -- a gateway entry is filed by the tag
    naming its conversation -- so the two sequences cannot be confused for one.
    """
    first, _ = _run(monkeypatch, tmp_path, [_configure(tmp_path), _pass("a"), {"type": "stop"}])
    second, _ = _run(monkeypatch, tmp_path, [_configure(tmp_path), _pass("b"), {"type": "stop"}])

    assert first.submitted[0]["rid"] == second.submitted[0]["rid"] == 1


def test_a_workflow_event_carries_the_pass_it_belongs_to(monkeypatch, tmp_path):
    """What the child streams up is grouped by pass in the conversation's log."""
    dispatcher, _ = _run(monkeypatch, tmp_path, [
        _configure(tmp_path), _pass("first"), {"type": "stop"},
    ])

    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    dispatcher.sink({"rid": 1, "type": "event", "event": {"type": "output"}})

    frame = json.loads(out.getvalue().strip())
    assert frame["type"] == "workflow_event"
    assert frame["rid"] == 1


def test_an_event_with_no_pass_is_not_given_one(monkeypatch, tmp_path):
    """A default here would be indistinguishable from a real first pass.

    The child's own ids start at 1, so a placeholder would claim the event
    belonged to the first pass rather than showing it arrived detached.
    """
    dispatcher, _ = _run(monkeypatch, tmp_path, [_configure(tmp_path), {"type": "stop"}])

    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    dispatcher.sink({"type": "event", "event": {"type": "output"}})

    assert json.loads(out.getvalue().strip())["rid"] is None
