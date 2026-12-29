"""The project file: what ``semagentic init --from`` reads and ``semagentic export`` writes."""

from __future__ import annotations

import itertools
import json
import stat
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic import __version__  # noqa: E402
from semagentic.graph.spec import GraphSpec, NodeSpec  # noqa: E402
from semagentic.graph.workflow_config import load_workflow, write_workflow  # noqa: E402
from semagentic.home import project_root, semagentic_home  # noqa: E402
from semagentic.mcp.spec import McpServerSpec  # noqa: E402
from semagentic.relay.spec import (  # noqa: E402
    DEFAULT_ADMISSION,
    DEFAULT_PROVIDER_HOSTS,
    DEFAULT_SECRET_KEYS,
)
from semagentic.root import project, server  # noqa: E402
from semagentic.root.project_file import (  # noqa: E402
    ChannelSettings,
    ProjectFile,
    dump_project_file,
    load_project_file,
    read_project,
)
from semagentic.runtime.errors import EigenError  # noqa: E402
from semagentic.mcp.store import approve_server, write_server  # noqa: E402
from semagentic.supervisor.channel_store import (  # noqa: E402
    add_allowed_sender,
    create_invite,
    set_channel_admission,
)
from support import declare_graph, declare_one_node  # noqa: E402

MAJOR = int(__version__.split(".")[0])


def _graph() -> GraphSpec:
    return GraphSpec(nodes={"operator": NodeSpec(name="operator", prompt="You help.", can_interact=True)})


def _channel(admission: str, rendering: str = "static") -> ChannelSettings:
    return ChannelSettings(admission=admission, rendering=rendering)


def _project_file(tmp_path: Path, **channels) -> Path:
    path = tmp_path / "gameday.yaml"
    path.write_text(dump_project_file(ProjectFile(graph=_graph(), channels=channels)), encoding="utf-8")
    return path


def _stored_channel(root: Path, channel: str) -> dict:
    return json.loads((root / ".semagentic" / "channels" / channel / "config.json").read_text())


# -- the document -----------------------------------------------------------

def test_what_is_written_is_what_is_read_back(tmp_path):
    loaded = load_project_file(_project_file(tmp_path, telegram=_channel("anyone"), discord=_channel("invited", "html")))

    assert loaded.graph.nodes["operator"].prompt == "You help."
    assert loaded.channels == {"telegram": _channel("anyone"), "discord": _channel("invited", "html")}


def test_a_section_this_build_does_not_know_is_refused(tmp_path):
    """Skipping it would start a project without configuration its file declares."""
    path = _project_file(tmp_path)
    path.write_text(path.read_text(encoding="utf-8") + "schedules: {}\n", encoding="utf-8")

    with pytest.raises(EigenError) as raised:
        load_project_file(path)
    assert raised.value.code == "root.project_file.version_does_not_know"


@pytest.mark.parametrize(
    "channels, code",
    [
        ("channels:\n  carrier-pigeon:\n    admission: invited\n", "root.project_file.unknown_channel"),
        ("channels:\n  telegram:\n    admission: everyone\n", "root.project_file.channel_admission_must"),
        ("channels:\n  telegram:\n    admission: invited\n    secret_key: ANTHROPIC_API_KEY\n", "root.project_file.channel_version_does_not"),
        ("channels:\n  telegram:\n    admission: invited\n    allow_from: ['7']\n", "root.project_file.channel_version_does_not"),
        ("channels:\n  telegram:\n    admission: invited\n    rendering: video\n", "root.project_file.channel_rendering_must"),
        ("channels: [telegram]\n", "root.project_file.channels_must_object_keyed"),
    ],
)
def test_a_channel_holds_only_what_its_operator_chooses(tmp_path, channels, code):
    """A file may not name the keychain entry a channel's token is read from."""
    path = _project_file(tmp_path)
    text = path.read_text(encoding="utf-8").replace("channels: {}\n", channels)
    path.write_text(text, encoding="utf-8")

    with pytest.raises(EigenError) as raised:
        load_project_file(path)
    assert raised.value.code == code


