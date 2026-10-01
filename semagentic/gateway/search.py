"""Web search tool.

Dependency-free web search with backend fallback:

  1. Parallel (PARALLEL_API_KEY)
  2. Brave (BRAVE_SEARCH_API_KEY)
  3. Tavily (TAVILY_API_KEY)
  4. SerpAPI (SERPAPI_API_KEY)

Every engine needs its key. With none stored, a search fails with an error that
names the keys to set.

The tool returns a stable text format with a leading "Source:" header so the
model can attribute where results came from.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import List

from ..runtime.errors import ToolError
from ..secrets import get_secret, secret_name_from_env
from ..runtime.tools import Tool, opt_int, req_str
from .egress_opener import urlopen as egress_urlopen

# The engines, in the order ``auto`` tries them, with the secret each one needs.
_KEYED_ENGINES = (
    ("parallel", "Parallel", "PARALLEL_API_KEY"),
    ("brave", "Brave Search", "BRAVE_SEARCH_API_KEY"),
    ("tavily", "Tavily", "TAVILY_API_KEY"),
    ("serpapi", "SerpAPI", "SERPAPI_API_KEY"),
)

DEFAULT_MAX_RESULTS = 5
MAX_RESULTS_CAP = 10
_UA = "semagentic/0.1"

# Parallel's search mode. ``fast`` is its high-quality mode with a one-second
# latency budget; the API's default, ``advanced``, trades latency for quality.
_PARALLEL_MODE = "fast"
# Characters of excerpt kept per result. Parallel returns whole passages, and
# the result is read into the model's context, so each is bounded.
_PARALLEL_CHARS_PER_RESULT = 1500


@dataclass
class _Backend:
    name: str
    display_name: str
    key: str | None = None


class WebSearchTool(Tool):
    name = "WebSearch"
    description = (
        "Search the web and return concise result snippets with titles and URLs. "
        "Supports engine='auto' (default) with fallback across Parallel, Brave, "
        "Tavily, then SerpAPI, whichever have a key configured. Use this for up-to-date external facts "
        "(news, sports, 'today', 'latest', etc.). The output starts with "
        "'Source: <engine>'."
    )

    def parallelizable(self) -> bool:
        return True

    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "max_results": {
                    "type": "integer",
                    "description": f"Maximum number of results (default {DEFAULT_MAX_RESULTS}, cap {MAX_RESULTS_CAP})",
                },
                "engine": {
                    "type": "string",
                    "description": "Search backend: auto|parallel|brave|tavily|serpapi",
                    "enum": ["auto", "parallel", "brave", "tavily", "serpapi"],
                },
            },
            "required": ["query"],
        }

    def call(self, input: dict) -> str:
        query = req_str(input, "query").strip()
        if not query:
            raise ToolError("query must not be empty")

        max_results = opt_int(input, "max_results", DEFAULT_MAX_RESULTS) or DEFAULT_MAX_RESULTS
        max_results = max(1, min(max_results, MAX_RESULTS_CAP))

        engine = input.get("engine", "auto")
        if not isinstance(engine, str):
            raise ToolError("'engine' must be a string when provided")
        engine = engine.strip().lower() or "auto"

        candidates = self._resolve_candidates(engine)

        errors: List[str] = []
        for backend in candidates:
            try:
                body = self._search_backend(backend, query, max_results)
                if errors:
                    header = f"Source: {backend.display_name} (web search) - fallback after {'; '.join(errors)}"
                else:
                    header = f"Source: {backend.display_name} (web search)"
                return f"{header}\n\n{body}"
            except ToolError as e:
                errors.append(f"{backend.name}: {e}")

        raise ToolError(f"all web search backends failed: {'; '.join(errors)}")

    def _resolve_candidates(self, engine: str) -> List[_Backend]:
        """The engines to try, in order, and only the keys they need.

        Which keys are read is decided by the engine asked for rather than by
        reading every key and choosing afterwards. That is not tidiness: a key
        is read from the OS keychain, and on a passphrase-locked store with no
        terminal to ask on, the read *blocks* rather than fails — so reading a
        credential a call has no use for can hang the call.

        A keychain that will not open raises ``SecretStoreError`` from here, as
        it does for every credentialed tool.
        """
        # An unrecognized engine behaves like ``auto``, which is every engine
        # in order.
        wanted = [row for row in _KEYED_ENGINES if row[0] == engine] or list(_KEYED_ENGINES)

        out: List[_Backend] = []
        for name, display_name, env_name in wanted:
            key = (get_secret(secret_name_from_env(env_name)) or "").strip()
            if key:
                out.append(_Backend(name, display_name, key))
        if not out:
            names = ", ".join(row[2] for row in wanted)
            raise ToolError(f"no web search key is configured; set {names} to use WebSearch")
        return out

    def _search_backend(self, backend: _Backend, query: str, max_results: int) -> str:
        if backend.name == "parallel":
            return self._search_parallel(query, max_results, backend.key or "")
        if backend.name == "tavily":
            return self._search_tavily(query, max_results, backend.key or "")
        if backend.name == "brave":
            return self._search_brave(query, max_results, backend.key or "")
        if backend.name == "serpapi":
            return self._search_serpapi(query, max_results, backend.key or "")
        raise ToolError(f"unknown search engine: {backend.name}")

    def _search_parallel(self, query: str, max_results: int, key: str) -> str:
        # The tool takes one query, which serves as both the objective and the
        # single keyword query Parallel requires.
        body = {
            "objective": query,
            "search_queries": [query],
            "mode": _PARALLEL_MODE,
            "advanced_settings": {
                "max_results": max_results,
                "excerpt_settings": {"max_chars_per_result": _PARALLEL_CHARS_PER_RESULT},
            },
        }
        req = urllib.request.Request(
            "https://api.parallel.ai/v1/search",
            data=json.dumps(body).encode("utf-8"),
            method="POST",
        )
        req.add_header("x-api-key", key)
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", _UA)
        data = self._load_json(req, "parallel")
        lines = []
        for i, row in enumerate((data.get("results") or [])[:max_results]):
            title = (row.get("title") or "").strip()
            url = (row.get("url") or "").strip()
            snippet = " … ".join(
                text.strip() for text in (row.get("excerpts") or []) if isinstance(text, str) and text.strip()
            )
            published = (row.get("publish_date") or "").strip()
            if published:
                snippet = f"[{published}] {snippet}"
            lines.append(f"{i + 1}. {title} ({url})\n   {snippet}")
        return "No results found." if not lines else "\n\n".join(lines)

    def _search_tavily(self, query: str, max_results: int, key: str) -> str:
        body = {
            "query": query,
            "max_results": max_results,
            "include_answer": False,
        }
        data = self._post_json("https://api.tavily.com/search", body, key)
        lines = []
        for i, row in enumerate((data.get("results") or [])[:max_results]):
            title = (row.get("title") or "").strip()
            url = (row.get("url") or "").strip()
            snippet = (row.get("content") or "").strip()
            lines.append(f"{i + 1}. {title} ({url})\n   {snippet}")
        return "No results found." if not lines else "\n\n".join(lines)

    def _search_brave(self, query: str, max_results: int, key: str) -> str:
        url = "https://api.search.brave.com/res/v1/web/search"
        params = urllib.parse.urlencode({"q": query, "count": str(max_results)})
        req = urllib.request.Request(f"{url}?{params}", method="GET")
        req.add_header("X-Subscription-Token", key)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", _UA)
        data = self._load_json(req, "brave")
        rows = (((data.get("web") or {}).get("results")) or [])[:max_results]
        lines = []
        for i, row in enumerate(rows):
            title = (row.get("title") or "").strip()
            url = (row.get("url") or "").strip()
            snippet = (row.get("description") or "").strip()
            lines.append(f"{i + 1}. {title} ({url})\n   {snippet}")
        return "No results found." if not lines else "\n\n".join(lines)

    def _search_serpapi(self, query: str, max_results: int, key: str) -> str:
        params = urllib.parse.urlencode(
            {
                "engine": "google",
                "q": query,
                "num": str(max_results),
                "api_key": key,
            }
        )
        req = urllib.request.Request(f"https://serpapi.com/search.json?{params}", method="GET")
        req.add_header("User-Agent", _UA)
        data = self._load_json(req, "serpapi")
        rows = (data.get("organic_results") or [])[:max_results]
        lines = []
        for i, row in enumerate(rows):
            title = (row.get("title") or "").strip()
            url = (row.get("link") or "").strip()
            snippet = (row.get("snippet") or "").strip()
            lines.append(f"{i + 1}. {title} ({url})\n   {snippet}")
        return "No results found." if not lines else "\n\n".join(lines)

    def _post_json(self, url: str, body: dict, key: str) -> dict:
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST")
        req.add_header("Authorization", f"Bearer {key}")
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", _UA)
        return self._load_json(req, "tavily")

    def _load_json(self, req: urllib.request.Request, backend: str) -> dict:
        try:
            with egress_urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
            raise ToolError(f"{backend} HTTP {e.code}: {body[:500]}")
        except urllib.error.URLError as e:
            raise ToolError(f"{backend}: {e.reason}")

        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise ToolError(f"{backend}: invalid JSON response")
