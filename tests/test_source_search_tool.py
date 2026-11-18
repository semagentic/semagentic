"""``DocumentSearch`` at the gateway: who is offered it, what it may search, and what a build may ask.

The tool is served by the gateway because embedding a query spends the user's
key. These tests hold the grants around it:

**A task has the tool by having an index.** A session with no index is not
offered it and cannot call it. A task whose tool list leaves it out cannot
either.

**A session searches the indexes root named for it.** A call names a folder, and
a folder the grant does not hold is refused, so one task cannot search another's.

**Only a build's session may ask for embeddings.** A sandbox's session names no
embedding model, so it cannot spend the key on text of its choosing.
"""

from __future__ import annotations

import base64
import io
import json
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.gateway import worker as worker_mod  # noqa: E402
from semagentic.graph.spec import DOCUMENT_SEARCH_TOOL  # noqa: E402
from semagentic.index.embed import embedding_model  # noqa: E402
from semagentic.index.store import build_index  # noqa: E402
from semagentic.mcp.tools import SessionGrant  # noqa: E402
from semagentic.runtime.errors import GatewaySessionError, ProviderError  # noqa: E402
from semagentic.runtime.tools import Tool, ToolRegistry  # noqa: E402

MODEL = "openai/text-embedding-3-small"


class _Search(Tool):
    name = "WebSearch"
    description = "search"

    def call(self, input: dict) -> str:
        return "results"


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(_Search())
    return registry


def _vector(text: str) -> bytes:
    """Points one way for text about refunds and another for everything else."""
    about = any(word in text.lower() for word in ("refund", "money"))
    return struct.pack("<2f", 1.0 if about else 0.0, 0.0 if about else 1.0)


def _embedding_reply(body: dict) -> dict:
    return {"data": [
        {"index": at, "embedding": base64.b64encode(_vector(text)).decode()}
        for at, text in enumerate(body["input"])
    ]}


@pytest.fixture
def indexes(tmp_path):
    """Two indexed folders: ``docs`` with vectors, ``faq`` keyword only."""
    docs = tmp_path / "sources" / "docs"
    docs.mkdir(parents=True)
    (docs / "policy.md").write_text("# Refunds\nThe refund window is 30 days.\n\n# Hours\nOpen nine to five.\n", encoding="utf-8")
    faq = tmp_path / "sources" / "faq"
    faq.mkdir()
    (faq / "faq.txt").write_text("Parking is behind the building.\n", encoding="utf-8")
    paths = {"docs": tmp_path / "docs.sqlite", "faq": tmp_path / "faq.sqlite"}
    build_index(docs, paths["docs"], MODEL, lambda texts: [_vector(text) for text in texts])
    build_index(faq, paths["faq"])
    return paths


def _grant(indexes, allowed=None, names=("docs", "faq")) -> SessionGrant:
    return SessionGrant.from_wire({
        "allowed": allowed,
        "indexes": [{"name": name, "path": str(indexes[name])} for name in names],
    })


def _frame(grant, method="invoke", **fields) -> dict:
    out = io.StringIO()
    worker_mod._serve_tool_frame(_registry(), {"rid": 1, **fields}, 1, method, out, lambda: True, grant)
    return json.loads(out.getvalue().strip())


def _search(grant, **input) -> dict:
    return _frame(grant, tool=DOCUMENT_SEARCH_TOOL, input=input)


@pytest.fixture
def embeddings(monkeypatch):
    """Answer embedding requests in place of the provider, and record each one."""
    asked = []

    def post(url, body):
        asked.append((url, body))
        return _embedding_reply(body)

    monkeypatch.setattr(worker_mod, "_post_json", post)
    return asked


@pytest.fixture
def no_embeddings(monkeypatch):
    def post(url, body):
        raise ProviderError("HTTP 401", code="test.no_key")

    monkeypatch.setattr(worker_mod, "_post_json", post)


def _described(grant) -> dict:
    return {tool["name"]: tool for tool in _frame(grant, method="describe")["tools"]}


# -- who is offered the tool ------------------------------------------------

def test_a_session_with_an_index_is_offered_the_tool_for_its_own_folders(indexes):
    tools = _described(_grant(indexes, allowed=["DocumentSearch"]))
    tool = tools["DocumentSearch"]

    assert "SourceSearch" not in tools
    assert tool["input_schema"]["properties"]["folder"]["enum"] == ["docs", "faq"]
    assert tool["requires_approval"] is False


def test_a_session_with_no_index_is_not_offered_the_tool_and_cannot_call_it():
    grant = SessionGrant.from_wire({"allowed": None})

    assert DOCUMENT_SEARCH_TOOL not in _described(grant)
    assert _search(grant, query="refund")["ok"] is False


