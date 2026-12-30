"""Compaction passes: which users they tidy, and what becomes of each (docs/design/memory.md §5)."""

from __future__ import annotations

import json
import struct
import threading

import pytest

from semagentic.runtime.errors import GraphError, SourceIndexError
from semagentic.graph.workflow_settings import Schedule
from semagentic.index.store import build_index
from semagentic.memory.files import (
    FactFields, delete_fact, facts_folder, index_file, read_facts, save_fact, user_folder,
)
from semagentic.memory.users import resolve_user, revoke_consent
from semagentic.relay.spec import MemoryConfig
from semagentic.root.conversations import SCHEDULE_CHANNEL
from semagentic.root.compaction import (
    COMPACTION_TASK, Compactor, compaction_schedule, compaction_workflow, needs_compaction,
)
from semagentic.root.memory import forget_user_memory, memory_settings
from semagentic.root.scheduler import (
    COMPACTION_SCHEDULE, OUTCOME_DONE, OUTCOME_FAILED, OUTCOME_PUBLISHED, OUTCOME_STOPPED, Scheduler,
)
from semagentic.supervisor.channel_store import consent_revision, set_channel_memory
from semagentic.supervisor.workspace import read_graph
from support import declare_graph

COMPACTION = {"model": "gpt-5.6-luna",
              "schedule": {"repeat": "day", "at": "03:00", "timezone": "UTC"}}
INSTRUCTIONS = "Remember time zones and confirmed meetings."


class FakeConversations:
    """Root's conversations as a compaction pass uses them. Each compaction ends with ``outcome`` unless ``hold``."""

    def __init__(self, outcomes=None, hold=False):
        self.outcomes = outcomes or {}
        self.hold = hold
        self.open = set()
        self.compactions = []
        self.ended = []
        self.started = threading.Event()
        self.compactor = None

    def open_users(self):
        return set(self.open)

    def run_compaction(self, message, workflow, binding, limit_seconds):
        self.compactions.append((message, workflow, binding))
        self.started.set()
        if not self.hold:
            self.compactor.compaction_finished(self.outcomes.get(binding.user_id, OUTCOME_PUBLISHED), "")

    def end(self, channel, conversation):
        self.ended.append((channel, conversation))
        self.compactor.compaction_finished(OUTCOME_STOPPED, "")

    def compacted(self):
        return [binding.user_id for _, _, binding in self.compactions]


class Pass:
    """A compactor over fake conversations, rebuilding indexes for real."""

    def __init__(self, conversations):
        self.conversations = conversations
        self.rebuilt = []
        self.recorded = []
        self.done = threading.Event()
        self.compactor = Compactor(conversations, read_graph=read_graph, rebuild=self.rebuild, record=self.record)
        conversations.compactor = self.compactor

    def rebuild(self, folder, embedding, guard):
        self.rebuilt.append(folder.name)

        def embed(texts):
            return [struct.pack("<ff", 1, 0)] * len(texts)

        build_index(facts_folder(folder), index_file(folder), embedding, embed if embedding else None, guard=guard)

    def record(self, name, outcome, detail):
        self.recorded.append((name, outcome))
        self.done.set()

    def run(self):
        assert self.compactor.start_pass()
        assert self.done.wait(10)
        return self.recorded[-1]


@pytest.fixture(autouse=True)
def memory_on():
    declare_graph({"assistant": {"can_interact": True, "memory_instructions": INSTRUCTIONS}}, input="chat_server")
    set_channel_memory("chat_server", {"enabled": True, "compaction": COMPACTION})


def user(account, *facts, built=False):
    user_id = resolve_user(account, "", "c_" + account, consent=consent_revision(memory_settings()))
    for text in facts:
        save_fact(user_folder(user_id), FactFields(text=text, category="Meeting"), max_facts=50, source_conv="c")
    if built:
        build_index(facts_folder(user_folder(user_id)), index_file(user_folder(user_id)))
    return user_id


def test_legacy_memory_settings_keep_the_schedule_model_and_instructions():
    settings = {"model": "custom-model", "instructions": "Keep bookings.",
                "schedule": {"repeat": "week", "on": "sunday", "at": "02:30", "timezone": "Europe/Berlin"}}
    config = MemoryConfig.from_data({"enabled": True, "dream": {"enabled": False, **settings}})
    saved = config.to_dict()
    assert saved["compaction"] == settings
    assert "dream" not in saved
    assert MemoryConfig.from_data(saved) == config


