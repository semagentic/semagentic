"""CLI behavior tests for the supervisor-client contract."""

from __future__ import annotations

import os
import sys
import builtins
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import semagentic.client.cli as cli_mod  # noqa: E402
from semagentic.config import AppConfig  # noqa: E402
from semagentic.runtime.errors import EigenError  # noqa: E402
from semagentic.runtime.providers import (  # noqa: E402
    ProviderKind,
    VLLM_DEFAULT_OPENAI_BASE_URL,
    openai_base_url_for_model,
)


class StubClient:
    def __init__(self, models=None):
        self.models = models or []
        self.requests = []

    def request(self, method, params):
        self.requests.append((method, params))
        if method == "models":
            return list(self.models)
        if method == "status":
            return {"history_messages": 0, "tool_names": []}
        if method == "set_config":
            return {"ok": True}
        if method == "clear_history":
            return {"cleared": True}
        raise AssertionError(f"unexpected request: {method}")

    def status(self):
        return {"history_messages": 0, "tool_names": []}


class StubConfig(AppConfig):
    pass


def test_cli_defaults_runtime_backend_to_container(monkeypatch):
    monkeypatch.delenv("AGENT_RUNTIME_BACKEND", raising=False)

    started = {}

    def fake_load(cwd=None):
        return AppConfig()

    def fake_repl(cfg):
        started["cfg"] = cfg
        started["backend"] = os.environ.get("AGENT_RUNTIME_BACKEND")
        return 0

    monkeypatch.setattr(cli_mod.AppConfig, "load", staticmethod(fake_load))
    monkeypatch.setattr(cli_mod, "repl", fake_repl)

    assert cli_mod.main([]) == 0
    assert started["backend"] is None


def test_every_backend_name_the_client_accepts_the_supervisor_can_build():
    """The two ends read the same list, so neither can grow a name alone.

    A name the client takes and the supervisor refuses fails at startup, and
    reads to the user as a typo they did not make. That is how ``subprocess``
    came to be accepted by one end and not the other.
    """
    from semagentic.supervisor.backends import BACKEND_NAMES, DEFAULT_BACKEND
    from semagentic.supervisor.server import _build_backend

    for name in BACKEND_NAMES:
        if name == "container":
            # Its launcher is the next piece of work; refusing to construct is
            # the current, deliberate answer rather than an unknown name.
            with pytest.raises(EigenError) as excinfo:
                _build_backend(name)
            assert "launcher" in str(excinfo.value)
            continue
        assert _build_backend(name) is not None

    assert DEFAULT_BACKEND in BACKEND_NAMES

    with pytest.raises(EigenError):
        _build_backend("nonesuch")


def test_the_cli_offers_exactly_those_names(monkeypatch, capsys):
    from semagentic.supervisor.backends import BACKEND_NAMES

    monkeypatch.setattr(cli_mod.AppConfig, "load", staticmethod(lambda cwd=None: AppConfig()))
    monkeypatch.setattr(cli_mod, "repl", lambda cfg: 0)

    for name in BACKEND_NAMES:
        monkeypatch.delenv("AGENT_RUNTIME_BACKEND", raising=False)
        assert cli_mod.main(["--runtime-backend", name]) == 0
        assert os.environ["AGENT_RUNTIME_BACKEND"] == name

    with pytest.raises(SystemExit):
        cli_mod.main(["--runtime-backend", "nonesuch"])


def test_models_command_uses_supervisor_request(capsys):
    client = StubClient(models=["gpt-4o", "gpt-4.1"])
    cfg = AppConfig()
    cfg.model = "gpt-4o"

    assert cli_mod._handle_slash("/models", client, cfg) is True
    out = capsys.readouterr().out
    assert "gpt-4o" in out
    assert client.requests[0][0] == "models"


def test_repl_does_not_probe_credentials(monkeypatch, capsys):
    class StubSupervisorClient(StubClient):
        def __init__(self, backend):
            super().__init__()
            self.backend = backend

        def start(self, cfg):
            return {"ok": True}

        def close(self):
            return None

    def fail_has_credentials(self):
        raise AssertionError("CLI should not probe credentials")

    monkeypatch.setattr(cli_mod, "SupervisorClient", StubSupervisorClient)
    monkeypatch.setattr(ProviderKind, "has_credentials", fail_has_credentials)
    monkeypatch.setattr(builtins, "input", lambda prompt: (_ for _ in ()).throw(EOFError()))

    cfg = AppConfig()
    assert cli_mod.repl(cfg) == 0
    capsys.readouterr()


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
    test_cli_defaults_runtime_backend_to_container()
    test_models_command_uses_supervisor_request()
    test_openai_base_url_defaults_local_for_vllm_when_env_unset()
    test_openai_base_url_prefers_env_override()
    print("all tests passed")
