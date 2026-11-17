"""The SQLite file one source folder's index is kept in.

One file holds everything a search reads: the chunks, an FTS5 table over their
text for keyword search, and, when the index was built with an embedding model,
one vector per chunk. SQLite and FTS5 come with Python, so the index adds no
dependency.

**A build writes a new file and renames it over the old one.** A search opens
the file for one query and closes it, so a search running during a build reads
the old index whole or the new one whole, never part of each.

**Vector search reads every vector.** There is no vector index. A source folder
is thousands of chunks, not millions, and comparing a query with each of them
takes milliseconds at that size.

**The two searches are merged by rank, not by score.** A BM25 score and a
cosine similarity are on different scales, so each chunk is scored by its
position in each list (reciprocal rank fusion) and the sums are compared.
"""

from __future__ import annotations

import hashlib
import heapq
import math
import operator
import os
import re
import sqlite3
import sys
import time
import uuid
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from ..home import semagentic_home
from ..runtime.errors import SourceIndexError
from .chunk import Chunk, chunk_text, is_indexed

INDEX_DIR = "index"
_SCHEMA_VERSION = "1"

# The largest file an index reads. A longer one is left out and reported.
MAX_FILE_BYTES = 4 * 1024 * 1024
# How many chunks one embedding request carries.
EMBED_BATCH = 64
# How many results each search contributes before the two are merged, as a
# multiple of how many are wanted.
_CANDIDATES = 4
# The constant of reciprocal rank fusion: a chunk at position ``n`` of one
# list scores ``1 / (_RRF + n)``.
_RRF = 60

# Texts in, one little-endian float32 vector out for each, in order.
Embedder = Callable[[List[str]], List[bytes]]


@dataclass(frozen=True)
class Hit:
    """One chunk a search returned."""

    path: str
    start_line: int
    end_line: int
    heading: str
    text: str
    score: float


def index_root() -> Path:
    """Where this project keeps its indexes: derived state, so it is in the state folder."""
    return semagentic_home() / INDEX_DIR


def index_path(node: str, source: str) -> Path:
    """The index file for the folder ``source`` of task ``node``. Does not create it."""
    return index_root() / node / f"{source}.sqlite"


# -- the files of a source folder ---------------------------------------------

def source_files(folder: Path) -> Tuple[Dict[str, Path], List[str]]:
    """The files of ``folder`` an index reads, by path below it, and the ones left out for size.

    Links are not followed. A sandbox is given the folder as a mount, where a
    link out of it leads nowhere, so indexing its target would put text in
    front of a model that the mount keeps from it.
    """
    found: Dict[str, Path] = {}
    oversized: List[str] = []
    for directory, subdirs, names in os.walk(folder, followlinks=False):
        subdirs[:] = sorted(name for name in subdirs if not (Path(directory) / name).is_symlink())
        for name in sorted(names):
            path = Path(directory) / name
            relative = path.relative_to(folder).as_posix()
            if not is_indexed(name) or path.is_symlink() or not path.is_file():
                continue
            if path.stat().st_size > MAX_FILE_BYTES:
                oversized.append(relative)
                continue
            found[relative] = path
    return found, oversized


def _manifest(files: Dict[str, Path]) -> Dict[str, str]:
    """Each file's SHA-256, by path. What an index is compared with to say whether it is current."""
    return {relative: hashlib.sha256(path.read_bytes()).hexdigest() for relative, path in files.items()}


# -- building -----------------------------------------------------------------

