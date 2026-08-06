"""Offline tests for the WebSearch tool backend-resolution behavior."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import semagentic.secrets as secrets_mod  # noqa: E402
from semagentic.gateway.search import WebSearchTool  # noqa: E402


class FakeKeyring:
    def __init__(self):
        self.data = {}

    def get_password(self, service, username):
        return self.data.get((service, username))

    def set_password(self, service, username, password):
        self.data[(service, username)] = password

    def delete_password(self, service, username):
        self.data.pop((service, username), None)


def _use_fake_keyring(data: dict[str, str] | None = None):
    fake = FakeKeyring()
    if data:
        for username, password in data.items():
            fake.set_password(secrets_mod.SERVICE_NAME, username, password)
    # Pin the generic KeyringSecret backend so the fake module-level keyring is
    # actually consulted. On Windows the default backend is WindowsKeyringSecret,
    # which reads Credential Manager directly and ignores secrets_mod.keyring.
    old = (secrets_mod.keyring, secrets_mod.active_secret_backend())
    secrets_mod.keyring = fake
    secrets_mod.configure_secret_backend(secrets_mod.KeyringSecret())
    return old, fake


def _restore(old):
    old_keyring, old_backend = old
    secrets_mod.keyring = old_keyring
    secrets_mod.configure_secret_backend(old_backend)


def test_candidates_auto_with_keys_and_ddg_floor():
    old, _ = _use_fake_keyring(
        {
            "tavily_api_key": "t",
            "brave_search_api_key": "b",
            "serpapi_api_key": "s",
        }
    )
    try:
        tool = WebSearchTool()
        chain = [b.name for b in tool._resolve_candidates("auto")]
        assert chain == ["tavily", "brave", "serpapi", "duckduckgo"]
    finally:
        _restore(old)


def test_candidates_auto_without_keys_uses_ddg_only():
    old, _ = _use_fake_keyring()
    try:
        tool = WebSearchTool()
        chain = [b.name for b in tool._resolve_candidates("auto")]
        assert chain == ["duckduckgo"]
    finally:
        _restore(old)


def test_candidates_pinned_engine_still_falls_back_to_ddg():
    old, _ = _use_fake_keyring({"tavily_api_key": "t"})
    try:
        tool = WebSearchTool()
        chain = [b.name for b in tool._resolve_candidates("tavily")]
        assert chain == ["tavily", "duckduckgo"]
    finally:
        _restore(old)


def test_candidates_pinned_ddg_has_no_extra_fallback():
    old, _ = _use_fake_keyring(
        {
            "tavily_api_key": "t",
            "brave_search_api_key": "b",
            "serpapi_api_key": "s",
        }
    )
    try:
        tool = WebSearchTool()
        chain = [b.name for b in tool._resolve_candidates("ddg")]
        assert chain == ["duckduckgo"]
    finally:
        _restore(old)


def test_source_header_includes_backend_name():
    old, _ = _use_fake_keyring()
    tool = WebSearchTool()

    # Monkeypatch backend resolution and fetch to keep this test offline.
    tool._resolve_candidates = lambda engine: [
        type("B", (), {"name": "duckduckgo", "display_name": "DuckDuckGo", "key": None})()
    ]
    tool._search_backend = lambda backend, query, max_results: "1. Example (https://example.com)\n   Snippet"

    try:
        out = tool.call({"query": "example"})
        assert out.startswith("Source: DuckDuckGo (web search)")
    finally:
        _restore(old)


def test_parse_ddg_lite_single_quote_markup():
    tool = WebSearchTool()
    sample = """
    <a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com&amp;rut=abc" class='result-link'>Example Title</a>
    <td class='result-snippet'>Example <b>snippet</b> text.</td>
    """
    links, snippets = tool._parse_ddg_results(sample, 5)
    assert links == [("Example Title", "https://example.com")]
    assert snippets == ["Example snippet text."]


if __name__ == "__main__":
    test_candidates_auto_with_keys_and_ddg_floor()
    test_candidates_auto_without_keys_uses_ddg_only()
    test_candidates_pinned_engine_still_falls_back_to_ddg()
    test_candidates_pinned_ddg_has_no_extra_fallback()
    test_source_header_includes_backend_name()
    test_parse_ddg_lite_single_quote_markup()
    print("all tests passed")
