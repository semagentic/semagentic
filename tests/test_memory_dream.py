"""Dream passes: which users they tidy, and what becomes of each (docs/design/memory.md §5)."""

from __future__ import annotations

import threading

import pytest

from semagentic.runtime.errors import GraphError
from semagentic.graph.workflow_settings import Schedule
from semagentic.index.store import build_index
from semagentic.memory.files import FactFields, facts_folder, index_file, save_fact, user_folder
from semagentic.memory.users import resolve_user
from semagentic.relay.spec import MemoryConfig
from semagentic.root.conversations import SCHEDULE_CHANNEL
from semagentic.root.dream import DREAM_SCHEDULE, DREAM_TASK, Dreamer, dream_schedule, needs_dream
from semagentic.root.memory import memory_settings
from semagentic.root.scheduler import OUTCOME_DONE, OUTCOME_FAILED, OUTCOME_PUBLISHED, OUTCOME_STOPPED
from semagentic.supervisor.channel_store import set_channel_memory
from semagentic.supervisor.workspace import read_graph
from support import declare_graph

DREAM = {"enabled": True, "model": "gpt-5.6-luna",
         "schedule": {"repeat": "day", "at": "03:00", "timezone": "UTC"}}
SCHEMA = {"profile_sections": ["Timezone"], "fact_categories": ["Meeting"]}


class FakeConversations:
    """Root's conversations as a dream pass uses them. Each dream ends with ``outcome`` unless ``hold``."""

    def __init__(self, outcomes=None, hold=False):
        self.outcomes = outcomes or {}
        self.hold = hold
        self.open = set()
        self.dreams = []
        self.ended = []
        self.started = threading.Event()
        self.dreamer = None

    def open_users(self):
        return set(self.open)

    def run_dream(self, message, workflow, binding, config, limit_seconds):
        self.dreams.append((message, workflow, binding, config))
        self.started.set()
        if not self.hold:
            self.dreamer.dream_finished(self.outcomes.get(binding.user_id, OUTCOME_PUBLISHED), "")

    def end(self, channel, conversation):
        self.ended.append((channel, conversation))
        self.dreamer.dream_finished(OUTCOME_STOPPED, "")

    def dreamed(self):
        return [binding.user_id for _, _, binding, _ in self.dreams]


class Pass:
    """A dreamer over fake conversations, rebuilding indexes for real."""

    def __init__(self, conversations):
        self.conversations = conversations
        self.rebuilt = []
        self.recorded = []
        self.done = threading.Event()
        self.dreamer = Dreamer(conversations, read_graph=read_graph, rebuild=self.rebuild, record=self.record)
        conversations.dreamer = self.dreamer

    def rebuild(self, folder, embedding):
        self.rebuilt.append(folder.name)
        build_index(facts_folder(folder), index_file(folder))

    def record(self, name, outcome, detail):
        self.recorded.append((name, outcome))
        self.done.set()

    def run(self):
        assert self.dreamer.start_pass()
        assert self.done.wait(10)
        return self.recorded[-1]


@pytest.fixture(autouse=True)
def memory_on():
    declare_graph({"assistant": {"can_interact": True, "memory_schema": SCHEMA}}, input="chat_server")
    set_channel_memory("chat_server", {"enabled": True, "dream": DREAM})


def user(account, *facts, built=False):
    user_id = resolve_user(account, "", "c_" + account)
    for text in facts:
        save_fact(user_folder(user_id), FactFields(text=text, category="Meeting"), max_facts=50, source_conv="c")
    if built:
        build_index(facts_folder(user_folder(user_id)), index_file(user_folder(user_id)))
    return user_id


def test_the_dream_is_armed_under_a_name_no_task_schedule_can_have():
    schedule = dream_schedule(memory_settings())

    assert schedule.name == DREAM_SCHEDULE
    with pytest.raises(GraphError):
        Schedule.from_data({**schedule.to_dict(), "name": DREAM_SCHEDULE}, "a task")
    assert dream_schedule(MemoryConfig.from_data({"enabled": True})) is None
    assert dream_schedule(None) is None


