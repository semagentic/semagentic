"""Publishing from a conversation, the events it raises, and delivering them to listeners.

A conversation task granted ``PublishFiles`` publishes after each pass of its
conversation that succeeds. Each task that ran in a pass that succeeded raises
``finish_turn``, unless an event started the pass itself. A pass an event
starts goes to the tasks it wakes, as a turn of their own. Delivery wakes an
event's listeners in every chat, but only for a task still in the workflow.
The child supervisor is a fake, so a pass ends when a test says it did.
"""

from __future__ import annotations

from semagentic.graph.layout import PUBLISHED_CURRENT
from semagentic.graph.spec import Edge, GraphSpec
from semagentic.graph.workflow_config import write_workflow
from semagentic.relay.message import InboundMessage
from datetime import datetime, timezone

from semagentic.root.conversations import ConversationSupervisors, scheduled_message
from semagentic.root.events import Event, EventDelivery, event_message
from semagentic.supervisor.channel_store import read_chats, record_chat
from semagentic.supervisor.workspace import authored_graph_file, published_dir, publishing_dir
from test_scheduled_runs import _DAILY, _PUBLISHES, FakeProcess, FakeRelay, _node


def _workflow() -> GraphSpec:
    """A scout that publishes on a schedule, and a conversation whose keeper publishes and whose operator listens to both."""
    return GraphSpec(
        nodes={
            "scout": _node("scout", schedules=[_DAILY], **_PUBLISHES),
            "operator": _node("operator", can_interact=True, uses_files_from=["scout", "keeper"],
                              listens_to=["scout:finish_turn", "keeper:finish_turn"]),
            "keeper": _node("keeper", **_PUBLISHES),
        },
        edges=(Edge("note", "operator", "keeper"), Edge("kept", "keeper", "operator")),
    )


class _Registry:
    def __init__(self, workflow=None):
        write_workflow(workflow or _workflow(), authored_graph_file())
        FakeProcess.instances = []
        self.relay = FakeRelay()
        self.raised = []
        self.root = ConversationSupervisors(
            service=lambda _method, _params: {}, relay=self.relay, process_factory=FakeProcess,
        )
        # Handed over on a thread of its own; the tests record it in line.
        self.root._raise = lambda events: events and self.raised.append([(e.source, e.name) for e in events])

    def chat(self, text="hi", conversation="42", **submit) -> FakeProcess:
        message = InboundMessage(channel="telegram", conversation=conversation, sender="7", message_id=text, text=text)
        self.root.submit(message, "operator:input", **submit)
        return FakeProcess.instances[-1]


AT = datetime(2026, 10, 28, 14, 0, tzinfo=timezone.utc)


def _scout_finished(channel, conversation):
    return event_message(channel, conversation, Event("scout", "finish_turn", AT))


def _pass_complete(child, status="ok"):
    child.emit({"type": "pass_complete", "result": {"nodes": [
        {"node": "operator", "status": "ok", "detail": ""},
        {"node": "keeper", "status": status, "detail": ""},
    ]}})


def _staging(child, task="keeper"):
    return publishing_dir(task, child.execution_root)


def _current(task="keeper"):
    return published_dir(task) / PUBLISHED_CURRENT


def test_a_conversation_task_that_publishes_is_given_its_folder_before_its_child_starts():
    registry = _Registry()
    child = registry.chat()

    assert _staging(child).is_dir()
    assert not _staging(child, "scout").exists()
    registry.root.close()


def test_a_pass_that_succeeds_publishes_and_each_task_that_ran_raises_finish_turn():
    registry = _Registry()
    child = registry.chat()
    (_staging(child) / "facts.md").write_text("likes tea", encoding="utf-8")

    _pass_complete(child)

    assert (_current() / "facts.md").read_text(encoding="utf-8") == "likes tea"
    assert registry.raised == [[("keeper", "finish_turn"), ("operator", "finish_turn")]]
    registry.root.close()


def test_a_pass_that_changed_nothing_publishes_nothing_and_still_raises_finish_turn():
    registry = _Registry()
    child = registry.chat()

    _pass_complete(child)

    assert not _current().exists()
    assert registry.raised == [[("keeper", "finish_turn"), ("operator", "finish_turn")]]
    registry.root.close()


