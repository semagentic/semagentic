"""Root creates an isolated child supervisor for every channel conversation."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic import conversation_log  # noqa: E402
from semagentic.graph.spec import GraphSpec, NodeSpec  # noqa: E402
from semagentic.logger import NO_LOG_FLAG  # noqa: E402
from semagentic.graph.workflow_settings import WorkflowSettings  # noqa: E402
from semagentic.graph.workflow_config import write_workflow  # noqa: E402
from semagentic.relay.message import InboundMessage, OutboundMessage  # noqa: E402
from semagentic.root import conversations as conversations_mod  # noqa: E402
from semagentic.root.conversations import ConversationSupervisors  # noqa: E402
from semagentic.root.supervisor_process import SupervisorProcess  # noqa: E402
from semagentic.runtime.errors import EigenError  # noqa: E402
from semagentic.supervisor.workspace import authored_graph_file  # noqa: E402


class FakeProcess:
    instances = []

    def __init__(self, execution_root, *, audit_log_path, log_path, service, on_event):
        self.execution_root = Path(execution_root)
        self.audit_log_path = Path(audit_log_path) if audit_log_path is not None else None
        self.log_path = log_path
        self.service = service
        self.on_event = on_event
        self.requests = []
        self.started = False
        self.closed = False
        self.forgot = None
        FakeProcess.instances.append(self)

    def start(self):
        self.started = True

    def is_running(self):
        return self.started and not self.closed

    def run_graph(self, request):
        self.requests.append(request)
        return True

    def close(self, *, forget_memory=True):
        self.forgot = forget_memory
        self.closed = True


class FakeRelay:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)


def _message(conversation, text="hello"):
    return InboundMessage("telegram", conversation, "sender", "mid-" + conversation, text, "@tenant", "reply")


def test_root_isolates_conversations_in_separate_execution_roots():
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    relay = FakeRelay()
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=relay, process_factory=FakeProcess)

    root.submit(_message("one", "first"), "operator:input")
    root.submit(_message("two", "second"), "operator:input")
    root.submit(_message("one", "again"), "operator:input")

    assert len(FakeProcess.instances) == 2
    first, second = FakeProcess.instances
    assert first.execution_root != second.execution_root
    assert len(first.execution_root.name) == 12
    assert (first.execution_root / "workflow.yaml").read_text(encoding="utf-8") == authored_graph_file().read_text(encoding="utf-8")
    assert (second.execution_root / "workflow.yaml").is_file()
    assert [request["params"]["inputs"] for request in first.requests] == [{"operator:input": ["first"]}]
    assert [request["params"]["inputs"] for request in second.requests] == [{"operator:input": ["second"]}]
    assert first.audit_log_path is None
    assert second.audit_log_path is None
    assert all("rid" not in request for request in first.requests + second.requests)


def test_root_routes_child_output_only_to_its_conversation():
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    relay = FakeRelay()
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=relay, process_factory=FakeProcess)
    root.submit(_message("one"), "operator:input")
    child = FakeProcess.instances[0]

    child.on_event({"type": "workflow_event", "event": {
        "rid": -1, "type": "event", "event": {"type": "output", "output": {"text": "answer"}},
    }})

    assert relay.sent == [
        OutboundMessage("telegram", "one", "Working on your request.", reply_to="reply"),
        OutboundMessage("telegram", "one", "answer", reply_to="reply"),
    ]


def test_root_serializes_messages_for_one_conversation():
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    relay = FakeRelay()
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=relay, process_factory=FakeProcess)

    root.submit(_message("one", "first"), "operator:input")
    root.submit(_message("one", "second"), "operator:input")
    child = FakeProcess.instances[0]

    assert [request["params"]["inputs"] for request in child.requests] == [{"operator:input": ["first"]}]
    assert [message.text for message in relay.sent] == ["Working on your request.", "Your message is queued."]
    child.on_event({"type": "workflow_event", "event": {
        "rid": -1, "type": "event", "event": {"type": "pass_complete"},
    }})

    assert [request["params"]["inputs"] for request in child.requests] == [
        {"operator:input": ["first"]}, {"operator:input": ["second"]},
    ]
    assert [message.text for message in relay.sent] == [
        "Working on your request.", "Your message is queued.",
        "This request finished without a reply. Please try again.", "Working on your request.",
    ]
    # Root sends no rid at all: the child mints one per pass, because a pass id
    # only has to be unique within its conversation.
    assert all("rid" not in request for request in child.requests)


def test_channel_pass_with_output_does_not_send_no_reply_notice():
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    relay = FakeRelay()
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=relay, process_factory=FakeProcess)
    root.submit(_message("one"), "operator:input")
    child = FakeProcess.instances[0]
    child.on_event({"type": "workflow_event", "event": {"type": "event", "event": {"type": "output", "output": {"text": "answer"}}}})
    child.on_event({"type": "workflow_event", "event": {"type": "event", "event": {"type": "pass_complete"}}})

    assert [message.text for message in relay.sent] == ["Working on your request.", "answer"]


def test_stopping_the_workflow_freezes_every_conversation():
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess)
    root.submit(_message("one", "first"), "operator:input")
    root.submit(_message("one", "second"), "operator:input")
    root.submit(InboundMessage("browser", "job", "operator", "browser-1", "hello"), "operator:input")
    telegram_child, browser_child = FakeProcess.instances

    root.freeze_all()
    root.wait_for_ended()

    assert telegram_child.closed is True
    assert telegram_child.forgot is False
    assert len(telegram_child.requests) == 1
    assert browser_child.closed is True
    assert browser_child.forgot is False
    assert [job["status"] for job in root.jobs()] == ["frozen", "frozen"]
    assert root.active_count() == 0


def _browser_message(job_id, text="hello"):
    return InboundMessage("browser", job_id, "operator", "browser-1", text, "operator")


def _job_root(updates=None):
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    return ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess,
                                   on_job_event=updates.append if updates is not None else None)


def test_a_browser_job_is_recorded_like_a_channel_job():
    updates = []
    root = _job_root(updates)

    root.submit(_browser_message("job-1"), "operator:input")
    child = FakeProcess.instances[0]
    child.on_event({"type": "workflow_event", "event": {
        "rid": 1, "type": "event", "event": {"type": "agent_started", "node": "operator"},
    }})
    child.on_event({"type": "workflow_event", "event": {
        "rid": 1, "type": "event", "event": {"type": "pass_complete", "result": {"status": "ok"}},
    }})

    job = root.jobs()[0]
    assert job["job_id"] == "job-1"
    assert job["channel"] == "browser"
    assert job["status"] == "waiting_for_input"
    assert [event["type"] for event in job["events"]] == ["workflow_prompt", "agent_started", "pass_complete"]
    assert [update["job_id"] for update in updates] == ["job-1"] * 3
    assert root.relay.sent == []
    root.close()


def test_channel_job_snapshot_tracks_live_pass_and_is_kept_when_its_conversation_ends():
    updates = []
    root = _job_root(updates)

    root.submit(_message("one", "hello"), "operator:input")
    child = FakeProcess.instances[0]
    job = root.jobs()[0]
    assert job["job_id"] == "telegram:" + child.execution_root.name
    assert job["events"][0]["type"] == "workflow_prompt"
    child.on_event({"type": "workflow_event", "event": {
        "rid": 1, "type": "event", "event": {"type": "agent_started", "node": "operator"},
    }})
    child.on_event({"type": "workflow_event", "event": {
        "rid": 1, "type": "event", "event": {"type": "pass_complete"},
    }})
    assert root.jobs()[0]["status"] == "waiting_for_input"
    assert [event["type"] for event in root.jobs()[0]["events"]] == [
        "workflow_prompt", "channel_notice", "agent_started", "pass_complete", "channel_notice",
    ]
    assert [event["seq"] for event in updates] == [1, 2, 3, 4, 5]

    root.end("telegram", "one")
    root.wait_for_ended()
    [ended] = root.jobs()
    assert ended["job_id"] == job["job_id"]
    assert ended["status"] == "ended"
    assert ended["ended"] is not None
    assert len(ended["events"]) == 5
    assert updates[-1]["status"] == "ended"
    assert updates[-1]["seq"] == 6


def _pass_complete(child):
    child.on_event({"type": "workflow_event", "event": {
        "rid": 1, "type": "event", "event": {"type": "pass_complete"},
    }})


def _idle_root(monkeypatch, updates=None, minutes=1):
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)},
                             settings=WorkflowSettings(idle_timeout_minutes=minutes)), authored_graph_file())
    FakeProcess.instances = []
    monkeypatch.setattr(conversations_mod, "SECONDS_PER_MINUTE", 0.05)
    return ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(),
                                   process_factory=FakeProcess, on_job_event=updates.append if updates is not None else None)


def _wait_until(condition, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


def test_a_channel_conversation_waiting_on_its_user_freezes_after_the_cutoff(monkeypatch):
    updates = []
    root = _idle_root(monkeypatch, updates)

    root.submit(_message("one"), "operator:input")
    child = FakeProcess.instances[0]
    memory = child.execution_root / "mount" / "operator" / "memory.json"
    memory.parent.mkdir(parents=True)
    memory.write_text("[]\n", encoding="utf-8")
    _pass_complete(child)

    assert _wait_until(lambda: root.active_count() == 0)
    root.wait_for_ended()
    assert child.closed
    # Told to keep what its nodes remember, and its folder is kept with it.
    assert child.forgot is False
    assert memory.is_file()
    assert [job["status"] for job in root.jobs()] == ["frozen"]
    assert updates[-1]["status"] == "frozen"
    record = json.loads((child.execution_root / conversations_mod.CONVERSATION_FILE).read_text(encoding="utf-8"))
    assert (record["channel"], record["conversation"], record["prompt"]) == ("telegram", "one", "hello")


def test_a_channel_conversation_that_resumes_after_the_cutoff_carries_on(monkeypatch):
    root = _idle_root(monkeypatch)

    root.submit(_message("one", "first"), "operator:input")
    first = FakeProcess.instances[0]
    _pass_complete(first)
    assert _wait_until(lambda: root.active_count() == 0)
    root.submit(_message("one", "so, what do you think?"), "operator:input")

    (job,) = root.jobs()
    second = FakeProcess.instances[1]
    assert second is not first
    assert second.execution_root == first.execution_root
    assert job["job_id"] == "telegram:" + first.execution_root.name
    assert job["status"] == "running"
    assert job["prompt"] == "first"
    assert [e["text"] for e in job["events"] if e["type"] == "workflow_prompt"] == [
        "first", "so, what do you think?",
    ]
    root.close()


def test_a_thawed_conversation_runs_the_workflow_as_authored_now(monkeypatch):
    root = _idle_root(monkeypatch)
    root.submit(_message("one"), "operator:input")
    first = FakeProcess.instances[0]
    for name in ("operator", "departed"):
        (first.execution_root / "mount" / name).mkdir(parents=True)
        (first.execution_root / "mount" / name / "memory.json").write_text("[]\n", encoding="utf-8")
    _pass_complete(first)
    assert _wait_until(lambda: root.active_count() == 0)

    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="changed", can_interact=True)},
                             settings=WorkflowSettings(idle_timeout_minutes=1)), authored_graph_file())
    root.submit(_message("one", "again"), "operator:input")

    folder = FakeProcess.instances[1].execution_root
    assert (folder / "workflow.yaml").read_text(encoding="utf-8") == authored_graph_file().read_text(encoding="utf-8")
    assert (folder / "mount" / "operator" / "memory.json").is_file()
    assert not (folder / "mount" / "departed").exists()
    root.close()


def test_a_frozen_conversation_outlives_the_registry_that_froze_it(monkeypatch):
    root = _idle_root(monkeypatch)
    root.submit(_message("one", "first"), "operator:input")
    first = FakeProcess.instances[0]
    _pass_complete(first)
    root.close()
    (frozen,) = root.jobs()
    assert frozen["status"] == "frozen"

    restored = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(),
                                       process_factory=FakeProcess)
    restored.restore()
    (job,) = restored.jobs()
    assert job["job_id"] == frozen["job_id"]
    assert job["status"] == "frozen"
    assert job["prompt"] == "first"
    assert [event["type"] for event in job["events"]] == [event["type"] for event in frozen["events"]]

    restored.submit(_message("one", "again"), "operator:input")
    assert FakeProcess.instances[-1].execution_root == first.execution_root
    assert [job["job_id"] for job in restored.jobs()] == [frozen["job_id"]]
    restored.close()


def test_a_folder_without_a_record_is_not_taken_up():
    audit_kept = conversations_mod.conversations_root() / "0123456789ab"
    audit_kept.mkdir(parents=True)
    (audit_kept / conversations_mod.CONVERSATION_FILE).write_text('{"channel": "browser"}', encoding="utf-8")
    (conversations_mod.conversations_root() / "fedcba987654").mkdir()

    root = _job_root()
    root.restore()

    assert root.jobs() == []


def _saved_root(monkeypatch, updates=None, limit=1):
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)},
                             settings=WorkflowSettings(max_saved_conversations=limit)), authored_graph_file())
    FakeProcess.instances = []
    return ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess,
                                   on_job_event=updates.append if updates is not None else None)


def test_frozen_conversations_past_the_limit_lose_their_folder(monkeypatch):
    updates = []
    root = _saved_root(monkeypatch, updates)
    root.submit(_message("old"), "operator:input")
    root.submit(_message("new"), "operator:input")
    old, new = FakeProcess.instances

    root.freeze_all()
    root.wait_for_ended()

    (kept,) = root.jobs()
    assert kept["job_id"] == "telegram:" + new.execution_root.name
    assert not old.execution_root.exists()
    assert new.execution_root.is_dir()
    assert any(update["job_id"] == "telegram:" + old.execution_root.name and update.get("removed")
               for update in updates)

    root.submit(_message("old", "back again"), "operator:input")
    assert FakeProcess.instances[-1].execution_root not in (old.execution_root, new.execution_root)
    root.close()


def test_an_audited_conversation_past_the_limit_is_kept_but_not_taken_up(monkeypatch):
    from semagentic import system_settings as settings_mod

    monkeypatch.setattr(settings_mod, "_settings", settings_mod.SystemSettings(audit_mode=True))
    root = _saved_root(monkeypatch)
    root.submit(_message("old"), "operator:input")
    root.submit(_message("new"), "operator:input")
    old, new = FakeProcess.instances

    root.freeze_all()
    root.wait_for_ended()

    assert old.execution_root.is_dir()
    assert not (old.execution_root / conversations_mod.CONVERSATION_FILE).exists()
    restored = _saved_root(monkeypatch, limit=5)
    restored.restore()
    assert [job["job_id"] for job in restored.jobs()] == ["telegram:" + new.execution_root.name]


def test_dropping_saved_conversations_leaves_running_ones(monkeypatch):
    root = _job_root()
    root.submit(_message("frozen"), "operator:input")
    root.submit(_browser_message("ended"), "operator:input")
    root.submit(_message("running"), "operator:input")
    root._freeze(("telegram", "frozen"))
    root.end("browser", "ended")
    root.wait_for_ended()

    root.drop_saved()

    assert [job["status"] for job in root.jobs()] == ["running"]
    root.close()


def test_a_browser_conversation_frozen_by_a_stop_carries_on_from_the_page():
    root = _job_root()
    root.submit(_browser_message("job-1", "first"), "operator:input")
    first = FakeProcess.instances[0]
    _pass_complete(first)
    root.close()

    restored = _job_root()
    restored.restore()
    (job,) = restored.jobs()
    assert (job["job_id"], job["status"]) == ("job-1", "frozen")

    restored.submit(_browser_message("job-1", "again"), "operator:input")
    assert FakeProcess.instances[-1].execution_root == first.execution_root
    assert [job["status"] for job in restored.jobs()] == ["running"]
    restored.close()


def test_an_ended_browser_conversation_is_kept_whole_and_takes_no_more_messages():
    root = _job_root()
    root.submit(_browser_message("job-1"), "operator:input")
    child = FakeProcess.instances[0]
    (child.execution_root / "mount" / "operator").mkdir(parents=True)
    (child.execution_root / "mount" / "operator" / "picture.png").write_bytes(b"png")

    root.end("browser", "job-1")
    root.wait_for_ended()

    assert child.forgot is False
    assert (child.execution_root / "mount" / "operator" / "picture.png").is_file()
    restored = _job_root()
    restored.restore()
    (job,) = restored.jobs()
    assert (job["job_id"], job["status"]) == ("job-1", "ended")
    assert job["ended"] is not None
    try:
        restored.submit(_browser_message("job-1", "again"), "operator:input")
    except EigenError:
        pass
    else:
        raise AssertionError("an ended conversation took a message")


def test_ending_a_frozen_browser_conversation_marks_it_ended():
    root = _job_root()
    root.submit(_browser_message("job-1"), "operator:input")
    root._freeze(("browser", "job-1"))
    root.wait_for_ended()

    root.end("browser", "job-1")

    (job,) = root.jobs()
    assert job["status"] == "ended"
    record = json.loads((FakeProcess.instances[0].execution_root / conversations_mod.CONVERSATION_FILE)
                        .read_text(encoding="utf-8"))
    assert record["status"] == "ended"


def test_a_job_is_listed_by_the_message_that_started_it():
    """A later message is a turn within the job, not a new subject for it."""
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess)

    root.submit(_message("one", "what do you think about Drew Lock?"), "operator:input")
    _pass_complete(FakeProcess.instances[0])
    root.submit(_message("one", "I think so too."), "operator:input")

    (job,) = root.jobs()
    assert job["prompt"] == "what do you think about Drew Lock?"
    assert [e["text"] for e in job["events"] if e["type"] == "workflow_prompt"] == [
        "what do you think about Drew Lock?", "I think so too.",
    ]
    root.close()


def test_the_cutoff_is_the_idle_timeout_of_the_workflow_the_job_runs(monkeypatch):
    root = _idle_root(monkeypatch, minutes=3)
    root.submit(_message("one"), "operator:input")
    # Edited after the job began. The job runs the snapshot it started with,
    # and so does its cutoff.
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)},
                             settings=WorkflowSettings(idle_timeout_minutes=9)), authored_graph_file())
    _pass_complete(FakeProcess.instances[0])

    assert root._idle_timers[("telegram", "one")].interval == 3 * 0.05
    root.close()


def test_a_running_pass_is_never_cut_off(monkeypatch):
    root = _idle_root(monkeypatch)

    root.submit(_message("one"), "operator:input")
    time.sleep(0.2)

    assert root.active_count() == 1
    root.close()


def test_a_new_message_stops_the_cutoff(monkeypatch):
    root = _idle_root(monkeypatch)

    root.submit(_message("one"), "operator:input")
    child = FakeProcess.instances[0]
    _pass_complete(child)
    root.submit(_message("one", "again"), "operator:input")
    time.sleep(0.2)

    assert root.active_count() == 1
    assert FakeProcess.instances == [child]
    assert len(child.requests) == 2
    root.close()


def test_a_browser_conversation_freezes_after_the_cutoff_too(monkeypatch):
    root = _idle_root(monkeypatch)

    message = InboundMessage("browser", "job-1", "operator", "browser-1", "hello", "operator")
    root.submit(message, "operator:input")
    child = FakeProcess.instances[0]
    _pass_complete(child)

    assert _wait_until(lambda: root.active_count() == 0)
    root.wait_for_ended()
    assert child.forgot is False
    assert [job["status"] for job in root.jobs()] == ["frozen"]
    root.submit(InboundMessage("browser", "job-1", "operator", "browser-2", "again", "operator"), "operator:input")
    assert FakeProcess.instances[-1].execution_root == child.execution_root
    root.close()


def test_root_does_not_record_the_childs_duplicate_prompt():
    root = _job_root()

    root.submit(_browser_message("job-1"), "operator:input")
    FakeProcess.instances[0].on_event({"type": "workflow_event", "event": {
        "rid": 1, "type": "event", "event": {"type": "workflow_prompt", "text": "hello"},
    }})

    assert [event["type"] for event in root.jobs()[0]["events"]] == ["workflow_prompt"]
    root.close()


def test_an_ended_browser_job_cannot_be_run_again():
    root = _job_root()
    root.submit(_browser_message("job-1"), "operator:input")
    root.end("browser", "job-1")

    try:
        root.submit(_browser_message("job-1", "again"), "operator:input")
    except EigenError as e:
        assert "ended" in str(e)
    else:
        raise AssertionError("an ended job was run again")
    assert len(FakeProcess.instances) == 1
    assert [job["status"] for job in root.jobs()] == ["ended"]
    root.close()


def test_a_browser_pass_that_cannot_start_says_so_in_its_transcript(monkeypatch):
    root = _job_root()
    monkeypatch.setattr(FakeProcess, "run_graph", lambda self, request: False)
    root.submit(_browser_message("job-1"), "operator:input")

    job = root.jobs()[0]
    assert job["status"] == "waiting_for_input"
    assert job["events"][-1]["type"] == "channel_notice"
    assert root.relay.sent == []
    root.close()


def test_ended_jobs_are_kept_up_to_the_saved_conversations_limit(monkeypatch):
    updates = []
    root = _saved_root(monkeypatch, updates, limit=2)
    for name in ("job-1", "job-2", "job-3"):
        root.submit(_browser_message(name), "operator:input")
    root.submit(_message("open"), "operator:input")
    # Ended out of the order they began in: the limit keeps the ones that
    # ended last.
    for name in ("job-2", "job-1", "job-3"):
        root.end("browser", name)

    assert [(job["job_id"], job["status"]) for job in root.jobs()] == [
        ("job-1", "ended"), ("job-3", "ended"), ("telegram:" + FakeProcess.instances[3].execution_root.name, "running"),
    ]
    assert any(update["job_id"] == "job-2" and update.get("removed") for update in updates)
    root.close()


def test_a_conversation_past_the_limit_is_deleted_without_an_audit_log(monkeypatch):
    root = _saved_root(monkeypatch)
    root.submit(_browser_message("old"), "operator:input")
    old = FakeProcess.instances[0]
    (old.execution_root / "mount" / "operator").mkdir(parents=True)
    assert old.audit_log_path is None
    root.end("browser", "old")
    root.wait_for_ended()
    assert old.execution_root.is_dir()

    root.submit(_browser_message("new"), "operator:input")
    root.end("browser", "new")
    # The deletion runs behind the caller, so an assertion about the folder
    # being gone has to wait for it the way shutdown does.
    root.wait_for_ended()

    assert old.closed is True
    assert not old.execution_root.exists()


def test_retained_conversation_runs_keep_the_execution_root(monkeypatch):
    from semagentic import system_settings as settings_mod

    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    monkeypatch.setattr(
        settings_mod,
        "_settings",
        settings_mod.SystemSettings(audit_mode=True),
    )
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess)
    root.submit(_message("one"), "operator:input")
    child = FakeProcess.instances[0]
    assert child.audit_log_path is not None
    child.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
    child.audit_log_path.write_text("audit\n", encoding="utf-8")

    root.end("telegram", "one")
    root.wait_for_ended()

    assert child.closed is True
    assert child.execution_root.is_dir()
    assert child.audit_log_path.read_text(encoding="utf-8") == "audit\n"


def test_deleting_an_audited_conversation_after_disabling_audit_removes_its_log(monkeypatch):
    from semagentic import system_settings as settings_mod

    monkeypatch.setattr(settings_mod, "_settings", settings_mod.SystemSettings(audit_mode=True))
    root = _saved_root(monkeypatch)
    root.submit(_browser_message("old"), "operator:input")
    child = FakeProcess.instances[0]
    assert child.audit_log_path is not None
    child.audit_log_path.parent.mkdir(parents=True, exist_ok=True)
    child.audit_log_path.write_text("audit\n", encoding="utf-8")
    root.end("browser", "old")

    monkeypatch.setattr(settings_mod, "_settings", settings_mod.SystemSettings(audit_mode=False))
    root.submit(_browser_message("new"), "operator:input")
    root.end("browser", "new")
    root.wait_for_ended()

    assert not child.execution_root.exists()
    assert not child.audit_log_path.exists()


def test_root_files_gateway_entries_under_the_conversation_that_tagged_them(tmp_path):
    """The routing that replaces a globally unique rid.

    One gateway serves every conversation, so its entries arrive at root with
    only the tag the worker stamped to say whose they are. Both conversations
    here use the same rid on purpose: a rid identifies a pass inside its own
    conversation, and two running at once legitimately share one.
    """
    first, second = tmp_path / "aaa_log.jsonl", tmp_path / "bbb_log.jsonl"
    conversation_log.register("aaa", first)
    conversation_log.register("bbb", second)
    try:
        for tag in ("aaa", "bbb"):
            conversation_log.write_conversation_entry({
                "time": "2026-01-01T00:00:00.000000",
                "status": "send",
                "from": "gate",
                "to": "agent",
                "tag": tag,
                "message": {"rid": 1, "method": "invoke"},
            })
    finally:
        conversation_log.forget("aaa")
        conversation_log.forget("bbb")

    assert '"tag": "aaa"' in first.read_text(encoding="utf-8")
    assert '"tag": "bbb"' in second.read_text(encoding="utf-8")
    assert len(second.read_text(encoding="utf-8").splitlines()) == 1


def test_gateway_entries_for_unaudited_conversations_are_not_written(monkeypatch, tmp_path):
    fallback = []
    monkeypatch.setattr(conversation_log, "write_entry", fallback.append)
    conversation_log.register("unaudited", None)
    try:
        conversation_log.write_conversation_entry({
            "time": "2026-01-01T00:00:00.000000",
            "status": "send", "from": "gate", "to": "agent",
            "tag": "unaudited", "message": {"rid": 1},
        })
    finally:
        conversation_log.forget("unaudited")

    assert fallback == []
    assert list(tmp_path.iterdir()) == []


def test_only_a_conversation_without_an_audit_log_is_unaudited(tmp_path):
    conversation_log.register("kept", tmp_path / "kept_log.jsonl")
    conversation_log.register("dropped", None)
    try:
        assert conversation_log.audited("kept")
        assert not conversation_log.audited("dropped")
        # Root's own work, and a conversation already ended.
        assert conversation_log.audited("")
        assert conversation_log.audited("gone")
    finally:
        conversation_log.forget("kept")
        conversation_log.forget("dropped")


def test_a_child_supervisor_without_an_audit_log_is_told_to_log_nothing(tmp_path):
    def command(audit_log_path):
        return SupervisorProcess(
            str(tmp_path / "run"),
            audit_log_path=audit_log_path,
            log_path="logs",
            service=lambda _method, _params: {},
            on_event=lambda _frame: None,
        ).command

    assert command(None)[-1] == NO_LOG_FLAG
    assert NO_LOG_FLAG not in command(str(tmp_path / "run_log.jsonl"))


def test_child_supervisor_writes_audit_entries_only_when_enabled(tmp_path):
    script = (
        "import json, sys\n"
        "for raw in sys.stdin:\n"
        "    frame = json.loads(raw)\n"
        "    sys.stderr.write(json.dumps({'status': 'send', 'from': 'super', "
        "'to': 'root', 'message': frame}) + '\\n')\n"
        "    sys.stderr.flush()\n"
        "    sys.stdout.write(json.dumps({'type': 'ready'}) + '\\n')\n"
        "    sys.stdout.flush()\n"
        "    if frame['type'] == 'stop': break\n"
    )
    for enabled in (False, True):
        path = tmp_path / f"{enabled}_log.jsonl"
        ready = threading.Event()
        child = SupervisorProcess(
            str(tmp_path / str(enabled)),
            audit_log_path=str(path) if enabled else None,
            log_path="logs",
            service=lambda _method, _params: {},
            on_event=lambda _frame: ready.set(),
            command=[sys.executable, "-c", script],
        )
        child.start()
        try:
            assert ready.wait(timeout=5)
            if not enabled:
                assert not path.exists()
        finally:
            child.close()
        assert path.exists() is enabled
        if enabled:
            assert '"from": "super"' in path.read_text(encoding="utf-8")
            assert '"from": "root"' in path.read_text(encoding="utf-8")


def test_a_stopping_child_has_its_teardown_requests_answered(tmp_path):
    """The child's teardown asks root for things, and root answers before it lets go.

    Ending a session revokes its gateway grant and releases its proxy network,
    both of which are root's to do. A stop that stopped carrying root's answers,
    or a child that stopped reading them, would leave the child waiting until it
    is killed, and the session network behind it.

    The child here is the real supervisor loop with its dispatcher replaced by
    one whose teardown makes exactly those two requests.
    """
    script = (
        "import sys, types\n"
        "import semagentic.supervisor.server as server\n"
        "class Dispatcher:\n"
        "    def __init__(self, session): self.session = session\n"
        "    def add_workflow_sink(self, sink): pass\n"
        "    def start(self): pass\n"
        "    def finish(self, forget=True):\n"
        "        self.session.gateway.end_session('s1', 1)\n"
        "        self.session.proxy.release_network('s1')\n"
        "server.Dispatcher = Dispatcher\n"
        "server.build_backend = lambda name: None\n"
        "server.Session = lambda backend, gateway, backend_factory, proxy: "
        "types.SimpleNamespace(gateway=gateway, proxy=proxy)\n"
        "from semagentic.logger import NO_LOG_FLAG\n"
        "server.child_output([NO_LOG_FLAG])\n"
        "raise SystemExit(server.main())\n"
    )
    calls = []
    events = []
    ready = threading.Event()

    def on_event(frame):
        events.append(frame.get("type"))
        if frame.get("type") == "ready":
            ready.set()

    child = SupervisorProcess(
        str(tmp_path / "run"),
        audit_log_path=None,
        log_path="logs",
        service=lambda method, _params: calls.append(method) or {},
        on_event=on_event,
        command=[sys.executable, "-c", script],
    )
    child.start()
    proc = child._proc
    assert ready.wait(timeout=10)
    started = time.monotonic()
    child.close()

    assert calls == ["end_gateway_session", "release_proxy_network"]
    assert events[-1] == "stopped"
    # It exited on its own when root closed its input, rather than being
    # terminated at the stop timeout.
    assert proc.returncode == 0
    assert time.monotonic() - started < 10


def test_a_child_that_does_not_stop_is_terminated(monkeypatch, tmp_path):
    from semagentic.root import supervisor_process

    monkeypatch.setattr(supervisor_process, "_STOP_TIMEOUT", 0.5)
    script = "import time\nwhile True: time.sleep(1)\n"
    child = SupervisorProcess(
        str(tmp_path / "run"),
        audit_log_path=None,
        log_path="logs",
        service=lambda _method, _params: {},
        on_event=lambda _frame: None,
        command=[sys.executable, "-c", script],
    )
    child.start()
    proc = child._proc
    child.close()
    assert proc.wait(timeout=5) != 0


def test_root_keeps_an_entry_it_cannot_place_rather_than_dropping_it(monkeypatch):
    """An entry with no live conversation goes to root's own log.

    It arrives untagged when root called the gateway on its own behalf, and
    tagged-but-unknown when the drain is still finishing after a conversation
    ended. Late in root's log is recoverable; silently discarded is not.
    """
    kept = []
    monkeypatch.setattr(conversation_log, "write_entry", kept.append)

    conversation_log.write_conversation_entry({
        "time": "2026-01-01T00:00:00.000000",
        "status": "send", "from": "super", "to": "gate",
        "message": {"method": "shutdown"},
    })
    conversation_log.write_conversation_entry({
        "time": "2026-01-01T00:00:01.000000",
        "status": "send", "from": "gate", "to": "agent",
        "tag": "ended-already",
        "message": {"rid": 1},
    })

    assert len(kept) == 2


def test_the_conversation_a_thread_serves_is_its_own(tmp_path):
    """Root serves each child on its own reader thread, several at once.

    A plain global would have one child's call overwrite the tag another is
    logging under, which is the whole reason this is a ContextVar.
    """
    seen = {}

    def record(name):
        with conversation_log.serving(name):
            barrier.wait(timeout=5)
            seen[name] = conversation_log.current_tag()

    barrier = threading.Barrier(2)
    threads = [threading.Thread(target=record, args=(n,)) for n in ("aaa", "bbb")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert seen == {"aaa": "aaa", "bbb": "bbb"}
    assert conversation_log.current_tag() == ""


def test_ending_a_conversation_does_not_wait_for_the_child_to_stop():
    """What the browser's "End this chat" is allowed to block on.

    Stopping a child supervisor means stopping its container, which takes far
    longer than a click should hold the UI for. Only the registry entry has to
    go synchronously -- once it has, nothing can route to the conversation and
    the next message starts a fresh child, whatever the old one is still doing.
    """
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    release = threading.Event()

    class SlowProcess(FakeProcess):
        def close(self, **kwargs):
            release.wait(timeout=5)
            super().close(**kwargs)

    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=SlowProcess)
    root.submit(_message("one"), "operator:input")
    child = FakeProcess.instances[0]

    root.end("telegram", "one")

    # Returned with the teardown still in hand, so it never waited for it.
    assert child.closed is False
    assert child.execution_root.is_dir()

    # And the conversation is already unreachable: this starts a second child
    # rather than queueing behind the one being stopped.
    root.submit(_message("one"), "operator:input")
    assert len(FakeProcess.instances) == 2
    assert FakeProcess.instances[1] is not child

    release.set()
    root.wait_for_ended()
    assert child.closed is True
    # Ended, not deleted: the folder is kept like a frozen one's.
    assert child.execution_root.is_dir()


def test_closing_the_registry_waits_for_the_teardowns_it_started():
    """Shutdown is the one caller that does have to wait.

    The conversations are being stopped because the process is going, so
    returning before their children have stopped would leave them orphaned.
    """
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []

    class SlowProcess(FakeProcess):
        def close(self, **kwargs):
            time.sleep(0.05)
            super().close(**kwargs)

    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=SlowProcess)
    root.submit(_message("one"), "operator:input")
    root.submit(_message("two"), "operator:input")

    root.close()

    assert [child.closed for child in FakeProcess.instances] == [True, True]