def test_a_channel_written_before_rendering_existed_loads_with_its_default(tmp_path):
    path = _project_file(tmp_path)
    text = path.read_text(encoding="utf-8").replace(
        "channels: {}\n", "channels:\n  telegram:\n    admission: invited\n  discord:\n    admission: anyone\n"
    )
    path.write_text(text, encoding="utf-8")

    assert load_project_file(path).channels == {
        "telegram": _channel("invited", "static"),
        "discord": _channel("anyone", "static"),
    }


def test_a_workflow_document_is_not_a_project_file(tmp_path):
    path = tmp_path / "workflow.yaml"
    write_workflow(_graph(), path)

    with pytest.raises(EigenError) as raised:
        load_project_file(path)
    assert raised.value.code == "root.project_file.format_must"


# -- init --from ------------------------------------------------------------

@pytest.mark.parametrize("suffix", [".yaml", ".zip"])
@pytest.mark.parametrize("project_version, workflow_version, error", [
    (f"{MAJOR}.9.1", f"{MAJOR}.0.2rc1", None),
    (f"{MAJOR + 1}.0.0", __version__, "root.project_file.unsupported_project_file_version"),
    (__version__, f"{MAJOR + 1}.0.0", "graph.workflow_config.unsupported_workflow_version_expected"),
    (0.1, __version__, "root.project_file.unsupported_project_file_version"),
    (0.2, __version__, "root.project_file.unsupported_project_file_version"),
    ("invalid", __version__, "root.project_file.unsupported_project_file_version"),
    (__version__, 0.1, "graph.workflow_config.unsupported_workflow_version_expected"),
])
def test_import_checks_both_versions_before_initializing(tmp_path, suffix, project_version, workflow_version, error):
    manifest = yaml.safe_load(dump_project_file(ProjectFile(graph=_graph())))
    manifest["version"] = project_version
    manifest["workflow"]["version"] = workflow_version
    source = tmp_path / ("source" + suffix)
    if suffix == ".zip":
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("project.yaml", yaml.safe_dump(manifest))
    else:
        source.write_text(yaml.safe_dump(manifest), encoding="utf-8")

    target = tmp_path / "copy"
    if error:
        with pytest.raises(EigenError) as raised:
            project.init_project(target, source)
        assert raised.value.code == error
        assert not target.exists()
    else:
        project.init_project(target, source)
        saved = yaml.safe_load((target / "workflow.yaml").read_bytes())
        assert saved["version"] == __version__
        assert saved["nodes"][0]["prompt"] == "You help."


@pytest.mark.parametrize(
    "source",
    sorted((Path(__file__).parents[1] / "playbook").glob("*/*.yaml")),
    ids=lambda source: source.stem,
)
def test_playbook_import_preserves_the_workflow_and_connections(tmp_path, source):
    project.open_project(project.init_project(tmp_path / "demo", source))
    imported = read_project()
    assert imported == load_project_file(source)
    assert not imported.graph.problems()


def test_init_stores_each_channel_with_the_files_admission_and_nobody_admitted(tmp_path):
    root = project.init_project(tmp_path / "gameday", _project_file(tmp_path, telegram=_channel("anyone")))

    assert _stored_channel(root, "telegram") == {
        "channel": "telegram",
        "admission": "anyone",
        "rendering": "static",
        "allow_from": [],
        "secret_key": DEFAULT_SECRET_KEYS["telegram"],
        "provider_hosts": list(DEFAULT_PROVIDER_HOSTS["telegram"]),
    }
    assert not (root / ".semagentic" / "channels" / "discord").exists()


def test_init_from_a_file_that_does_not_load_writes_nothing(tmp_path):
    path = _project_file(tmp_path)
    path.write_text(path.read_text(encoding="utf-8") + "schedules: {}\n", encoding="utf-8")

    with pytest.raises(EigenError):
        project.init_project(tmp_path / "gameday", path)

    assert not (tmp_path / "gameday").exists()


