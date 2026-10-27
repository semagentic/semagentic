"""A scheduled run in root's conversation registry.

Each run is a conversation of its own that ends with its pass. What carries
over is the tasks' workspaces: their files, and not what the model remembered.
The child supervisor is a fake, so a pass ends when a test says it did.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from semagentic.constants import WORKSPACE_DIR
from semagentic.graph.layout import memory_file
from semagentic.graph.spec import GraphSpec, NodeSpec
from semagentic.graph.workflow_config import write_workflow
from semagentic.root import scheduler as scheduler_mod
from semagentic.root.conversations import ConversationSupervisors, scheduled_message
from semagentic.supervisor.workspace import authored_graph_file, scheduled_root


class FakeProcess:
    instances = []

    def __init__(self, execution_root, *, audit_log_path, log_path, service, on_event):
        self.execution_root = Path(execution_root)
        self.on_event = on_event
        self.requests = []
        self.closed = False
        self.forgot = None
        FakeProcess.instances.append(self)

    def start(self, rid=None):
        pass

    def is_running(self):
        return not self.closed

    def run_graph(self, request, rid):
        self.requests.append(request)
        return True

    def close(self, *, forget_memory=True, rid=None):
        self.forgot = forget_memory
        self.closed = True

    def emit(self, event):
        self.on_event({"type": "workflow_event", "event": {"rid": 1, "type": "event", "event": event}})

    def finish(self, *, status="ok", detail=""):
        self.emit({"type": "pass_complete", "result": {"nodes": [
            {"node": "operator", "status": status, "detail": detail},
        ]}})


class FakeRelay:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)


class _Registry:
    def __init__(self):
        write_workflow(
            GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="check", can_interact=True)}),
            authored_graph_file(),
        )
        FakeProcess.instances = []
        self.relay = FakeRelay()
        self.outcomes = []
        self.root = ConversationSupervisors(
            service=lambda _method, _params: {}, relay=self.relay, process_factory=FakeProcess,
            on_scheduled_outcome=lambda *outcome: self.outcomes.append(outcome),
        )

    def start(self, limit_seconds=3600.0) -> FakeProcess:
        assert self.root.run_scheduled(
            scheduled_message("digest", "Scheduled run"), "operator:input", {"permissions": "auto"}, limit_seconds)
        return FakeProcess.instances[-1]


def _workspace(child) -> Path:
    return child.execution_root / WORKSPACE_DIR / "operator"


def test_the_next_run_finds_the_files_the_last_one_left_and_not_its_memory():
    registry = _Registry()
    first = registry.start()
    _workspace(first).mkdir(parents=True)
    (_workspace(first) / "seen.txt").write_text("price 10", encoding="utf-8")
    memory_file(_workspace(first)).write_text("[]", encoding="utf-8")
    first.finish()
    registry.root.wait_for_ended()

    second = registry.start()

    assert first.forgot is True
    assert (_workspace(second) / "seen.txt").read_text(encoding="utf-8") == "price 10"
    assert not memory_file(_workspace(second)).exists()
    assert not (scheduled_root() / WORKSPACE_DIR).exists()
    registry.root.close()


def test_a_run_is_given_its_workflow_s_permission_mode():
    registry = _Registry()
    child = registry.start()

    assert child.requests[0]["params"]["config"] == {"permissions": "auto"}
    registry.root.close()


def test_a_second_run_does_not_start_while_the_first_is_going():
    registry = _Registry()
    registry.start()

    assert not registry.root.run_scheduled(
        scheduled_message("digest", "Scheduled run"), "operator:input", {}, 3600.0)
    assert len(FakeProcess.instances) == 1
    registry.root.close()


def test_a_run_sends_nothing_through_the_relay():
    registry = _Registry()
    child = registry.start()
    child.emit({"type": "output", "output": {"text": "prices changed"}})
    child.finish()

    assert registry.relay.sent == []
    assert registry.outcomes == [("digest", scheduler_mod.OUTCOME_REPLIED, "")]


def test_a_run_whose_task_says_nothing_is_quiet_and_one_whose_task_failed_has_failed():
    registry = _Registry()
    registry.start().finish()
    registry.root.wait_for_ended()
    registry.start().finish(status="failed", detail="the model refused")

    assert [outcome for _, outcome, _ in registry.outcomes] == [
        scheduler_mod.OUTCOME_QUIET, scheduler_mod.OUTCOME_FAILED,
    ]


def test_a_run_ends_with_its_pass_and_is_listed_as_ended():
    registry = _Registry()
    registry.start().finish()

    jobs = registry.root.jobs()
    assert [(job["channel"], job["sender_label"], job["status"]) for job in jobs] == [
        ("schedule", "digest", "ended"),
    ]


def test_a_run_that_outlasts_its_limit_is_stopped():
    registry = _Registry()
    child = registry.start(limit_seconds=0.05)

    deadline = time.monotonic() + 5.0
    while not registry.outcomes and time.monotonic() < deadline:
        time.sleep(0.01)
    registry.root.wait_for_ended()

    assert [outcome for _, outcome, _ in registry.outcomes] == [scheduler_mod.OUTCOME_TIMED_OUT]
    assert child.closed


def test_stopping_the_workflow_ends_a_run_rather_than_freezing_it():
    registry = _Registry()
    child = registry.start()
    _workspace(child).mkdir(parents=True)

    registry.root.freeze_all()
    registry.root.wait_for_ended()

    assert [outcome for _, outcome, _ in registry.outcomes] == [scheduler_mod.OUTCOME_STOPPED]
    assert [job["status"] for job in registry.root.jobs()] == ["ended"]
    assert (scheduled_root() / WORKSPACE_DIR / "operator").is_dir()


def test_a_run_the_server_died_in_is_ended_and_its_workspaces_go_back():
    registry = _Registry()
    child = registry.start()
    _workspace(child).mkdir(parents=True)
    (_workspace(child) / "seen.txt").write_text("price 10", encoding="utf-8")

    # A new server finds the run's folder with the workspaces still in it.
    restarted = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(),
                                        process_factory=FakeProcess)
    restarted.restore()

    assert [job["status"] for job in restarted.jobs()] == ["ended"]
    assert (scheduled_root() / WORKSPACE_DIR / "operator" / "seen.txt").is_file()
    record = json.loads((child.execution_root / "conversation.json").read_text(encoding="utf-8"))
    assert record["status"] == "ended"
    registry.root.close()
