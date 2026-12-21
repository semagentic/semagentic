"""Root creates an isolated child supervisor for every channel conversation."""

from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic import conversation_log  # noqa: E402
from semagentic.graph.spec import GraphSpec, NodeSpec  # noqa: E402
from semagentic.logger import NO_LOG_FLAG  # noqa: E402
from semagentic.graph import workflow_settings as workflow_settings_mod  # noqa: E402
from semagentic.graph.workflow_settings import WorkflowSettings  # noqa: E402
from semagentic.graph.workflow_config import write_workflow  # noqa: E402
from semagentic.relay.message import InboundMessage, OutboundMessage  # noqa: E402
from semagentic.relay.spec import ChannelSpec  # noqa: E402
from semagentic.root import conversations as conversations_mod  # noqa: E402
from semagentic.root.conversations import ConversationSupervisors  # noqa: E402
from semagentic.root.supervisor_process import SupervisorProcess  # noqa: E402
from semagentic.runtime.errors import EigenError  # noqa: E402
from semagentic.supervisor.channel_driver import ChannelDriver  # noqa: E402
from semagentic.supervisor.channel_store import read_chats  # noqa: E402
from semagentic.supervisor.workspace import authored_graph_file  # noqa: E402
from support import declare_graph  # noqa: E402


class FakeProcess:
    instances = []

    def __init__(self, execution_root, *, audit_log_path, log_path, service, on_event):
        self.execution_root = Path(execution_root)
        self.audit_log_path = Path(audit_log_path) if audit_log_path is not None else None
        self.log_path = log_path
        self.service = service
        self.on_event = on_event
        self.requests = []
        self.rids = []
        self.started = False
        self.closed = False
        self.forgot = None
        self.started_rid = None
        self.stopped_rid = None
        FakeProcess.instances.append(self)

    def start(self, rid=None):
        self.started = True
        self.started_rid = rid

    def is_running(self):
        return self.started and not self.closed

    def run_graph(self, request, rid):
        self.requests.append(request)
        self.rids.append(rid)
        return True

    def close(self, *, forget_history=True, rid=None):
        self.forgot = forget_history
        self.stopped_rid = rid
        self.closed = True


class FakeRelay:
    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    def send_call(self, message, **frame):
        self.sent.append((message, frame))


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
    # One count across conversations, so a rid names one message wherever it
    # is logged. The third message waits behind the first conversation's pass.
    assert first.rids == [1] and second.rids == [2]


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


def test_ending_web_chat_retires_its_supervisor_and_excludes_it_from_events_until_the_visitor_writes():
    declare_graph({"operator": {"can_interact": True}}, input="chat_server")
    spec = ChannelSpec(channel="chat_server", secret_key="CHAT_SERVER_TOKEN", allow_from=("c_ana", "c_ben"))
    relay = FakeRelay()
    FakeProcess.instances = []
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=relay, process_factory=FakeProcess)
    driver = ChannelDriver(relay, {"chat_server": spec}, conversations=root)
    ana = InboundMessage("chat_server", "c_ana", "c_ana", "1", "Hello")
    ben = InboundMessage("chat_server", "c_ben", "c_ben", "2", "Hi")
    end = replace(ana, message_id="3", text="", ends_chat=True).to_wire()
    try:
        driver.on_event(ana.to_wire())
        driver.on_event(ben.to_wire())
        original, other = FakeProcess.instances

        driver.on_event(end)
        root.wait_for_ended()
        assert original.closed and not other.closed
        assert [job["status"] for job in root.jobs()] == ["ended", "running"]
        assert [chat["conversation"] for chat in read_chats("chat_server")] == ["c_ben"]
        # A delivery thread may have read the target list just before the end.
        root.submit(ana, "", wake=("operator",))
        assert len(FakeProcess.instances) == 2

        driver.on_event(replace(ana, message_id="4", text="New question").to_wire())
        fresh = FakeProcess.instances[-1]
        driver.on_event(end)
        assert fresh.execution_root != original.execution_root
        assert fresh.is_running()
        assert [request["params"]["inputs"] for request in fresh.requests] == [{"operator:input": ["New question"]}]
    finally:
        root.close()


