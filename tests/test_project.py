"""A project folder: ``semagentic init``, ``semagentic serve``, and what keeps them apart."""

from __future__ import annotations

import json
import os
import re
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic import home as home_mod  # noqa: E402
from semagentic.graph.spec import GraphSpec, NodeSpec  # noqa: E402
from semagentic.graph.workflow_config import load_workflow  # noqa: E402
from semagentic.root import project, server  # noqa: E402
from semagentic.root.project_file import ProjectFile, dump_project_file  # noqa: E402
from semagentic.runtime.errors import EigenError  # noqa: E402
from semagentic.supervisor.workspace import (  # noqa: E402
    authored_graph_file,
    node_source_dir,
    reset_project,
)


def _write_project_file(path: Path, graph: GraphSpec) -> Path:
    path.write_text(dump_project_file(ProjectFile(graph=graph)), encoding="utf-8")
    return path


def _project_file(tmp_path: Path) -> Path:
    return _write_project_file(
        tmp_path / "gameday.yaml",
        GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="You help.", can_interact=True)}),
    )


# -- init -------------------------------------------------------------------

def test_init_from_a_file_makes_a_project_of_the_folder(tmp_path):
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path))

    assert load_workflow(root / "workflow.yaml").nodes["operator"].prompt == "You help."
    assert (root / "docs" / "operator").is_dir()
    assert (root / ".semagentic" / ".gitignore").read_text(encoding="utf-8") == "*\n"
    assert project.is_project(root)


def test_init_with_no_file_starts_an_empty_workflow(tmp_path):
    root = tmp_path / "blank"
    root.mkdir()
    (root / "README.md").write_text("hello\n", encoding="utf-8")

    assert project.init_project(root) == root

    assert load_workflow(root / "workflow.yaml").nodes == {}
    assert (root / "README.md").read_text(encoding="utf-8") == "hello\n"


def test_the_command_line_init_is_the_same_act(tmp_path):
    assert server.main(["init", str(tmp_path / "gameday"), "--from", str(_project_file(tmp_path))]) == 0
    assert project.is_project(tmp_path / "gameday")


def test_init_on_a_project_clears_it_and_makes_it_again(tmp_path):
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path))
    (root / "docs" / "operator" / "data.csv").write_text("1\n", encoding="utf-8")
    (root / ".semagentic" / "mount").mkdir()
    (root / "system" / "settings.yaml").write_text("audit_mode: true\n", encoding="utf-8")
    other = _write_project_file(
        tmp_path / "other.yaml",
        GraphSpec(nodes={"scout": NodeSpec(name="scout", prompt="You look.")}),
    )

    assert project.init_project(root, other) == root

    assert set(load_workflow(root / "workflow.yaml").nodes) == {"scout"}
    assert [entry.name for entry in (root / "docs").iterdir()] == ["scout"]
    assert list((root / "docs" / "scout").iterdir()) == []
    assert not (root / ".semagentic" / "mount").exists()
    assert [entry.name for entry in (root / "system").iterdir()] == ["known_models.yaml"]


def test_empty_init_replaces_the_instance_and_its_runtime_state(tmp_path):
    root = project.init_project(tmp_path / "gameday")
    state = root / ".semagentic"
    instance = state / "instance.json"
    original = json.loads(instance.read_bytes())
    instance.write_text(json.dumps({**original, "port": 9000, "attached": True}), encoding="utf-8")
    (state / "old-cache").mkdir()

    project.init_project(root)

    rebuilt = json.loads(instance.read_bytes())
    assert rebuilt["id"] != original["id"]
    assert rebuilt == {"id": rebuilt["id"], "port": None}
    assert not (state / "old-cache").exists()


def test_empty_init_on_a_project_clears_all_contents(tmp_path):
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path))
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    (root / ".env").write_text("LOCAL=yes\n", encoding="utf-8")
    (root / "sources").mkdir()
    (root / "sources" / "note.md").write_text("old note\n", encoding="utf-8")
    outside = tmp_path / "external"
    outside.mkdir()
    (outside / "note.md").write_text("keep this\n", encoding="utf-8")
    (root / "source-link").symlink_to(outside, target_is_directory=True)

    project.init_project(root)

    assert not (root / "README.md").exists()
    assert not (root / ".env").exists()
    assert not (root / "source-link").is_symlink()
    assert not (root / "sources").exists()
    assert (outside / "note.md").read_text(encoding="utf-8") == "keep this\n"
    assert {entry.name for entry in root.iterdir()} == {".semagentic", "docs", "system", "workflow.yaml"}
    assert list((root / "docs").iterdir()) == []
    assert load_workflow(root / "workflow.yaml").nodes == {}


def test_init_from_a_file_keeps_loose_files_in_an_existing_project(tmp_path):
    root = project.init_project(tmp_path / "gameday")
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    source = _project_file(root)

    project.init_project(root, source)

    assert (root / "README.md").read_text(encoding="utf-8") == "hello\n"
    assert source.is_file()


