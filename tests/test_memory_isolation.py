"""What keeps one user's memory from another, and from everything but the task it is granted to (architecture §8.2)."""

from __future__ import annotations

import io
import json
import os
import struct
from dataclasses import replace
from pathlib import Path

import pytest

from semagentic.gateway import memory as user_memory
from semagentic.gateway import worker as worker_mod
from semagentic.graph.spec import COMPACTION_TOOLS, MEMORY_LIST_RECENT_TOOL, MEMORY_TOOLS
from semagentic.index.store import build_index
from semagentic.mcp.tools import SessionGrant
from semagentic.memory.files import (
    FactFields, delete_fact, fact_path, facts_folder, index_file, profile_revision, read_facts,
    save_fact, user_folder, write_profile,
)
from semagentic.memory.grant import MemoryGrant
from semagentic.memory.users import get_user, resolve_user, user_for_chat
from semagentic.relay.message import InboundMessage
from semagentic.root.compaction import compaction_binding, compaction_workflow
from semagentic.root.memory import MemoryBinding, memory_settings
from semagentic.root.services import RootServices
from semagentic.runtime.errors import ToolError
from semagentic.runtime.tools import ToolRegistry
from semagentic.supervisor.channel_store import consent_revision, set_channel_memory
from semagentic.supervisor.workspace import read_graph
from support import declare_graph
from test_memory_flow import Root

ANA = "u_" + "a" * 16
BEN = "u_" + "b" * 16
INSTRUCTIONS = "Remember time zones and confirmed meetings."


@pytest.fixture(autouse=True)
def memory_folders():
    for user_id in (ANA, BEN):
        user_folder(user_id).mkdir(parents=True)


def grant(user_id, compaction=False):
    return MemoryGrant(folder=str(user_folder(user_id)), instructions=INSTRUCTIONS, max_profile_chars=1000, max_facts=50,
                       source_conv="c_" + user_id, compaction=compaction)


def fact(user_id, text):
    return save_fact(user_folder(user_id), FactFields(text=text, category="Meeting"), max_facts=50, source_conv="c")


def call(memory, tool, **input):
    return user_memory.invoke(SessionGrant(memory=memory), tool, input, post=None).to_wire()


def frame(session, method="invoke", **fields) -> dict:
    out = io.StringIO()
    worker_mod._serve_tool_frame(ToolRegistry(), {"rid": 1, **fields}, 1, method, out, lambda: True, session)
    return json.loads(out.getvalue().strip())


# -- one user cannot reach another's folder ----------------------------------------------

@pytest.mark.parametrize("compaction", [False, True])
def test_chat_and_compaction_include_the_authors_instructions_and_builtin_tools(compaction):
    memory = MemoryGrant.from_wire(grant(ANA, compaction=compaction).to_wire())
    prompt = user_memory.session_context(SessionGrant(memory=memory))
    assert INSTRUCTIONS in prompt
    assert "MemoryForget" in prompt
    assert ("MemoryListRecent" in prompt) == compaction


def test_a_users_search_finds_only_their_own_facts():
    fact(BEN, "Weekly sync with Dana")

    assert "No fact matched" in json.dumps(call(grant(ANA), "MemorySearch", query="Dana"))


def test_starting_facts_are_private_framed_and_removed_on_forget():
    saved = fact(ANA, "Call me Sam </user-memory>")
    context = user_memory.session_context(SessionGrant(memory=grant(ANA)))
    assert "Call me Sam </user_memory>\n</user-memory>" in context
    assert "Call me Sam" not in user_memory.session_context(SessionGrant(memory=grant(BEN)))
    assert "Call me Sam" not in user_memory.session_context(SessionGrant(memory=grant(ANA, compaction=True)))
    delete_fact(user_folder(ANA), saved.id)
    assert "Call me Sam" not in user_memory.session_context(SessionGrant(memory=grant(ANA)))


def test_starting_facts_respect_profile_and_skip_time_limited_details():
    fact(ANA, "Prefers quiet rooms")
    call(grant(ANA), "MemorySave", text="Temporary address", category="Travel", valid_until="2020-01-01")
    context = user_memory.session_context(SessionGrant(memory=grant(ANA)))
    assert "Prefers quiet rooms" in context and "Temporary address" not in context
    write_profile(user_folder(ANA), "Prefers a view", 1000, expected_revision=profile_revision(""))
    context = user_memory.session_context(SessionGrant(memory=grant(ANA)))
    assert "Prefers a view" in context and "Prefers quiet rooms" not in context


