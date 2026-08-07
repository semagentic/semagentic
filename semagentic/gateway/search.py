"""Web search tool.

Dependency-free web search with backend fallback:

  1. Tavily (TAVILY_API_KEY)
  2. Brave (BRAVE_SEARCH_API_KEY)
  3. SerpAPI (SERPAPI_API_KEY)
  4. DuckDuckGo HTML scrape (no key)

The tool returns a stable text format with a leading "Source:" header so the
model can attribute where results came from.
"""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import List

from ..runtime.errors import ToolError
from ..secrets import get_secret, secret_name_from_env
from ..runtime.tools import Tool, opt_int, req_str

DEFAULT_MAX_RESULTS = 5
MAX_RESULTS_CAP = 10
_UA = "semagentic/0.1"
_DDG_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


@dataclass
class _Backend:
    name: str
    display_name: str
    key: str | None = None


class WebSearchTool(Tool):
    name = "WebSearch"
    description = (
        "Search the web and return concise result snippets with titles and URLs. "
        "Supports engine='auto' (default) with fallback across Tavily, Brave, "
        "SerpAPI, then DuckDuckGo. Use this for up-to-date external facts "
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
                    "description": "Search backend: auto|tavily|brave|serpapi|duckduckgo|ddg",
                    "enum": ["auto", "tavily", "brave", "serpapi", "duckduckgo", "ddg"],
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
        if not candidates:
            raise ToolError("no search backends available")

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
        def read_secret(env_name: str) -> str:
            return (get_secret(secret_name_from_env(env_name)) or "").strip()

        tavily = read_secret("TAVILY_API_KEY")
        brave = read_secret("BRAVE_SEARCH_API_KEY")
        serpapi = read_secret("SERPAPI_API_KEY")

        out: List[_Backend] = []
        if engine in ("", "auto"):
            if tavily:
                out.append(_Backend("tavily", "Tavily", tavily))
            if brave:
                out.append(_Backend("brave", "Brave Search", brave))
            if serpapi:
                out.append(_Backend("serpapi", "SerpAPI", serpapi))
            out.append(_Backend("duckduckgo", "DuckDuckGo"))
            return out

        if engine == "tavily":
            if tavily:
                out.append(_Backend("tavily", "Tavily", tavily))
            out.append(_Backend("duckduckgo", "DuckDuckGo"))
            return out

        if engine == "brave":
            if brave:
                out.append(_Backend("brave", "Brave Search", brave))
            out.append(_Backend("duckduckgo", "DuckDuckGo"))
            return out

        if engine == "serpapi":
            if serpapi:
                out.append(_Backend("serpapi", "SerpAPI", serpapi))
            out.append(_Backend("duckduckgo", "DuckDuckGo"))
            return out

        # Explicit DDG choice means no further fallback chain.
        if engine in ("duckduckgo", "ddg"):
            return [_Backend("duckduckgo", "DuckDuckGo")]

        # Unknown engine -> behave like auto.
        return self._resolve_candidates("auto")

    def _search_backend(self, backend: _Backend, query: str, max_results: int) -> str:
        if backend.name == "tavily":
            return self._search_tavily(query, max_results, backend.key or "")
        if backend.name == "brave":
            return self._search_brave(query, max_results, backend.key or "")
        if backend.name == "serpapi":
            return self._search_serpapi(query, max_results, backend.key or "")
        return self._search_ddg(query, max_results)

    def _search_tavily(self, query: str, max_results: int, key: str) -> str:
        body = {
            "api_key": key,
            "query": query,
            "max_results": max_results,
            "include_answer": False,
        }
        data = self._post_json("https://api.tavily.com/search", body)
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

    def _search_ddg(self, query: str, max_results: int) -> str:
        html_text = self._fetch_ddg_html("https://html.duckduckgo.com/html/", query)
        links, snippets = self._parse_ddg_results(html_text, max_results)

        # DDG sometimes returns anti-bot anomaly pages on /html without error status.
        if not links or self._looks_like_ddg_block_page(html_text):
            lite_html = self._fetch_ddg_html("https://lite.duckduckgo.com/lite/", query)
            lite_links, lite_snippets = self._parse_ddg_results(lite_html, max_results)
            if lite_links:
                links, snippets = lite_links, lite_snippets

        if not links:
            return "No results found."

        lines = []
        for i, (title, url) in enumerate(links):
            snippet = snippets[i] if i < len(snippets) else ""
            lines.append(f"{i + 1}. {title} ({url})\n   {snippet}")
        return "\n\n".join(lines)

    def _fetch_ddg_html(self, base_url: str, query: str) -> str:
        params = urllib.parse.urlencode({"q": query})
        req = urllib.request.Request(
            f"{base_url}?{params}",
            method="GET",
            headers={"User-Agent": _DDG_UA},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
            raise ToolError(f"duckduckgo HTTP {e.code}: {body[:300]}")
        except urllib.error.URLError as e:
            raise ToolError(f"duckduckgo: {e.reason}")

    @staticmethod
    def _looks_like_ddg_block_page(html_text: str) -> bool:
        """Whether DuckDuckGo served an anti-bot page rather than results.

        These come back with HTTP 200 and a plausible-looking body, so status
        code is no signal and parsing can even yield a few anchors. Detecting
        them is what lets ``_search_ddg`` retry against /lite.
        """
        lowered = html_text.lower()
        return any(
            marker in lowered
            for marker in (
                "anomaly_modal",
                "unfortunately, bots use duckduckgo too",
                "detected unusual activity",
            )
        )

    def _parse_ddg_results(self, html_text: str, max_results: int) -> tuple[list[tuple[str, str]], list[str]]:
        anchor_re = re.compile(r"<a\s+([^>]*?)>(.*?)</a>", re.IGNORECASE | re.DOTALL)
        href_attr_re = re.compile(r"\bhref\s*=\s*['\"]([^'\"]+)['\"]", re.IGNORECASE)
        class_attr_re = re.compile(r"\bclass\s*=\s*['\"]([^'\"]+)['\"]", re.IGNORECASE)
        snippet_re = re.compile(
            r"class=['\"](?:result__snippet|result-snippet)['\"][^>]*>(.*?)</(?:a|div|td)>",
            re.IGNORECASE | re.DOTALL,
        )

        links = []
        for m in anchor_re.finditer(html_text):
            attrs = m.group(1)
            class_m = class_attr_re.search(attrs)
            if not class_m:
                continue
            class_tokens = set(class_m.group(1).split())
            if "result__a" not in class_tokens and "result-link" not in class_tokens:
                continue
            href_m = href_attr_re.search(attrs)
            if not href_m:
                continue
            href = self._clean_ddg_href(href_m.group(1))
            title = self._strip_html(m.group(2))
            links.append((title, href))
            if len(links) >= max_results:
                break

        snippets = []
        for m in snippet_re.finditer(html_text):
            snippets.append(self._strip_html(m.group(1) or ""))
            if len(snippets) >= max_results:
                break
        return links, snippets

    def _post_json(self, url: str, body: dict) -> dict:
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", _UA)
        return self._load_json(req, "tavily")

    def _load_json(self, req: urllib.request.Request, backend: str) -> dict:
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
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

    @staticmethod
    def _strip_html(s: str) -> str:
        text = re.sub(r"<[^>]+>", "", s)
        text = html.unescape(text)
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _clean_ddg_href(href: str) -> str:
        # DDG often wraps outbound URLs as /l/?uddg=<encoded target>.
        href = html.unescape(href)
        parsed = urllib.parse.urlparse(href)
        if parsed.netloc.endswith("duckduckgo.com") or href.startswith("/"):
            qs = urllib.parse.parse_qs(parsed.query)
            uddg = qs.get("uddg")
            if uddg:
                return urllib.parse.unquote(uddg[0])
        return href