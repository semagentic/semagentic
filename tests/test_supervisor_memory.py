"""The install's own file: what this install runs with.

``~/.semagentic/system/settings.yaml`` outlives every session and every node.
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

def test_everything_this_install_keeps_is_under_one_folder(monkeypatch):
    monkeypatch.setattr(home_mod, "_home", None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/someone")))

    home = Path("/home/someone/.semagentic")
    assert semagentic_home() == home
    assert system_dir() == home / "system"
    assert config_path() == home / "system" / "settings.yaml"
    assert workspace_root() == home / "mount"


def test_the_home_is_not_read_from_the_environment(monkeypatch):
    """It locates the settings file, so a shell that could set it would choose
    which install every other setting is read from."""
    monkeypatch.setattr(home_mod, "_home", None)
    monkeypatch.setenv("SEMAGENTIC_HOME", "/somewhere/else")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/someone")))

    assert semagentic_home() == Path("/home/someone/.semagentic")


def test_set_home_moves_the_whole_install(monkeypatch, tmp_path):
    """The one seam, and what ``--home`` uses."""
    monkeypatch.setattr(home_mod, "_home", None)
    home_mod.set_home(tmp_path / "install")

    assert semagentic_home() == tmp_path / "install"
    assert config_path() == tmp_path / "install" / "system" / "settings.yaml"


# -- configuration ---------------------------------------------------------

def test_a_setting_in_the_file_reaches_the_code_that_reads_it():
    _write({"log_file": "session.jsonl", "auto_save_interval_seconds": 12.5})

    settings = load_system_settings()

    assert settings.resolved_log_file() == "session.jsonl"
    assert settings.resolved_auto_save_interval() == 12.5


def test_the_log_directory_defaults_to_the_installs_own_folder():
    """A supervisor can be started from anywhere; a log that lands wherever
    that happened to be is a log nobody can find twice."""
    _write({})

    assert load_system_settings().resolved_log_dir() == semagentic_home() / "logs"


def test_the_log_file_setting_is_a_name_and_not_a_path():
    """Where the log goes is ``log_path``'s business, and two settings that
    could disagree would leave the answer depending on which was read first."""
    _write({"log_path": "/var/log/semagentic", "log_file": "/etc/passwd"})

    settings = load_system_settings()

    assert settings.resolved_log_file() == "passwd"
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
def test_an_unusable_history_limit_falls_back_to_the_default(bad):
    _write({"workflow_run_history_limit": bad})

    from semagentic.system_settings import DEFAULT_RUN_HISTORY_LIMIT

    assert load_system_settings().resolved_run_history_limit() == DEFAULT_RUN_HISTORY_LIMIT


@pytest.mark.parametrize("bad", ["", "not a number", 0, -3, None])
def test_an_unusable_channel_message_limit_falls_back_to_the_default(bad):
    _write({"channel_message_max_chars": bad})

    from semagentic.system_settings import DEFAULT_CHANNEL_MESSAGE_MAX_CHARS

    assert load_system_settings().resolved_channel_message_max_chars() == (
        DEFAULT_CHANNEL_MESSAGE_MAX_CHARS
    )


def test_an_empty_value_is_not_a_setting():
    """Absent and blank mean the same thing: fall through to the default."""
    _write({"log_file": "", "egress_proxy_url": "   "})

    settings = load_system_settings()

    assert settings.resolved_log_file() == "log.jsonl"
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


def test_no_module_keeps_a_variable_name_for_a_setting():
    """No module names an environment variable for a setting.

    A constant holding one of these names is a reader waiting to be written, so
    the names themselves are gone rather than merely unused.
    """
    retired = (
        "HOME_ENV",
        "WORKSPACE_ROOT_ENV",
        "ALLOWLIST_ENV",
        "PROXY_URL_ENV",
        "PROXY_IMAGE_ENV",
        "KEYRING_BACKEND_ENV",
        "LOG_DIR_ENV",
        "LOG_FILE_ENV",
        "AUTO_SAVE_INTERVAL_ENV",
        "RUN_HISTORY_LIMIT_ENV",
        "GATEWAY_BIND_ENV",
        "RUNTIME_SOURCE_ENV",
    )
    offenders = [
        f"{path.relative_to(REPO_ROOT)}: {name}"
        for path in (REPO_ROOT / "semagentic").rglob("*.py")
        for name in retired
        if name in path.read_text(encoding="utf-8")
    ]

    assert offenders == []


# -- the file itself -------------------------------------------------------

def test_a_malformed_file_does_not_stop_a_session():
    """It holds settings; a stray character must not be fatal."""
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text("{not json", encoding="utf-8")

    assert load() == SystemSettings()


def test_a_key_this_version_does_not_know_is_ignored():
    _write({"written_by_a_later_version": {"keep": True}, "log_file": "a.jsonl"})

    assert load().log_file == "a.jsonl"


def test_saving_writes_the_file_and_this_process_runs_with_it():
    """A client told a setting took must not find the supervisor still on the old one."""
    _write({"log_file": "before.jsonl"})
    load_system_settings()

    apply_system_settings(SystemSettings.from_dict({"log_file": "after.jsonl"}))

    assert yaml.safe_load(config_path().read_text(encoding="utf-8"))["log_file"] == "after.jsonl"
    assert system_settings().resolved_log_file() == "after.jsonl"


def test_every_field_is_one_a_client_may_send():
    """Derived from the dataclass, so a field added needs one edit rather than two."""
    assert known_field_names() == {
        "global_system_prompt",
        "log_path",
        "log_file",
        "auto_save_interval_seconds",
        "workflow_run_history_limit",
        "channel_message_max_chars",
        "egress_proxy_url",
        "history_policy",
    }


def test_nothing_here_says_which_node_runs():
    """A supervisor that knew which node to start would be choosing one, and in
    a graph no node is the one it would choose. The user's graph says, per run.
    """
    from semagentic.supervisor import server as server_mod

    assert not hasattr(SystemSettings, "agent_zero")
    assert "agent_zero" not in known_field_names()
    assert not hasattr(server_mod.Supervisor, "agent_id")