def test_legacy_schedule_keeps_its_failure_pause_and_last_run(tmp_path):
    path = tmp_path / "schedules.json"
    state = {"failures": 3, "disabled": "stopped after 3 failed runs in a row", "outcome": "failed", "at": 1234}
    path.write_text(json.dumps({":dream": state}), encoding="utf-8")
    scheduler = Scheduler(lambda *_: True, path, threaded=False)
    schedule = compaction_schedule(memory_settings())
    scheduler.arm([schedule])
    [row] = scheduler.status([schedule])
    assert row["name"] == ":compaction" and row["next"] is None
    assert {key: row[key] for key in state} == state
    assert list(json.loads(path.read_text(encoding="utf-8"))) == [":compaction"]


def test_compaction_is_armed_under_a_name_no_task_schedule_can_have():
    schedule = compaction_schedule(memory_settings())

    assert schedule.name == COMPACTION_SCHEDULE
    with pytest.raises(GraphError):
        Schedule.from_data({**schedule.to_dict(), "name": COMPACTION_SCHEDULE}, "a task")
    assert compaction_schedule(MemoryConfig()) is None
    assert compaction_schedule(None) is None


@pytest.mark.parametrize("compaction", [{}, {"enabled": False}])
def test_memory_schedules_daily_passes_using_the_interactive_model_by_default(compaction):
    declare_graph({"assistant": {"can_interact": True, "config": {"model": "test-chat-model"},
                                 "memory_instructions": INSTRUCTIONS}}, input="chat_server")
    set_channel_memory("chat_server", {"enabled": True, "compaction": compaction})
    schedule = compaction_schedule(memory_settings())
    assert schedule.name == COMPACTION_SCHEDULE and schedule.enabled
    assert (schedule.repeat, schedule.at, schedule.timezone) == ("day", "03:00", "UTC")
    assert memory_settings().to_dict()["compaction"] == {"schedule": COMPACTION["schedule"]}

    user("someone", "Weekly sync")
    conversations = FakeConversations()
    assert Pass(conversations).run() == (COMPACTION_SCHEDULE, OUTCOME_DONE)
    [(_, workflow, binding)] = conversations.compactions
    assert workflow.nodes[COMPACTION_TASK].config["model"] == "test-chat-model"
    assert binding.grant.instructions == INSTRUCTIONS


def test_compaction_model_follows_the_agent_address_only_while_inherited():
    declare_graph({"assistant": {"can_interact": True, "memory_instructions": INSTRUCTIONS}},
                  input="chat_server", defaults={"model": "ollama/local", "base_url": "http://localhost:8081"})
    graph = read_graph()
    inherited = compaction_workflow(graph, MemoryConfig(enabled=True)).nodes[COMPACTION_TASK]
    assert inherited.config == {"model": "ollama/local", "base_url": "http://localhost:8081", "allowed_tools": []}
    override = compaction_workflow(graph, memory_settings()).nodes[COMPACTION_TASK]
    assert override.config == {"model": COMPACTION["model"], "allowed_tools": []}


def test_inherited_compaction_model_respects_the_agents_output_budget():
    declare_graph({"assistant": {"can_interact": True, "memory_instructions": INSTRUCTIONS,
                                 "config": {"model": "vllm/local", "max_tokens": 4096}}},
                  input="chat_server", defaults={"max_tokens": 8192})
    graph = read_graph()
    inherited = compaction_workflow(graph, MemoryConfig(enabled=True)).nodes[COMPACTION_TASK]
    assert inherited.config.get("max_tokens") == 4096
    override = compaction_workflow(graph, memory_settings()).nodes[COMPACTION_TASK]
    assert "max_tokens" not in override.config


def test_a_pass_tidies_only_users_whose_index_is_missing_or_out_of_date():
    current = user("current", "Weekly sync", built=True)
    missing = user("missing", "Dentist on Friday")
    stale = user("stale", "Gym on Monday", built=True)
    save_fact(user_folder(stale), FactFields(text="Gym on Tuesday", category="Meeting"), max_facts=50, source_conv="c")
    conversations = FakeConversations()

    assert Pass(conversations).run() == (COMPACTION_SCHEDULE, OUTCOME_DONE)
    assert sorted(conversations.compacted()) == sorted([missing, stale])
    assert current not in conversations.compacted()