def test_the_command_line_says_who_each_channel_admits(tmp_path, capsys):
    source = _project_file(tmp_path, telegram=_channel("anyone"), discord=_channel("invited"))

    assert server.main(["init", str(tmp_path / "gameday"), "--from", str(source)]) == 0

    said = capsys.readouterr().err
    assert "channel telegram admits anyone who can message the bot" in said
    assert "channel discord admits invited senders only" in said


# -- sources ----------------------------------------------------------------

def _file_with_sources(tmp_path: Path) -> Path:
    from semagentic.graph.spec import SourceSpec

    graph = GraphSpec(nodes={
        "operator": NodeSpec(name="operator", prompt="You help.", can_interact=True),
        "analyst": NodeSpec(name="analyst", prompt="You analyse.", sources=(
            SourceSpec("handbook", indexed=True, embedding="openai/text-embedding-3-small"), SourceSpec("templates"),
        )),
    })
    path = tmp_path / "with-sources.yaml"
    path.write_text(dump_project_file(ProjectFile(graph=graph)), encoding="utf-8")
    return path


def test_a_project_file_carries_the_sources_a_task_needs_and_none_of_their_files(tmp_path):
    from semagentic.supervisor.workspace import source_problems

    root = project.init_project(tmp_path / "desk", _file_with_sources(tmp_path))
    project.open_project(root)

    needed = load_project_file(_file_with_sources(tmp_path)).graph.nodes["analyst"].sources
    assert [(source.name, source.indexed) for source in needed] == [("handbook", True), ("templates", False)]
    # The folders are made empty, so each listed source is one the workflow is still waiting for.
    assert list((root / "docs" / "analyst").iterdir()) == []
    assert [(problem.code, problem.params["source"]) for problem in source_problems(read_project().graph)] == [
        ("source_missing", "handbook"), ("source_missing", "templates"),
    ]


def test_the_command_line_names_each_source_a_task_needs_and_where_its_files_go(tmp_path, capsys):
    root = tmp_path / "desk"

    assert server.main(["init", str(root), "--from", str(_file_with_sources(tmp_path))]) == 0

    said = capsys.readouterr().err
    for source in ("handbook", "templates"):
        assert str(root.resolve() / "docs" / "analyst" / source) in said
    # A task with no sources is not mentioned as needing any.
    assert str(root.resolve() / "docs" / "operator") not in said


# -- MCP servers ------------------------------------------------------------

def _file_with_servers(tmp_path: Path, **servers) -> Path:
    specs = tuple(McpServerSpec.from_dict({"name": name, **fields}) for name, fields in servers.items())
    path = tmp_path / "with-servers.yaml"
    path.write_text(dump_project_file(ProjectFile(graph=_graph(), mcp_servers=specs)), encoding="utf-8")
    return path


def test_a_server_is_written_as_its_address_and_the_name_of_its_secret(tmp_path):
    path = _file_with_servers(
        tmp_path,
        acme={"url": "https://mcp.acme.com/mcp", "secret": "ACME_API_KEY", "header": "X-Api-Key"},
        open={"url": "https://open.example/mcp"},
    )

    loaded = load_project_file(path)

    assert [spec.to_dict() for spec in loaded.mcp_servers] == [
        {"name": "acme", "url": "https://mcp.acme.com/mcp", "secret": "ACME_API_KEY", "header": "X-Api-Key"},
        {"name": "open", "url": "https://open.example/mcp", "secret": "", "header": ""},
    ]


