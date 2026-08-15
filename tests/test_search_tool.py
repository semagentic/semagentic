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


def test_an_explicit_ddg_search_reads_no_secret_at_all():
    """The keyless engine must not touch the keychain to be chosen.

    Reading one is not merely wasted work. A key comes from the OS keychain,
    and a passphrase-locked store with no terminal to prompt on *blocks* the
    read rather than failing it — so a credential the call has no use for is
    enough to hang the call.
    """
    recorder = RecordingSecret()
    old = _use_secret_backend(recorder)
    try:
        tool = WebSearchTool()
        assert [b.name for b in tool._resolve_candidates("ddg")] == ["duckduckgo"]
        assert recorder.reads == []
    finally:
        secrets_mod.configure_secret_backend(old)


def test_a_pinned_engine_reads_only_its_own_key():
    recorder = RecordingSecret()
    old = _use_secret_backend(recorder)
    try:
        tool = WebSearchTool()
        tool._resolve_candidates("brave")
        assert recorder.reads == ["brave_search_api_key"]
    finally:
        secrets_mod.configure_secret_backend(old)


def test_auto_reads_every_keyed_engine_because_it_may_use_any():
    recorder = RecordingSecret()
    old = _use_secret_backend(recorder)
    try:
        tool = WebSearchTool()
        tool._resolve_candidates("auto")
        assert recorder.reads == ["tavily_api_key", "brave_search_api_key", "serpapi_api_key"]
    finally:
        secrets_mod.configure_secret_backend(old)


def test_a_store_that_will_not_open_still_leaves_duckduckgo():
    """A keychain failure costs the keyed engines, not the search."""
    old = _use_secret_backend(LockedSecret())
    try:
        tool = WebSearchTool()
        assert [b.name for b in tool._resolve_candidates("auto")] == ["duckduckgo"]
    finally:
        secrets_mod.configure_secret_backend(old)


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