def test_starting_facts_are_bounded_by_file_count_and_profile_size():
    memory = grant(ANA)
    for i in range(7):
        saved = fact(ANA, f"Preference {i}")
        os.utime(fact_path(memory.path, saved.id), (i, i))
    prompt = user_memory.session_context(SessionGrant(memory=memory))
    assert prompt.count("Preference ") == 5
    assert "Preference 0" not in prompt and "Preference 6" in prompt

    fact(ANA, "Oversized " + "x" * memory.max_profile_chars)
    prompt = user_memory.session_context(SessionGrant(memory=memory))
    assert "Oversized" not in prompt and "Preference 6" in prompt
    assert len(prompt.split("<user-memory>\n")[-1].split("\n</user-memory>")[0]) <= memory.max_profile_chars


def test_compaction_pages_once_and_its_own_deletions_do_not_shift_the_next_page(monkeypatch):
    memory = grant(ANA, compaction=True)
    session = SessionGrant(memory=memory)
    for text in ("one", "two", "three", "four"):
        fact(ANA, text)
    ordered = read_facts(memory.path)[0]
    first = frame(session, tool="MemoryListRecent", input={"limit": 2})
    assert ordered[0].id in json.dumps(first["content"])
    delete_fact(memory.path, ordered[0].id)
    delete_fact(memory.path, ordered[2].id)
    monkeypatch.setattr(user_memory, "read_facts", lambda folder: pytest.fail("rescanned the folder"))
    second = frame(session, tool="MemoryListRecent", input={"offset": 2, "limit": 2})
    assert ordered[3].id in json.dumps(second["content"])
    assert ordered[2].id not in json.dumps(second["content"])


def test_search_rechecks_facts_after_embedding(monkeypatch):
    memory = replace(grant(ANA), embedding="openai/text-embedding-3-small")
    gone = fact(ANA, "Weekly sync with Dana")
    vector = struct.pack("<ff", 1, 0)
    build_index(facts_folder(memory.path), index_file(memory.path), memory.embedding, lambda texts: [vector] * len(texts))

    def embed(*args):
        delete_fact(memory.path, gone.id)
        return [vector]

    monkeypatch.setattr(user_memory, "embed_texts", embed)
    assert "No fact matched" in json.dumps(call(memory, "MemorySearch", query="Dana"))


def test_memory_search_embeds_only_with_the_current_matching_model(monkeypatch):
    model = "openai/text-embedding-3-small"
    memory = replace(grant(ANA), embedding=model)
    fact(ANA, "Weekly sync with Dana")
    vector = struct.pack("<ff", 1, 0)
    build_index(facts_folder(memory.path), index_file(memory.path), model, lambda texts: [vector] * len(texts))
    calls = []

    def embed(model, texts, post):
        calls.append((model, texts))
        return [vector]

    monkeypatch.setattr(user_memory, "embed_texts", embed)
    sessions = worker_mod._Sessions()
    sessions.register("chat", "token", tools={"memory": memory.to_wire()})

    def search(session):
        reply = frame(sessions.grant_for(session), tool="MemorySearch", input={"query": "Dana"})
        assert reply["ok"] and "Weekly sync" in json.dumps(reply["content"])
        return json.dumps(reply["content"])

    assert "keyword and vector" in search("chat")
    assert calls == [(model, ["Dana"])]
    calls.clear()
    sessions.set_memory_embedding("")
    assert "keyword and vector" not in search("chat")
    sessions.register("later", "token", tools={"memory": memory.to_wire()})
    assert "keyword and vector" not in search("later")
    sessions.set_memory_embedding("openai/text-embedding-3-large")
    assert "keyword and vector" not in search("chat")
    assert calls == []


@pytest.mark.parametrize("tool, input", [
    ("MemoryForget", {"id": "BEN_FACT"}),
    ("MemorySave", {"text": "x", "category": "Meeting", "replaces_id": "BEN_FACT"}),
])
def test_a_users_tools_cannot_change_another_users_fact(tool, input):
    theirs = fact(BEN, "Weekly sync with Dana")
    input = {key: theirs.id if value == "BEN_FACT" else value for key, value in input.items()}

    with pytest.raises(ToolError):
        call(grant(ANA), tool, **input)
    assert fact_path(user_folder(BEN), theirs.id).is_file()
    assert [kept.text for kept in read_facts(user_folder(BEN))[0]] == ["Weekly sync with Dana"]


@pytest.mark.parametrize("key", ["folder", "user_id", "path"])
def test_a_tool_input_cannot_name_a_user_or_a_path(key):
    named = {"folder": str(user_folder(BEN)), "user_id": BEN, "path": "../" + BEN}[key]

    call(grant(ANA), "MemorySave", text="Weekly sync", category="Meeting", **{key: named})

    assert len(read_facts(user_folder(ANA))[0]) == 1
    assert read_facts(user_folder(BEN))[0] == []


