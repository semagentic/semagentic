"""The index of one source folder: chunking, building, searching, and knowing it is out of date.

A task's source folder is turned into one SQLite file that answers keyword
search always and vector search when it was built with an embedding model.
These tests hold what a search may rely on:

**A chunk says where it came from.** Its file, its lines and the headings above
it, so a result can send a reader to the file.

**The two searches find different things.** Keyword search finds an exact term
that means nothing to an embedding. Vector search finds a passage that shares
no word with the query.

**An index knows when its folder has changed**, and reads only the files it is
for.
"""

from __future__ import annotations

import base64
import sqlite3
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.index import store, vectors  # noqa: E402
from semagentic.index.chunk import CHUNK_CHARS, OVERLAP_CHARS, chunk_text  # noqa: E402
from semagentic.index.embed import embed_texts, embedding_model  # noqa: E402
from semagentic.index.store import (  # noqa: E402
    MAX_FILE_BYTES,
    build_index,
    index_embedding,
    index_status,
    search_index,
)
from semagentic.runtime.errors import ProviderError, SourceIndexError  # noqa: E402

# The words a stand-in embedding counts. Two texts about the same word point
# the same way, which is all a vector search needs to be tested.
_AXES = ("refund", "ship", "disk")
# What the stand-in treats as the same thing as each axis.
_SYNONYMS = {"money": "refund", "delivery": "ship", "storage": "disk"}


def _vector(text: str) -> bytes:
    words = text.lower()
    for word, axis in _SYNONYMS.items():
        words = words.replace(word, axis)
    return struct.pack(f"<{len(_AXES)}f", *(words.count(axis) + 0.01 for axis in _AXES))


def _embed(texts):
    return [_vector(text) for text in texts]


@pytest.fixture
def folder(tmp_path):
    source = tmp_path / "docs"
    (source / "ops").mkdir(parents=True)
    (source / "policy.md").write_text(
        "# Policy\n\n## Refunds\nThe refund window is 30 days.\n\n## Shipping\nOrders ship in two days.\n",
        encoding="utf-8",
    )
    (source / "ops" / "codes.txt").write_text("ERR_4012 means the disk is full.\n", encoding="utf-8")
    return source


# -- chunks -----------------------------------------------------------------

def test_a_chunk_names_its_lines_and_the_headings_above_it():
    chunks = chunk_text("policy.md", "# Policy\n\n## Refunds\nThirty days.\n\n## Shipping\nTwo days.\n")

    assert [(c.start_line, c.end_line, c.heading) for c in chunks] == [
        (1, 4, "Policy > Refunds"), (6, 7, "Policy > Shipping"),
    ]
    assert "Thirty days." in chunks[0].text and "Two days." not in chunks[0].text


def test_a_heading_ends_the_section_above_it_at_its_own_level():
    chunks = chunk_text("a.md", "# One\n## Deep\ntext\n\n# Two\nmore\n")

    assert [c.heading for c in chunks] == ["One > Deep", "Two"]


def test_a_hash_line_in_a_code_block_or_a_text_file_is_not_a_heading():
    fenced = chunk_text("a.md", "# Real\n\n```\n# comment\n```\n")
    plain = chunk_text("a.txt", "# not a heading\nbody\n")

    assert {c.heading for c in fenced} == {"Real"}
    assert [c.heading for c in plain] == [""]


def test_long_text_is_cut_into_chunks_that_repeat_where_they_join():
    paragraphs = [f"paragraph {n} " + "word " * 40 for n in range(30)]
    chunks = chunk_text("long.txt", "\n\n".join(paragraphs))

    assert len(chunks) > 1
    assert all(len(c.text) <= CHUNK_CHARS + OVERLAP_CHARS for c in chunks)
    # Every paragraph is somewhere, and each chunk after the first starts with
    # the paragraph the one before ended on.
    assert all(any(p.strip() in c.text for c in chunks) for p in paragraphs)
    for before, after in zip(chunks, chunks[1:]):
        assert after.start_line <= before.end_line


