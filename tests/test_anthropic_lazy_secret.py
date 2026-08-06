"""Tests for lazy secret loading.

Provider auth is no longer resolved inside the Anthropic provider. The provider
stays credential-free; the gateway worker reads API keys from the keychain and
injects them as per-host headers when it builds the egress proxy. These tests
pin that contract: the provider fetches nothing at construction time, and the
gateway loads the secret only when the proxy is built.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import semagentic.runtime.providers.anthropic as anthropic_mod  # noqa: E402
from semagentic.gateway import worker as worker_mod  # noqa: E402


def test_provider_init_does_not_fetch_secret(monkeypatch):
    # The provider must be constructible without touching any secret store and
    # must not put auth into its request headers.
    provider = anthropic_mod.AnthropicProvider(base_url="http://localhost:9000")
    assert provider.api_key is None

    headers = provider._headers()
    assert "x-api-key" not in headers


def test_auth_secret_is_loaded_lazily(monkeypatch):
    calls = {"count": 0}

    def fake_get_secret(name):
        calls["count"] += 1
        return "lazy-key"

    monkeypatch.setattr(worker_mod, "get_secret", fake_get_secret)

    # Importing / patching alone must not read any secret.
    assert calls["count"] == 0

    proxy = worker_mod._build_gateway_proxy()

    # The secret is read only when the proxy is built, and it lands in the
    # per-host header map for the Anthropic API host.
    assert calls["count"] >= 1
    assert proxy.provider_headers["api.anthropic.com"]["x-api-key"] == "lazy-key"


def test_missing_key_omits_header(monkeypatch):
    calls = {"count": 0}

    def fake_get_secret(name):
        calls["count"] += 1
        return ""

    monkeypatch.setattr(worker_mod, "get_secret", fake_get_secret)

    proxy = worker_mod._build_gateway_proxy()

    # An empty key means no header is injected for the Anthropic host; the
    # gateway does not raise here.
    assert calls["count"] >= 1
    assert "api.anthropic.com" not in proxy.provider_headers
