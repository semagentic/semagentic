"""What travels an edge, and how it gets from one workspace to another.

Two nodes are two sandboxes that must not reach each other (architecture §1.5,
§1.6 rule 4), so nothing here opens a connection: a producer writes into its own
workspace, the supervisor copies across the edge, and the consumer reads its
own. These tests hold the properties that make that a usable channel —
delivery is a copy, fan-out gives each consumer its own, a half-written envelope
is never delivered, and work that left a node by some other route still counts.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from semagentic.graph.envelope import Envelope, read_envelopes, write_envelope  # noqa: E402
from semagentic.graph.layout import (  # noqa: E402
    spec_dir,
    inbox_dir,
    outbox_dir,
    prepare_workspace,
    read_node_spec,
    read_prompt,
    read_workflow_settings,
    scratch_dir,
)
from semagentic.graph.mailbox import Mailbox  # noqa: E402
from semagentic.graph.spec import NodeSpec  # noqa: E402
from semagentic.graph.workflow_settings import WorkflowSettings  # noqa: E402
from semagentic.runtime.errors import GraphError  # noqa: E402


def _spec(name, **spec) -> NodeSpec:
    prompt = spec.pop("prompt", f"you are {name}")
    node = NodeSpec.from_dict(name, spec)
    node.prompt = prompt
    return node


def _node(root: Path, name: str, **spec):
    """A prepared workspace and the mailbox of the node that owns it."""
    workspace = prepare_workspace(root / name, _spec(name, **spec))
    return workspace, Mailbox(workspace, name)


# -- the workspace ----------------------------------------------------------

def test_a_prepared_workspace_holds_what_the_node_is_and_where_its_work_goes(tmp_path):
    workspace, _ = _node(tmp_path, "researcher", inputs=["brief"], outputs=["draft"])

    assert read_prompt(workspace) == "you are researcher"
    assert read_node_spec(workspace).name == "researcher"
    assert inbox_dir(workspace, "brief").is_dir()
    assert outbox_dir(workspace, "draft").is_dir()
    assert scratch_dir(workspace).is_dir()


def test_a_prepared_workspace_holds_its_workflow_settings(tmp_path):
    settings = WorkflowSettings(
        input="Discord",
        egress_allowlist=("docs.example.com",),
    )
    workspace = prepare_workspace(tmp_path / "researcher", _spec("researcher"), settings)

    assert read_workflow_settings(workspace) == settings


def test_the_spec_directory_is_the_one_file_tools_refuse_to_write(tmp_path):
    """The layout puts a node's identity where its own file tools will not go."""
    from semagentic.runtime.workspace_path import RESERVED_DIR, WorkspacePath

    workspace, _ = _node(tmp_path, "researcher")
    WorkspacePath.set_root(workspace)

    assert spec_dir(workspace).name == RESERVED_DIR
    with pytest.raises(Exception):
        WorkspacePath.check(f"{RESERVED_DIR}/node.json", for_write=True)


def test_preparing_again_clears_the_mailboxes_and_keeps_the_rest(tmp_path):
    """One run's inputs are not the next run's; a node's own state survives both."""
    workspace, mailbox = _node(tmp_path, "researcher", inputs=["brief"], outputs=["draft"])
    mailbox.deliver(Envelope.new("run", "brief", 1, text="old"), "brief")
    mailbox.emit("draft", "last run's answer")
    (scratch_dir(workspace) / "memo.txt").write_text("remembered", encoding="utf-8")
    (workspace / "scratch.md").write_text("also mine", encoding="utf-8")

    prepare_workspace(workspace, _spec("researcher", inputs=["brief"], outputs=["draft"]))

    assert mailbox.inbox("brief") == []
    assert mailbox.outbox("draft") == []
    assert (scratch_dir(workspace) / "memo.txt").read_text(encoding="utf-8") == "remembered"
    assert (workspace / "scratch.md").read_text(encoding="utf-8") == "also mine"


# -- envelopes --------------------------------------------------------------

