"""Offline tests for CLI model validation against provider discovery."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.cli import _validate_model_against_discovery  # noqa: E402
from semagentic.config import AppConfig  # noqa: E402
from semagentic.runtime.errors import ProviderError  # noqa: E402
from semagentic.runtime.providers import (  # noqa: E402
    Provider,
    ProviderKind,
    VLLM_DEFAULT_OPENAI_BASE_URL,
    openai_base_url_for_model,
)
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


def test_appconfig_default_model_is_claude_sonnet_5():
    cfg = AppConfig()
    assert cfg.model == "claude-sonnet-5"


def test_openai_base_url_defaults_local_for_vllm_when_env_unset():
    old = os.environ.pop("OPENAI_BASE_URL", None)
    try:
        assert openai_base_url_for_model("vllm/nvidia/Qwen3.6-35B-A3B-NVFP4") == VLLM_DEFAULT_OPENAI_BASE_URL
        assert openai_base_url_for_model("gpt-4o") is None
    finally:
        if old is not None:
            os.environ["OPENAI_BASE_URL"] = old


def test_openai_base_url_prefers_env_override():
    old = os.environ.get("OPENAI_BASE_URL")
    os.environ["OPENAI_BASE_URL"] = "http://127.0.0.1:9000/v1"
    try:
        assert openai_base_url_for_model("vllm/foo") == "http://127.0.0.1:9000/v1"
        assert openai_base_url_for_model("gpt-4o") == "http://127.0.0.1:9000/v1"
    finally:
        if old is None:
            os.environ.pop("OPENAI_BASE_URL", None)
        else:
            os.environ["OPENAI_BASE_URL"] = old


if __name__ == "__main__":
    test_validate_accepts_exact_model_id()
    test_validate_accepts_prefixed_alias_against_stripped_list_id()
    test_validate_rejects_unknown_model_when_discovery_available()
    test_validate_warns_when_discovery_unavailable()
    test_appconfig_default_model_is_claude_sonnet_5()
    test_openai_base_url_defaults_local_for_vllm_when_env_unset()
    test_openai_base_url_prefers_env_override()
    print("all tests passed")
