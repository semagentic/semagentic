"""A scheduled run in root's conversation registry.

Each run is a conversation of its own that runs one scheduled task's chain and
ends with its pass. Its tasks start with empty workspaces, and what carries
over is what the chain published. The child supervisor is a fake, so a pass
ends when a test says it did, and a test writes into the folders a task would
publish from.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from semagentic.constants import WORKSPACE_DIR
from semagentic.graph.layout import PUBLISHED_CURRENT
from semagentic.graph.spec import Edge, GraphSpec, NodeSpec
from semagentic.graph.workflow_config import write_workflow
from semagentic.root import scheduler as scheduler_mod
from semagentic.root.conversations import ConversationSupervisors, scheduled_message
from semagentic.supervisor.workspace import authored_graph_file, published_dir, publishing_dir

_DAILY = {"name": "digest", "repeat": "day", "at": "07:00", "timezone": "UTC"}


# What a task that publishes is granted.
_PUBLISHES = {"config": {"allowed_tools": ["Emit", "PublishFiles"]}}


def _node(name: str, **spec) -> NodeSpec:
    node = NodeSpec.from_dict(name, spec)
    node.prompt = name
    return node


def _workflow() -> GraphSpec:
    """Two chains and a conversation: research feeds summary and both publish; watch publishes nothing."""
    return GraphSpec(
        nodes={
            "operator": _node("operator", can_interact=True, uses_files_from=["summary"],
                              listens_to=["summary:finish_turn"]),
            "research": _node("research", schedules=[_DAILY], **_PUBLISHES),
            "summary": _node("summary", **_PUBLISHES),
            "watch": _node("watch", schedules=[{**_DAILY, "name": "watch"}]),
        },
        edges=(Edge("notes", "research", "summary"),),
    )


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

    def close(self, *, forget_history=True, rid=None):
        self.forgot = forget_history
        self.closed = True

    def emit(self, event):
        self.on_event({"type": "workflow_event", "event": {"rid": 1, "type": "event", "event": event}})

    def finish(self, *, status="ok", detail=""):
        self.emit({"type": "pass_complete", "result": {"nodes": [
            {"node": "research", "status": "ok", "detail": ""},
            {"node": "summary", "status": status, "detail": detail},
        ]}})


class FakeRelay:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)


class _Registry:
    def __init__(self):
        write_workflow(_workflow(), authored_graph_file())
        FakeProcess.instances = []
        self.relay = FakeRelay()
        self.outcomes = []
        self.root = ConversationSupervisors(
            service=lambda _method, _params: {}, relay=self.relay, process_factory=FakeProcess,
            on_scheduled_outcome=lambda *outcome: self.outcomes.append(outcome),
        )

    def start(self, limit_seconds=3600.0, task="research") -> FakeProcess:
        assert self.run(task, limit_seconds)
        return FakeProcess.instances[-1]

    def run(self, task="research", limit_seconds=3600.0) -> bool:
        return self.root.run_scheduled(
            scheduled_message("digest", "Scheduled run"), task, {"permissions": "auto"}, limit_seconds)

    def finish(self, child, **result) -> None:
        """End ``child``'s pass, and wait for what it wrote to be published or dropped."""
        child.finish(**result)
        self.root.wait_for_ended()


def _workspace(child) -> Path:
    return child.execution_root / WORKSPACE_DIR / "research"


def _staging(child, task: str) -> Path:
    """Where ``task`` writes what it publishes in ``child``'s run."""
    return publishing_dir(task, child.execution_root)


def _published(task: str) -> Path:
    return published_dir(task) / PUBLISHED_CURRENT


def test_a_run_s_pass_runs_its_chain_starting_with_the_schedule_s_text():
    registry = _Registry()
    child = registry.start()

    params = child.requests[0]["params"]
    assert (params["inputs"], params["chain"], params["opening"]) == ({}, "research", "Scheduled run")
    assert params["config"] == {"permissions": "auto"}
    registry.root.close()


def test_the_next_run_starts_in_a_folder_of_its_own_with_nothing_the_last_one_left():
    registry = _Registry()
    first = registry.start()
    _workspace(first).mkdir(parents=True)
    (_workspace(first) / "seen.txt").write_text("price 10", encoding="utf-8")
    registry.finish(first)

    second = registry.start()

    assert second.execution_root != first.execution_root
    assert not (_workspace(second) / "seen.txt").exists()
    assert (_workspace(first) / "seen.txt").is_file()
    registry.root.close()


