"""Tests for lazy secret loading in Anthropic provider."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.errors import ProviderError  # noqa: E402
import semagentic.runtime.providers.anthropic as anthropic_mod  # noqa: E402


def test_provider_init_does_not_fetch_secret(monkeypatch):
    calls = {"count": 0}

    def fake_get_secret(_):
        calls["count"] += 1
        return "unused"

    monkeypatch.setattr(anthropic_mod, "get_secret", fake_get_secret)

    provider = anthropic_mod.AnthropicProvider(base_url="http://localhost:9000")
    assert calls["count"] == 0
    headers = provider._headers()
    assert "x-api-key" not in headers


def test_auth_secret_is_loaded_lazily(monkeypatch):
    calls = {"count": 0}

    def fake_get_secret(_):
        calls["count"] += 1
        return "lazy-key"

    monkeypatch.setattr(anthropic_mod, "get_secret", fake_get_secret)

    provider = anthropic_mod.AnthropicProvider(base_url="https://api.anthropic.com")
    assert calls["count"] == 0

    headers = provider._headers()
    assert calls["count"] == 1
    assert headers["x-api-key"] == "lazy-key"


def test_auth_raises_only_when_needed(monkeypatch):
    calls = {"count": 0}

    def fake_get_secret(_):
        calls["count"] += 1
        return ""

    monkeypatch.setattr(anthropic_mod, "get_secret", fake_get_secret)

    provider = anthropic_mod.AnthropicProvider(base_url="https://api.anthropic.com")
    assert calls["count"] == 0

    try:
        provider._headers()
        assert False, "expected ProviderError"
    except ProviderError as e:
        assert "ANTHROPIC_API_KEY" in str(e)
    assert calls["count"] == 1
