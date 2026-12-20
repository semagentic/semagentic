"""A task's source folders as a client manages them: upload, index, and what a session is granted.

A data source is a folder under ``docs/<task>/``, uploaded from the editor,
that an author may have indexed. These tests hold what root guarantees:

**A client names a task and a folder, never a path.** An upload lands below the
task's own sources or nowhere.

**Root builds the index and holds no key.** The vectors come from the gateway,
and a build that needs a key which is not stored asks for nothing.

**A session is granted its own task's indexes.** Root names each index file from
the task's name, so a caller cannot point a session at another task's.
"""

from __future__ import annotations

import struct
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.graph.spec import DOCUMENT_SEARCH_TOOL, NodeSpec  # noqa: E402
from semagentic.index.store import MAX_FILE_BYTES, index_embedding, index_path, search_index  # noqa: E402
from semagentic.root.sources import SourcesAdmin  # noqa: E402
from semagentic.runtime.errors import EigenError, GatewayClientError, GraphError  # noqa: E402
from semagentic.supervisor.gateway_process import GatewayProcess  # noqa: E402
from semagentic.supervisor.models import known_models_path  # noqa: E402
from semagentic.supervisor.workspace import (  # noqa: E402
    check_graph,
    node_source_dir,
    read_graph,
    rename_node,
    save_graph,
    source_problems,
)

NODE = "analyst"
MODEL = "openai/text-embedding-3-small"


class _Gateway:
    """Stands in for the gateway: says whether a key is stored, and answers a build's embeddings."""

    def __init__(self, key_present=True):
        self.key_present = key_present
        self.builds = []

    def secret_present(self, rid, name):
        return self.key_present

    @contextmanager
    def embedder(self, model, rid, proxy=""):
        self.builds.append((model, proxy))
        yield lambda texts: [struct.pack("<2f", 1.0, float(len(text) % 7)) for text in texts]


class _Proxy:
    """Stands in for the egress proxy, recording the sessions a build opens and closes."""

    def __init__(self):
        self.allowed = {}
        self.ended = []

    def register_session(self, session_id, token, allowlist=None):
        self.allowed[session_id] = list(allowlist or [])

    def gateway_proxy_url(self, session_id, token):
        return f"http://{session_id}@proxy"

    def end_session(self, session_id):
        self.ended.append(session_id)


def _save(*names, **spec) -> None:
    save_graph({
        "nodes": [{"name": name, "spec": {"kind": "agent", **spec}, "prompt": f"You are {name}."} for name in names],
        "edges": [],
    })


@pytest.fixture
def admin():
    _save(NODE)
    return SourcesAdmin(_Gateway())


def _upload(admin, source="docs", path="guide.md", text="# Guide\nThe refund window is 30 days.\n", node=NODE):
    return admin.handle("add_source_file", {"node": node, "source": source, "path": path, "text": text}, 1)


def _listed(admin, node=NODE) -> dict:
    return {source["name"]: source for source in admin.handle("list_sources", {"node": node}, 1)["sources"]}


