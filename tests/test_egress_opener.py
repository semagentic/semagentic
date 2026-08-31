"""Tests for gateway egress route selection."""

from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.gateway import egress_opener


def test_loopback_urls_bypass_the_session_proxy(monkeypatch):
    seen = []

    def build_opener(handler):
        seen.append(handler.proxies)
        return object()

    monkeypatch.setattr(egress_opener.urllib.request, "build_opener", build_opener)

    with egress_opener.egress_as("http://session:token@proxy:3128"):
        egress_opener.opener("http://localhost:8000/v1/models")
        egress_opener.opener("http://127.0.0.1:8000/v1/models")
        egress_opener.opener("http://[::1]:8000/v1/models")

    assert seen == [{}, {}, {}]


def test_non_loopback_urls_use_the_session_proxy(monkeypatch):
    seen = []

    def build_opener(handler):
        seen.append(handler.proxies)
        return object()

    monkeypatch.setattr(egress_opener.urllib.request, "build_opener", build_opener)

    with egress_opener.egress_as("http://session:token@proxy:3128"):
        egress_opener.opener("https://api.openai.com/v1/models")

    assert seen == [{
        "http": "http://session:token@proxy:3128",
        "https": "http://session:token@proxy:3128",
    }]