def test_a_line_longer_than_a_chunk_is_cut_and_keeps_its_line_number():
    chunks = chunk_text("one.txt", "first\n\n" + "x" * (CHUNK_CHARS * 2 + 10))

    assert "".join(c.text for c in chunks if c.start_line == 3).count("x") == CHUNK_CHARS * 2 + 10
    assert all(len(c.text) <= CHUNK_CHARS + OVERLAP_CHARS for c in chunks)


def test_an_empty_file_has_no_chunks():
    assert chunk_text("empty.md", "\n\n  \n") == []


# -- building and searching ---------------------------------------------------

def test_keyword_search_finds_an_exact_term(folder, tmp_path):
    index = tmp_path / "index" / "docs.sqlite"
    build_index(folder, index)

    hits = search_index(index, "ERR_4012", 3)

    assert [(hit.path, hit.start_line, hit.end_line) for hit in hits] == [("ops/codes.txt", 1, 1)]


def test_vector_search_finds_a_passage_that_shares_no_word_with_the_query(folder, tmp_path):
    index = tmp_path / "docs.sqlite"
    build_index(folder, index, "test/model", _embed)

    assert search_index(index, "money back", 1) == []
    hits = search_index(index, "money back", 1, _vector("money back"))

    assert [(hit.path, hit.heading) for hit in hits] == [("policy.md", "Policy > Refunds")]


def test_a_passage_both_searches_find_ranks_above_one_only_one_finds(folder, tmp_path):
    index = tmp_path / "docs.sqlite"
    build_index(folder, index, "test/model", _embed)

    # "days" is in both sections; the query's vector points at shipping only.
    hits = search_index(index, "days", 2, _vector("delivery"))

    assert [hit.heading for hit in hits] == ["Policy > Shipping", "Policy > Refunds"]


def test_a_query_is_words_and_never_search_syntax(folder, tmp_path):
    index = tmp_path / "docs.sqlite"
    build_index(folder, index)

    for query in ('"refund', "refund AND (", "NEAR(refund", "refund*", "-", "policy.md:refund"):
        search_index(index, query, 3)


def test_an_index_records_the_model_it_was_built_with(folder, tmp_path):
    keyword, vector = tmp_path / "k.sqlite", tmp_path / "v.sqlite"
    build_index(folder, keyword)
    build_index(folder, vector, "test/model", _embed)

    assert index_embedding(keyword) == ""
    assert index_embedding(vector) == "test/model"


@pytest.mark.parametrize(("count", "dimensions", "strategy"), [
    (50_000, 0, "keyword"),
    (1_000, 1_536, "flat"),
    (3_000, 1_536, "native_flat"),
    (10_000, 3, "native_flat"),
    (100_000, 768, "native_flat"),
    (75_000, 1_536, "native_flat"),
    (100_000, 1_536, "hnsw"),
])
def test_strategy_depends_on_the_number_and_size_of_vectors(count, dimensions, strategy):
    assert vectors.strategy_for(count, dimensions) == strategy


@pytest.mark.parametrize("strategy", [vectors.NATIVE_FLAT, vectors.HNSW])
def test_native_indexes_use_the_same_passages_for_keywords_and_vectors(folder, tmp_path, monkeypatch, strategy):
    monkeypatch.setattr(vectors, "strategy_for", lambda *args: strategy)
    index = tmp_path / "docs.sqlite"
    status = build_index(folder, index, "test/model", _embed)

    assert status["vector_strategy"] == strategy
    assert [hit.path for hit in search_index(index, "ERR_4012", 3)] == ["ops/codes.txt"]
    assert [hit.heading for hit in search_index(index, "money back", 1, _vector("money back"))] == ["Policy > Refunds"]
    assert search_index(index, "ERR_4012", 3, _vector("money back"))[0].path == "ops/codes.txt"
    with pytest.raises(SourceIndexError) as raised:
        search_index(index, "money back", 1, struct.pack("<2f", 1, 2))
    assert raised.value.code == "index.store.vector_size_mismatch"