def _settled(admin, source="docs", node=NODE) -> dict:
    """The source as listed once no build of its index is running."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        listed = _listed(admin, node)[source]
        if (listed["build"] or {}).get("state") != "building":
            return listed
        time.sleep(0.01)
    raise AssertionError(f"the index of {source} was still being built after 10 seconds")


def _build(admin, source="docs", node=NODE, **params) -> dict:
    """Start a build and wait for it to end. Returns the source as then listed."""
    admin.handle("build_source_index", {"node": node, "source": source, **params}, 1)
    return _settled(admin, source, node)


# -- uploading --------------------------------------------------------------

def test_an_uploaded_file_lands_in_the_tasks_own_source_folder(admin):
    _upload(admin, path="handbook/guide.md")

    stored = node_source_dir(NODE) / "docs" / "handbook" / "guide.md"
    assert stored.read_text(encoding="utf-8").startswith("# Guide")
    assert _listed(admin)["docs"]["files"] == 1


@pytest.mark.parametrize("path", [
    "../escape.md", "a/../../escape.md", "/etc/passwd.md", "a\\b.md", "a//b.md", ".hidden.md",
    ".git/config.md", "", "a/./b.md", "c:evil.md", " padded.md",
])
def test_a_path_that_is_not_a_plain_one_below_the_folder_is_refused(admin, path):
    with pytest.raises(EigenError):
        _upload(admin, path=path)

    assert not (node_source_dir(NODE) / "docs").exists()
    assert not (node_source_dir(NODE).parent / "escape.md").exists()


@pytest.mark.parametrize("source", ["../other", "Docs", "", "a/b", ".", None])
def test_a_source_name_that_is_not_a_folder_name_is_refused(admin, source):
    with pytest.raises(EigenError):
        _upload(admin, source=source)


def test_a_file_that_is_not_markdown_or_text_is_refused(admin):
    with pytest.raises(EigenError):
        _upload(admin, path="run.sh", text="rm -rf /\n")


def test_a_file_larger_than_an_index_reads_is_refused(admin):
    with pytest.raises(EigenError):
        _upload(admin, text="x" * (MAX_FILE_BYTES + 1))


def test_a_task_that_was_never_saved_has_no_sources(admin):
    for node in ("stranger", "../analyst", None):
        with pytest.raises(EigenError):
            _upload(admin, node=node)
        with pytest.raises(EigenError):
            admin.handle("list_sources", {"node": node}, 1)


def test_an_upload_does_not_write_through_a_link_in_the_folder(admin, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (node_source_dir(NODE) / "docs").symlink_to(outside, target_is_directory=True)

    with pytest.raises(EigenError):
        _upload(admin)

    assert list(outside.iterdir()) == []


def test_only_folders_are_listed_as_sources(admin):
    _upload(admin)
    (node_source_dir(NODE) / "loose.py").write_text("print('hi')\n", encoding="utf-8")

    assert list(_listed(admin)) == ["docs"]


def test_document_listing_and_reads_use_paths_relative_to_the_source(admin):
    guide = "# Guide\n\n**Markdown** and café.\n"
    _upload(admin, path="handbook/guide.md", text=guide)
    _upload(admin, path="FAQ.txt", text="A plain answer.\n")
    folder = node_source_dir(NODE) / "docs"
    (folder / ".private.md").write_text("hidden", encoding="utf-8")
    (folder / "example.py").write_text("pass", encoding="utf-8")

    assert _listed(admin)["docs"]["file_paths"] == ["FAQ.txt", "handbook/guide.md"]
    assert admin.handle("read_source_file", {
        "node": NODE, "source": "docs", "path": "handbook/guide.md",
    }, 1) == {"text": guide}


def test_document_reads_refuse_links_invalid_paths_and_oversized_files(admin, tmp_path):
    _upload(admin)
    folder = node_source_dir(NODE) / "docs"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "guide.md").write_text("outside", encoding="utf-8")
    (folder / "linked.md").symlink_to(outside / "guide.md")
    (folder / "linked-folder").symlink_to(outside, target_is_directory=True)
    (folder / "large.md").write_bytes(b"x" * (MAX_FILE_BYTES + 1))

    assert _listed(admin)["docs"]["file_paths"] == ["guide.md"]
    for path in ("linked.md", "linked-folder/guide.md", "large.md", "../guide.md", "missing.md"):
        with pytest.raises(EigenError):
            admin.handle("read_source_file", {"node": NODE, "source": "docs", "path": path}, 1)


# -- indexing -----------------------------------------------------------------

def test_a_folder_is_not_indexed_until_it_is_built(admin):
    _upload(admin)
    assert _listed(admin)["docs"]["index"] is None

    _build(admin)

    index = _listed(admin)["docs"]["index"]
    assert (index["chunks"], index["embedding"], index["stale"]) == (1, "", False)
    assert [hit.path for hit in search_index(index_path(NODE, "docs"), "refund", 3)] == ["guide.md"]
    # Keyword search asks the gateway for nothing.
    assert admin.gateway.builds == []


def test_uploading_another_file_makes_the_index_out_of_date(admin):
    _upload(admin)
    _build(admin)

    _upload(admin, path="more.md", text="More.\n")

    assert _listed(admin)["docs"]["index"]["stale"] is True


def test_a_build_with_an_embedding_model_gets_its_vectors_from_the_gateway(admin):
    _upload(admin)

    _build(admin, embedding=MODEL)

    assert admin.gateway.builds == [(MODEL, "")]
    assert index_embedding(index_path(NODE, "docs")) == MODEL


def test_a_build_reaches_only_the_embedding_models_host_and_gives_the_proxy_session_back():
    _save(NODE)
    proxy = _Proxy()
    admin = SourcesAdmin(_Gateway(), proxy)
    _upload(admin)

    _build(admin, embedding=MODEL)

    (session_id, allowlist), = proxy.allowed.items()
    assert allowlist == ["api.openai.com"]
    assert proxy.ended == [session_id]
    assert admin.gateway.builds == [(MODEL, f"http://{session_id}@proxy")]


def test_a_build_whose_key_is_not_stored_asks_the_gateway_for_nothing():
    _save(NODE)
    admin = SourcesAdmin(_Gateway(key_present=False))
    _upload(admin)

    with pytest.raises(EigenError):
        admin.handle("build_source_index", {"node": NODE, "source": "docs", "embedding": MODEL}, 1)

    assert admin.gateway.builds == []
    assert _listed(admin)["docs"]["build"] is None
    assert not index_path(NODE, "docs").exists()


def test_an_embedding_model_this_build_does_not_know_is_refused(admin):
    _upload(admin)

    with pytest.raises(EigenError):
        admin.handle("build_source_index", {"node": NODE, "source": "docs", "embedding": "nobody/none"}, 1)


def test_the_models_an_index_may_use_are_listed_with_whether_their_key_is_stored(admin):
    models = admin.handle("list_sources", {"node": NODE}, 1)["embedding_models"]

    assert [(model["id"], model["secret_present"]) for model in models] == [
        (MODEL, True), ("openai/text-embedding-3-large", True),
    ]


_EMBEDDINGS = """models:
  - provider: OpenAI
    model: gpt-x
    context_window: 1000
    max_output_tokens: 100
    default_output_tokens: 100
    cached_input_price: 0.01
  - provider: OpenAI
    model: openai/embed-cheap
    kind: embedding
    label: embed-cheap
    input_price: 0.02
  - provider: OpenAI
    model: openai/embed-dear
    kind: embedding
    cost_band: 3
  - provider: Nobody
    model: nobody/embed
    kind: embedding
    input_price: 0.01