def test_a_task_whose_tool_list_leaves_the_tool_out_cannot_search(indexes):
    grant = _grant(indexes, allowed=["WebSearch"])

    assert DOCUMENT_SEARCH_TOOL not in _described(grant)
    assert _search(grant, query="refund")["ok"] is False


def test_a_grant_whose_indexes_are_malformed_registers_nothing():
    for indexes in ("docs", [{"name": "docs"}], [{"name": "docs", "path": 3}]):
        with pytest.raises(GatewaySessionError):
            SessionGrant.from_wire({"allowed": None, "indexes": indexes})


# -- what a search returns ----------------------------------------------------

def test_a_search_returns_the_passage_with_its_folder_file_and_lines(indexes, embeddings):
    reply = _search(_grant(indexes), query="parking", folder="faq")

    assert reply["ok"] is True
    assert "faq/faq.txt lines 1-1" in reply["content"]
    assert "Parking is behind the building." in reply["content"]


def test_a_query_is_embedded_with_the_model_its_index_was_built_with(indexes, embeddings):
    reply = _search(_grant(indexes), query="money back", folder="docs")

    # No word of the query is in the folder, so only the vector could find it.
    assert "The refund window is 30 days." in reply["content"]
    model = embedding_model(MODEL)
    assert [(url, body["model"], body["input"]) for url, body in embeddings] == [(model.url, model.model, ["money back"])]


def test_a_keyword_index_is_searched_without_an_embedding_request(indexes, embeddings):
    _search(_grant(indexes), query="parking", folder="faq")

    assert embeddings == []


def test_leaving_the_folder_out_searches_every_indexed_folder(indexes, embeddings):
    grant = _grant(indexes)

    assert "docs/policy.md" in _search(grant, query="refund")["content"]
    assert "faq/faq.txt" in _search(grant, query="parking")["content"]


def test_a_folder_the_session_was_not_granted_is_refused(indexes, embeddings):
    grant = _grant(indexes, names=("faq",))

    assert _search(grant, query="refund", folder="docs")["ok"] is False
    # Nor is it searched when no folder is named.
    assert "policy.md" not in _search(grant, query="refund")["content"]
    # A folder is a name in the grant, never a path to an index file.
    assert _search(grant, query="refund", folder=str(indexes["docs"]))["ok"] is False


def test_a_failed_embedding_request_still_answers_by_keyword(indexes, no_embeddings):
    reply = _search(_grant(indexes), query="refund window", folder="docs")

    assert reply["ok"] is True
    assert "The refund window is 30 days." in reply["content"]


def test_an_index_that_was_never_built_fails_no_call(indexes, embeddings, tmp_path):
    grant = SessionGrant.from_wire({"indexes": [
        {"name": "missing", "path": str(tmp_path / "missing.sqlite")},
        {"name": "faq", "path": str(indexes["faq"])},
    ]})

    reply = _search(grant, query="parking")

    assert reply["ok"] is True
    assert "faq/faq.txt" in reply["content"]


def test_the_number_of_passages_is_capped(indexes, embeddings):
    reply = _search(_grant(indexes), query="refund hours parking open", max_results=1)

    assert reply["content"].count("\n[") == 1


def test_an_empty_query_is_refused(indexes):
    assert _search(_grant(indexes), query="  ")["ok"] is False
    assert _search(_grant(indexes))["ok"] is False


# -- embeddings for a build ---------------------------------------------------

def test_a_build_session_is_answered_one_vector_for_each_text(embeddings):
    grant = SessionGrant.from_wire({"allowed": [], "embedding": MODEL})

    reply = _frame(grant, method="embed", texts=["refund policy", "opening hours"])

    assert [base64.b64decode(vector) for vector in reply["result"]["vectors"]] == [
        _vector("refund policy"), _vector("opening hours"),
    ]
    # The reply is the vectors, which the log has no use for.
    assert reply["unlogged"] is True


def test_a_session_that_was_not_registered_to_build_cannot_ask_for_embeddings(indexes, embeddings):
    reply = _frame(_grant(indexes), method="embed", texts=["anything"])

    assert reply["ok"] is False
    assert embeddings == []


def test_a_build_session_may_call_no_tool(embeddings):
    grant = SessionGrant.from_wire({"allowed": [], "embedding": MODEL})

    assert _frame(grant, tool="WebSearch", input={"query": "x"})["ok"] is False


def test_embeddings_are_asked_for_on_the_tool_channel_and_not_the_control_pipe():
    assert "embed" in worker_mod._TOOL_METHODS
