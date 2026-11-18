"""The tool a task searches its indexed source folders with.

Served by the gateway and not by the sandbox, because a search over an index
built with an embedding model embeds the query first, and that request spends
the user's key. The index files stay outside the sandbox for the same reason
they can: the answer is all a task needs of them.

Offered only to a session whose grant names an index, so a task with none never
sees the tool. Which index files a session may search is in its grant, which
root wrote: the tool's input names a folder, never a file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..graph.spec import DOCUMENT_SEARCH_TOOL
from ..index.embed import Post, embed_texts
from ..index.store import Hit, search_index
from ..runtime.errors import EigenError, ToolError
from ..runtime.tools import opt_int, req_str
from ..runtime.types import ToolResultContent

DEFAULT_MAX_RESULTS = 5
MAX_RESULTS_CAP = 10


def describe(indexes: Dict[str, str]) -> dict:
    """The catalog row for the tool, naming the folders this session may search."""
    names = sorted(indexes)
    return {
        "name": DOCUMENT_SEARCH_TOOL,
        "description": (
            "Search your indexed document folders and return the passages that best match "
            "a query. Each result starts with a file path and a line range. The path is relative "
            "to your sources folder, and Read can open that file for the text around the passage. "
            f"Indexed folders: {', '.join(names)}."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look for, as words or a question"},
                "folder": {
                    "type": "string",
                    "enum": names,
                    "description": "The indexed folder to search. Leave out to search all of them",
                },
                "max_results": {
                    "type": "integer",
                    "description": f"Maximum number of passages (default {DEFAULT_MAX_RESULTS}, cap {MAX_RESULTS_CAP})",
                },
            },
            "required": ["query"],
        },
        "requires_approval": False,
        "parallelizable": True,
    }


def search(indexes: Dict[str, str], input: dict, post: Post) -> ToolResultContent:
    """Answer one call: search the folders asked for, and write the best passages as text.

    ``post`` sends an embedding request with the user's key attached. A query
    is embedded once for each embedding model among the indexes searched. When
    that fails, the folder is still searched by keyword and the result says so.
    """
    query = req_str(input, "query").strip()
    if not query:
        raise ToolError("query is empty")
    limit = max(1, min(opt_int(input, "max_results", DEFAULT_MAX_RESULTS), MAX_RESULTS_CAP))
    folder = input.get("folder")
    if folder is None:
        chosen = sorted(indexes)
    elif folder in indexes:
        chosen = [folder]
    else:
        raise ToolError(f"{folder!r} is not an indexed folder. The indexed folders are: {', '.join(sorted(indexes))}")

    query_vectors: Dict[str, bytes] = {}
    found: List[Tuple[str, Hit]] = []
    searched: List[str] = []
    for name in chosen:
        path = Path(indexes[name])
        if not path.is_file():
            searched.append(f"{name} (no index has been built)")
            continue
        used_vector = False
        failed = ""

        def embed_query(embedding: str) -> Optional[bytes]:
            nonlocal used_vector, failed
            try:
                if embedding not in query_vectors:
                    query_vectors[embedding] = embed_texts(embedding, [query], post)[0]
                used_vector = True
                return query_vectors[embedding]
            except EigenError as e:
                failed = f"; vector search failed: {e}"
                return None

        try:
            hits = search_index(path, query, limit, embed_query=embed_query)
        except EigenError as e:
            searched.append(f"{name} (could not be searched: {e})")
            continue
        searched.append(f"{name} ({'keyword and vector' if used_vector else 'keyword'} search{failed})")
        found.extend((name, hit) for hit in hits)

    # A score is a sum over ranks, so scores from two folders compare.
    found.sort(key=lambda entry: entry[1].score, reverse=True)
    lines = ["Searched: " + ", ".join(searched)]
    if not found:
        lines.append("No passage matched.")
    for number, (name, hit) in enumerate(found[:limit], start=1):
        where = f"{name}/{hit.path} lines {hit.start_line}-{hit.end_line}"
        lines.append(f"\n[{number}] {where}" + (f" ({hit.heading})" if hit.heading else "") + f"\n{hit.text}")
    return ToolResultContent.text("\n".join(lines))