def test_init_on_a_project_reads_the_new_workflow_before_deleting_the_old(tmp_path):
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path))

    with pytest.raises(EigenError) as raised:
        project.init_project(root, tmp_path / "missing.yaml")
    assert raised.value.code == "root.project.no_project_file"

    assert set(load_workflow(root / "workflow.yaml").nodes) == {"operator"}


def test_init_refuses_a_project_that_is_being_served(tmp_path):
    """That server is reading and writing the files init would delete."""
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path))
    project.open_project(root)
    project.lock_project()
    held = project._lock_handle
    try:
        with pytest.raises(EigenError) as raised:
            project.init_project(root)
        assert raised.value.code == "root.project.being_served_stop_server"
        assert set(load_workflow(root / "workflow.yaml").nodes) == {"operator"}
    finally:
        held.close()
        project._lock_handle = None


def test_the_command_line_says_when_it_cleared_a_project(tmp_path, capsys):
    root = tmp_path / "gameday"
    assert server.main(["init", str(root)]) == 0
    assert "created a semagentic project" in capsys.readouterr().err

    archive = root / "test.zip"
    assert server.main(["export", str(root), "--to", str(archive)]) == 0
    assert server.main(["init", str(root), "--from", str(archive)]) == 0
    assert archive.is_file()
    capsys.readouterr()

    assert server.main(["init", str(root)]) == 0
    assert "cleared and re-created the semagentic project" in capsys.readouterr().err
    assert not archive.exists()


def test_init_refuses_to_write_over_a_workflow_somebody_wrote(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    (root / "workflow.yaml").write_text("mine\n", encoding="utf-8")

    with pytest.raises(EigenError) as raised:
        project.init_project(root)
    assert raised.value.code == "root.project.already_exists_move_aside"
    assert (root / "workflow.yaml").read_text(encoding="utf-8") == "mine\n"


def test_an_existing_folder_with_other_files_may_become_a_project(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text("hello\n", encoding="utf-8")

    project.init_project(root)

    assert (root / "README.md").read_text(encoding="utf-8") == "hello\n"


def test_the_instance_id_is_docker_safe_and_not_just_the_folder_name(tmp_path):
    first = project.init_project(tmp_path / "a" / "My Bot (v2)")
    second = project.init_project(tmp_path / "b" / "My Bot (v2)")

    ids = [json.loads((r / ".semagentic" / "instance.json").read_text())["id"] for r in (first, second)]
    for value in ids:
        assert re.fullmatch(r"[a-z0-9][a-z0-9_-]*-[0-9a-f]{6}", value), value
        assert value.startswith("my-bot-v2-")
    assert ids[0] != ids[1]


# -- serve ------------------------------------------------------------------

def test_serve_refuses_a_folder_that_is_not_a_project(tmp_path, capsys):
    assert server.main(["serve", str(tmp_path)]) != 0
    assert "semagentic init" in capsys.readouterr().err


def test_serve_opens_the_project_it_is_given(monkeypatch, tmp_path):
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path))
    served = []
    monkeypatch.setattr(project, "lock_project", lambda: None)
    monkeypatch.setattr(server, "lock_project", lambda: None)
    monkeypatch.setattr(server, "serve_clients", lambda address, **options: served.append((address, options)) or 0)

    assert server.main(["serve", str(root), "--listen", "127.0.0.1:0"]) == 0

    assert served == [("127.0.0.1:0", {
        "token": None, "allowed_origins": [], "passphrase_file": None, "start": False, "status_file": None,
    })]
    assert home_mod.project_root() == root
    assert authored_graph_file() == root / "workflow.yaml"
    assert node_source_dir("operator") == root / "docs" / "operator"


def test_serve_shows_progress_before_checking_images(monkeypatch, tmp_path, capsys):
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path))
    monkeypatch.setattr(server, "PUBLISHED_IMAGES", {"runtime": server.AGENT_RUNTIME_IMAGE})
    monkeypatch.setattr(server, "egress_proxy_for", lambda: None)
    monkeypatch.setattr(server, "gateway_bind_host_for_name", lambda *_: "127.0.0.1")
    checked = []

    def check_images(images):
        checked.append((images, capsys.readouterr().err))
        raise EigenError("image check failed", code="test.project.image_check_failed")

    monkeypatch.setattr(server, "pull_published_images", check_images)
    capsys.readouterr()

    assert server.main(["serve", str(root), "--listen", "127.0.0.1:0"]) != 0
    [(images, shown)] = checked
    assert images == [server.AGENT_RUNTIME_IMAGE]
    assert shown.strip()


