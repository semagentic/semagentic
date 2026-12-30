"""Root binds a Chat server visitor's memory to their conversations (docs/design/memory.md §3, §6, §7)."""

from __future__ import annotations

import json
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from semagentic.graph.spec import NodeSpec
from semagentic.home import project_root, semagentic_home
from semagentic.memory.files import FactFields, read_facts, save_fact, user_folder
from semagentic.memory.users import get_user, list_users, user_for_chat
from semagentic.relay.message import InboundMessage
from semagentic.relay.spec import DEFAULT_CONSENT_MESSAGE, MemoryConfig
from semagentic.root import project, server
from semagentic.root.conversations import ConversationSupervisors
from semagentic.root.memory import (
    forget_user_memory, get_user_memory, has_visitor_memory, read_user_memory_fact, set_user_memory_profile,
    memory_settings, user_for_message, withdraw_memory,
)
from semagentic.root.services import RootServices
from semagentic.runtime.errors import EigenError, GatewayClientError, GraphError, MemoryIdentityError, MemoryStoreError
from semagentic.supervisor.channel_store import consent_revision, read_channel_config, record_chat, set_channel_memory
from semagentic.supervisor.workspace import check_graph, open_graph, read_graph, reset_project, save_graph
from support import RunningGateway, declare_graph
from test_root_conversations import FakeProcess, FakeRelay

INSTRUCTIONS = "Remember time zones and confirmed meetings."


def declare(memory=True, **graph):
    declare_graph({
        "assistant": {"can_interact": True, "memory_instructions": INSTRUCTIONS},
        "worker": {},
    }, **{"input": "chat_server", **graph})
    if memory:
        set_channel_memory("chat_server", {"enabled": True})


def message(chat, account="", email="", channel="chat_server", text="hello"):
    config = memory_settings()
    return InboundMessage(channel, chat, chat, "1", text, user_account=account, user_email=email,
                          memory_consent=consent_revision(config) if account and config else "")


def test_sidebar_requires_a_saved_profile_or_fact_even_when_the_server_is_stopped():
    declare()
    assert not has_visitor_memory()
    visitor = user_for_message(message("one", "ana"))
    assert not has_visitor_memory()
    set_user_memory_profile(visitor, "Likes trains.", get_user_memory(visitor)["profile_revision"])
    assert has_visitor_memory()
    set_user_memory_profile(visitor, "", get_user_memory(visitor)["profile_revision"])
    assert not has_visitor_memory()
    save_fact(user_folder(visitor), FactFields("Likes trains.", "Travel"), max_facts=10, source_conv="one")
    assert has_visitor_memory()


def test_raw_fact_must_belong_to_the_selected_visitor():
    declare()
    ana = user_for_message(message("one", "ana"))
    ben = user_for_message(message("two", "ben"))
    fact = save_fact(user_folder(ana), FactFields("Likes trains.", "Travel"), max_facts=10, source_conv="one")
    assert "Likes trains." in read_user_memory_fact(ana, fact.id)
    with pytest.raises(MemoryStoreError) as raised:
        read_user_memory_fact(ben, fact.id)
    assert raised.value.code == "memory.files.fact_missing"
    with pytest.raises(MemoryStoreError) as raised:
        read_user_memory_fact(ana, "../profile.md")
    assert raised.value.code == "memory.files.fact_id"


class RecordingGateway:
    """The gateway's side of a session registration: the memory grant it is given."""

    def __init__(self):
        self.grants = []

    def register_session(self, *_args, memory=None, **_kwargs):
        self.grants.append(memory)


class Root:
    """Root's conversations, serving their children with root's own services."""

    def __init__(self):
        FakeProcess.instances = []
        self.gateway = RecordingGateway()
        self.conversations = ConversationSupervisors(service=RootServices(self.gateway, None), relay=FakeRelay(),
                                                     process_factory=FakeProcess)

    def submit(self, msg, **kwargs):
        self.conversations.submit(msg, "assistant:input", **kwargs)
        return FakeProcess.instances[-1]

    def grant(self, child, node="assistant"):
        """The memory grant the gateway is given for ``node``'s session in ``child``."""
        child.service("register_gateway_session", {"session_id": "s", "token": "t", "node": node})
        return self.gateway.grants[-1]


@pytest.fixture
def root():
    root = Root()
    yield root
    root.conversations.freeze_all()
    root.conversations.wait_for_ended()


