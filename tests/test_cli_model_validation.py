"""Offline tests for CLI model validation against provider discovery."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.cli import _validate_model_against_discovery  # noqa: E402
from semagentic.config import AppConfig  # noqa: E402
from semagentic.errors import ProviderError  # noqa: E402
from semagentic.providers import Provider, ProviderKind  # noqa: E402
import semagentic.cli as cli_mod  # noqa: E402


class StubProvider(Provider):
    kind = ProviderKind.OPENAI

    def __init__(self, models=None, error: Exception | None = None):
        self._models = models or []
        self._error = error

    def stream(self, req):
        raise AssertionError("stream should not be called in this test")

    def list_models(self):
        if self._error:
            raise self._error
        return list(self._models)


def test_validate_accepts_exact_model_id():
    cfg = AppConfig()
    stub = StubProvider(models=["gpt-4o", "gpt-4.1"])
    old = cli_mod.build_provider
    cli_mod.build_provider = lambda model, _cfg: stub
    try:
        provider, msg = _validate_model_against_discovery("gpt-4o", cfg)
        assert provider is stub
        assert msg is None
    finally:
        cli_mod.build_provider = old


def test_validate_accepts_prefixed_alias_against_stripped_list_id():
    cfg = AppConfig()
    stub = StubProvider(models=["nvidia/Qwen3.6-35B-A3B-NVFP4"])
    old = cli_mod.build_provider
    cli_mod.build_provider = lambda model, _cfg: stub
    try:
        provider, msg = _validate_model_against_discovery(
            "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4", cfg
        )
        assert provider is stub
        assert msg is None
    finally:
        cli_mod.build_provider = old


def test_validate_rejects_unknown_model_when_discovery_available():
    cfg = AppConfig()
    stub = StubProvider(models=["gpt-4o", "gpt-4.1"])
    old = cli_mod.build_provider
    cli_mod.build_provider = lambda model, _cfg: stub
    try:
        provider, msg = _validate_model_against_discovery("gpt-9-fake", cfg)
        assert provider is None
        assert msg is not None
        assert "not found in provider discovery list" in msg
    finally:
        cli_mod.build_provider = old


def test_validate_warns_when_discovery_unavailable():
    cfg = AppConfig()
    stub = StubProvider(error=ProviderError("connection refused"))
    old = cli_mod.build_provider
    cli_mod.build_provider = lambda model, _cfg: stub
    try:
        provider, msg = _validate_model_against_discovery("gpt-4o", cfg)
        assert provider is stub
        assert msg is not None
        assert "could not validate model via discovery" in msg
    finally:
        cli_mod.build_provider = old


if __name__ == "__main__":
    test_validate_accepts_exact_model_id()
    test_validate_accepts_prefixed_alias_against_stripped_list_id()
    test_validate_rejects_unknown_model_when_discovery_available()
    test_validate_warns_when_discovery_unavailable()
    print("all tests passed")