def test_serve_passes_the_unattended_options_on(monkeypatch, tmp_path):
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path))
    token, passphrase = tmp_path / "token", tmp_path / "passphrase"
    for path, text in ((token, "ab" * 32 + "\n"), (passphrase, "secret\n")):
        path.write_bytes(text.encode("utf-8"))
        os.chmod(path, 0o600)
    served = []
    monkeypatch.setattr(server, "lock_project", lambda: None)
    monkeypatch.setattr(server, "serve_clients", lambda address, **options: served.append(options) or 0)

    assert server.main([
        "serve", str(root), "--listen", "127.0.0.1:0",
        "--allow-origin", "https://a.example.com", "--allow-origin", "https://b.example.com",
        "--token-file", str(token), "--passphrase-file", str(passphrase),
        "--start", "--status-file", str(tmp_path / "status.json"),
    ]) == 0

    assert served == [{
        "token": "ab" * 32,
        "allowed_origins": ["https://a.example.com", "https://b.example.com"],
        "passphrase_file": str(passphrase),
        "start": True,
        "status_file": str(tmp_path / "status.json"),
    }]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_serve_refuses_a_passphrase_file_others_may_read_before_starting(monkeypatch, tmp_path):
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path))
    passphrase = tmp_path / "passphrase"
    passphrase.write_bytes(b"secret\n")
    os.chmod(passphrase, 0o644)
    served = []
    monkeypatch.setattr(server, "lock_project", lambda: None)
    monkeypatch.setattr(server, "serve_clients", lambda address, **options: served.append(options) or 0)

    assert server.main(["serve", str(root), "--passphrase-file", str(passphrase)]) != 0
    assert served == []


def test_one_server_per_project(tmp_path):
    """A second would share the instance id, and with it every Docker name."""
    root = project.init_project(tmp_path / "gameday")
    project.open_project(root)
    project.lock_project()
    held = project._lock_handle
    try:
        with pytest.raises(EigenError) as raised:
            project.lock_project()
        assert raised.value.code == "root.project.another_semagentic_server_already"
    finally:
        held.close()
        project._lock_handle = None


def test_the_port_is_remembered_and_used_again(tmp_path):
    root = project.init_project(tmp_path / "gameday")
    project.open_project(root)

    first = project.listen_address(None)
    again = project.listen_address(None)

    assert first == again
    port = int(first.rsplit(":", 1)[1])
    assert json.loads((root / ".semagentic" / "instance.json").read_text())["port"] == port


def test_a_taken_port_is_replaced_by_a_free_one(tmp_path):
    root = project.init_project(tmp_path / "gameday")
    project.open_project(root)
    with socket.create_server(("127.0.0.1", 0)) as taken:
        busy = taken.getsockname()[1]
        state = root / ".semagentic" / "instance.json"
        data = json.loads(state.read_text())
        data["port"] = busy
        state.write_text(json.dumps(data))

        chosen = int(project.listen_address(None).rsplit(":", 1)[1])

    assert chosen != busy
    assert json.loads(state.read_text())["port"] == chosen


def test_an_address_asked_for_wins_and_is_not_remembered(tmp_path):
    root = project.init_project(tmp_path / "gameday")
    project.open_project(root)

    assert project.listen_address("127.0.0.1:9123") == "127.0.0.1:9123"
    assert json.loads((root / ".semagentic" / "instance.json").read_text())["port"] is None


# -- reset ------------------------------------------------------------------

def test_editor_reset_clears_managed_files_and_keeps_the_running_instance(tmp_path):
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path))
    project.open_project(root)
    identity = (root / ".semagentic" / "instance.json").read_text()
    (root / ".semagentic" / "logs").mkdir()
    (node_source_dir("operator") / "data.csv").write_text("1\n", encoding="utf-8")
    (root / "system" / "settings.yaml").write_text("log_path: logs\n", encoding="utf-8")

    gone = reset_project()

    assert ".semagentic/logs" in gone["removed"]
    assert (root / ".semagentic" / "instance.json").read_text() == identity
    assert (root / ".semagentic" / ".gitignore").exists()
    assert load_workflow(root / "workflow.yaml").nodes == {}
    assert list((root / "docs").iterdir()) == []
    assert [entry.name for entry in (root / "system").iterdir()] == ["known_models.yaml"]


# -- the first attach -------------------------------------------------------

def test_the_first_attach_is_claimed_once_and_remembered(tmp_path):
    """A new project's empty keychain is offered for filling once, not on every connect."""
    root = project.init_project(tmp_path / "gameday")
    project.open_project(root)

    assert project.claim_first_attach() is True
    assert project.claim_first_attach() is False
    assert json.loads((root / ".semagentic" / "instance.json").read_text())["attached"] is True


def test_a_client_is_told_when_it_is_the_first_to_attach():
    from test_supervisor_transport import FakeBackend, FakeGateway, ScriptedTransport
    from semagentic.root.server import Root

    def attach():
        transport = ScriptedTransport([{"rid": 1, "method": "attach", "params": {"after": 0}}])
        Root(FakeBackend(), transport=transport, gateway=FakeGateway(), backend_factory=FakeBackend).serve()
        return next(frame for frame in transport.sent if frame.get("rid") == 1)["result"]

    assert attach()["first_attach"] is True
    assert attach()["first_attach"] is False