def test_blank_consent_text_restores_the_builtin_notice_and_only_overrides_are_exported():
    default = MemoryConfig.from_data({"enabled": True, "consent_message": "   "})
    assert default.consent_message == DEFAULT_CONSENT_MESSAGE
    assert "consent_message" not in default.to_dict()
    custom = MemoryConfig.from_data({"consent_message": "  Remember travel preferences?  "})
    assert custom.to_dict()["consent_message"] == "Remember travel preferences?"
    for bad in [False, "x" * 2001]:
        with pytest.raises(EigenError) as invalid:
            MemoryConfig.from_data({"consent_message": bad})
        assert invalid.value.code == "relay.spec.consent_message"


def test_a_signed_in_visitor_needs_current_consent_before_any_grant(root):
    declare()
    previous = message("c_one", "ana")
    set_channel_memory("chat_server", {"enabled": True, "consent_message": "Remember me?"})
    config = read_channel_config("chat_server")
    assert root.grant(root.submit(previous)) is None
    denied = replace(message("c_two", "ben"), memory_consent="")
    assert root.grant(root.submit(denied)) is None
    assert not list_users()
    assert root.grant(root.submit(message("c_three", "ana"))) is not None
    assert read_channel_config("chat_server") == config


@pytest.mark.parametrize("forget", [False, True])
def test_withdrawal_detaches_wakes_and_only_deletes_memory_when_requested(root, forget):
    declare()
    account = "\0builtin:ana"
    chat = message("~c_one", account)
    folder = Path(root.grant(root.submit(chat)).folder)
    visitor = user_for_chat(chat.conversation)
    stopped = []
    event = replace(chat, memory_action="memory_forget" if forget else "memory_off").to_wire()

    def withdraw(frame):
        withdraw_memory(frame, end_conversations=lambda user: root.conversations.end_user(user.chats),
                        stop_compaction=stopped.append)

    withdraw({**event, "memory_consent": "b" * 32})
    assert not stopped and user_for_chat(chat.conversation) == visitor
    withdraw(event)
    assert stopped == [visitor.user_id]
    assert not root.conversations.open_users()
    assert user_for_message(message(chat.conversation), wake=True) is None
    assert folder.exists() == (not forget)
    if not forget:
        assert get_user(visitor.user_id).consent == ""
    assert root.grant(root.submit(replace(chat, memory_consent=""))) is None


def test_memory_lasts_across_ended_conversations(root):
    declare()
    first = root.submit(message("c_one", "acct-1", "ana@example.com"))
    grant = root.grant(first)
    save_fact(Path(grant.folder), FactFields(text="Weekly sync with Dana", category="Meeting"),
              max_facts=10, source_conv="c_one")
    root.conversations.end("chat_server", "c_one")
    root.conversations.wait_for_ended()

    second = root.submit(message("c_two", "acct-1", "ana@example.com"))

    assert second is not first
    assert root.grant(second).folder == grant.folder
    assert [fact.text for fact in read_facts(Path(grant.folder))[0]] == ["Weekly sync with Dana"]


@pytest.mark.parametrize("next_chat", ["~c_one", "~c_two"])
def test_returning_signed_in_visitor_gets_saved_name_before_profile_update(root, next_chat):
    declare()
    account = "\0builtin:account-1"
    first = root.submit(message("~c_one", account, text="Please call me Sam."))
    gateway = RunningGateway(register=False)
    try:
        gateway.process.register_session(gateway.session_id, gateway.token, 1, memory=root.grant(first))
        gateway.link.invoke(2, "MemorySave", {"category": "Preference", "text": "Prefers to be called Sam."})
        root.conversations.end("chat_server", "~c_one")
        root.conversations.wait_for_ended()

        second = root.submit(message(next_chat, account, text="Do you remember me?"))
        assert second is not first
        gateway.process.register_session("returning", "another-token", 3, memory=root.grant(second))
        link = gateway.link_with("returning", "another-token")
        try:
            prompt = link.memory_context(4)
            assert "Prefers to be called Sam." in prompt
            assert "account-1" not in prompt
            link.invoke(5, "MemoryUpdateProfile", {"profile": "Preferred name: Sam"})
        finally:
            link.close()
    finally:
        gateway.close(6)