def test_a_task_that_did_not_run_in_the_pass_raises_nothing():
    registry = _Registry()
    child = registry.chat()

    child.emit({"type": "pass_complete", "result": {"nodes": [{"node": "operator", "status": "ok", "detail": ""}]}})

    assert registry.raised == [[("operator", "finish_turn")]]
    registry.root.close()


def test_a_conversation_where_nothing_publishes_still_raises_finish_turn():
    registry = _Registry(GraphSpec(nodes={"operator": _node("operator", can_interact=True)}))
    child = registry.chat()

    child.emit({"type": "pass_complete", "result": {"nodes": [{"node": "operator", "status": "ok", "detail": ""}]}})

    assert registry.raised == [[("operator", "finish_turn")]]
    registry.root.close()


def test_a_pass_that_failed_publishes_nothing_and_its_folder_goes_back():
    registry = _Registry()
    child = registry.chat()
    (_staging(child) / "facts.md").write_text("likes tea", encoding="utf-8")

    _pass_complete(child, status="failed")

    assert not _current().exists()
    assert list(_staging(child).iterdir()) == []
    assert registry.raised == []
    registry.root.close()


def test_a_conversation_starts_its_next_pass_from_another_conversation_s_publish():
    registry = _Registry()
    first = registry.chat(conversation="1")
    second = registry.chat(conversation="2")
    _pass_complete(second)
    (_staging(first) / "facts.md").write_text("likes tea", encoding="utf-8")
    _pass_complete(first)

    registry.chat(text="again", conversation="2")

    assert (_staging(second) / "facts.md").read_text(encoding="utf-8") == "likes tea"
    registry.root.close()


def test_an_event_s_message_wakes_its_listeners_with_a_turn_of_their_own():
    registry = _Registry()
    message = _scout_finished("telegram", "42")

    registry.root.submit(message, "", wake=("operator",))
    child = FakeProcess.instances[-1]

    params = child.requests[0]["params"]
    assert (params["inputs"], params["wake"], params["opening"]) == ({}, ["operator"], message.text)
    registry.root.close()


def test_a_pass_an_event_started_publishes_without_raising_an_event():
    registry = _Registry()
    registry.root.submit(_scout_finished("telegram", "42"), "", wake=("operator",))
    child = FakeProcess.instances[-1]
    (_staging(child) / "facts.md").write_text("likes tea", encoding="utf-8")

    _pass_complete(child)

    assert (_current() / "facts.md").read_text(encoding="utf-8") == "likes tea"
    assert registry.raised == []
    registry.root.close()


def test_an_event_s_message_is_not_answered_with_notices_meant_for_a_person():
    registry = _Registry()
    registry.root.submit(_scout_finished("telegram", "42"), "", wake=("operator",))
    child = FakeProcess.instances[-1]

    _pass_complete(child)

    assert registry.relay.sent == []
    registry.root.close()


def test_a_scheduled_run_that_published_raises_finish_turn():
    registry = _Registry()
    assert registry.root.run_scheduled(scheduled_message("digest", "Scheduled run"), "scout", 3600.0)
    child = FakeProcess.instances[-1]
    (_staging(child, "scout") / "prices.md").write_text("up", encoding="utf-8")

    child.emit({"type": "pass_complete", "result": {"nodes": [{"node": "scout", "status": "ok", "detail": ""}]}})
    registry.root.wait_for_ended()

    assert registry.raised == [[("scout", "finish_turn")]]


def test_a_scheduled_run_that_changed_nothing_still_raises_finish_turn():
    registry = _Registry()
    assert registry.root.run_scheduled(scheduled_message("digest", "Scheduled run"), "scout", 3600.0)
    child = FakeProcess.instances[-1]

    child.emit({"type": "pass_complete", "result": {"nodes": [{"node": "scout", "status": "ok", "detail": ""}]}})
    registry.root.wait_for_ended()

    assert registry.raised == [[("scout", "finish_turn")]]