def build_index(folder: Path, destination: Path, embedding: str = "", embed: Optional[Embedder] = None) -> dict:
    """Index the files of ``folder`` into ``destination``, replacing any index there.

    ``embedding`` names the model ``embed`` asks, and is recorded so a search
    embeds its query with the same one. With neither, the index is keyword
    search only.

    Returns what :func:`index_status` says about the new index.
    """
    if bool(embedding) != (embed is not None):
        raise SourceIndexError("an embedding model and the means to ask it go together", code="index.store.embedding_and_embedder")
    try:
        files, oversized = source_files(folder)
        manifest = _manifest(files)
        chunks: List[Chunk] = []
        for relative, path in files.items():
            chunks.extend(chunk_text(relative, path.read_bytes().decode("utf-8", errors="replace")))
    except OSError as e:
        raise SourceIndexError(f"could not read the files in {folder}: {e}", code="index.store.could_not_read_files")

    vectors: List[Optional[bytes]] = [None] * len(chunks)
    if embed is not None:
        for at in range(0, len(chunks), EMBED_BATCH):
            batch = chunks[at:at + EMBED_BATCH]
            answered = embed([_embedded_text(chunk) for chunk in batch])
            if len(answered) != len(batch):
                raise SourceIndexError(
                    f"the embedding model answered {len(answered)} vectors for {len(batch)} texts", code="index.store.embedding_count_mismatch"
                )
            vectors[at:at + len(batch)] = [_unit(vector).tobytes() for vector in answered]
        sizes = {len(vector) for vector in vectors if vector is not None}
        if len(sizes) > 1:
            raise SourceIndexError("the embedding model answered vectors of different sizes", code="index.store.embedding_sizes_differ")

    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        # What a build that was cut off left behind. One index is built by one
        # caller at a time, so nothing else is writing these.
        for leftover in destination.parent.glob(f".{destination.name}.*.tmp"):
            leftover.unlink()
        db = sqlite3.connect(temporary)
        try:
            with db:
                db.executescript(
                    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                    "CREATE TABLE files (path TEXT PRIMARY KEY, sha256 TEXT NOT NULL);"
                    "CREATE TABLE chunks (id INTEGER PRIMARY KEY, path TEXT NOT NULL, start_line INTEGER NOT NULL,"
                    " end_line INTEGER NOT NULL, heading TEXT NOT NULL, text TEXT NOT NULL, vector BLOB);"
                    "CREATE VIRTUAL TABLE chunks_fts USING fts5(text, heading, path, content='chunks', content_rowid='id');"
                )
                db.executemany("INSERT INTO meta VALUES (?, ?)", [
                    ("schema", _SCHEMA_VERSION),
                    ("embedding", embedding),
                    ("built_at", str(int(time.time()))),
                    ("oversized", "\n".join(oversized)),
                ])
                db.executemany("INSERT INTO files VALUES (?, ?)", sorted(manifest.items()))
                rows = [
                    (number, chunk.path, chunk.start_line, chunk.end_line, chunk.heading, chunk.text, vectors[number - 1])
                    for number, chunk in enumerate(chunks, start=1)
                ]
                db.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
                db.executemany(
                    "INSERT INTO chunks_fts (rowid, text, heading, path) VALUES (?, ?, ?, ?)",
                    [(row[0], row[5], row[4], row[1]) for row in rows],
                )
        finally:
            db.close()
        os.replace(temporary, destination)
    except (OSError, sqlite3.Error) as e:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise SourceIndexError(f"could not write the index at {destination}: {e}", code="index.store.could_not_write_index")
    return index_status(folder, destination)


def _embedded_text(chunk: Chunk) -> str:
    """What is embedded for ``chunk``: its text under the file and headings it came from."""
    title = " > ".join(part for part in (chunk.path, chunk.heading) if part)
    return f"{title}\n\n{chunk.text}"


def _floats(vector: bytes) -> array:
    """``vector`` as floats. It is little-endian float32 on the wire and in the file."""
    values = array("f")
    if len(vector) % values.itemsize or not vector:
        raise SourceIndexError("an embedding vector is not a whole number of float32 values", code="index.store.vector_malformed")
    values.frombytes(vector)
    if sys.byteorder == "big":
        values.byteswap()
    return values


def _unit(vector: bytes) -> array:
    """``vector`` scaled to length 1, so a dot product of two is their cosine similarity.

    Returned in the file's byte order.
    """
    values = _floats(vector)
    length = math.sqrt(sum(value * value for value in values))
    if not length or not math.isfinite(length):
        raise SourceIndexError("an embedding vector has no direction", code="index.store.vector_zero")
    scaled = array("f", (value / length for value in values))
    if sys.byteorder == "big":
        scaled.byteswap()
    return scaled


# -- reading ------------------------------------------------------------------

def _open(path: Path) -> sqlite3.Connection:
    """Open the index at ``path`` read-only."""
    try:
        db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        if dict(db.execute("SELECT key, value FROM meta")).get("schema") != _SCHEMA_VERSION:
            db.close()
            raise SourceIndexError(f"the index at {path} was built by another version. Build it again", code="index.store.other_version")
        return db
    except sqlite3.Error as e:
        raise SourceIndexError(f"could not open the index at {path}: {e}", code="index.store.could_not_open_index")


