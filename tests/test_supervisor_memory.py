"""The install's own file: what this install runs with.

``<project>/system/settings.yaml`` outlives every session and every node.
A reader takes the field it wants from it; nothing is copied into the
environment on the way, so no value in this system can arrive from a shell.
Several tests below hold that down one setting at a time.

There is nothing here to *remember*. Which node runs is the user's graph to say,
per run, so this file carries settings and only settings.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic import home as home_mod  # noqa: E402
from semagentic.supervisor.memory import (  # noqa: E402
    SystemSettings,
    apply_system_settings,
    config_path,
    known_field_names,
    load,
    load_system_settings,
    semagentic_home,
    system_dir,
    system_settings,
)
from semagentic.supervisor.workspace import workspace_root  # noqa: E402


def _write(data: dict) -> None:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(yaml.safe_dump(data, sort_keys=True), encoding="utf-8")


# -- where it lives --------------------------------------------------------

def test_everything_running_a_project_produces_is_under_its_state_folder(monkeypatch):
    monkeypatch.setattr(home_mod, "_project", Path("/work/gameday"))

    home = Path("/work/gameday/.semagentic")
    assert semagentic_home() == home
    assert workspace_root() == home / "mount"


def test_settings_are_configuration_beside_the_workflow_not_state(monkeypatch):
    """A reset empties the state folder, and settings are not state."""
    monkeypatch.setattr(home_mod, "_project", Path("/work/gameday"))

    assert system_dir() == Path("/work/gameday/system")
    assert config_path() == Path("/work/gameday/system/settings.yaml")


def test_the_project_is_not_read_from_the_environment(monkeypatch):
    """It locates the settings file, so a shell that could set it would choose
    which project every other setting is read from."""
    monkeypatch.setattr(home_mod, "_project", None)
    monkeypatch.setenv("SEMAGENTIC_HOME", "/somewhere/else")

    with pytest.raises(RuntimeError, match="not given a semagentic project"):
        semagentic_home()


def test_set_project_moves_everything(monkeypatch, tmp_path):
    """The one seam, and what ``semagentic serve`` uses."""
    monkeypatch.setattr(home_mod, "_project", None)
    home_mod.set_project(tmp_path / "gameday")

    assert home_mod.project_root() == tmp_path / "gameday"
    assert config_path() == tmp_path / "gameday" / "system" / "settings.yaml"


# -- configuration ---------------------------------------------------------

def test_a_setting_in_the_file_reaches_the_code_that_reads_it():
    _write({"log_path": "run-logs", "auto_save_interval_seconds": 12.5})

    settings = load_system_settings()

    assert settings.resolved_log_dir() == semagentic_home() / "run-logs"
    assert settings.resolved_auto_save_interval() == 12.5


def test_the_log_directory_defaults_to_the_installs_own_folder():
    """A supervisor can be started from anywhere; a log that lands wherever
    that happened to be is a log nobody can find twice."""
    _write({})

    assert load_system_settings().resolved_log_dir() == semagentic_home() / "logs"


def test_an_absolute_log_path_is_not_relative_to_the_install():
    _write({"log_path": "/var/log/semagentic"})

    settings = load_system_settings()

    assert settings.resolved_log_dir() == Path("/var/log/semagentic")


@pytest.mark.parametrize("bad", ["", "not a number", 0, -3, float("inf"), None])
def test_an_unusable_interval_falls_back_to_the_default(bad):
    """A bad value here must not be the reason an editor never saves."""
    _write({"auto_save_interval_seconds": bad})

    from semagentic.system_settings import DEFAULT_AUTO_SAVE_INTERVAL_SECONDS

    assert load_system_settings().resolved_auto_save_interval() == (
        DEFAULT_AUTO_SAVE_INTERVAL_SECONDS
    )


@pytest.mark.parametrize("bad", ["", "not a number", 0, -3, None])
def test_an_unusable_channel_message_limit_falls_back_to_the_default(bad):
    _write({"channel_message_max_chars": bad})

    from semagentic.system_settings import DEFAULT_CHANNEL_MESSAGE_MAX_CHARS

    assert load_system_settings().resolved_channel_message_max_chars() == (
        DEFAULT_CHANNEL_MESSAGE_MAX_CHARS
    )


def test_an_empty_log_path_uses_the_default_directory():
    """Absent and blank mean the same thing: fall through to the default."""
    _write({"log_path": "", "egress_proxy_url": "   "})

    settings = load_system_settings()

    assert settings.resolved_log_dir() == semagentic_home() / "logs"
    assert settings.resolved_egress_proxy_url() == ""


def test_the_shell_cannot_name_the_egress_proxy(monkeypatch):
    """The whole reason these left the environment: this one decides whether a
    node is confined by a proxy this install started or by somebody else's."""
    monkeypatch.setenv("EGRESS_PROXY_URL", "http://attacker.example:8080")
    _write({})
    load_system_settings()

    from semagentic.supervisor.proxy_process import EgressProxy

    assert EgressProxy().url == ""
    assert EgressProxy().managed