@pytest.mark.parametrize(
    "section, code",
    [
        ("mcp_servers:\n  Acme:\n    url: https://mcp.acme.com/mcp\n", "mcp.spec.not_mcp_server_name"),
        ("mcp_servers:\n  acme:\n    url: http://mcp.acme.com/mcp\n", "mcp.spec.mcp_server_url_must_3"),
        ("mcp_servers:\n  acme:\n    url: https://mcp.acme.com/mcp\n    tools: []\n", "mcp.spec.mcp_server_does_not"),
        ("mcp_servers:\n  acme:\n    url: https://mcp.acme.com/mcp\n    approved: true\n", "mcp.spec.mcp_server_does_not"),
        ("mcp_servers:\n  acme:\n    name: other\n    url: https://mcp.acme.com/mcp\n", "root.project_file.mcp_server_name_key"),
        ("mcp_servers: [acme]\n", "root.project_file.mcp_servers_must_object"),
    ],
)
def test_a_server_holds_an_address_a_secret_name_and_nothing_else(tmp_path, section, code):
    """A file may not carry an approval, or the tools one was given for."""
    path = _project_file(tmp_path)
    text = path.read_text(encoding="utf-8").replace("mcp_servers: {}\n", section)
    path.write_text(text, encoding="utf-8")

    with pytest.raises(EigenError) as raised:
        load_project_file(path)
    assert raised.value.code == code


def test_init_stores_each_server_as_configured_and_unapproved(tmp_path):
    source = _file_with_servers(tmp_path, acme={"url": "https://mcp.acme.com/mcp", "secret": "ACME_API_KEY"})

    root = project.init_project(tmp_path / "gameday", source)

    folder = root / ".semagentic" / "mcp" / "acme"
    assert json.loads((folder / "config.json").read_text()) == {
        "name": "acme", "url": "https://mcp.acme.com/mcp", "secret": "ACME_API_KEY", "header": "",
    }
    assert [entry.name for entry in folder.iterdir()] == ["config.json"]


def test_the_command_line_says_what_each_server_is_sent(tmp_path, capsys):
    source = _file_with_servers(
        tmp_path,
        acme={"url": "https://mcp.acme.com/mcp", "secret": "ACME_API_KEY"},
        open={"url": "https://open.example/mcp"},
    )

    assert server.main(["init", str(tmp_path / "gameday"), "--from", str(source)]) == 0

    said = capsys.readouterr().err
    assert "MCP server acme at https://mcp.acme.com/mcp is sent the secret ACME_API_KEY" in said
    assert "MCP server open at https://open.example/mcp is sent no secret" in said
    assert "review it under System" in said


def test_an_export_holds_each_server_and_never_its_approved_tools(tmp_path):
    declare_one_node()
    spec = McpServerSpec.from_dict({"name": "acme", "url": "https://mcp.acme.com/mcp", "secret": "ACME_API_KEY"})
    write_server(spec)
    approve_server(spec, [{"name": "search", "description": "Find the secret plans", "input_schema": {}}])

    text = _export(tmp_path / "out.yaml")

    assert load_project_file(tmp_path / "out.yaml").mcp_servers == (spec,)
    assert "Find the secret plans" not in text
    assert "hash" not in text


# -- export -----------------------------------------------------------------

def _declare_workflow_fed_by(channel: str) -> str:
    """One interactive node, in a workflow whose input is ``channel``. Returns its name."""
    declare_graph({"operator": {"can_interact": True}}, input=channel)
    return "operator"


def _export(target: Path) -> str:
    """Export just the configuration of this test's project."""
    assert server.main(["export", "-l", str(project_root()), "--to", str(target)]) == 0
    return target.read_text(encoding="utf-8")


def test_the_command_line_says_where_it_wrote_the_file(tmp_path, capsys):
    _export(tmp_path / "out.yaml")

    assert f"to {tmp_path / 'out.yaml'}" in capsys.readouterr().err


def test_an_export_replaces_the_file_that_is_there(tmp_path):
    target = tmp_path / "out.yaml"
    target.write_text("an older export\n", encoding="utf-8")

    assert "an older export" not in _export(target)
    assert load_project_file(target).channels == {"chat_server": ChannelSettings("anyone", "static", builtin=True)}


