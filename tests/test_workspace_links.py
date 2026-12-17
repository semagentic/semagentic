"""A node's links are never followed by the supervisor.

The supervisor is not sandboxed, and it reads and writes inside a node's mount:
it writes the spec copy and the inbox, and it reads the outbox. The node can
leave a symlink anywhere in its own mount, `Bash` included, and the host
resolves that link for whoever follows it. Followed on a read, it hands the
node — or the chat it answers — any file the user can read. Followed on a
write, it overwrites any file the user can write.

Each test plants a link where the node could, aimed at a file outside the
mount, and checks that the outside file was neither read nor changed.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.graph import confined  # noqa: E402
from semagentic.graph.envelope import Envelope, read_envelopes, write_envelope  # noqa: E402
from semagentic.graph.layout import (  # noqa: E402
    inbox_dir,
    node_file,
    outbox_dir,
    prepare_workspace,
    scratch_dir,
    spec_dir,
)
from semagentic.graph.mailbox import Mailbox  # noqa: E402
from semagentic.graph.spec import NodeSpec  # noqa: E402
from semagentic.runtime.errors import GraphError  # noqa: E402

SECRET = "the user's private key"


def _spec(name: str) -> NodeSpec:
    node = NodeSpec.from_dict(name, {"inputs": ["brief"], "outputs": ["draft"]})
    node.prompt = f"you are {name}"
    return node


def _link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"this platform cannot make a symlink here: {e}")


@pytest.fixture
def setup(tmp_path):
    """A prepared workspace, and a file outside it standing for one of the user's."""
    outside = tmp_path / "home"
    outside.mkdir()
    secret = outside / "id_rsa"
    secret.write_text(SECRET, encoding="utf-8")
    workspace = prepare_workspace(tmp_path / "mount" / "researcher", _spec("researcher"))
    return workspace, Mailbox(workspace, "researcher"), outside, secret


# -- reading the outbox -----------------------------------------------------

def test_a_link_left_in_the_outbox_is_not_harvested(setup):
    workspace, mailbox, _, secret = setup
    _link(outbox_dir(workspace, "draft") / "x.txt", secret)

    assert mailbox.harvest(["draft"]) == {"draft": []}
    assert mailbox.has_output("draft") is False


def test_an_outbox_port_that_is_a_link_yields_nothing(setup):
    workspace, mailbox, outside, _ = setup
    port = outbox_dir(workspace, "draft")
    port.rmdir()
    _link(port, outside)

    assert mailbox.harvest(["draft"]) == {"draft": []}


def test_an_envelope_that_is_a_link_is_not_read(setup):
    workspace, mailbox, outside, _ = setup
    planted = Envelope.new("researcher", "draft", 1, text=SECRET)
    write_envelope(outside, planted, root=outside)
    _link(outbox_dir(workspace, "draft") / f"{planted.basename()}.json", outside / f"{planted.basename()}.json")

    assert mailbox.outbox("draft") == []


def test_a_payload_that_is_a_link_is_refused(setup):
    """An envelope naming a linked file is how a payload would be read for an edge or the chat."""
    workspace, mailbox, _, secret = setup
    directory = outbox_dir(workspace, "draft")
    envelope = Envelope.new("researcher", "draft", 1, file="report.txt")
    write_envelope(directory, envelope, root=workspace)
    _link(directory / "report.txt", secret)

    with pytest.raises(GraphError):
        envelope.read_payload(directory, workspace)
    with pytest.raises(GraphError):
        mailbox.text_of(envelope, "draft", box=outbox_dir)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this platform")
def test_a_fifo_in_the_outbox_neither_blocks_nor_counts(setup):
    """Opening a FIFO waits for a writer, which would hang the supervisor."""
    workspace, mailbox, _, _ = setup
    directory = outbox_dir(workspace, "draft")
    os.mkfifo(directory / "pipe")
    envelope = Envelope.new("researcher", "draft", 1, file="pipe")
    write_envelope(directory, envelope, root=workspace)

    with pytest.raises(GraphError):
        envelope.read_payload(directory, workspace)
    assert [e.id for e in mailbox.harvest(["draft"])["draft"]] == [envelope.id]