def test_an_index_missing_its_strategy_requires_a_rebuild(folder, tmp_path):
    index = tmp_path / "docs.sqlite"
    build_index(folder, index, "test/model", _embed)
    with sqlite3.connect(index) as db:
        db.execute("DELETE FROM meta WHERE key = 'vector_strategy'")

    assert index_status(folder, index) is None
    with pytest.raises(SourceIndexError) as raised:
        search_index(index, "money back", 1, _vector("money back"))
    assert raised.value.code == "index.store.other_version"


def test_a_query_uses_one_snapshot_even_if_the_native_index_is_rebuilt_while_embedding(folder, tmp_path, monkeypatch):
    monkeypatch.setattr(vectors, "strategy_for", lambda *args: vectors.NATIVE_FLAT)
    index = tmp_path / "docs.sqlite"
    build_index(folder, index, "test/old", _embed)
    query = "money back"
    assert search_index(index, query, 1, _vector(query))[0].heading == "Policy > Refunds"

    def rebuild(embedding):
        assert embedding == "test/old"
        (folder / "policy.md").write_text("# New policy\nRefunds are accepted.\n", encoding="utf-8")
        build_index(folder, index, "test/new", _embed)
        return _vector(query)

    assert search_index(index, query, 1, embed_query=rebuild)[0].heading == "Policy > Refunds"
    assert index_embedding(index) == "test/new"
    assert search_index(index, query, 1, _vector(query))[0].heading == "New policy"


def test_a_model_and_the_means_to_ask_it_go_together(folder, tmp_path):
    with pytest.raises(SourceIndexError):
        build_index(folder, tmp_path / "i.sqlite", "test/model")
    with pytest.raises(SourceIndexError):
        build_index(folder, tmp_path / "i.sqlite", "", _embed)


def test_a_model_that_answers_too_few_vectors_builds_nothing(folder, tmp_path):
    index = tmp_path / "docs.sqlite"

    with pytest.raises(SourceIndexError):
        build_index(folder, index, "test/model", lambda texts: _embed(texts)[:-1])

    assert not index.exists()
    assert list(tmp_path.glob(".docs.sqlite.*")) == []


def test_a_native_rebuild_that_fails_during_a_later_batch_keeps_the_previous_index(folder, tmp_path, monkeypatch):
    monkeypatch.setattr(vectors, "strategy_for", lambda *args: vectors.HNSW)
    monkeypatch.setattr(store, "EMBED_BATCH", 1)
    index = tmp_path / "docs.sqlite"
    build_index(folder, index, "test/old", _embed)
    batches = iter((_vector("refund"), struct.pack("<2f", 1, 2)))

    with pytest.raises(SourceIndexError) as raised:
        build_index(folder, index, "test/new", lambda texts: [next(batches)])
    assert raised.value.code == "index.store.embedding_sizes_differ"

    assert index_embedding(index) == "test/old"
    assert list(tmp_path.glob(".docs.sqlite.*")) == []
    assert [hit.heading for hit in search_index(index, "money back", 1, _vector("money back"))] == ["Policy > Refunds"]


def test_a_build_clears_what_one_that_was_cut_off_left_behind(folder, tmp_path):
    index = tmp_path / "docs.sqlite"
    leftover = tmp_path / ".docs.sqlite.0123abcd.tmp"
    leftover.write_bytes(b"half an index")
    other = tmp_path / ".faq.sqlite.0123abcd.tmp"
    other.write_bytes(b"another index's")

    build_index(folder, index)

    assert not leftover.exists()
    assert other.exists()