def index_embedding(path: Path) -> str:
    """The embedding model the index at ``path`` was built with, or ``""`` for keyword search only."""
    db = _open(path)
    try:
        return dict(db.execute("SELECT key, value FROM meta")).get("embedding", "")
    finally:
        db.close()


def index_status(folder: Path, path: Path) -> Optional[dict]:
    """What the index at ``path`` holds, and whether it still matches ``folder``. ``None`` when there is none.

    ``stale`` is true when a file the index reads was added, changed or removed
    since the build.
    """
    if not path.is_file():
        return None
    db = _open(path)
    try:
        meta = dict(db.execute("SELECT key, value FROM meta"))
        indexed = dict(db.execute("SELECT path, sha256 FROM files"))
        chunks = db.execute("SELECT count(*) FROM chunks").fetchone()[0]
    except sqlite3.Error as e:
        raise SourceIndexError(f"could not read the index at {path}: {e}", code="index.store.could_not_read_index")
    finally:
        db.close()
    try:
        current = _manifest(source_files(folder)[0])
    except OSError as e:
        raise SourceIndexError(f"could not read the files in {folder}: {e}", code="index.store.could_not_read_files")
    return {
        "chunks": chunks,
        "files": len(indexed),
        "embedding": meta.get("embedding", ""),
        "built_at": int(meta.get("built_at") or 0),
        "oversized": [name for name in meta.get("oversized", "").split("\n") if name],
        "stale": current != indexed,
    }


# -- searching ----------------------------------------------------------------

_WORD = re.compile(r"\w+", re.UNICODE)

_dot = getattr(math, "sumprod", None) or (lambda a, b: sum(map(operator.mul, a, b)))


def _keyword_ids(db: sqlite3.Connection, query: str, limit: int) -> List[int]:
    """The chunks that hold any word of ``query``, best match first.

    Each word is quoted, so nothing in a query is read as FTS5 syntax.
    """
    words = _WORD.findall(query)
    if not words:
        return []
    match = " OR ".join(f'"{word}"' for word in words)
    return [row[0] for row in db.execute(
        "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?", (match, limit)
    )]


def _vector_ids(db: sqlite3.Connection, query_vector: bytes, limit: int) -> List[int]:
    """The chunks whose vectors are nearest ``query_vector``, nearest first."""
    query = _floats(_unit(query_vector).tobytes())
    scored = []
    for chunk_id, blob in db.execute("SELECT id, vector FROM chunks WHERE vector IS NOT NULL"):
        vector = _floats(blob)
        if len(vector) != len(query):
            raise SourceIndexError(
                "the query was embedded at a different size from the index. Build the index again", code="index.store.vector_size_mismatch"
            )
        scored.append((_dot(query, vector), chunk_id))
    return [chunk_id for _, chunk_id in heapq.nlargest(limit, scored)]


def search_index(path: Path, query: str, limit: int, query_vector: Optional[bytes] = None) -> List[Hit]:
    """The ``limit`` chunks of the index at ``path`` that best match ``query``.

    Keyword search always runs. Vector search runs when ``query_vector`` is
    given, which is ``query`` embedded by the model the index was built with.
    """
    db = _open(path)
    try:
        wanted = max(1, limit) * _CANDIDATES
        scores: Dict[int, float] = {}
        ranked = [_keyword_ids(db, query, wanted)]
        if query_vector is not None:
            ranked.append(_vector_ids(db, query_vector, wanted))
        for ids in ranked:
            for position, chunk_id in enumerate(ids, start=1):
                scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (_RRF + position)
        best = heapq.nlargest(max(1, limit), scores.items(), key=lambda item: (item[1], -item[0]))
        hits = []
        for chunk_id, score in best:
            row = db.execute(
                "SELECT path, start_line, end_line, heading, text FROM chunks WHERE id = ?", (chunk_id,)
            ).fetchone()
            hits.append(Hit(*row, score=score))
        return hits
    except sqlite3.Error as e:
        raise SourceIndexError(f"could not search the index at {path}: {e}", code="index.store.could_not_search_index")
    finally:
        db.close()