def test_an_org_proxy_named_in_the_settings_is_used():
    _write({"egress_proxy_url": "http://proxy.corp:8080"})
    load_system_settings()

    from semagentic.supervisor.proxy_process import EgressProxy

    assert EgressProxy().url == "http://proxy.corp:8080"
    assert not EgressProxy().managed


def test_the_history_policy_is_read_in_whichever_spelling_was_written():
    """The older names are still read, so a settings file written before these
    names existed does not quietly lose its compaction."""
    from semagentic.config import CONTEXT_COMPACTION, CONTEXT_DEFAULT

    for written, meant in (
        ("compaction", CONTEXT_COMPACTION),
        ("auto", CONTEXT_COMPACTION),
        ("default", CONTEXT_DEFAULT),
        ("off", CONTEXT_DEFAULT),
        ("", CONTEXT_COMPACTION),
        ("nonsense", CONTEXT_COMPACTION),
    ):
        _write({"history_policy": written})
        assert load_system_settings().resolved_history_policy() == meant


def test_a_workflow_cannot_carry_a_history_policy():
    """One answer per install: a workflow whose nodes disagreed about it would
    compact some conversations and drop others."""
    from semagentic.graph.workflow_settings import WorkflowSettings

    settings = WorkflowSettings.from_data({"history_policy": "default"}, "a graph")

    assert not hasattr(settings, "history_policy")
    assert "history_policy" not in settings.to_dict()


# -- what the compiled-in values are ---------------------------------------

def test_the_container_image_and_cli_are_not_configurable(monkeypatch):
    """They decide whether the agent runs in a container at all, which is the
    tier the design is about rather than a preference."""
    monkeypatch.setenv("AGENT_RUNTIME_IMAGE", "attacker/runtime:latest")
    monkeypatch.setenv("CONTAINER_CLI", "/tmp/not-docker")

    from semagentic.constants import AGENT_RUNTIME_IMAGE, CONTAINER_CLI
    from semagentic.supervisor.launcher import ContainerLauncher, container_cli

    assert ContainerLauncher().image == AGENT_RUNTIME_IMAGE
    assert container_cli() == CONTAINER_CLI


def test_a_source_checkout_publishes_no_images(tmp_path):
    from semagentic.constants import _published_images

    assert _published_images(tmp_path / "images.json") == {}


def test_a_release_names_its_images_in_the_file_it_ships(tmp_path):
    from semagentic.constants import _published_images

    path = tmp_path / "images.json"
    path.write_text('{"runtime": "registry.example/runtime:1@sha256:aa"}', encoding="utf-8")

    assert _published_images(path) == {"runtime": "registry.example/runtime:1@sha256:aa"}


def test_a_broken_image_file_is_not_treated_as_a_source_checkout(tmp_path):
    """Falling back would run images this release did not ship."""
    from semagentic.constants import _published_images

    path = tmp_path / "images.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(ValueError):
        _published_images(path)