def test_a_pass_tidies_only_users_whose_index_is_missing_or_out_of_date():
    current = user("current", "Weekly sync", built=True)
    missing = user("missing", "Dentist on Friday")
    stale = user("stale", "Gym on Monday", built=True)
    save_fact(user_folder(stale), FactFields(text="Gym on Tuesday", category="Meeting"), max_facts=50, source_conv="c")
    conversations = FakeConversations()

    assert Pass(conversations).run() == (DREAM_SCHEDULE, OUTCOME_DONE)
    assert sorted(conversations.dreamed()) == sorted([missing, stale])
    assert current not in conversations.dreamed()


def test_each_dreamed_user_has_their_index_rebuilt():
    first = user("first", "Weekly sync")
    second = user("second", "Dentist on Friday")
    run = Pass(FakeConversations())

    run.run()

    assert sorted(run.rebuilt) == sorted([first, second])
    assert not needs_dream(first) and not needs_dream(second)


def test_a_user_with_an_open_conversation_is_skipped():
    chatting = user("chatting", "Weekly sync")
    idle = user("idle", "Dentist on Friday")
    conversations = FakeConversations()
    conversations.open = {chatting}
    run = Pass(conversations)

    assert run.run() == (DREAM_SCHEDULE, OUTCOME_DONE)
    assert conversations.dreamed() == [idle]
    assert needs_dream(chatting)


def test_a_chat_that_opens_stops_its_users_dream_and_skips_the_rebuild():
    dreaming = user("dreaming", "Weekly sync")
    conversations = FakeConversations(hold=True)
    run = Pass(conversations)

    assert run.dreamer.start_pass()
    assert conversations.started.wait(10)
    run.dreamer.chat_opened(dreaming)

    assert run.done.wait(10)
    assert run.recorded == [(DREAM_SCHEDULE, OUTCOME_DONE)]
    message = conversations.dreams[0][0]
    assert conversations.ended == [(SCHEDULE_CHANNEL, message.conversation)]
    assert run.rebuilt == []
    assert needs_dream(dreaming)


def test_a_failed_dream_fails_the_pass_and_is_not_rebuilt():
    failing = user("failing", "Weekly sync")
    fine = user("fine", "Dentist on Friday")
    run = Pass(FakeConversations(outcomes={failing: OUTCOME_FAILED}))

    assert run.run() == (DREAM_SCHEDULE, OUTCOME_FAILED)
    assert run.rebuilt == [fine]


def test_a_pass_with_memory_off_fails():
    user("someone", "Weekly sync")
    set_channel_memory("chat_server", {"enabled": False})
    conversations = FakeConversations()

    assert Pass(conversations).run() == (DREAM_SCHEDULE, OUTCOME_FAILED)
    assert conversations.dreams == []


def test_a_second_pass_does_not_start_while_one_is_going():
    user("someone", "Weekly sync")
    conversations = FakeConversations(hold=True)
    run = Pass(conversations)

    assert run.dreamer.start_pass()
    assert conversations.started.wait(10)
    assert not run.dreamer.start_pass()
    run.dreamer.stop()
    assert run.done.wait(10)


def test_the_dream_task_is_the_only_task_and_names_no_tools():
    someone = user("someone", "Weekly sync")
    conversations = FakeConversations()
    Pass(conversations).run()

    [(_, workflow, binding, config)] = conversations.dreams
    assert list(workflow.nodes) == [DREAM_TASK]
    assert workflow.nodes[DREAM_TASK].config["allowed_tools"] == []
    assert workflow.nodes[DREAM_TASK].config["model"] == DREAM["model"]
    assert binding.node == DREAM_TASK
    assert binding.user_id == someone
    assert config["permissions"] == "auto"
