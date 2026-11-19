"""Select and search the native vector index stored with one folder's passages."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections import OrderedDict
from itertools import islice
from typing import Iterable, List

import faiss
import numpy as np

from ..runtime.errors import SourceIndexError

KEYWORD = "keyword"
FLAT = "flat"
NATIVE_FLAT = "native_flat"
HNSW = "hnsw"
_NATIVE = (NATIVE_FLAT, HNSW)

# About 3,000 and 100,000 vectors at 1,536 dimensions. A graph needs enough
# vectors to justify its build cost and a broad search for good recall.
_NATIVE_MIN_VALUES = 4_500_000
_NATIVE_MIN_CHUNKS = 10_000
_HNSW_MIN_VALUES = 153_600_000
_HNSW_MIN_CHUNKS = 10_000
_IO_BYTES = 1024 * 1024
_CACHE_BYTES = 768 * _IO_BYTES

# The build ID belongs to the opened SQLite snapshot. An in-flight query
# retains its own reference when a rebuild or another folder evicts an entry.
_cache: OrderedDict[str, tuple[faiss.Index, int]] = OrderedDict()
_cache_lock = threading.Lock()
_cached_bytes = 0


def strategy_for(chunks: int, dimensions: int) -> str:
    """Choose from the work an exact scan would do and the number of neighbors."""
    if not dimensions:
        return KEYWORD
    values = chunks * dimensions
    if values >= _HNSW_MIN_VALUES and chunks >= _HNSW_MIN_CHUNKS:
        return HNSW
    if values >= _NATIVE_MIN_VALUES or chunks >= _NATIVE_MIN_CHUNKS:
        return NATIVE_FLAT
    return FLAT


def write_native(db: sqlite3.Connection, strategy: str, vectors: Iterable[bytes], dimensions: int) -> None:
    """Write a native index in blocks so it can exceed SQLite's single-value limit."""
    if strategy not in _NATIVE:
        return
    db.execute("CREATE TABLE vector_index (id INTEGER PRIMARY KEY, data BLOB NOT NULL)")

    def write(data: bytes) -> int:
        db.execute("INSERT INTO vector_index (data) VALUES (?)", (data,))
        return len(data)

    try:
        faiss.omp_set_num_threads(min(4, os.cpu_count() or 1))
        if strategy == HNSW:
            index = faiss.IndexHNSWFlat(dimensions, 32, faiss.METRIC_INNER_PRODUCT)
            index.hnsw.efConstruction = 160
        else:
            index = faiss.IndexFlatIP(dimensions)
        batch_size = max(1, _IO_BYTES // (dimensions * 4))
        remaining = iter(vectors)
        while batch := b"".join(islice(remaining, batch_size)):
            matrix = np.frombuffer(batch, dtype="<f4").reshape(-1, dimensions)
            index.add(np.ascontiguousarray(matrix, dtype=np.float32))
        faiss.write_index(index, faiss.PyCallbackIOWriter(write, _IO_BYTES))
    except (RuntimeError, ValueError, MemoryError) as e:
        raise SourceIndexError(f"could not build the {strategy} vector index: {e}", code="index.vectors.build_failed") from e


def _read_native(db: sqlite3.Connection) -> faiss.Index:
    blocks = iter(db.execute("SELECT data FROM vector_index ORDER BY id"))
    pending = b""

    def read(size: int) -> bytes:
        nonlocal pending
        parts = []
        while size:
            if not pending:
                row = next(blocks, None)
                if row is None:
                    break
                pending = row[0]
            take = min(size, len(pending))
            parts.append(pending[:take])
            pending = pending[take:]
            size -= take
        return b"".join(parts)

    return faiss.read_index(faiss.PyCallbackIOReader(read, _IO_BYTES))


def _native_index(db: sqlite3.Connection, build_id: str) -> faiss.Index:
    global _cached_bytes
    with _cache_lock:
        if build_id in _cache:
            _cache.move_to_end(build_id)
            return _cache[build_id][0]

        # Make room before loading. Keep one oversized index warm on its own.
        size = db.execute("SELECT SUM(length(data)) FROM vector_index").fetchone()[0] or 0
        while _cache and _cached_bytes + size > _CACHE_BYTES:
            _, (_, evicted_size) = _cache.popitem(last=False)
            _cached_bytes -= evicted_size
        index = _read_native(db)
        _cache[build_id] = index, size
        _cached_bytes += size
        return index


def native_ids(db: sqlite3.Connection, build_id: str, strategy: str, query: bytes, limit: int) -> List[int]:
    """Search an immutable index and translate its zero-based labels to chunk IDs."""
    try:
        index = _native_index(db, build_id)
        vector = np.frombuffer(query, dtype="<f4")
        if vector.size != index.d:
            raise SourceIndexError(
                "the query was embedded at a different size from the index. Build the index again",
                code="index.store.vector_size_mismatch",
            )
        faiss.omp_set_num_threads(1)
        params = None
        if strategy == HNSW:
            params = faiss.SearchParametersHNSW()
            params.efSearch = min(index.ntotal, max(1024, limit * 16))
        _, labels = index.search(np.ascontiguousarray(vector.reshape(1, -1), dtype=np.float32), limit, params=params)
        return [int(label) + 1 for label in labels[0] if label >= 0]
    except (RuntimeError, ValueError, MemoryError) as e:
        raise SourceIndexError(f"could not search the {strategy} vector index: {e}", code="index.vectors.search_failed") from e
