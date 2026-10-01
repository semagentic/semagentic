"""Offline tests for the WebSearch tool backend-resolution behavior."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import semagentic.secrets as secrets_mod  # noqa: E402
from semagentic.gateway.search import WebSearchTool  # noqa: E402
from semagentic.runtime.errors import ToolError  # noqa: E402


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


def test_candidates_auto_tries_every_keyed_engine_in_order():
    old, _ = _use_fake_keyring(
        {
            "parallel_api_key": "p",
            "tavily_api_key": "t",
            "brave_search_api_key": "b",
            "serpapi_api_key": "s",
        }
    )
    try:
        tool = WebSearchTool()
        chain = [b.name for b in tool._resolve_candidates("auto")]
        assert chain == ["parallel", "brave", "tavily", "serpapi"]
    finally:
        _restore(old)


def test_candidates_auto_skips_engines_without_a_key():
    old, _ = _use_fake_keyring({"brave_search_api_key": "b"})
    try:
        tool = WebSearchTool()
        chain = [b.name for b in tool._resolve_candidates("auto")]
        assert chain == ["brave"]
    finally:
        _restore(old)


def test_no_key_at_all_is_an_error_naming_the_keys():
    old, _ = _use_fake_keyring()
    try:
        tool = WebSearchTool()
        with pytest.raises(ToolError) as e:
            tool._resolve_candidates("auto")
        assert "PARALLEL_API_KEY, BRAVE_SEARCH_API_KEY, TAVILY_API_KEY, SERPAPI_API_KEY" in str(e.value)
    finally:
        _restore(old)


def test_a_pinned_engine_does_not_fall_back_to_another():
    old, _ = _use_fake_keyring({"tavily_api_key": "t", "brave_search_api_key": "b"})
    try:
        tool = WebSearchTool()
        chain = [b.name for b in tool._resolve_candidates("tavily")]
        assert chain == ["tavily"]
    finally:
        _restore(old)


def test_a_pinned_engine_without_its_key_names_only_that_key():
    old, _ = _use_fake_keyring({"tavily_api_key": "t"})
    try:
        tool = WebSearchTool()
        with pytest.raises(ToolError) as e:
            tool._resolve_candidates("brave")
        assert str(e.value).endswith("set BRAVE_SEARCH_API_KEY to use WebSearch")
    finally:
        _restore(old)


class RecordingSecret(secrets_mod.Secret):
    """A store that records every name asked of it, and holds nothing.

    Standing in for the keychain rather than faking one: what these tests are
    about is *which* secrets a call reaches for, so the interesting output is
    the list of reads, not their values.
    """

    def __init__(self):
        self.reads: list[str] = []

    def get(self, secret_name: str):
        self.reads.append(secret_name)
        return None

    def set(self, secret_name: str, value: str) -> None:  # pragma: no cover - unused
        raise AssertionError("a search must never write a secret")

    def delete(self, secret_name: str) -> None:  # pragma: no cover - unused
        raise AssertionError("a search must never delete a secret")


class LockedSecret(RecordingSecret):
    """A store that will not open, the way a locked keychain will not."""

    def get(self, secret_name: str):
        self.reads.append(secret_name)
        raise secrets_mod.SecretStoreError("keychain access failed: locked")


def _use_secret_backend(backend):
    old = secrets_mod.active_secret_backend()
    secrets_mod.configure_secret_backend(backend)
    return old


def test_a_pinned_engine_reads_only_its_own_key():
    """Reading a key the call has no use for is not merely wasted work.

    A key comes from the OS keychain, and a passphrase-locked store with no
    terminal to prompt on *blocks* the read rather than failing it — so a
    credential the call has no use for is enough to hang the call.
    """
    recorder = RecordingSecret()
    old = _use_secret_backend(recorder)
    try:
        tool = WebSearchTool()
        with pytest.raises(ToolError):
            tool._resolve_candidates("brave")
        assert recorder.reads == ["brave_search_api_key"]
    finally:
        secrets_mod.configure_secret_backend(old)


def test_auto_reads_every_keyed_engine_because_it_may_use_any():
    recorder = RecordingSecret()
    old = _use_secret_backend(recorder)
    try:
        tool = WebSearchTool()
        with pytest.raises(ToolError):
            tool._resolve_candidates("auto")
        assert recorder.reads == ["parallel_api_key", "brave_search_api_key", "tavily_api_key", "serpapi_api_key"]
    finally:
        secrets_mod.configure_secret_backend(old)


def test_a_store_that_will_not_open_is_not_reported_as_a_missing_key():
    old = _use_secret_backend(LockedSecret())
    try:
        tool = WebSearchTool()
        with pytest.raises(secrets_mod.SecretStoreError):
            tool._resolve_candidates("auto")
    finally:
        secrets_mod.configure_secret_backend(old)


def test_source_header_includes_backend_name():
    old, _ = _use_fake_keyring()
    tool = WebSearchTool()

    # Monkeypatch backend resolution and fetch to keep this test offline.
    tool._resolve_candidates = lambda engine: [
        type("B", (), {"name": "tavily", "display_name": "Tavily", "key": "t"})()
    ]
    tool._search_backend = lambda backend, query, max_results: "1. Example (https://example.com)\n   Snippet"

    try:
        out = tool.call({"query": "example"})
        assert out.startswith("Source: Tavily (web search)")
    finally:
        _restore(old)


def test_tavily_sends_its_key_as_a_bearer_header(monkeypatch):
    import io
    import json

    import semagentic.gateway.search as search_mod

    sent = []

    def fake_urlopen(req, timeout):
        sent.append(req)
        return io.BytesIO(b'{"results": [{"title": "T", "url": "https://t.example", "content": "c"}]}')

    monkeypatch.setattr(search_mod, "egress_urlopen", fake_urlopen)
    out = WebSearchTool()._search_tavily("q", 3, "tvly-k")

    assert out.startswith("1. T (https://t.example)")
    assert sent[0].get_header("Authorization") == "Bearer tvly-k"
    assert "api_key" not in json.loads(sent[0].data)


def test_parallel_sends_its_key_and_formats_excerpts(monkeypatch):
    import io
    import json

    import semagentic.gateway.search as search_mod

    sent = []

    def fake_urlopen(req, timeout):
        sent.append(req)
        return io.BytesIO(json.dumps({
            "search_id": "search_1",
            "results": [
                {"url": "https://p.example", "title": "P", "publish_date": "2026-09-28",
                 "excerpts": ["first", "second"]},
                {"url": "https://q.example", "title": None, "excerpts": []},
            ],
        }).encode("utf-8"))

    monkeypatch.setattr(search_mod, "egress_urlopen", fake_urlopen)
    out = WebSearchTool()._search_parallel("eagles score", 3, "par-k")

    assert out == "1. P (https://p.example)\n   [2026-09-28] first … second\n\n2.  (https://q.example)\n   "
    req = sent[0]
    assert req.full_url == "https://api.parallel.ai/v1/search"
    assert req.get_header("X-api-key") == "par-k"
    body = json.loads(req.data)
    assert body["search_queries"] == ["eagles score"]
    assert body["advanced_settings"]["max_results"] == 3
    assert "par-k" not in req.data.decode("utf-8")