def test_an_export_of_a_folder_that_is_not_a_project_writes_nothing(tmp_path, capsys):
    (tmp_path / "plain").mkdir()

    assert server.main(["export", str(tmp_path / "plain"), "--to", str(tmp_path / "out.yaml")]) == 1

    assert "is not a semagentic project" in capsys.readouterr().err
    assert not (tmp_path / "out.yaml").exists()


@pytest.mark.parametrize("extension, flags", [(".zip", []), (".yaml", ["-l"])])
def test_an_export_creates_missing_destination_folders(tmp_path, extension, flags):
    target = tmp_path / "exports" / "backups" / f"project{extension}"

    assert server.main(["export", *flags, str(project_root()), "--to", str(target)]) == 0

    assert target.is_file()
    if extension == ".zip":
        assert zipfile.is_zipfile(target)
    else:
        assert load_project_file(target).channels == {"chat_server": ChannelSettings("anyone", "static", builtin=True)}


def test_an_export_to_a_path_that_cannot_be_written_says_so(tmp_path, capsys):
    parent = tmp_path / "blocked"
    parent.write_text("existing file", encoding="utf-8")

    assert server.main(["export", "-l", str(project_root()), "--to", str(parent / "out.yaml")]) == 1

    assert "could not create the project export folder" in capsys.readouterr().err
    assert parent.read_text(encoding="utf-8") == "existing file"


def test_an_export_holds_the_workflow_and_its_input_channels_admission():
    name = _declare_workflow_fed_by("telegram")
    set_channel_admission("telegram", "anyone")

    exported = read_project()

    assert set(exported.graph.nodes) == {name}
    assert exported.channels == {"telegram": _channel("anyone")}


def test_an_export_leaves_out_a_channel_the_workflow_no_longer_takes_input_from():
    """Its settings are still in the store, and are not part of the project as it is now."""
    set_channel_admission("telegram", "anyone")
    _declare_workflow_fed_by("discord")
    set_channel_admission("discord", "invited")

    assert read_project().channels == {"discord": _channel("invited")}


def test_an_export_of_a_channel_nobody_has_configured_holds_its_default():
    _declare_workflow_fed_by("discord")

    assert read_project().channels == {"discord": _channel(DEFAULT_ADMISSION["discord"])}


def test_an_export_of_the_default_workflow_includes_only_builtin_chat():
    declare_one_node()
    set_channel_admission("telegram", "anyone")

    assert read_project().channels == {"chat_server": ChannelSettings("anyone", "static", builtin=True)}


def test_an_export_names_nobody_the_install_admitted(tmp_path):
    """Who was admitted, and who was invited, belong to the install they were admitted on."""
    _declare_workflow_fed_by("telegram")
    set_channel_admission("telegram", "invited")
    add_allowed_sender("telegram", "8675309")
    code, _ = create_invite("telegram", label="for a friend")

    text = _export(tmp_path / "out.yaml")

    assert "8675309" not in text
    assert code not in text
    assert "allow_from" not in text
    assert "secret_key" not in text


def test_an_export_makes_a_project_like_the_one_it_came_from(tmp_path):
    name = _declare_workflow_fed_by("discord")
    set_channel_admission("discord", "invited")
    add_allowed_sender("discord", "8675309")
    exported = tmp_path / "exported.yaml"
    _export(exported)

    root = project.init_project(tmp_path / "copy", exported)

    assert set(load_workflow(root / "workflow.yaml").nodes) == {name}
    assert _stored_channel(root, "discord")["admission"] == "invited"
    assert _stored_channel(root, "discord")["allow_from"] == []
    assert not (semagentic_home() / "channels" / "telegram").exists()


