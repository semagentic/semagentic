"""Searching one visitor's facts: the index built during compaction and facts written since.

**A hit from the index counts only if its file is unchanged since the build.**
The build recorded each file's SHA-256, so a hit on a fact rewritten or deleted
afterwards is dropped.

**Facts added or changed since the build are searched directly**, by keyword,
and merged with the index's hits by rank. With no index, every fact is.

Search never writes, and never waits on a build.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..index.store import index_files, search_index
from ..runtime.errors import EigenError, SourceIndexError
from .files import FACT_SUFFIX, Fact, facts_revision, index_file, read_facts

# How many results the index is asked for, as a multiple of how many are wanted:
# some may be dropped for having changed.
_CANDIDATES = 4
# The constant of reciprocal rank fusion, as document search uses: a fact at
# position ``n`` of one list scores ``1 / (_RRF + n)``.
_RRF = 60
_WORD = re.compile(r"\w+", re.UNICODE)

# An embedding model's name and a text in, the text's vector out.
EmbedQuery = Callable[[str, str], bytes]


@dataclass
class MemorySearch:
    """What a search found, best first, and how it searched."""

    facts: List[Fact] = field(default_factory=list)
    # What was searched, and anything that could not be.
    notes: List[str] = field(default_factory=list)


def search_memory(folder: Path, query: str, limit: int, *, embedding: str = "",
                  embed: Optional[EmbedQuery] = None) -> MemorySearch:
    """The ``limit`` facts of the visitor at ``folder`` that best match ``query``.

    Only embed the query when the index's model matches the configured one.
    If embedding fails, the index is searched by keyword and the notes say so.
    """
    result = MemorySearch()
    revision = facts_revision(folder)
    facts, unreadable = read_facts(folder)
    if unreadable:
        result.notes.append("could not read: " + "; ".join(unreadable))
    current: Dict[str, Fact] = {fact.id: fact for fact in facts}
    ranked: List[List[str]] = []
    unindexed = set(current)
    path = index_file(folder)
    if path.is_file():
        how = "keyword"

        def embed_query(model: str) -> Optional[bytes]:
            nonlocal how
            if not embedding or model != embedding or embed is None:
                return None
            try:
                vector = embed(model, query)
            except EigenError as e:
                how = f"keyword (vector search failed: {e})"
                return None
            how = "keyword and vector"
            return vector

        try:
            indexed = index_files(path)
            hits = search_index(path, query, max(1, limit) * _CANDIDATES, embed_query=embed_query)
        except SourceIndexError as e:
            result.notes.append(f"the index could not be searched ({e}), so every fact was searched by keyword")
        else:
            unchanged = {fact_id for fact_id, fact in current.items()
                         if indexed.get(fact_id + FACT_SUFFIX) == fact.sha256}
            found: List[str] = []
            for hit in hits:
                fact_id = hit.path[:-len(FACT_SUFFIX)]
                if fact_id in unchanged and fact_id not in found:
                    found.append(fact_id)
            ranked.append(found)
            unindexed -= unchanged
            result.notes.append(f"{len(unchanged)} indexed facts by {how} search")
    # A provider request can outlive a deletion or rewrite. Drop the old
    # snapshot and answer from the current files without another provider call.
    if revision != facts_revision(folder) or not folder.is_dir():
        facts, unreadable = read_facts(folder)
        current = {fact.id: fact for fact in facts}
        unindexed = set(current)
        ranked.clear()
        result.notes = ["facts changed during search"]
        if unreadable:
            result.notes.append("could not read: " + "; ".join(unreadable))
    result.notes.append(f"{len(unindexed)} facts by keyword search")
    ranked.append(_keyword_ranked([current[fact_id] for fact_id in unindexed], query))

    scores: Dict[str, float] = {}
    for ids in ranked:
        for position, fact_id in enumerate(ids, start=1):
            scores[fact_id] = scores.get(fact_id, 0.0) + 1.0 / (_RRF + position)
    best = sorted(scores, key=lambda fact_id: (scores[fact_id], current[fact_id].updated_at), reverse=True)
    result.facts = [current[fact_id] for fact_id in best[:max(1, limit)]]
    return result


def _keyword_ranked(facts: List[Fact], query: str) -> List[str]:
    """The ids of the facts holding any word of ``query``, most words first, then newest."""
    words = {word.casefold() for word in _WORD.findall(query)}
    scored = []
    for fact in facts:
        held = {word.casefold() for word in _WORD.findall(" ".join((fact.category, *fact.tags, fact.text)))}
        matched = len(words & held)
        if matched:
            scored.append((matched, fact.updated_at, fact.id))
    scored.sort(reverse=True)
    return [fact_id for _, _, fact_id in scored]