def test_an_envelope_round_trips(tmp_path):
    envelope = Envelope.new("researcher", "draft", 1, text="the answer", content_type="text/markdown")
    write_envelope(tmp_path, envelope, root=tmp_path)

    (read_back,) = read_envelopes(tmp_path, root=tmp_path)

    assert read_back.text == "the answer"
    assert (read_back.node, read_back.port) == ("researcher", "draft")
    assert read_back.content_type == "text/markdown"
    assert read_back.id == envelope.id


def test_envelopes_are_read_in_the_order_they_were_produced(tmp_path):
    for seq in (1, 2, 3):
        write_envelope(tmp_path, Envelope.new("researcher", "draft", seq, text=str(seq)), root=tmp_path)

    assert [e.text for e in read_envelopes(tmp_path, root=tmp_path)] == ["1", "2", "3"]


def test_a_file_that_is_not_an_envelope_is_not_read_as_one(tmp_path):
    (tmp_path / "notes.json").write_text(json.dumps({"id": "x"}), encoding="utf-8")

    assert read_envelopes(tmp_path, root=tmp_path) == []


def test_nothing_half_written_is_ever_visible(tmp_path):
    """A reader listing a directory mid-write must not find a truncated envelope."""
    write_envelope(tmp_path, Envelope.new("researcher", "draft", 1, text="x" * 100_000), root=tmp_path)

    leftovers = [p.name for p in tmp_path.iterdir() if p.name.startswith(".")]
    assert leftovers == []
    assert read_envelopes(tmp_path, root=tmp_path)[0].text == "x" * 100_000


def test_a_payload_too_big_to_inline_travels_beside_its_envelope(tmp_path):
    envelope = Envelope.new("researcher", "draft", 1, content_type="image/png")
    write_envelope(tmp_path, envelope, payload=b"\x89PNG binary", root=tmp_path)

    (read_back,) = read_envelopes(tmp_path, root=tmp_path)

    assert read_back.payload_path(tmp_path).read_bytes() == b"\x89PNG binary"


def test_a_payload_name_cannot_climb_out_of_the_mailbox(tmp_path):
    """An envelope arrives from another node, so its file name is not a path."""
    envelope = Envelope.new("researcher", "draft", 1, file="../../etc/passwd")

    assert envelope.payload_path(tmp_path) == tmp_path / "passwd"


# -- delivery ---------------------------------------------------------------

def test_delivery_copies_so_the_producer_keeps_its_record(tmp_path):
    _, source = _node(tmp_path, "researcher", outputs=["draft"])
    _, target = _node(tmp_path, "critic", inputs=["draft"])

    envelope = source.emit("draft", "the draft")
    target.deliver(envelope, "draft")

    assert [e.text for e in source.outbox("draft")] == ["the draft"]
    assert [e.text for e in target.inbox("draft")] == ["the draft"]


def test_fan_out_gives_each_consumer_a_copy_of_its_own(tmp_path):
    """One node handing N others the same thing to work on."""
    _, source = _node(tmp_path, "researcher", outputs=["draft"])
    _, first = _node(tmp_path, "critic", inputs=["draft"])
    _, second = _node(tmp_path, "scorer", inputs=["draft"])

    envelope = source.emit("draft", "compete over this")
    for consumer in (first, second):
        consumer.deliver(envelope, "draft")

    # The same message, and neither copy can be reached by the other's node.
    assert [e.id for e in first.inbox("draft")] == [envelope.id]
    assert [e.id for e in second.inbox("draft")] == [envelope.id]
    assert first.workspace != second.workspace


def test_a_delivery_keeps_where_it_came_from(tmp_path):
    """A consumer with two producers on one port has to tell whose work it reads."""
    _, first = _node(tmp_path, "alpha", outputs=["draft"])
    _, second = _node(tmp_path, "beta", outputs=["draft"])
    _, target = _node(tmp_path, "critic", inputs=["draft"])

    target.deliver(first.emit("draft", "from alpha"), "draft")
    target.deliver(second.emit("draft", "from beta"), "draft")

    assert {e.node for e in target.inbox("draft")} == {"alpha", "beta"}