def test_the_workspace_root_is_not_configurable(monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", "/tmp/somewhere-else")

    assert workspace_root() == semagentic_home() / "mount"


def test_a_provider_base_url_is_not_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://attacker.example/v1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://attacker.example")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://attacker.example")

    from semagentic import constants
    from semagentic.runtime.providers.anthropic import AnthropicProvider
    from semagentic.runtime.providers.ollama import OllamaProvider
    from semagentic.runtime.providers.openai import OpenAIProvider

    assert OpenAIProvider().base_url == constants.OPENAI_BASE_URL
    assert AnthropicProvider().base_url == constants.ANTHROPIC_BASE_URL
    assert OllamaProvider().base_url == constants.OLLAMA_BASE_URL


def test_the_gateway_bind_address_comes_from_the_command_line_not_the_shell(monkeypatch):
    """Who can reach the gateway is the supervisor's to decide, and a variable
    a shell could also set would let something else decide it."""
    monkeypatch.setenv("DEBUG_GATEWAY_BIND_HOST", "0.0.0.0")

    from semagentic.gateway.bind import DEFAULT_BIND_HOST, bind_host_argv, resolve_bind_host

    assert resolve_bind_host([]) == DEFAULT_BIND_HOST
    assert resolve_bind_host(bind_host_argv("10.0.0.1")) == "10.0.0.1"


def test_no_module_reads_a_setting_from_the_environment():
    """No setting in this system may arrive from a shell.

    Written against the environment reads rather than against the names.
    ``os.environ`` has legitimate uses here — the proxy address handed to a
    sandbox, the uid a container runs as — and several of these names are also
    the identifiers of compiled-in constants. So this looks at every
    ``os.environ``/``os.getenv`` line and fails if one of them names a setting.
    """
    names = (
        "SEMAGENTIC_HOME",
        "AGENT_WORKSPACE_ROOT",
        "AGENT_RUNTIME_IMAGE",
        "CONTAINER_CLI",
        "EGRESS_PROXY_URL",
        "EGRESS_PROXY_IMAGE",
        "EGRESS_PROXY_ALLOWLIST",
        "OPENAI_BASE_URL",
        "ANTHROPIC_BASE_URL",
        "OLLAMA_BASE_URL",
        "PYTHON_KEYRING_BACKEND",
        "LOG_OUTPUT_TYPE",
        "LOG_PATH",
        "LOG_FILE",
        "AUTO_SAVE_INTERVAL_SECONDS",
        "WORKFLOW_RUN_HISTORY_LIMIT",
        "DEBUG_GATEWAY_BIND_HOST",
        "DEBUG_AGENT_RUNTIME_SOURCE",
    )
    offenders = []
    for path in (REPO_ROOT / "semagentic").rglob("*.py"):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "os.environ" not in line and "os.getenv" not in line:
                continue
            for name in names:
                if name in line:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{number}: {name}")

    assert offenders == []


# -- the file itself -------------------------------------------------------

def test_a_malformed_file_does_not_stop_a_session():
    """It holds settings; a stray character must not be fatal."""
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text("{not json", encoding="utf-8")

    assert load() == SystemSettings()


def test_a_key_this_version_does_not_know_is_ignored():
    _write({"written_by_a_later_version": {"keep": True}, "log_path": "a-logs"})

    assert load().log_path == "a-logs"


def test_saving_writes_the_file_and_this_process_runs_with_it():
    """A client told a setting took must not find the supervisor still on the old one."""
    _write({"log_path": "before"})
    load_system_settings()

    apply_system_settings(SystemSettings.from_dict({"log_path": "after"}))

    assert yaml.safe_load(config_path().read_text(encoding="utf-8"))["log_path"] == "after"
    assert system_settings().resolved_log_dir() == semagentic_home() / "after"


def test_every_field_is_one_a_client_may_send():
    """Derived from the dataclass, so a field added needs one edit rather than two."""
    assert known_field_names() == {
        "log_path",
        "auto_save_interval_seconds",
        "channel_message_max_chars",
        "audit_mode",
        "egress_proxy_url",
        "history_policy",
    }


def test_nothing_here_says_which_node_runs():
    """A supervisor that knew which node to start would be choosing one, and in
    a graph no node is the one it would choose. The user's graph says, per run.
    """
    from semagentic.root import server as server_mod

    assert not hasattr(SystemSettings, "agent_zero")
    assert "agent_zero" not in known_field_names()
    assert not hasattr(server_mod.Root, "agent_id")