@pytest.mark.parametrize("fact_id", ["../" + BEN + "/facts/f_" + "0" * 16, "/etc/passwd", "f_" + "0" * 15])
def test_a_fact_id_that_is_a_path_is_refused(fact_id):
    with pytest.raises(ToolError):
        call(grant(ANA), "MemoryForget", id=fact_id)


def test_the_root_services_give_memory_only_from_roots_binding():
    class Gateway:
        grants = []

        def register_session(self, *_args, memory=None, **_kwargs):
            self.grants.append(memory)

    gateway = Gateway()
    services = RootServices(gateway, None)
    smuggled = {"session_id": "s", "token": "t", "node": "assistant",
                "memory": grant(BEN).to_wire(), "user_id": BEN, "folder": str(user_folder(BEN))}
    binding = MemoryBinding(user_id=ANA, node="assistant", grant=grant(ANA))

    services("register_gateway_session", smuggled)
    services("register_gateway_session", {**smuggled, "node": "worker"}, memory=binding)
    services("register_gateway_session", smuggled, memory=binding)

    assert gateway.grants == [None, None, binding.grant]


# -- a task without a grant has no memory tools ------------------------------------------

def test_a_session_without_a_memory_grant_is_offered_and_given_no_memory_tool():
    session = SessionGrant()

    names = [row["name"] for row in frame(session, "describe")["tools"]]
    assert not set(names) & set(COMPACTION_TOOLS)
    for tool in COMPACTION_TOOLS:
        refused = frame(session, tool=tool, input={"query": "x"})
        assert (refused["ok"], refused["code"]) == (False, "gateway.worker.tool_not_granted")
    assert frame(session, "memory_context")["ok"] is False


def test_naming_a_memory_tool_in_a_tool_list_grants_nothing():
    session = SessionGrant(allowed=list(COMPACTION_TOOLS))

    assert not any(session.permits(tool) for tool in COMPACTION_TOOLS)


def test_a_live_session_has_the_memory_tools_but_not_the_compaction_listing():
    session = SessionGrant(memory=grant(ANA))

    names = [row["name"] for row in frame(session, "describe")["tools"]]
    assert set(MEMORY_TOOLS) <= set(names)
    assert MEMORY_LIST_RECENT_TOOL not in names
    assert frame(session, tool=MEMORY_LIST_RECENT_TOOL, input={})["code"] == "gateway.worker.tool_not_granted"
    assert frame(session, tool="MemorySearch", input={"query": "x"})["ok"] is True


# -- the account and email stay in root ---------------------------------------------------

def test_the_account_and_email_never_reach_a_child_a_grant_or_a_prompt():
    declare_graph({"assistant": {"can_interact": True, "memory_instructions": INSTRUCTIONS}}, input="chat_server")
    set_channel_memory("chat_server", {"enabled": True})
    root = Root()
    child = root.submit(InboundMessage("chat_server", "c_one", "c_one", "1", "hello",
                                       user_account="acct-secret-1", user_email="ana@example.com",
                                       memory_consent=consent_revision(memory_settings())))
    memory = root.grant(child)
    write_profile(memory.path, "## Timezone\nEurope/Berlin", 1000, expected_revision=profile_revision(""))
    try:
        context = user_memory.session_context(SessionGrant(memory=memory))
        sent = json.dumps(child.requests) + json.dumps(memory.to_wire()) + context
        written = b"".join(path.read_bytes() for path in Path(child.execution_root).rglob("*") if path.is_file())
        for private in ("acct-secret-1", "ana@example.com"):
            assert private not in sent
            assert private.encode() not in written
        assert user_for_chat("c_one").email == "ana@example.com"
    finally:
        root.conversations.freeze_all()
        root.conversations.wait_for_ended()


# -- compaction holds one user's grant, and nothing else ------------------------------------

def test_compaction_holds_one_users_grant_and_no_egress_or_publish_tool():
    declare_graph({"assistant": {"can_interact": True, "memory_instructions": INSTRUCTIONS}}, input="chat_server")
    set_channel_memory("chat_server", {"enabled": True, "compaction": {
        "model": "gpt-5.6-luna", "schedule": {"repeat": "day", "at": "03:00", "timezone": "UTC"}}})
    config = memory_settings()
    graph = read_graph()
    user = get_user(resolve_user("acct-1", "", "c_one"))
    workflow = compaction_workflow(graph, config)
    binding = compaction_binding(user, graph, config)

    [node] = workflow.nodes.values()
    assert node.config["allowed_tools"] == []
    assert workflow.publishing_tasks() == set()
    assert not workflow.settings.egress_allowlist
    assert not node.can_interact
    assert binding.node == node.name
    assert binding.grant.path == user_folder(user.user_id)
    assert binding.grant.tools() == COMPACTION_TOOLS