def test_every_message_gets_its_own_rid_and_a_thaw_does_not_start_again():
    """A rid is root's, given as the message arrives, and never reused in one log.

    A thawed conversation is a new child writing to the same log, so a count
    kept by the child would start again at 1.
    """
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess)

    root.submit(_message("one", "first"), "operator:input")
    first = FakeProcess.instances[0]
    first.on_event({"type": "workflow_event", "event": {"rid": 1, "type": "event", "event": {"type": "pass_complete"}}})
    root.freeze_all()
    root.submit(_message("one", "second"), "operator:input")
    second = FakeProcess.instances[1]

    assert first.rids == [1] and first.started_rid == 1
    assert second.rids == [2] and second.started_rid == 2
    # Nothing asked for that freeze, so its teardown names no request.
    assert first.stopped_rid is None
    root.close()


def test_a_message_keeps_the_rid_it_arrived_with():
    """A page's request was given its rid when root read it, and the pass runs under that one."""
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess)

    root.submit(_message("one"), "operator:input", 41)

    assert FakeProcess.instances[0].rids == [41]
    root.close()


def test_a_stop_carries_the_rid_of_the_request_that_asked_for_it():
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess)
    root.submit(_message("one"), "operator:input")

    root.freeze_all(9)
    root.wait_for_ended()

    assert FakeProcess.instances[0].stopped_rid == 9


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
    # Each message has its own rid, the queued one included.
    assert child.rids == [1, 2]


def test_only_interactive_task_activity_reaches_the_viewer_and_history_keeps_the_events():
    declare_graph({"operator": {"can_interact": True}}, input="chat_server")
    FakeProcess.instances = []
    relay = FakeRelay()
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=relay, process_factory=FakeProcess)
    message = InboundMessage("chat_server", "~guest", "~guest", "17", "route", reply_to="17")
    root.submit(message, "operator:input")
    child, = FakeProcess.instances

    def publish(kind, node="operator", **fields):
        child.on_event({"type": "workflow_event", "event": {"event": {"type": kind, "node": node, **fields}}})

    publish("tool_call", node="worker", name="private")
    publish("thinking_chunk", node="worker", text="private")
    update, = relay.sent
    assert update == OutboundMessage("chat_server", "~guest", "Working", reply_to="17", activity=True)
    assert update.to_wire()["unlogged"] and OutboundMessage.from_wire(update.to_wire()) == update
    publish("thinking_chunk", text="private")
    publish("thinking_chunk", text=" reasoning")
    publish("tool_call", name="ReadFiles")
    publish("tool_result", name="ReadFiles", output="private")
    publish("tool_call", id="a", name="mcp__mapbox__directions_tool", input={"origin": "private"})
    publish("tool_call", id="b", name="mcp__weather__forecast")
    publish("tool_result", id="b", name="mcp__weather__forecast", output="private")
    publish("tool_result", id="a", name="mcp__mapbox__directions_tool", output="private")
    publish("pass_complete")
    assert relay.sent[:-1] == [replace(update, text=label) for label in (
        "Working", "Thinking", "Working", "Using mapbox", "Using weather", "Using mapbox", "Working", "",
    )]
    assert not relay.sent[-1].activity and "without a reply" in relay.sent[-1].text
    events = _job(root)["events"]
    assert any(event["type"] == "thinking_chunk" and event["text"] == " reasoning" for event in events)
    assert any(event.get("input") == {"origin": "private"} for event in events)
    assert any(event.get("output") == "private" for event in events)
    root.close()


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


def _job_root(updates=None, **kwargs):
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    return ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess,
                                   on_job_event=updates.append if updates is not None else None, **kwargs)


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