def test_compaction_rebuilds_each_users_index():
    first = user("first", "Weekly sync")
    second = user("second", "Dentist on Friday")
    run = Pass(FakeConversations())

    run.run()

    assert sorted(run.rebuilt) == sorted([first, second])
    assert not needs_compaction(first) and not needs_compaction(second)


def test_changing_only_the_embedding_model_rebuilds_the_index_without_running_the_model():
    current = user("current", "Weekly sync", built=True)
    for model in ("openai/text-embedding-3-small", "openai/text-embedding-3-large", ""):
        set_channel_memory("chat_server", {"enabled": True, "compaction": COMPACTION, "embedding": model})
        assert needs_compaction(current)
        run = Pass(FakeConversations())
        assert run.run() == (COMPACTION_SCHEDULE, OUTCOME_DONE)
        assert run.rebuilt == [current]
        assert run.conversations.compacted() == []
        assert not needs_compaction(current)


def test_failed_index_retry_does_not_repeat_consolidation():
    current = user("current", "Weekly sync")
    run = Pass(FakeConversations())

    def fail(*args):
        raise SourceIndexError("offline", code="test.offline")

    run.compactor.rebuild = fail
    assert run.run() == (COMPACTION_SCHEDULE, OUTCOME_FAILED)
    assert run.conversations.compacted() == [current]
    retry = Pass(FakeConversations())
    assert retry.run() == (COMPACTION_SCHEDULE, OUTCOME_DONE)
    assert retry.conversations.compacted() == []
    assert retry.rebuilt == [current]


def forget(user_id, run):
    forget_user_memory(user_id, end_conversations=lambda user: None,
                       stop_compaction=lambda uid: run.compactor.stop_user(uid, wait=True))


def test_forgetting_the_active_visitor_stops_consolidation_and_removes_the_folder():
    current = user("one", "Weekly sync", built=True)
    folder = user_folder(current)
    save_fact(folder, FactFields(text="Team lunch", category="Meeting"), max_facts=10, source_conv="c")
    conversations = FakeConversations(hold=True)
    run = Pass(conversations)
    assert run.compactor.start_pass()
    assert conversations.started.wait(5)
    forget(current, run)
    assert run.done.wait(5)
    assert conversations.ended and not run.rebuilt
    assert not folder.exists()


def test_a_forgotten_user_waiting_in_a_pass_never_starts():
    users = {user(account, "Weekly sync") for account in ("one", "two")}
    conversations = FakeConversations(hold=True)
    run = Pass(conversations)
    assert run.compactor.start_pass()
    assert conversations.started.wait(5)
    [active] = conversations.compacted()
    [waiting] = users - {active}
    forget(waiting, run)
    conversations.hold = False
    run.compactor.compaction_finished(OUTCOME_PUBLISHED, "")
    assert run.done.wait(5)
    assert conversations.compacted() == run.rebuilt == [active]
    assert not user_folder(waiting).exists()


@pytest.mark.parametrize("forget_all", [False, True])
@pytest.mark.parametrize("pause_at", [1, 2, 3])
def test_forgetting_during_a_build_discards_the_candidate_without_waiting_for_it(monkeypatch, forget_all, pause_at):
    monkeypatch.setattr("semagentic.index.store.EMBED_BATCH", 1)
    user_id = user("one", "Weekly sync", "Dentist appointment", "Team lunch")
    folder = user_folder(user_id)
    run = Pass(FakeConversations())
    waiting = threading.Event()
    finish = threading.Event()
    batches = []

    def rebuild(folder, embedding, guard):
        def embed(texts):
            batches.append(texts)
            if len(batches) == pause_at:
                waiting.set()
                assert finish.wait(5)
            return [struct.pack("<ff", 1, 0)] * len(texts)

        build_index(facts_folder(folder), index_file(folder), "test/model", embed, guard=guard)

    run.compactor.rebuild = rebuild
    assert run.compactor.start_pass()
    assert waiting.wait(5)
    try:
        if forget_all:
            forget(user_id, run)
        else:
            delete_fact(folder, read_facts(folder)[0][0].id)
        assert not run.done.is_set()
    finally:
        finish.set()
    assert run.done.wait(5)
    assert run.recorded == [(COMPACTION_SCHEDULE, OUTCOME_DONE)]
    assert len(batches) == pause_at
    assert not list(folder.glob("*.tmp"))
    assert not index_file(folder).exists()
    assert folder.exists() != forget_all
    if not forget_all:
        assert needs_compaction(user_id)