# -- writing into the mount -------------------------------------------------

def test_a_spec_file_that_is_a_link_is_replaced_not_written_through(setup):
    workspace, _, _, secret = setup
    node_file(workspace).unlink()
    _link(node_file(workspace), secret)

    prepare_workspace(workspace, _spec("researcher"))

    assert secret.read_text(encoding="utf-8") == SECRET
    assert not node_file(workspace).is_symlink()
    assert '"name": "researcher"' in node_file(workspace).read_text(encoding="utf-8")


def test_a_spec_folder_that_is_a_link_is_replaced_not_written_into(setup):
    workspace, _, outside, _ = setup
    before = sorted(p.name for p in outside.iterdir())
    for path in spec_dir(workspace).iterdir():
        path.unlink()
    spec_dir(workspace).rmdir()
    _link(spec_dir(workspace), outside)

    prepare_workspace(workspace, _spec("researcher"))

    assert sorted(p.name for p in outside.iterdir()) == before
    assert spec_dir(workspace).is_dir() and not spec_dir(workspace).is_symlink()
    assert node_file(workspace).is_file()


def test_emptying_a_mailbox_removes_links_without_following_them(setup):
    workspace, _, outside, secret = setup
    _link(inbox_dir(workspace, "brief") / "into-home", outside)
    _link(outbox_dir(workspace, "draft") / "key", secret)

    prepare_workspace(workspace, _spec("researcher"))

    assert secret.read_text(encoding="utf-8") == SECRET
    assert list(inbox_dir(workspace, "brief").iterdir()) == []
    assert list(outbox_dir(workspace, "draft").iterdir()) == []


def test_a_mailbox_that_is_a_link_is_replaced_not_emptied(setup):
    workspace, _, outside, secret = setup
    for box in (inbox_dir(workspace), outbox_dir(workspace)):
        for port in box.iterdir():
            port.rmdir()
        box.rmdir()
    _link(inbox_dir(workspace), outside)

    prepare_workspace(workspace, _spec("researcher"))

    assert secret.read_text(encoding="utf-8") == SECRET
    assert inbox_dir(workspace, "brief").is_dir() and not inbox_dir(workspace).is_symlink()


def test_a_delivery_into_a_linked_port_does_not_land_outside(setup):
    workspace, mailbox, outside, _ = setup
    before = sorted(p.name for p in outside.iterdir())
    port = inbox_dir(workspace, "brief")
    port.rmdir()
    _link(port, outside)

    with pytest.raises(GraphError):
        mailbox.deliver(Envelope.new("user", "brief", 1, text="hello"), "brief")
    assert sorted(p.name for p in outside.iterdir()) == before


def test_the_node_keeps_whatever_it_put_at_state(setup):
    """scratch/ is the node's, so a link there is the node's business and not touched."""
    workspace, _, outside, _ = setup
    scratch_dir(workspace).rmdir()
    _link(scratch_dir(workspace), outside)

    prepare_workspace(workspace, _spec("researcher"))

    assert scratch_dir(workspace).is_symlink()


# -- the module itself ------------------------------------------------------

def test_a_path_outside_the_root_is_refused(tmp_path):
    with pytest.raises(OSError):
        confined.read_bytes(tmp_path / "a", tmp_path / "b" / "file")
    with pytest.raises(OSError):
        confined.write_bytes(tmp_path / "a", tmp_path / "a" / ".." / "file", b"x")


def test_a_regular_file_is_still_read_and_written(tmp_path):
    """The positive control: refusing links must not refuse everything."""
    confined.write_bytes(tmp_path, tmp_path / "deep" / "er" / "file.bin", b"\x89PNG")

    assert confined.read_bytes(tmp_path, tmp_path / "deep" / "er" / "file.bin") == b"\x89PNG"
    assert confined.regular_files(tmp_path, tmp_path / "deep" / "er") == ["file.bin"]
    assert read_envelopes(tmp_path / "deep", root=tmp_path) == []