def _idle_root(monkeypatch, updates=None, minutes=1, suspended=100000):
    # A minute here is a twentieth of a second. The suspended timeout defaults
    # to far longer than the suite, so a test that leaves a frozen conversation
    # behind does not have it ended under the next one. Its range is widened to
    # hold that default and the few scaled minutes a test waits out.
    monkeypatch.setattr(workflow_settings_mod, "SUSPENDED_TIMEOUT_MINUTES_RANGE", (1, 100000))
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)},
                             settings=WorkflowSettings(idle_timeout_minutes=minutes,
                                                       suspended_timeout_minutes=suspended)),
                   authored_graph_file())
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
    history = child.execution_root / "mount" / "operator" / "history.json"
    history.parent.mkdir(parents=True)
    history.write_text("[]\n", encoding="utf-8")
    _pass_complete(child)

    assert _wait_until(lambda: root.active_count() == 0)
    root.wait_for_ended()
    assert child.closed
    # Told to keep what its nodes remember, and its folder is kept with it.
    assert child.forgot is False
    assert history.is_file()
    assert [job["status"] for job in root.jobs()] == ["frozen"]
    assert updates[-1]["status"] == "frozen"
    record = json.loads((child.execution_root / conversations_mod.CONVERSATION_FILE).read_text(encoding="utf-8"))
    assert (record["channel"], record["conversation"], record["prompt"]) == ("telegram", "one", "hello")
    # The cutoff's thread is still trimming after the child is gone. Closing
    # waits for it, so it does not read the workflow after this test's project.
    root.close()


def test_a_suspended_conversation_is_ended_after_the_suspended_timeout(monkeypatch):
    """A chat whose user does not come back is ended, so it cannot grow without end.

    Its user's next message then starts a new conversation in a new folder.
    """
    root = _idle_root(monkeypatch, minutes=1, suspended=2)
    root.submit(_message("one"), "operator:input")
    first = FakeProcess.instances[0]
    _pass_complete(first)

    assert _wait_until(lambda: [job["status"] for job in root.jobs()] == ["ended"])
    root.submit(_message("one", "back"), "operator:input")

    assert FakeProcess.instances[-1].execution_root != first.execution_root
    assert sorted(job["status"] for job in root.jobs()) == ["ended", "running"]
    root.close()


def test_a_message_before_the_suspended_timeout_carries_the_conversation_on(monkeypatch):
    root = _idle_root(monkeypatch, minutes=1, suspended=6)
    root.submit(_message("one"), "operator:input")
    first = FakeProcess.instances[0]
    _pass_complete(first)
    assert _wait_until(lambda: [job["status"] for job in root.jobs()] == ["frozen"])

    root.submit(_message("one", "back"), "operator:input")
    time.sleep(0.5)  # longer than the suspended timeout

    assert FakeProcess.instances[-1].execution_root == first.execution_root
    assert [job["status"] for job in root.jobs()] == ["running"]
    root.close()


def test_a_conversation_frozen_too_long_before_a_restart_is_ended_on_restore():
    """The countdown runs from when it was frozen, not from when the server came back."""
    root = _job_root()
    root.submit(_message("one"), "operator:input")
    child = FakeProcess.instances[0]
    _pass_complete(child)
    root.close()
    path = child.execution_root / conversations_mod.CONVERSATION_FILE
    record = json.loads(path.read_text(encoding="utf-8"))
    assert abs(record["suspended"] - time.time()) < 60
    record["suspended"] = time.time() - 2 * 3600
    path.write_text(json.dumps(record), encoding="utf-8")

    restored = _job_root()
    restored.restore()

    assert _wait_until(lambda: [job["status"] for job in restored.jobs()] == ["ended"])
    restored.close()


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
    assert job["prompt"] == "so, what do you think?"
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
        (first.execution_root / "mount" / name / "history.json").write_text("[]\n", encoding="utf-8")
    _pass_complete(first)
    assert _wait_until(lambda: root.active_count() == 0)

    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="changed", can_interact=True)},
                             settings=WorkflowSettings(idle_timeout_minutes=1)), authored_graph_file())
    root.submit(_message("one", "again"), "operator:input")

    folder = FakeProcess.instances[1].execution_root
    assert (folder / "workflow.yaml").read_text(encoding="utf-8") == authored_graph_file().read_text(encoding="utf-8")
    assert (folder / "mount" / "operator" / "history.json").is_file()
    assert not (folder / "mount" / "departed").exists()
    root.close()