def test_compaction_uses_the_setting_at_rebuild_time_if_embeddings_were_turned_off():
    set_channel_memory("chat_server", {"enabled": True, "compaction": COMPACTION, "embedding": "openai/text-embedding-3-small"})
    active = user("active", "Weekly sync")
    conversations = FakeConversations(hold=True)
    run = Pass(conversations)

    assert run.compactor.start_pass()
    assert conversations.started.wait(10)
    set_channel_memory("chat_server", {"enabled": True, "compaction": COMPACTION})
    run.compactor.compaction_finished(OUTCOME_PUBLISHED, "")

    assert run.done.wait(10)
    assert run.rebuilt == [active]
    assert not needs_compaction(active)


def test_compaction_skips_users_without_current_consent():
    conversations = FakeConversations()
    user("ana", "Meet on Monday")
    revoke_consent("ana")
    allowed = user("ben", "Meet on Tuesday")
    Pass(conversations).run()
    assert conversations.compacted() == [allowed]


def test_a_user_with_an_open_conversation_is_skipped():
    chatting = user("chatting", "Weekly sync")
    idle = user("idle", "Dentist on Friday")
    conversations = FakeConversations()
    conversations.open = {chatting}
    run = Pass(conversations)

    assert run.run() == (COMPACTION_SCHEDULE, OUTCOME_DONE)
    assert conversations.compacted() == [idle]
    assert needs_compaction(chatting)


def test_a_chat_that_opens_stops_its_users_compaction_and_skips_the_rebuild():
    active = user("active", "Weekly sync")
    conversations = FakeConversations(hold=True)
    run = Pass(conversations)

    assert run.compactor.start_pass()
    assert conversations.started.wait(10)
    run.compactor.chat_opened(active)

    assert run.done.wait(10)
    assert run.recorded == [(COMPACTION_SCHEDULE, OUTCOME_DONE)]
    message = conversations.compactions[0][0]
    assert conversations.ended == [(SCHEDULE_CHANNEL, message.conversation)]
    assert run.rebuilt == []
    assert needs_compaction(active)


def test_a_failed_compaction_fails_the_pass_and_is_not_rebuilt():
    failing = user("failing", "Weekly sync")
    fine = user("fine", "Dentist on Friday")
    run = Pass(FakeConversations(outcomes={failing: OUTCOME_FAILED}))

    assert run.run() == (COMPACTION_SCHEDULE, OUTCOME_FAILED)
    assert run.rebuilt == [fine]


def test_a_pass_with_memory_off_fails():
    user("someone", "Weekly sync")
    set_channel_memory("chat_server", {"enabled": False})
    conversations = FakeConversations()

    assert Pass(conversations).run() == (COMPACTION_SCHEDULE, OUTCOME_FAILED)
    assert conversations.compactions == []


def test_a_second_pass_does_not_start_while_one_is_going():
    user("someone", "Weekly sync")
    conversations = FakeConversations(hold=True)
    run = Pass(conversations)

    assert run.compactor.start_pass()
    assert conversations.started.wait(10)
    assert not run.compactor.start_pass()
    run.compactor.stop()
    assert run.done.wait(10)


def test_the_compaction_task_is_the_only_task_and_names_no_tools():
    someone = user("someone", "Weekly sync")
    conversations = FakeConversations()
    Pass(conversations).run()

    [(_, workflow, binding)] = conversations.compactions
    assert list(workflow.nodes) == [COMPACTION_TASK]
    assert workflow.nodes[COMPACTION_TASK].config["allowed_tools"] == []
    assert workflow.nodes[COMPACTION_TASK].config["model"] == COMPACTION["model"]
    assert binding.node == COMPACTION_TASK
    assert binding.user_id == someone