def test_a_rebuild_replaces_the_index(folder, tmp_path):
    index = tmp_path / "docs.sqlite"
    build_index(folder, index)
    (folder / "policy.md").write_text("Returns are accepted for a year.\n", encoding="utf-8")

    build_index(folder, index)

    assert search_index(index, "refund", 3) == []
    assert [hit.path for hit in search_index(index, "returns", 3)] == ["policy.md"]


# -- which files, and whether they have changed -----------------------------

def test_only_markdown_and_text_files_are_indexed(folder, tmp_path):
    (folder / "script.py").write_text("refund = 1\n", encoding="utf-8")
    index = tmp_path / "docs.sqlite"

    status = build_index(folder, index)

    assert status["files"] == 2
    assert {hit.path for hit in search_index(index, "refund", 5)} == {"policy.md"}


def test_a_link_out_of_the_folder_is_not_indexed(folder, tmp_path):
    outside = tmp_path / "secret.md"
    outside.write_text("the passphrase is hunter2\n", encoding="utf-8")
    (folder / "link.md").symlink_to(outside)
    (folder / "linked").symlink_to(tmp_path, target_is_directory=True)
    index = tmp_path / "docs.sqlite"

    build_index(folder, index)

    assert search_index(index, "passphrase", 5) == []


def test_a_file_too_large_to_index_is_left_out_and_reported(folder, tmp_path):
    (folder / "huge.txt").write_text("x" * (MAX_FILE_BYTES + 1), encoding="utf-8")

    status = build_index(folder, tmp_path / "docs.sqlite")

    assert status["oversized"] == ["huge.txt"]
    assert status["files"] == 2


def test_an_index_is_current_until_a_file_it_reads_changes(folder, tmp_path):
    index = tmp_path / "docs.sqlite"
    assert index_status(folder, index) is None
    build_index(folder, index)
    assert index_status(folder, index)["stale"] is False

    # A file it does not read changes nothing.
    (folder / "notes.py").write_text("x = 1\n", encoding="utf-8")
    assert index_status(folder, index)["stale"] is False

    (folder / "policy.md").write_text("changed\n", encoding="utf-8")
    assert index_status(folder, index)["stale"] is True


@pytest.mark.parametrize("change", ["add", "remove"])
def test_adding_or_removing_a_file_makes_the_index_out_of_date(folder, tmp_path, change):
    index = tmp_path / "docs.sqlite"
    build_index(folder, index)

    if change == "add":
        (folder / "new.md").write_text("new\n", encoding="utf-8")
    else:
        (folder / "ops" / "codes.txt").unlink()

    assert index_status(folder, index)["stale"] is True


# -- the embedding request ----------------------------------------------------

def test_an_embedding_request_asks_the_model_for_every_text_at_once():
    model = embedding_model("openai/text-embedding-3-small")
    asked = []

    def post(url, body):
        asked.append((url, body))
        # Out of order, as the reply's own index allows.
        return {"data": [
            {"index": 1, "embedding": base64.b64encode(_vector("ship")).decode()},
            {"index": 0, "embedding": base64.b64encode(_vector("refund")).decode()},
        ]}

    vectors = embed_texts(model.id, ["refund", "ship"], post)

    assert vectors == [_vector("refund"), _vector("ship")]
    assert [(url, body["model"], body["input"]) for url, body in asked] == [
        (model.url, model.model, ["refund", "ship"]),
    ]


@pytest.mark.parametrize("reply", [
    {}, {"data": []}, {"data": [{"index": 0, "embedding": "not base64!"}]},
    {"data": [{"index": 5, "embedding": "AAAA"}]}, {"data": ["x"]},
])
def test_a_reply_without_a_vector_for_each_text_is_refused(reply):
    model = "openai/text-embedding-3-small"

    with pytest.raises(ProviderError):
        embed_texts(model, ["one"], lambda url, body: reply)


def test_an_unknown_embedding_model_is_refused_before_anything_is_asked():
    with pytest.raises(ProviderError):
        embed_texts("nobody/none", ["one"], lambda url, body: pytest.fail("asked"))
