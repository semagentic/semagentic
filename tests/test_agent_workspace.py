"""Where an agent works, who decides it, and how that survives a restart.

The folder an agent can reach is the whole of §1.1's scope control: one bind
mount, and nothing else of the user's disk. These tests hold three claims about
which folder that is.

**The supervisor decides it, not the client.** The agent works in
``<workspace root>/<agent_id>``, whatever directory the user typed the command
in and whatever a config payload asks for. A client that could name the folder
could name any folder, which would make the mount a suggestion.

**No agent is special.** Every id is minted the same way, so nothing about a
folder tells a new supervisor which agent to attach to.

**Which is why it is remembered.** ``supervisor.json`` records the agent, so the
next supervisor reads it rather than guessing — and an id that was never
recorded would leave a folder nothing can find again.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from semagentic.runtime.server import SessionStatus  # noqa: E402
from semagentic.supervisor import SandboxBackend, Supervisor  # noqa: E402
from semagentic.supervisor.memory import config_path  # noqa: E402
from semagentic.supervisor.transport import Transport  # noqa: E402
from semagentic.supervisor.workspace import (  # noqa: E402
    agent_config_path,
    workspace_root,
)


class CapturingBackend(SandboxBackend):
    """Records the config each verb was given, and what was on disk by then."""

    def __init__(self):
        self.started = None
        self.updated = None
        self.workspace_existed = None

    def start_session(self, cfg, approver, endpoint, rid: int) -> None:
        self.started = cfg
        # Read here rather than after serve(): the claim is that the folder is
        # there *before* the runtime is started, since the container backend
        # bind-mounts it as part of starting one.
        self.workspace_existed = Path(cfg.working_dir).is_dir()

    def run_turn(self, rid: int, prompt: str):
        yield {"type": "notice", "text": "turn"}

    def stop_session(self, rid) -> None:
        return None

    def clear_history(self, rid: int) -> None:
        return None

    def update_config(self, cfg, rid: int) -> None:
        self.updated = cfg

    def status(self, rid: int) -> SessionStatus:
        return SessionStatus(
            model="fake",
            permissions="ask",
            provider_kind="openai",
            history_messages=0,
            tool_names=[],
        )

    def list_models(self, rid: int) -> list[str]:
        return ["fake"]


class StubGateway:
    def start(self, bind_host: str = "127.0.0.1") -> None:
        return None

    def get_endpoint(self, rid: int):
        return ("127.0.0.1", 0)

    def register_session(self, session_id: str, token: str, rid: int) -> None:
        return None

    def end_session(self, rid: int) -> None:
        return None

    def close(self, rid: int) -> None:
        return None


class ScriptedTransport(Transport):
    def __init__(self, requests):
        self.requests = list(requests)
        self.sent = []

    def open(self) -> None:
        return None

    def is_open(self) -> bool:
        return True

    def send(self, payload: dict) -> None:
        self.sent.append(payload)

    def receive(self):
        return self.requests.pop(0) if self.requests else None

    def close(self) -> None:
        return None


def _serve(backend, requests):
    """Run one supervisor over a scripted conversation and hand back the replies."""
    transport = ScriptedTransport(requests)
    Supervisor(backend, transport=transport, gateway=StubGateway()).serve()
    return transport.sent


def _start(config: dict) -> dict:
    return {"rid": 1, "method": "start_session", "params": {"config": config}}


def _remembered_agent() -> str:
    return json.loads(config_path().read_text(encoding="utf-8"))["agent_zero"]


# -- where an agent works --------------------------------------------------

def test_the_agent_works_in_its_own_folder_and_not_the_users(tmp_path):
    backend = CapturingBackend()
    _serve(backend, [_start({"working_dir": str(tmp_path)})])

    assert backend.started.working_dir == str(workspace_root() / _remembered_agent())


def test_the_workspace_exists_before_the_runtime_is_started():
    # Docker creates a missing bind-mount source as root, which would leave the
    # agent a workspace it cannot write in.
    backend = CapturingBackend()
    _serve(backend, [_start({})])

    assert backend.workspace_existed is True


def test_a_config_change_cannot_move_the_agent(tmp_path):
    backend = CapturingBackend()
    _serve(
        backend,
        [
            _start({}),
            {"rid": 2, "method": "set_config", "params": {"config": {"working_dir": str(tmp_path)}}},
        ],
    )

    assert backend.updated.working_dir == str(workspace_root() / _remembered_agent())


def test_the_agents_own_file_configures_it(tmp_path):
    """The middle layer, resolved where the agent is known rather than by the client."""
    # Minted on the first start, so the file can only be written for an agent
    # that exists — which is the same order a user would work in.
    _serve(CapturingBackend(), [_start({})])
    path = agent_config_path(_remembered_agent())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"model": "claude-opus-5", "max_tokens": 1234}', encoding="utf-8")

    backend = CapturingBackend()
    _serve(backend, [_start({})])

    assert backend.started.model == "claude-opus-5"
    assert backend.started.max_tokens == 1234


def test_what_the_run_asked_for_beats_the_agents_file():
    _serve(CapturingBackend(), [_start({})])
    path = agent_config_path(_remembered_agent())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"model": "claude-opus-5", "permissions": "plan"}', encoding="utf-8")

    backend = CapturingBackend()
    _serve(backend, [_start({"model": "qwen3.5"})])

    assert backend.started.model == "qwen3.5"        # the flag
    assert backend.started.permissions == "plan"     # still the file


def test_a_later_change_does_not_undo_an_earlier_one():
    """Each set_config names only what it changes, so the rest must be held."""
    backend = CapturingBackend()
    _serve(
        backend,
        [
            _start({"model": "qwen3.5"}),
            {"rid": 2, "method": "set_config", "params": {"config": {"permissions": "auto"}}},
        ],
    )

    assert backend.updated.model == "qwen3.5"
    assert backend.updated.permissions == "auto"


def test_the_directory_the_command_ran_in_configures_nothing(tmp_path):
    """A settings file beside the user is not read: the agent cannot see there."""
    (tmp_path / ".semagentic").mkdir(parents=True)
    (tmp_path / ".semagentic" / "settings.json").write_text(
        '{"model": "planted-by-the-directory"}', encoding="utf-8"
    )

    backend = CapturingBackend()
    _serve(backend, [_start({"working_dir": str(tmp_path)})])

    assert backend.started.model != "planted-by-the-directory"
    assert backend.started.working_dir == str(workspace_root() / _remembered_agent())


# -- which agent it is -----------------------------------------------------

def test_the_first_agent_is_minted_and_written_down():
    """Nothing is special about the id; what makes it findable is the record."""
    backend = CapturingBackend()
    _serve(backend, [_start({})])

    agent_id = Path(backend.started.working_dir).name
    assert agent_id == _remembered_agent()
    assert agent_id not in ("", "0")


def test_a_later_supervisor_runs_the_agent_it_remembers():
    first = CapturingBackend()
    _serve(first, [_start({})])
    (Path(first.started.working_dir) / "notes.md").write_text("kept", encoding="utf-8")

    second = CapturingBackend()
    _serve(second, [_start({})])

    assert second.started.working_dir == first.started.working_dir
    assert (Path(second.started.working_dir) / "notes.md").read_text(encoding="utf-8") == "kept"


def test_other_folders_do_not_change_which_agent_is_run():
    """The record decides, so a folder appearing beside it is not a vote."""
    first = CapturingBackend()
    _serve(first, [_start({})])
    for name in ("00000000000000000000000000000000", "ffffffffffffffffffffffffffffffff"):
        (workspace_root() / name).mkdir()

    second = CapturingBackend()
    _serve(second, [_start({})])

    assert second.started.working_dir == first.started.working_dir


def test_the_remembered_agent_is_honored_when_a_user_sets_it():
    """The option is settable: point it elsewhere and the session follows."""
    chosen = "a" * 32
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps({"agent_zero": chosen}), encoding="utf-8")

    backend = CapturingBackend()
    _serve(backend, [_start({})])

    assert backend.started.working_dir == str(workspace_root() / chosen)


def test_the_supervisor_owned_fields_are_named_once():
    """The exclusion lives with the field, so a settings file and a client
    payload cannot disagree about which fields they may set."""
    from dataclasses import fields

    from semagentic.config import SUPERVISOR_OWNED, AgentConfig

    settable = AgentConfig.settable_fields()
    assert "working_dir" in SUPERVISOR_OWNED
    assert settable == {f.name for f in fields(AgentConfig)} - SUPERVISOR_OWNED
    assert not (settable & SUPERVISOR_OWNED)


def test_two_agents_do_not_share_a_folder():
    from semagentic.supervisor.workspace import agent_workspace, mint_agent_id

    folders = {agent_workspace(mint_agent_id()) for _ in range(3)}

    assert len(folders) == 3


# -- and what the user is told ---------------------------------------------

def test_the_client_is_told_which_agent_it_got_and_where_it_works():
    """The runtime cannot answer this: inside a container it only sees /workspace."""
    backend = CapturingBackend()
    sent = _serve(backend, [_start({})])

    result = sent[0]["result"]
    assert result["agent_id"] == _remembered_agent()
    assert result["workspace"] == str(workspace_root() / _remembered_agent())
    # Still a status reply, with everything a status reply carried before.
    assert result["model"] == "fake"


def test_the_workspace_root_is_under_the_users_home(monkeypatch):
    monkeypatch.delenv("SEMAGENTIC_HOME", raising=False)
    monkeypatch.delenv("AGENT_WORKSPACE_ROOT", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/someone")))

    assert workspace_root() == Path("/home/someone/.semagentic/workspace")