def test_a_scheduled_run_that_failed_raises_nothing():
    registry = _Registry()
    assert registry.root.run_scheduled(scheduled_message("digest", "Scheduled run"), "scout", 3600.0)
    child = FakeProcess.instances[-1]
    (_staging(child, "scout") / "prices.md").write_text("up", encoding="utf-8")

    child.emit({"type": "pass_complete", "result": {"nodes": [{"node": "scout", "status": "failed", "detail": ""}]}})
    registry.root.wait_for_ended()

    assert registry.raised == []


def test_visitor_events_target_both_chats_regardless_of_last_activity():
    registry = _Registry()
    for job in ("job-a", "job-b"):
        record_chat("chat_server", job)
        registry.root.submit(InboundMessage(channel="chat_server", conversation=job, sender=job,
                                            message_id=job, text="hi"), "operator:input")
    next(iter(registry.root._jobs.values()))["last_active"] += 100
    delivery = _visitor_delivery(registry.root)
    delivery.deliver([Event("scout", "finish_turn", AT)])
    assert [len(queue) for queue in registry.root._queues.values()] == [1, 1]
    registry.root.close()


def _visitor_delivery(root):
    return EventDelivery(root, graph=_workflow, active=lambda: True,
                         targets=lambda channel: [(channel, item["conversation"]) for item in read_chats(channel)])


def test_an_event_before_the_first_visitor_creates_no_conversation():
    registry = _Registry()
    _visitor_delivery(registry.root).deliver([Event("scout", "finish_turn", AT)])
    assert registry.root.jobs() == []
    registry.root.close()


# -- delivering an event -----------------------------------------------------

class _Submitted:
    """Stands in for the conversation registry, keeping what was submitted to it."""

    def __init__(self):
        self.calls = []

    def submit(self, message, endpoint, rid=None, wake=()):
        self.calls.append((message.channel, message.conversation, message.sender_label, wake))


def _delivery(workflow=None, active=True):
    submitted = _Submitted()
    delivery = EventDelivery(
        submitted, graph=lambda: workflow or _workflow(),
        targets=lambda channel: [("telegram", "42"), ("telegram", "7")], active=lambda: active,
    )
    return delivery, submitted


def test_an_event_wakes_its_listeners_in_every_chat():
    delivery, submitted = _delivery()

    delivery.deliver([Event("scout", "finish_turn", AT)])

    assert submitted.calls == [("telegram", "42", "scout:finish_turn", ("operator",)),
                               ("telegram", "7", "scout:finish_turn", ("operator",))]


def test_an_event_from_a_task_no_longer_in_the_workflow_reaches_nobody():
    workflow = _workflow()
    del workflow.nodes["scout"]
    delivery, submitted = _delivery(workflow)

    delivery.deliver([Event("scout", "finish_turn", AT)])

    assert submitted.calls == []


def test_an_event_nobody_listens_to_reaches_nobody():
    workflow = _workflow()
    workflow.nodes["operator"].listens_to = ()
    delivery, submitted = _delivery(workflow)

    delivery.deliver([Event("scout", "finish_turn", AT)])

    assert submitted.calls == []


def test_nothing_is_delivered_while_the_workflow_is_not_running():
    delivery, submitted = _delivery(active=False)

    delivery.deliver([Event("scout", "finish_turn", AT)])

    assert submitted.calls == []


# -- the chats an event reaches ----------------------------------------------

def test_each_chat_is_listed_once_in_the_order_it_was_first_admitted():
    record_chat("telegram", "42", "Ops room")
    record_chat("telegram", "7", "")
    record_chat("telegram", "42", "Ops room")

    assert read_chats("telegram") == [{"conversation": "42", "label": "Ops room"},
                                      {"conversation": "7", "label": ""}]


def test_a_chat_s_label_follows_what_the_plugin_last_called_it():
    record_chat("telegram", "42", "Ops room")
    record_chat("telegram", "42", "Operations")
    record_chat("telegram", "42", "")

    assert read_chats("telegram") == [{"conversation": "42", "label": "Operations"}]


def test_a_channel_with_no_admitted_chat_lists_none():
    assert read_chats("discord") == []