"""


def test_the_models_offered_are_the_project_lists_embedding_entries_a_provider_here_serves(admin):
    known_models_path().write_text(_EMBEDDINGS, encoding="utf-8")

    models = admin.handle("list_sources", {"node": NODE}, 1)["embedding_models"]

    assert [(m["id"], m["label"], m["provider"], m["secret"], m.get("cost_band"), m.get("input_price"))
            for m in models] == [
        ("openai/embed-cheap", "embed-cheap", "OpenAI", "OPENAI_API_KEY", 1, 0.02),
        ("openai/embed-dear", "openai/embed-dear", "OpenAI", "OPENAI_API_KEY", 3, None),
    ]


@pytest.mark.parametrize("model", [MODEL, "nobody/embed", "gpt-x"])
def test_a_model_the_project_list_does_not_offer_is_refused_before_a_build(admin, model):
    known_models_path().write_text(_EMBEDDINGS, encoding="utf-8")
    _upload(admin)

    with pytest.raises(EigenError) as raised:
        admin.handle("build_source_index", {"node": NODE, "source": "docs", "embedding": model}, 1)
    assert raised.value.code == "root.sources.unknown_embedding_model"
    assert admin.gateway.builds == []


def test_removing_an_index_keeps_the_files_and_deleting_a_source_takes_both(admin):
    _upload(admin)
    _build(admin)

    admin.handle("remove_source_index", {"node": NODE, "source": "docs"}, 1)
    assert not index_path(NODE, "docs").exists()
    assert (node_source_dir(NODE) / "docs" / "guide.md").is_file()

    _build(admin)
    admin.handle("delete_source", {"node": NODE, "source": "docs"}, 1)
    assert not (node_source_dir(NODE) / "docs").exists()
    assert not index_path(NODE, "docs").exists()
    assert _listed(admin) == {}


def test_a_source_that_is_not_there_cannot_be_built_or_deleted(admin):
    for method in ("build_source_index", "remove_source_index", "delete_source"):
        with pytest.raises(EigenError):
            admin.handle(method, {"node": NODE, "source": "nothing"}, 1)


def test_one_tasks_sources_are_not_anothers():
    _save(NODE, "reviewer")
    admin = SourcesAdmin(_Gateway())
    _upload(admin)
    _build(admin)

    assert _listed(admin, "reviewer") == {}
    with pytest.raises(EigenError):
        admin.handle("build_source_index", {"node": "reviewer", "source": "docs"}, 1)


# -- a build runs after its request is answered ---------------------------------

class _HeldGateway(_Gateway):
    """A gateway whose embeddings wait until the test lets them through, or fail."""

    def __init__(self, fail=False):
        super().__init__()
        self.release = threading.Event()
        self.fail = fail

    @contextmanager
    def embedder(self, model, rid, proxy=""):
        def embed(texts):
            assert self.release.wait(10)
            if self.fail:
                raise GatewayClientError("HTTP 500 from the provider", code="test.provider_failed")
            return [struct.pack("<2f", 1.0, 0.0) for _ in texts]

        yield embed


@pytest.fixture
def held():
    _save(NODE)
    admin = SourcesAdmin(_HeldGateway())
    _upload(admin)
    yield admin
    admin.gateway.release.set()


def test_a_build_is_answered_when_it_starts_and_listed_as_building_until_it_ends(held):
    reply = held.handle("build_source_index", {"node": NODE, "source": "docs", "embedding": MODEL}, 1)

    assert reply["sources"][0]["build"] == {"state": "building"}
    assert _listed(held)["docs"]["index"] is None

    held.gateway.release.set()
    done = _settled(held)

    assert done["build"] is None
    assert done["index"]["embedding"] == MODEL


def test_an_index_being_built_is_not_built_twice_removed_or_deleted(held):
    held.handle("build_source_index", {"node": NODE, "source": "docs", "embedding": MODEL}, 1)

    for method in ("build_source_index", "remove_source_index", "delete_source"):
        with pytest.raises(EigenError):
            held.handle(method, {"node": NODE, "source": "docs"}, 1)
    with pytest.raises(EigenError) as raised:
        held.delete_node({"name": NODE})
    assert raised.value.code == "root.sources.task_build_in_progress"

    held.gateway.release.set()
    assert _settled(held)["index"] is not None
    assert (node_source_dir(NODE) / "docs" / "guide.md").is_file()
    held.delete_node({"name": NODE})
    assert not node_source_dir(NODE).exists()
    assert not index_path(NODE, "docs").exists()


def test_a_file_can_be_uploaded_while_an_index_is_built_and_makes_it_out_of_date(held):
    held.handle("build_source_index", {"node": NODE, "source": "docs", "embedding": MODEL}, 1)

    _upload(held, path="late.md", text="Late.\n")
    held.gateway.release.set()

    # Either the build read the file or it did not, and the listing says which.
    done = _settled(held)["index"]
    assert done["stale"] is (done["files"] == 1)


def test_a_build_that_fails_is_listed_with_its_error_and_leaves_the_last_index_in_place():
    _save(NODE)
    admin = SourcesAdmin(_HeldGateway(fail=True))
    _upload(admin)
    _build(admin)
    admin.gateway.release.set()

    failed = _build(admin, embedding=MODEL)

    assert (failed["build"]["state"], failed["build"]["code"]) == ("failed", "test.provider_failed")
    assert failed["build"]["error"]
    # The keyword index built before is still the one searches read.
    assert failed["index"]["embedding"] == ""
    assert [hit.path for hit in search_index(index_path(NODE, "docs"), "refund", 3)] == ["guide.md"]

    # A build that works clears the failure.
    assert _build(admin)["build"] is None


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_defect_in_a_build_is_listed_and_not_lost_with_its_thread(monkeypatch):
    from semagentic.root import sources as sources_mod

    _save(NODE)
    admin = SourcesAdmin(_Gateway())
    _upload(admin)
    monkeypatch.setattr(sources_mod, "build_index", lambda *args, **kwargs: 1 / 0)

    failed = _build(admin)
    # The thread ends on the error after recording it. Waited for here, so the
    # error is this test's and not whichever test runs next.
    for thread in threading.enumerate():
        if thread.name == "index-build":
            thread.join(10)

    assert failed["build"]["state"] == "failed"
    assert failed["build"]["code"].startswith("root.sources.")


# -- the task's own record of what is indexed ---------------------------------

def test_the_sources_a_task_needs_are_saved_with_the_workflow_and_read_back():
    _save(NODE, sources=[{"name": "docs", "index": {"embedding": MODEL}}, {"name": "faq", "index": {}}, {"name": "templates"}])

    spec = read_graph().nodes[NODE]

    assert [(source.name, source.indexed, source.embedding) for source in spec.sources] == [
        ("docs", True, MODEL), ("faq", True, ""), ("templates", False, ""),
    ]
    assert [source.name for source in spec.indexed_sources] == ["docs", "faq"]
    # Written back as it was read, and not at all for a task with none.
    assert spec.to_dict()["sources"] == [
        {"name": "docs", "index": {"embedding": MODEL}}, {"name": "faq", "index": {}}, {"name": "templates"},
    ]
    assert "sources" not in NodeSpec.from_dict("plain", {}).to_dict()


@pytest.mark.parametrize("sources", [
    "docs", ["docs"], [{"name": "../docs"}], [{"name": "docs", "index": "yes"}],
    [{"name": "docs", "index": {"embedding": 3}}], [{"name": "docs"}, {"name": "docs"}], [{"source": "docs"}],
])
def test_a_source_entry_that_names_no_folder_is_refused(sources):
    with pytest.raises(GraphError):
        NodeSpec.from_dict(NODE, {"sources": sources})


def test_a_task_that_searches_a_source_and_a_tool_list_that_leaves_the_search_out_is_a_problem():
    def problems(sources, **config):
        return NodeSpec.from_dict(NODE, {"sources": sources, "config": config}).problems(check_prompt=False)

    searched = [{"name": "docs", "index": {}}]
    assert problems(searched) == []
    assert problems(searched, allowed_tools=["Emit", DOCUMENT_SEARCH_TOOL]) == []
    assert len(problems(searched, allowed_tools=["Emit"])) == 1
    assert len(problems(searched, disallowed_tools=[DOCUMENT_SEARCH_TOOL])) == 1
    # A source the task only reads needs no search tool.
    assert problems([{"name": "docs"}], allowed_tools=["Emit"]) == []


# -- whether the sources a workflow lists are here ------------------------------

def _source_codes() -> list:
    return [(problem.code, problem.params["source"]) for problem in source_problems(read_graph())]


def test_a_listed_source_with_no_files_is_a_problem_until_they_are_uploaded(admin):
    _save(NODE, sources=[{"name": "docs"}])
    assert _source_codes() == [("source_missing", "docs")]

    # A folder with nothing in it is still a source with no files.
    (node_source_dir(NODE) / "docs").mkdir()
    assert _source_codes() == [("source_missing", "docs")]

    _upload(admin)
    assert _source_codes() == []


def test_a_source_the_task_searches_is_a_problem_until_its_index_is_built(admin):
    _save(NODE, sources=[{"name": "docs", "index": {}}])
    _upload(admin)
    assert _source_codes() == [("source_index_not_built", "docs")]

    _build(admin)
    assert _source_codes() == []

    # Files that changed since leave the index out of date, which stops nothing.
    _upload(admin, path="more.md", text="More.\n")
    assert _listed(admin)["docs"]["index"]["stale"] is True
    assert _source_codes() == []


def test_a_folder_the_workflow_does_not_list_is_no_problem(admin):
    _upload(admin)

    assert _source_codes() == []


def test_the_workflow_check_and_a_save_both_report_sources_that_are_not_here():
    saved = save_graph({
        "nodes": [{"name": NODE, "spec": {"kind": "agent", "sources": [{"name": "docs", "index": {}}]}, "prompt": "p"}],
        "edges": [],
    })
    checked = check_graph()

    for report in (saved, checked):
        details = [detail for detail in report["problem_details"] if detail["code"] == "source_missing"]
        assert [detail["params"] for detail in details] == [{"task": NODE, "source": "docs"}]
        assert len(report["problems"]) == len(report["problem_details"])


def test_renaming_a_task_takes_its_indexes_with_it(admin):
    _upload(admin)
    _build(admin)

    rename_node({"from": NODE, "to": "researcher"})

    assert not index_path(NODE, "docs").exists()
    assert _listed(admin, "researcher")["docs"]["index"]["stale"] is False


# -- what a session is granted ------------------------------------------------

def _registered(monkeypatch, **grant) -> dict:
    """The grant a registration sends the gateway."""
    sent = []
    gateway = GatewayProcess()
    monkeypatch.setattr(gateway, "_call", lambda payload: sent.append(payload) or {"ok": True})
    gateway.register_session("session", "token", 1, **grant)
    return sent[0]["tools"]


def test_a_session_is_granted_the_index_files_of_its_own_task(monkeypatch):
    grant = _registered(monkeypatch, node=NODE, indexes=["docs", "faq"])

    assert grant["indexes"] == [
        {"name": "docs", "path": str(index_path(NODE, "docs"))},
        {"name": "faq", "path": str(index_path(NODE, "faq"))},
    ]


def test_a_session_of_a_task_with_no_index_is_granted_none(monkeypatch):
    assert _registered(monkeypatch, node=NODE)["indexes"] == []


@pytest.mark.parametrize("node, indexes", [("../analyst", ["docs"]), (NODE, ["../../etc"]), ("", ["docs"]), (NODE, ["a/b"])])
def test_an_index_named_by_anything_but_a_task_and_a_folder_registers_nothing(monkeypatch, node, indexes):
    with pytest.raises(GatewayClientError):
        _registered(monkeypatch, node=node, indexes=indexes)


# -- through a real gateway process -------------------------------------------

def test_a_task_searches_its_index_through_the_gateway_and_another_task_cannot(admin):
    """The whole path a search takes: root's registration, the gateway process, a runtime's socket."""
    from support import RunningGateway

    _upload(admin)
    _build(admin)
    running = RunningGateway(register=False)
    try:
        running.process.register_session(running.session_id, running.token, 1, node=NODE, indexes=["docs"])
        running.process.register_session("other-session", "other-token", 1, node="reviewer")
        other = running.link_with("other-session", "other-token")

        names = [tool["name"] for tool in running.link.describe(1)]
        found = running.link.invoke(2, DOCUMENT_SEARCH_TOOL, {"query": "refund window"})

        assert DOCUMENT_SEARCH_TOOL in names
        assert "docs/guide.md lines 1-2" in found.to_text()
        assert DOCUMENT_SEARCH_TOOL not in [tool["name"] for tool in other.describe(3)]
        with pytest.raises(EigenError):
            other.invoke(4, DOCUMENT_SEARCH_TOOL, {"query": "refund window"})
        other.close()
    finally:
        running.close(5)


def test_a_builds_embedder_sends_each_batch_on_one_connection_and_ends_its_session(monkeypatch):
    """The framing of a build's embedding requests, against a socket standing in for the gateway."""
    import base64
    import json
    import socket
    import threading

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    frames = []

    def serve():
        conn, _ = server.accept()
        with conn, conn.makefile("r", encoding="utf-8") as reader:
            for line in reader:
                frame = json.loads(line)
                frames.append(frame)
                vectors = [base64.b64encode(struct.pack("<f", float(len(text)))).decode() for text in frame["texts"]]
                conn.sendall((json.dumps({"rid": frame["rid"], "ok": True, "result": {"vectors": vectors}}) + "\n").encode())

    threading.Thread(target=serve, daemon=True).start()
    gateway = GatewayProcess()
    calls = []
    monkeypatch.setattr(gateway, "_call", lambda payload: calls.append(payload) or {"ok": True, "rid": payload.get("rid")})
    monkeypatch.setattr(gateway, "get_endpoint", lambda rid: server.getsockname())
    monkeypatch.setattr(gateway, "is_running", lambda: True)

    with gateway.embedder(MODEL, 7) as embed:
        first = embed(["a", "bb"])
        second = embed(["ccc"])

    assert [struct.unpack("<f", vector)[0] for vector in first + second] == [1.0, 2.0, 3.0]
    assert [frame["texts"] for frame in frames] == [["a", "bb"], ["ccc"]]
    # The session is bound to the model over the pipe, unlogged, and ended after the build.
    registered, ended = calls
    assert (registered["tools"], registered["log"]) == ({"allowed": [], "embedding": MODEL}, False)
    assert {frame["session_id"] for frame in frames} == {registered["session_id"]}
    assert (ended["method"], ended["session_id"]) == ("end_session", registered["session_id"])
    server.close()