def test_a_frozen_conversation_outlives_the_registry_that_froze_it(monkeypatch):
    root = _idle_root(monkeypatch)
    root.submit(replace(_message("one", "first"), conversation_label="Game Night"), "operator:input")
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
    assert job["conversation_label"] == "Game Night"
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


def test_a_browser_job_is_listed_by_the_message_that_started_it():
    """A later message is a turn within the job, not a new subject for it."""
    root = _job_root()

    root.submit(_browser_message("job-1", "what do you think about Drew Lock?"), "operator:input")
    _pass_complete(FakeProcess.instances[0])
    root.submit(_browser_message("job-1", "I think so too."), "operator:input")

    (job,) = root.jobs()
    assert job["prompt"] == "what do you think about Drew Lock?"
    assert [e["text"] for e in job["events"] if e["type"] == "workflow_prompt"] == [
        "what do you think about Drew Lock?", "I think so too.",
    ]
    root.close()


def test_a_channel_job_is_listed_by_its_latest_message_and_who_sent_it():
    updates = []
    root = _job_root(updates)

    root.submit(replace(_message("one", "what is the score?"), sender_label="@ada", conversation_label="Game Night"),
                "operator:input")
    _pass_complete(FakeProcess.instances[0])
    root.submit(replace(_message("one", "and the one before?"), sender_label="@grace", conversation_label="Game Night"),
                "operator:input")

    (job,) = root.jobs()
    assert (job["conversation_label"], job["sender_label"], job["prompt"]) == (
        "Game Night", "@grace", "and the one before?",
    )
    assert (updates[-1]["conversation_label"], updates[-1]["sender_label"]) == ("Game Night", "@grace")
    root.close()


def test_ending_a_channel_job_by_its_id_makes_the_next_message_a_new_conversation():
    updates = []
    root = _job_root(updates)
    root.submit(_message("one", "plan a trip"), "operator:input")
    first = FakeProcess.instances[0]
    _pass_complete(first)
    (job,) = root.jobs()

    root.end_job(job["job_id"], rid=7)
    root.wait_for_ended()

    assert first.closed
    assert [j["status"] for j in root.jobs()] == ["ended"]
    assert updates[-1]["status"] == "ended"
    root.submit(_message("one", "start over"), "operator:input")
    second = FakeProcess.instances[-1]
    assert second.execution_root != first.execution_root
    assert sorted(j["status"] for j in root.jobs()) == ["ended", "running"]
    root.close()


def test_ending_a_job_that_is_not_running_does_nothing():
    root = _job_root()

    root.end_job("telegram:nothing-here")

    assert root.jobs() == []
    root.close()


def test_a_message_without_a_conversation_label_keeps_the_one_the_job_has():
    root = _job_root()

    root.submit(replace(_message("one"), conversation_label="#general"), "operator:input")
    _pass_complete(FakeProcess.instances[0])
    root.submit(_message("one", "again"), "operator:input")

    (job,) = root.jobs()
    assert job["conversation_label"] == "#general"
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
    monkeypatch.setattr(FakeProcess, "run_graph", lambda self, request, rid: False)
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
        "    def cancel(self): pass\n"
        "    def finish(self, forget=True, rid=None):\n"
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