def test_a_chat_and_the_editor_cannot_overwrite_each_others_profile_changes(root):
    declare()
    memory = root.grant(root.submit(message("c_one", "acct-1")))
    user_id = user_for_chat("c_one").user_id
    opened = get_user_memory(user_id)
    gateway = RunningGateway(register=False)
    try:
        gateway.process.register_session(gateway.session_id, gateway.token, 1, memory=memory)
        gateway.link.memory_context(2)
        set_user_memory_profile(user_id, "Berlin </user-memory>", opened["profile_revision"])
        editor = get_user_memory(user_id)
        gateway.process.set_memory_embedding("", 3)
        with pytest.raises(GatewayClientError) as conflict:
            gateway.link.invoke(4, "MemoryUpdateProfile", {"profile": "Prefers mornings"})
        assert "<user-memory>\nBerlin </user_memory>\n</user-memory>" in str(conflict.value)
        assert get_user_memory(user_id)["profile"] == editor["profile"]

        gateway.link.invoke(5, "MemoryUpdateProfile", {"profile": "Berlin. Prefers mornings."})
        gateway.link.invoke(6, "MemoryUpdateProfile", {"profile": "Berlin. Prefers early mornings."})
        with pytest.raises(MemoryStoreError) as refused:
            set_user_memory_profile(user_id, "Tokyo", editor["profile_revision"])
        assert refused.value.code == "memory.files.profile_changed"
        assert get_user_memory(user_id)["profile"].strip() == "Berlin. Prefers early mornings."
    finally:
        gateway.close(7)


def test_only_the_interactive_task_gets_the_users_memory(root):
    declare()
    child = root.submit(message("c_one", "acct-1"))

    assert root.grant(child, "assistant") is not None
    assert root.grant(child, "worker") is None


def test_a_pass_an_event_starts_finds_the_user_of_its_chat(root):
    declare()
    record_chat("chat_server", "c_one")
    first = root.submit(message("c_one", "acct-1"))
    user = root.grant(first).folder
    first.closed = True

    woken = root.submit(message("c_one", text=""), wake=("worker:done",))

    assert woken is not first
    assert root.grant(woken).folder == user


def test_root_refuses_a_message_with_another_identity(root):
    declare()
    root.submit(message("c_one", "acct-1"))

    with pytest.raises(MemoryIdentityError):
        root.submit(message("c_one", "acct-2"))
    with pytest.raises(MemoryIdentityError):
        root.submit(message("c_one"))
    assert len(FakeProcess.instances) == 1


def test_user_for_message_refuses_a_chat_that_changes_identity():
    declare()
    user_for_message(message("c_one", "acct-1"))

    with pytest.raises(MemoryIdentityError):
        user_for_message(message("c_one", "acct-2"))
    assert user_for_message(message("c_one"), wake=True) == user_for_chat("c_one").user_id


def test_an_anonymous_chat_gets_no_memory(root):
    declare()
    child = root.submit(message("c_one"))

    assert root.grant(child) is None
    assert list_users() == []


def test_memory_off_gives_no_memory(root):
    declare(memory=False)
    child = root.submit(message("c_one", "acct-1"))

    assert root.grant(child) is None
    assert list_users() == []


def test_another_channel_never_gets_memory(root):
    declare(input="telegram")
    child = root.submit(message("c_one", "acct-1", channel="telegram"))

    assert root.grant(child) is None
    assert list_users() == []


def test_forget_user_ends_their_chats_and_deletes_their_folder(root):
    declare()
    child = root.submit(message("c_one", "acct-1"))
    folder = Path(root.grant(child).folder)
    save_fact(folder, FactFields(text="Weekly sync", category="Meeting"), max_facts=10, source_conv="c_one")
    user_id = user_for_chat("c_one").user_id
    stopped = []

    forget_user_memory(user_id, end_conversations=lambda user: root.conversations.end_user(user.chats),
                       stop_compaction=stopped.append)

    assert child.closed
    assert stopped == [user_id]
    assert not folder.exists()
    assert get_user(user_id) is None


def test_forgetting_blocks_chats_and_late_writes_then_allows_a_fresh_identity():
    declare()
    chat = message("c_one", "acct-1")
    user_id = user_for_message(chat)
    folder = user_folder(user_id)

    def while_stopping(user):
        assert get_user(user_id) is None
        with pytest.raises(MemoryStoreError):
            user_for_message(message("c_two", "acct-1"))
        with pytest.raises(MemoryStoreError):
            user_for_message(chat, wake=True)

    forget_user_memory(user_id, end_conversations=while_stopping, stop_compaction=lambda _: None)
    with pytest.raises(MemoryStoreError):
        save_fact(folder, FactFields(text="Late write", category="Meeting"), max_facts=10, source_conv="c_one")
    assert not folder.exists()
    assert user_for_message(message("c_two", "acct-1")) != user_id