# -- through root -------------------------------------------------------------

def test_a_client_reaches_these_through_root():
    from semagentic.root.server import Root
    from test_supervisor_transport import FakeBackend, FakeGateway, ScriptedTransport

    _save(NODE)
    transport = ScriptedTransport([
        {"rid": 1, "method": "add_source_file", "unlogged": True,
         "params": {"node": NODE, "source": "docs", "path": "guide.md", "text": "The refund window is 30 days.\n"}},
        {"rid": 2, "method": "list_sources", "params": {"node": NODE}},
        {"rid": 3, "method": "build_source_index", "params": {"node": NODE, "source": "docs"}},
        {"rid": 4, "method": "build_source_index", "params": {"node": NODE, "source": "nothing"}},
    ])
    root = Root(FakeBackend(), transport=transport, gateway=FakeGateway(), backend_factory=FakeBackend)
    root.serve()

    assert [reply["ok"] for reply in transport.sent[:4]] == [True, True, True, False]
    assert [source["name"] for source in transport.sent[1]["result"]["sources"]] == ["docs"]
    # The reply to an upload is as unlogged as the upload was.
    assert transport.sent[0].get("unlogged") is True and "unlogged" not in transport.sent[1]
    # An error reply names where it was raised.
    assert transport.sent[3]["code"].startswith("root.sources.")
    # The build was started by the request and finishes after its reply.
    assert _settled(root.sources)["index"]["chunks"] == 1