def test_a_run_that_succeeds_publishes_what_every_task_in_its_chain_wrote():
    registry = _Registry()
    child = registry.start()
    (_staging(child, "research") / "notes.md").write_text("rates rose", encoding="utf-8")
    (_staging(child, "summary") / "brief.md").write_text("rates up", encoding="utf-8")

    registry.finish(child)

    assert registry.outcomes == [("digest", scheduler_mod.OUTCOME_PUBLISHED, "")]
    assert (_published("research") / "notes.md").read_text(encoding="utf-8") == "rates rose"
    assert (_published("summary") / "brief.md").read_text(encoding="utf-8") == "rates up"
    assert not _staging(child, "research").exists()
    assert child.closed


def test_a_run_that_succeeds_without_changing_what_was_published_is_unchanged():
    registry = _Registry()
    first = registry.start()
    registry.finish(first)
    second = registry.start()
    (_staging(second, "research") / "notes.md").write_text("rates rose", encoding="utf-8")
    registry.finish(second)
    third = registry.start()
    registry.finish(third)

    assert [outcome for _, outcome, _ in registry.outcomes] == [
        scheduler_mod.OUTCOME_UNCHANGED, scheduler_mod.OUTCOME_PUBLISHED, scheduler_mod.OUTCOME_UNCHANGED,
    ]


def test_a_run_starts_from_what_its_chain_last_published():
    registry = _Registry()
    first = registry.start()
    (_staging(first, "research") / "notes.md").write_text("rates rose", encoding="utf-8")
    registry.finish(first)

    second = registry.start()

    assert (_staging(second, "research") / "notes.md").read_text(encoding="utf-8") == "rates rose"
    registry.root.close()


def test_a_run_with_a_failed_task_publishes_nothing_and_keeps_the_last_version():
    registry = _Registry()
    first = registry.start()
    (_staging(first, "research") / "notes.md").write_text("rates rose", encoding="utf-8")
    registry.finish(first)
    second = registry.start()
    (_staging(second, "research") / "notes.md").write_text("rates fell", encoding="utf-8")

    registry.finish(second, status="failed", detail="the model refused")

    assert [outcome for _, outcome, _ in registry.outcomes] == [
        scheduler_mod.OUTCOME_PUBLISHED, scheduler_mod.OUTCOME_FAILED,
    ]
    assert (_published("research") / "notes.md").read_text(encoding="utf-8") == "rates rose"
    assert not _published("summary").joinpath("brief.md").exists()
    assert not _staging(second, "research").exists()


def test_the_next_run_of_a_chain_may_start_once_the_last_one_is_published():
    registry = _Registry()
    registry.finish(registry.start())

    registry.start()

    assert len(FakeProcess.instances) == 2
    registry.root.close()


def test_a_second_run_of_a_chain_does_not_start_while_the_first_is_going():
    registry = _Registry()
    registry.start()

    assert not registry.run()
    assert len(FakeProcess.instances) == 1
    registry.root.close()


def test_runs_of_two_chains_may_go_at_once():
    registry = _Registry()
    registry.start()

    assert registry.run("watch")
    assert len(FakeProcess.instances) == 2
    registry.root.close()


def test_a_run_ends_with_its_pass_and_is_listed_as_ended():
    registry = _Registry()
    registry.finish(registry.start())

    jobs = registry.root.jobs()
    assert [(job["channel"], job["sender_label"], job["status"]) for job in jobs] == [
        ("schedule", "digest", "ended"),
    ]


def test_a_run_that_outlasts_its_limit_is_stopped_and_publishes_nothing():
    registry = _Registry()
    child = registry.start(limit_seconds=0.05)
    (_staging(child, "research") / "notes.md").write_text("half done", encoding="utf-8")

    deadline = time.monotonic() + 5.0
    while not registry.outcomes and time.monotonic() < deadline:
        time.sleep(0.01)
    registry.root.wait_for_ended()

    assert [outcome for _, outcome, _ in registry.outcomes] == [scheduler_mod.OUTCOME_TIMED_OUT]
    assert child.closed
    assert not _published("research").exists()


def test_stopping_the_workflow_ends_a_run_rather_than_freezing_it():
    registry = _Registry()
    child = registry.start()

    registry.root.freeze_all()
    registry.root.wait_for_ended()

    assert [outcome for _, outcome, _ in registry.outcomes] == [scheduler_mod.OUTCOME_STOPPED]
    assert [job["status"] for job in registry.root.jobs()] == ["ended"]
    assert child.closed


def test_a_run_the_server_died_in_is_ended():
    registry = _Registry()
    child = registry.start()

    # A new server finds the run's folder.
    restarted = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(),
                                        process_factory=FakeProcess)
    restarted.restore()

    assert [job["status"] for job in restarted.jobs()] == ["ended"]
    record = json.loads((child.execution_root / "conversation.json").read_text(encoding="utf-8"))
    assert record["status"] == "ended"
    registry.root.close()