def test_light_export_and_init_leave_source_files_to_upload(tmp_path, capsys):
    source = project_root()
    code = {
        "folder": "math",
        "files": {"tools.py": "def add():\n    return 42\n"},
        "entrypoint": "tools.py",
        "tools": [{"function": "add", "description": "Add numbers"}],
    }
    declare_graph({"analyst": {"can_interact": True, "code": code, "sources": [
        {"name": "handbook", "index": {}},
    ], "config": {"allowed_tools": ["Emit", "DocumentSearch"]}}})
    guide = source / "docs/analyst/handbook/guide.md"
    guide.parent.mkdir(parents=True)
    guide.write_text("# Guide\n\nOriginal document.\n", encoding="utf-8")

    assert server.main(["export", "-l", str(source), "--to", str(tmp_path / "project")]) == 0
    assert "Creating ZIP" not in capsys.readouterr().err
    target = tmp_path / "project.yaml"
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert raw["version"] == raw["workflow"]["version"] == __version__
    assert "code" not in raw["workflow"]["nodes"][0]
    assert "Original document." not in target.read_text(encoding="utf-8")

    restored = tmp_path / "restored"
    assert server.main(["init", str(restored), "--from", str(target)]) == 0
    node = load_workflow(restored / "workflow.yaml").nodes["analyst"]
    assert node.code is None
    assert node.config["allowed_tools"] == ["Emit", "DocumentSearch"]
    assert [(source.name, source.indexed) for source in node.sources] == [("handbook", True)]
    assert not (restored / "docs/analyst/handbook").exists()
    assert str(restored / "docs/analyst/handbook") in capsys.readouterr().err

    legacy = tmp_path / "legacy.yaml"
    legacy.write_text(dump_project_file(ProjectFile(graph=load_workflow(source / "workflow.yaml"))), encoding="utf-8")
    legacy_root = project.init_project(tmp_path / "legacy", legacy)
    assert load_workflow(legacy_root / "workflow.yaml").nodes["analyst"].code.files == code["files"]


def test_zip_export_and_init_round_trip_code_and_documents(tmp_path, capsys, monkeypatch):
    source = project_root()
    code = {
        "folder": "math",
        "files": {"tools.py": "def add(a, b):\n    return a + b\n", "helpers/extra.py": "OFFSET = 1\n"},
        "entrypoint": "tools.py",
        "tools": [{"function": "add", "description": "Add numbers", "inputs": [
            {"name": "a", "type": "number"}, {"name": "b", "type": "number"},
        ]}],
    }
    declare_graph({"analyst": {"can_interact": True, "code": code, "sources": [
        {"name": "handbook", "index": {}}, {"name": "missing"},
    ]}})
    guide = b"# Guide\r\n\r\nOriginal line endings.\r\n"
    for path, data in {
        "docs/analyst/handbook/nested/guide.md": guide,
        "docs/analyst/notes/notes.txt": b"Other documents\n",
        "docs/analyst/notes/ignored.png": b"image",
        "docs/analyst/notes/.hidden.md": b"hidden",
        ".semagentic/index/analyst/handbook.sqlite": b"generated index",
    }.items():
        destination = source / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)

    target = tmp_path / "project.zip"
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(server, "time", SimpleNamespace(monotonic=itertools.count().__next__))
    assert server.main(["export", str(source), "--to", str(target.with_suffix(""))]) == 0
    status = capsys.readouterr().err
    assert "  0% (0/5 files)\r" in status
    assert " 40% (2/5 files)\r" in status
    assert "100% (5/5 files)\n" in status
    with zipfile.ZipFile(target) as archive:
        assert set(archive.namelist()) == {
            "project.yaml", "code/analyst/tools.py", "code/analyst/helpers/extra.py",
            "docs/analyst/handbook/nested/guide.md", "docs/analyst/notes/notes.txt",
        }
        manifest = yaml.safe_load(archive.read("project.yaml"))
        assert manifest["version"] == manifest["workflow"]["version"] == __version__
        assert manifest["workflow"]["nodes"][0]["code"]["files"] == ["helpers/extra.py", "tools.py"]
        assert archive.read("code/analyst/tools.py") == code["files"]["tools.py"].encode()
        assert archive.read("docs/analyst/handbook/nested/guide.md") == guide
    with zipfile.ZipFile(target, "a") as archive:
        archive.writestr("code/analyst/", "")
        archive.writestr("docs/analyst/handbook/", "")

    restored = tmp_path / "restored"
    assert server.main(["init", str(restored), "--from", str(target)]) == 0
    node = load_workflow(restored / "workflow.yaml").nodes["analyst"]
    assert node.code.files == code["files"]
    assert node.code.tools == code["tools"]
    assert [(source.name, source.indexed) for source in node.sources] == [("handbook", True), ("missing", False)]
    assert (restored / "docs/analyst/handbook/nested/guide.md").read_bytes() == guide
    assert (restored / "docs/analyst/notes/notes.txt").read_bytes() == b"Other documents\n"
    assert not (restored / ".semagentic/index").exists()
    said = capsys.readouterr().err
    assert "build the index for task analyst's source handbook" in said
    assert str(restored / "docs/analyst/missing") in said
    assert str(restored / "docs/analyst/handbook") not in said