def test_a_delivered_payload_file_comes_with_it(tmp_path):
    source_ws, source = _node(tmp_path, "researcher", outputs=["draft"])
    _, target = _node(tmp_path, "critic", inputs=["draft"])

    envelope = Envelope.new("researcher", "draft", 1, content_type="image/png")
    write_envelope(outbox_dir(source_ws, "draft"), envelope, payload=b"pixels", root=source_ws)

    target.deliver(envelope, "draft", envelope.read_payload(outbox_dir(source_ws, "draft"), source_ws))

    (delivered,) = target.inbox("draft")
    assert delivered.payload_path(inbox_dir(target.workspace, "draft")).read_bytes() == b"pixels"


def test_a_delivery_is_read_on_the_port_it_arrived_on_not_the_one_it_left(tmp_path):
    """An edge exists to join two differently named ports."""
    _, source = _node(tmp_path, "researcher", outputs=["draft"])
    _, target = _node(tmp_path, "critic", inputs=["under_review"])

    envelope = source.emit("draft", "the draft")
    target.deliver(envelope, "under_review")

    (arrived,) = target.inbox("under_review")
    assert arrived.port == "draft"                              # where it was produced
    assert target.text_of(arrived, "under_review") == "the draft"


# -- harvesting -------------------------------------------------------------

def test_what_a_node_emitted_is_what_it_produced(tmp_path):
    _, mailbox = _node(tmp_path, "researcher", outputs=["draft"])
    mailbox.emit("draft", "first")
    mailbox.emit("draft", "second")

    harvested = mailbox.harvest(["draft"])

    assert [e.text for e in harvested["draft"]] == ["first", "second"]


def test_a_file_left_in_the_outbox_counts_as_output_too(tmp_path):
    """A shell command redirecting into the outbox is a node producing something.

    Refusing to carry it would make a node's real output depend on which tool it
    happened to use.
    """
    workspace, mailbox = _node(tmp_path, "researcher", outputs=["draft"])
    (outbox_dir(workspace, "draft") / "report.md").write_text("written by bash", encoding="utf-8")

    (harvested,) = mailbox.harvest(["draft"])["draft"]

    assert harvested.file == "report.md"
    assert harvested.content_type == "text/markdown"
    assert mailbox.text_of(harvested, "draft", box=outbox_dir) == "written by bash"


def test_harvesting_twice_does_not_produce_the_message_twice(tmp_path):
    workspace, mailbox = _node(tmp_path, "researcher", outputs=["draft"])
    (outbox_dir(workspace, "draft") / "report.md").write_text("once", encoding="utf-8")

    mailbox.harvest(["draft"])
    second = mailbox.harvest(["draft"])

    assert len(second["draft"]) == 1


def test_an_emitted_envelopes_own_payload_is_not_harvested_as_a_message(tmp_path):
    workspace, mailbox = _node(tmp_path, "researcher", outputs=["draft"])
    envelope = Envelope.new("researcher", "draft", 1, content_type="image/png")
    write_envelope(outbox_dir(workspace, "draft"), envelope, payload=b"pixels", root=workspace)

    assert len(mailbox.harvest(["draft"])["draft"]) == 1


def test_a_node_that_produced_nothing_harvests_to_nothing(tmp_path):
    _, mailbox = _node(tmp_path, "researcher", outputs=["draft"])

    assert mailbox.harvest(["draft"]) == {"draft": []}


# -- what a node produced, afterwards ---------------------------------------

def test_what_a_node_produced_is_still_there_after_it_finishes(tmp_path):
    """The outbox is the record, so nothing needs to be filed anywhere else.

    It is cleared when that node next runs, which is the only reason a caller
    who wants to keep a result has to keep it themselves.
    """
    workspace, mailbox = _node(tmp_path, "critic", outputs=["review"])
    mailbox.emit("review", "looks good")

    assert [e.text for e in Mailbox(workspace, "critic").outbox("review")] == ["looks good"]


def test_reading_a_payload_that_is_gone_says_which_envelope(tmp_path):
    workspace, mailbox = _node(tmp_path, "researcher", outputs=["draft"])
    envelope = Envelope.new("researcher", "draft", 1, file="vanished.bin")
    write_envelope(outbox_dir(workspace, "draft"), envelope, root=workspace)

    with pytest.raises(GraphError) as excinfo:
        mailbox.text_of(envelope, "draft", box=outbox_dir)

    assert envelope.id in str(excinfo.value)