def test_a_terminated_child_has_what_it_was_granted_taken_back(monkeypatch, tmp_path):
    """A child killed before its teardown runs must not leave its grants live.

    The child's own teardown ends its gateway session and releases its proxy
    network. A child terminated at the stop timeout never reaches it, and a
    gateway session left registered keeps a model stream it started relaying
    to a node that is gone.
    """
    from semagentic.root import supervisor_process

    monkeypatch.setattr(supervisor_process, "_STOP_TIMEOUT", 0.5)
    script = (
        "import json, sys, time\n"
        "for i, method in enumerate(['register_gateway_session', 'register_proxy_session', 'proxy_network']):\n"
        "    print(json.dumps({'type': 'root_request', 'rid': 1, 'id': i, 'method': method,"
        " 'params': {'session_id': 's1'}}), flush=True)\n"
        "print(json.dumps({'type': 'ready'}), flush=True)\n"
        "while True: time.sleep(1)\n"
    )
    calls = []
    ready = threading.Event()
    child = SupervisorProcess(
        str(tmp_path / "run"),
        audit_log_path=None,
        log_path="logs",
        service=lambda method, params: calls.append((method, params.get("session_id"))) or {},
        on_event=lambda frame: frame.get("type") == "ready" and ready.set(),
        command=[sys.executable, "-c", script],
    )
    child.start()
    assert ready.wait(timeout=10)
    calls.clear()
    child.close()

    assert calls == [
        ("end_gateway_session", "s1"),
        ("end_proxy_session", "s1"),
        ("release_proxy_network", "s1"),
    ]


def test_a_child_that_died_is_closed_before_its_conversation_starts_another():
    write_workflow(GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    root = ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess)
    root.submit(_message("one", "first"), "operator:input")
    first = FakeProcess.instances[0]
    first.on_event({"type": "workflow_event", "event": {
        "rid": 1, "type": "event", "event": {"type": "pass_complete"},
    }})
    first.started = False  # the process exited on its own

    root.submit(_message("one", "second"), "operator:input")

    assert first.closed and first.forgot is False
    assert len(FakeProcess.instances) == 2
    assert FakeProcess.instances[1].execution_root == first.execution_root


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



def _call_on(root):
    """An admitted visitor call and its child."""
    message = InboundMessage("chat_server", "~guest", "~guest", "call-1", "Voice call", starts_call=True)
    root.submit(message, "", 1, call="front")
    child = FakeProcess.instances[-1]
    child.frames = []
    child.call_frame = child.frames.append
    child.on_event({"type": "workflow_event", "event": {"type": "event", "event": {
        "type": "call_started", "node": "front",
    }}})
    return child


def _voice_root():
    write_workflow(GraphSpec(nodes={"front": NodeSpec(name="front", prompt="help", can_interact=True)}), authored_graph_file())
    FakeProcess.instances = []
    return ConversationSupervisors(service=lambda _method, _params: {}, relay=FakeRelay(), process_factory=FakeProcess)


def _job(root):
    job, = root.jobs()
    return job


def _hang_up(root):
    root.visitor_call_frame({"type": "visitor_hangup", "conversation": "~guest", "message_id": "call-1"})


def test_visitor_hangup_ends_audio_and_allows_the_pass_to_finish_before_redial():
    root = _voice_root()
    child = _call_on(root)

    _hang_up(root)

    assert [frame["method"] for frame in child.frames] == ["call_end"]
    # Connected tasks may still be working, and they publish when the pass finishes.
    assert not child.closed
    assert _job(root)["status"] != "ended"

    child.on_event({"type": "workflow_event", "event": {"type": "event", "event": {"type": "pass_complete"}}})
    assert _job(root)["status"] == "waiting_for_input"
    assert not root.typed_into_call(InboundMessage("chat_server", "~guest", "~guest", "m", "hi"))
    root.end_job(_job(root)["job_id"])
    assert _job(root)["status"] == "ended"


def test_a_call_that_ends_without_a_hang_up_leaves_the_conversation_open():
    root = _voice_root()
    child = _call_on(root)

    child.on_event({"type": "workflow_event", "event": {"type": "event", "event": {"type": "pass_complete"}}})

    assert _job(root)["status"] != "ended"
    assert not child.closed


def test_history_can_end_a_visitor_conversation_after_the_call():
    root = _voice_root()
    child = _call_on(root)
    child.on_event({"type": "workflow_event", "event": {"type": "event", "event": {"type": "pass_complete"}}})

    root.end_job(_job(root)["job_id"])

    assert _job(root)["status"] == "ended"


def test_hanging_up_a_call_that_never_started_does_nothing():
    root = _voice_root()
    _hang_up(root)
    assert root.jobs() == []