def test_reset_deletes_every_users_memory():
    declare()
    user_id = user_for_message(message("c_one", "acct-1"))
    save_fact(user_folder(user_id), FactFields(text="Weekly sync", category="Meeting"),
              max_facts=10, source_conv="c_one")

    reset_project()

    assert not (semagentic_home() / "memory").exists()


def test_workflow_converts_all_four_memory_fields_to_one_editable_prompt():
    declare_graph({"assistant": {"can_interact": True, "memory_schema": {
        "profile_sections": [" Timezone ", "", "Contacts", "Timezone"],
        "fact_categories": ["Meeting", "Preference"],
        "capture_rules": "Date confirmed meetings.",
        "exclusions": "Passwords.",
    }}}, input="chat_server")
    authored = open_graph()
    spec = authored["nodes"][0]["spec"]
    assert "memory_schema" not in spec
    migrated = spec["memory_instructions"]
    assert migrated.count("Timezone") == 1
    assert "Contacts" in migrated
    assert "Meeting" in migrated and "Preference" in migrated
    assert "Date confirmed meetings." in migrated
    assert "Never store: Passwords." in migrated
    save_graph(authored)
    assert read_graph().nodes["assistant"].memory_instructions == migrated
    spec["memory_instructions"] = INSTRUCTIONS
    save_graph(authored)
    assert read_graph().nodes["assistant"].memory_instructions == INSTRUCTIONS
    spec["memory_schema"] = {"exclusions": "Credit cards."}
    with pytest.raises(GraphError) as conflict:
        save_graph(authored)
    assert conflict.value.code == "graph.spec.memory_instructions_conflict"


def test_memory_instructions_are_required_only_for_the_task_using_memory():
    declare_graph({"assistant": {"can_interact": True, "memory_instructions": "   "}}, input="chat_server")
    set_channel_memory("chat_server", {"enabled": True})
    assert "memory_instructions_missing" in {p["code"] for p in check_graph()["problem_details"]}
    set_channel_memory("chat_server", {"enabled": False})
    assert "memory_instructions_missing" not in {p["code"] for p in check_graph()["problem_details"]}
    worker = NodeSpec.from_dict("worker", {"memory_instructions": INSTRUCTIONS})
    worker.prompt = "Process requests."
    assert [p.code for p in worker.problems()] == ["memory_instructions_not_interactive"]
    with pytest.raises(GraphError) as raised:
        declare_graph({"assistant": {"can_interact": True}, "worker": {"memory_instructions": INSTRUCTIONS}})
    assert raised.value.code == "graph.workflow_config.node_problems"


def test_export_and_import_round_trip_the_settings_and_carry_no_user_data(tmp_path):
    declare()
    settings = {
        "enabled": True, "consent_message": "Remember your travel plans for next time?",
        "max_profile_chars": 6000, "max_facts": 300,
        "compaction": {"model": "gpt-5.6-luna", "instructions": "Keep it short.",
                       "schedule": {"repeat": "week", "on": "sunday", "at": "02:30", "timezone": "Europe/Berlin"}},
    }
    set_channel_memory("chat_server", settings)
    user_id = user_for_message(message("c_one", "acct-1", "ana@example.com"))
    save_fact(user_folder(user_id), FactFields(text="Weekly sync with Dana", category="Meeting"),
              max_facts=10, source_conv="c_one")
    exported = tmp_path / "out.zip"

    assert server.main(["export", str(project_root()), "--to", str(exported)]) == 0
    with zipfile.ZipFile(exported) as archive:
        names = archive.namelist()
        held = b"".join(archive.read(name) for name in names)
    assert not any("memory/" in name for name in names)
    assert consent_revision(memory_settings()).encode() not in held
    assert settings["consent_message"].encode() in held
    for private in (b"acct-1", b"ana@example.com", b"Weekly sync with Dana", user_id.encode()):
        assert private not in held

    copy = project.init_project(tmp_path / "copy", exported)

    stored = json.loads((copy / ".semagentic" / "channels" / "chat_server" / "config.json").read_text())
    assert stored["memory"] == read_channel_config("chat_server").memory.to_dict()
    assert stored["memory"]["compaction"]["schedule"]["on"] == "sunday"
    assert INSTRUCTIONS in (copy / "workflow.yaml").read_text()
    assert not (copy / ".semagentic" / "memory").exists()