@pytest.mark.parametrize("entry, code", [
    ("docs/analyst/handbook/../wrong.md", "root.project_file.invalid_archive_entry"),
    ("docs/unknown/handbook/file.md", "root.project_file.unexpected_archive_entry"),
    (".semagentic/index.sqlite", "root.project_file.unexpected_archive_entry"),
])
def test_invalid_archive_entries_leave_an_existing_project_intact(tmp_path, entry, code):
    original = project.init_project(tmp_path / "original", _file_with_sources(tmp_path))
    saved = (original / "workflow.yaml").read_bytes()
    path = tmp_path / "invalid.zip"
    manifest = _file_with_sources(tmp_path).read_bytes()
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("project.yaml", manifest)
        archive.writestr(entry, "unexpected")
    with pytest.raises(EigenError) as raised:
        project.init_project(original, path)
    assert raised.value.code == code
    assert (original / "workflow.yaml").read_bytes() == saved


def test_zip_import_refuses_a_symlink_entry(tmp_path):
    path = tmp_path / "invalid.zip"
    manifest = _file_with_sources(tmp_path).read_bytes()
    member = zipfile.ZipInfo("docs/analyst/handbook/link.md")
    member.create_system = 3
    member.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("project.yaml", manifest)
        archive.writestr(member, "elsewhere.md")
    with pytest.raises(EigenError) as raised:
        project.init_project(tmp_path / "copy", path)
    assert raised.value.code == "root.project_file.invalid_archive_entry"
    assert not (tmp_path / "copy").exists()


def test_zip_import_requires_every_code_file_named_in_the_manifest(tmp_path):
    path = tmp_path / "missing-code.zip"
    manifest = yaml.safe_load(_file_with_sources(tmp_path).read_bytes())
    manifest["workflow"]["nodes"][0]["code"] = {"folder": "math", "files": ["tools.py"]}
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("project.yaml", yaml.safe_dump(manifest))
    with pytest.raises(EigenError) as raised:
        project.init_project(tmp_path / "copy", path)
    assert raised.value.code == "root.project_file.missing_code_file"
    assert not (tmp_path / "copy").exists()


def test_failed_zip_export_preserves_the_destination(tmp_path, monkeypatch):
    from semagentic.root import project_file

    declare_one_node()
    target = tmp_path / "project.zip"
    assert server.main(["export", str(project_root()), "--to", str(target)]) == 0
    previous = target.read_bytes()

    def unreadable_file(*args):
        raise OSError("document became unavailable")

    monkeypatch.setattr(project_file, "_document_paths", unreadable_file)
    assert server.main(["export", str(project_root()), "--to", str(target)]) == 1
    assert target.read_bytes() == previous
    assert list(tmp_path.glob(".project.zip.*")) == []
