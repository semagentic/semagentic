"""Images in a conversation: from a tool's result to the user's screen.

The path, in order: a tool's image is saved in the node's workspace; the node
names it in ``Emit``; the supervisor stores it once in the conversation's
folder and rewrites the message to carry a reference; root serves it to the
page only for an output that named it, and hands it to the relay as bytes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic import logger  # noqa: E402
from semagentic.graph.envelope import Envelope  # noqa: E402
from semagentic.graph.mailbox import Mailbox  # noqa: E402
from semagentic.graph.media import sniff_image, without_media_links  # noqa: E402
from semagentic.graph.spec import NodeSpec, Port  # noqa: E402
from semagentic.relay.channel_http import HttpResponse, _multipart  # noqa: E402
from semagentic.relay.message import OutboundImage, OutboundMessage  # noqa: E402
from semagentic.relay.plugins.discord import DiscordChannel  # noqa: E402
from semagentic.relay.plugins.telegram import TelegramChannel  # noqa: E402
from semagentic.relay.relay import ChannelContext  # noqa: E402
from semagentic.relay.spec import ChannelSpec  # noqa: E402
from semagentic.root.conversations import ConversationSupervisors, _outbound_images  # noqa: E402
from semagentic.root.server import Root  # noqa: E402
from semagentic.runtime.errors import EigenError, ToolError  # noqa: E402
from semagentic.runtime.tool_media import save_tool_images  # noqa: E402
from semagentic.runtime.tools.emit import EmitTool  # noqa: E402
from semagentic.runtime.types import ImageBlock, ImageSource, TextBlock, ToolResultContent  # noqa: E402
from semagentic.runtime.workspace_path import WorkspacePath  # noqa: E402
from semagentic.supervisor.media import MediaStore  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
GIF = b"GIF89a" + b"\0" * 16
PNG_ID = hashlib.sha256(PNG).hexdigest()


# -- what an image is ------------------------------------------------------------

@pytest.mark.parametrize("data, kind", [
    (PNG, "image/png"),
    (b"\xff\xd8\xff\xe0" + b"\0" * 8, "image/jpeg"),
    (GIF, "image/gif"),
    (b"RIFF\0\0\0\0WEBPVP8 ", "image/webp"),
    (b"<svg xmlns='http://www.w3.org/2000/svg'/>", None),
    (b"", None),
])
def test_an_image_is_known_by_its_first_bytes(data, kind):
    assert sniff_image(data) == kind


def test_a_chat_service_is_sent_the_text_without_the_images_it_shows():
    text = f"Here is the route.\n\n![route](media:{PNG_ID})\n\nSee [the map](media:{PNG_ID}) again."

    assert without_media_links(text) == "Here is the route.\n\nSee the map again."


def test_an_envelope_keeps_what_it_names_and_what_was_stored():
    envelope = Envelope.new("n", "out", 1, text="x", attachments=["media/a.png"])
    envelope.media = [{"id": PNG_ID, "content_type": "image/png", "size": 40, "alt": "a"}]

    again = Envelope.from_dict(json.loads(json.dumps(envelope.to_dict())))

    assert again.attachments == ["media/a.png"]
    assert again.media == envelope.media


# -- the runtime ------------------------------------------------------------------

@pytest.fixture
def workspace(tmp_path):
    WorkspacePath.set_root(tmp_path)
    WorkspacePath.set_source(None)
    return tmp_path


def _image_result() -> ToolResultContent:
    return ToolResultContent.blocks([
        TextBlock("a map:"),
        ImageBlock(ImageSource("image/png", base64.b64encode(PNG).decode())),
    ])


def test_a_tools_image_is_saved_in_the_workspace_and_the_model_is_told_where(workspace):
    content = save_tool_images(_image_result(), "mcp__mapbox__static_map_image_tool", can_emit=True)

    assert not content.is_blocks(), "the model is told the path, not shown the pixels"
    (saved,) = list((workspace / "media").iterdir())
    assert saved.name.startswith("static_map_image_tool-") and saved.suffix == ".png"
    assert saved.read_bytes() == PNG
    assert f"media/{saved.name}" in content.value
    assert "Emit's attachments" in content.value


def test_a_node_that_cannot_emit_is_not_told_how_to(workspace):
    content = save_tool_images(_image_result(), "mcp__mapbox__static_map_image_tool", can_emit=False)

    assert "Emit" not in content.value


def test_an_image_is_not_saved_through_a_link_the_node_left(workspace, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    os.symlink(elsewhere, workspace / "media")

    content = save_tool_images(_image_result(), "tool", can_emit=True)

    assert "could not be saved" in content.value
    assert list(elsewhere.iterdir()) == []


def test_a_result_with_no_image_is_left_as_it_is(workspace):
    content = ToolResultContent.text("sunny")

    assert save_tool_images(content, "tool", can_emit=True) is content


def _emit(workspace) -> EmitTool:
    spec = NodeSpec(name="planner", outputs=(Port("output"),))
    return EmitTool(spec, Mailbox(workspace, "planner"))


def test_emit_carries_the_images_it_names(workspace):
    (workspace / "media").mkdir()
    (workspace / "media" / "route.png").write_bytes(PNG)
    ref = "media:" + PNG_ID

    result = _emit(workspace).call({
        "port": "output", "content": "![route](media/route.png)",
        "attachments": ["./media/route.png", ref, "media/route.png"],
    })

    assert "with 2 images" in result
    (envelope,) = Mailbox(workspace, "planner").outbox("output")
    assert envelope.attachments == ["media/route.png", ref]


@pytest.mark.parametrize("attachments, problem", [
    (["media/missing.png"], "there is no file"),
    (["notes.txt"], "is not a PNG, JPEG, WebP or GIF"),
    (["../outside.png"], "escapes the working directory"),
    (["media:abc"], "is not a media reference"),
    ("media/route.png", "must be a list"),
    (["media/route.png"] * 11, "at most 10 images"),
])
def test_emit_refuses_what_it_cannot_send(workspace, attachments, problem):
    (workspace / "media").mkdir()
    (workspace / "media" / "route.png").write_bytes(PNG)
    (workspace / "notes.txt").write_text("hello", encoding="utf-8")

    with pytest.raises(ToolError, match=problem):
        _emit(workspace).call({"port": "output", "content": "x", "attachments": attachments})


# -- the supervisor ---------------------------------------------------------------

def _collect(store: MediaStore, workspace: Path, text: str, attachments: list, node: str = "planner"):
    warnings = []
    envelope = Envelope.new(node, "output", 1, text=text, attachments=attachments)
    store.collect(node, workspace, envelope, warnings.append)
    return envelope, warnings


def test_an_image_is_stored_once_under_its_hash_and_the_message_names_it(tmp_path):
    workspace = tmp_path / "mount" / "planner"
    (workspace / "media").mkdir(parents=True)
    (workspace / "media" / "a.png").write_bytes(PNG)
    (workspace / "media" / "b.png").write_bytes(PNG)
    store = MediaStore(tmp_path / "media")

    envelope, warnings = _collect(
        store, workspace, "![first](media/a.png) and ![second](/workspace/media/b.png)", ["media/a.png", "media/b.png"]
    )

    assert warnings == []
    assert envelope.text == f"![first](media:{PNG_ID}) and ![second](media:{PNG_ID})"
    assert envelope.attachments == []
    assert envelope.media == [{"id": PNG_ID, "content_type": "image/png", "size": len(PNG), "alt": "first"}]
    assert [p.name for p in (tmp_path / "media").iterdir() if p.suffix == ".png"] == [PNG_ID + ".png"]
    assert store.holds("planner") == {PNG_ID}


def test_a_node_may_name_an_image_it_was_given_and_no_other(tmp_path):
    workspace = tmp_path / "mount" / "critic"
    workspace.mkdir(parents=True)
    store = MediaStore(tmp_path / "media")
    store.root.mkdir()
    (store.root / (PNG_ID + ".png")).write_bytes(PNG)
    ref = "media:" + PNG_ID

    envelope, warnings = _collect(store, workspace, f"![map]({ref})", [ref], node="critic")
    assert envelope.media == [] and "was not given" in warnings[0]

    store.give("critic", [PNG_ID])
    envelope, warnings = _collect(MediaStore(tmp_path / "media"), workspace, f"![map]({ref})", [ref], node="critic")
    assert warnings == []
    assert envelope.media[0]["id"] == PNG_ID


def test_an_attachment_the_supervisor_cannot_carry_is_left_out_and_the_message_still_goes(tmp_path, tmp_path_factory):
    workspace = tmp_path / "mount" / "planner"
    workspace.mkdir(parents=True)
    secret = tmp_path_factory.mktemp("home") / "id_rsa.png"
    secret.write_bytes(PNG)
    os.symlink(secret, workspace / "link.png")
    (workspace / "notes.png").write_text("not an image", encoding="utf-8")
    store = MediaStore(tmp_path / "media")

    envelope, warnings = _collect(store, workspace, "hello", ["link.png", "notes.png", "../x.png"])

    assert envelope.text == "hello"
    assert envelope.media == []
    assert len(warnings) == 3
    assert not (tmp_path / "media").exists() or not any(p.suffix == ".png" for p in (tmp_path / "media").iterdir())


# -- root -------------------------------------------------------------------------

def _conversations(tmp_path, attachments) -> ConversationSupervisors:
    folder = tmp_path / "conv" / "abc"
    (folder / "media").mkdir(parents=True)
    (folder / "media" / (PNG_ID + ".png")).write_bytes(PNG)
    registry = ConversationSupervisors.__new__(ConversationSupervisors)
    registry._jobs_lock = threading.Lock()
    registry._jobs = {"job-1": {"events": [{"type": "output", "output": {"text": "x", "attachments": attachments}}]}}
    registry._folders = {"job-1": folder}
    return registry


def test_the_page_is_sent_an_image_its_conversation_showed(tmp_path):
    registry = _conversations(tmp_path, [{"id": PNG_ID, "content_type": "image/png", "size": 40}])

    result = registry.media("job-1", PNG_ID)

    assert result == {"content_type": "image/png", "data": base64.b64encode(PNG).decode()}


def test_the_page_is_not_sent_an_image_no_output_of_that_conversation_named(tmp_path):
    registry = _conversations(tmp_path, [])

    with pytest.raises(EigenError, match="has no image"):
        registry.media("job-1", PNG_ID)
    with pytest.raises(EigenError, match="no conversation"):
        registry.media("job-2", PNG_ID)


def test_root_answers_get_media_without_recording_the_bytes(tmp_path):
    sent = []
    root = Root.__new__(Root)
    root.media = _conversations(tmp_path, [{"id": PNG_ID, "content_type": "image/png", "size": 40}]).media
    root.dispatcher = SimpleNamespace(
        _send=lambda frame, record=True: sent.append((frame, record)),
        send_error=lambda rid, error: sent.append(({"error": error}, True)),
    )

    root.handle_request({"rid": 5, "method": "get_media", "params": {"job_id": "job-1", "id": PNG_ID}})

    frame, record = sent[-1]
    assert frame["result"]["content_type"] == "image/png"
    assert frame["unlogged"] is True and record is False


def test_a_channel_reply_carries_the_images_its_output_named(tmp_path):
    folder = _conversations(tmp_path, [])._folders["job-1"]

    images = _outbound_images(folder, [
        {"id": PNG_ID, "content_type": "image/png", "size": 40, "alt": "the route"},
        {"id": "f" * 64, "content_type": "image/png", "size": 40},
        "not an attachment",
    ])

    assert images == (OutboundImage("image/png", base64.b64encode(PNG).decode(), "the route"),)


def test_images_cross_to_the_relay_and_back():
    message = OutboundMessage("telegram", "42", "hi", images=(OutboundImage("image/png", "AAAA", "map"),))

    assert OutboundMessage.from_wire(json.loads(json.dumps(message.to_wire()))) == message


def test_the_log_holds_an_images_length_and_not_its_bytes():
    frame = {"images": [{"content_type": "image/png", "data": "A" * 5000, "alt": "map"}],
             "source": {"media_type": "image/png", "data": "B" * 10}, "text": {"data": "kept"}}

    logged = logger._redact(frame)

    assert logged["images"][0]["data"] == "<5000 characters of base64>"
    assert logged["images"][0]["alt"] == "map"
    assert logged["source"]["data"] == "<10 characters of base64>"
    assert logged["text"]["data"] == "kept", "only a field beside an image's type is an image"


# -- the relay --------------------------------------------------------------------

class FakeHttp:
    def __init__(self, body='{"ok": true, "result": {}}'):
        self.calls = []
        self.body = body

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return HttpResponse(200, {}, self.body)


def _context(channel: str, http) -> ChannelContext:
    return ChannelContext(
        spec=ChannelSpec(channel=channel, secret_key="TOKEN"),
        cursor=None,
        credential="123:secret",
        proxy_url="",
        deliver=lambda _message: None,
        checkpoint=lambda _cursor: None,
        http=http,
        websocket=lambda *_args, **_kwargs: None,
        report=lambda _state, _detail: None,
        stopping=threading.Event(),
        log=lambda _line: None,
    )


def _images():
    return (
        OutboundImage("image/png", base64.b64encode(PNG).decode(), "the route"),
        OutboundImage("image/gif", base64.b64encode(GIF).decode(), ""),
    )


def test_telegram_sends_the_text_then_each_image():
    http = FakeHttp()
    channel = TelegramChannel()
    channel._ctx = _context("telegram", http)

    channel.send(OutboundMessage("telegram", "42", "here it is", images=_images()))

    text, photo, animation = http.calls
    assert text["url"].endswith("/sendMessage")
    assert photo["url"].endswith("/sendPhoto")
    assert photo["fields"] == {"chat_id": "42", "caption": "the route"}
    assert photo["files"] == [("photo", "image.png", "image/png", PNG)]
    assert animation["url"].endswith("/sendAnimation")
    assert animation["files"][0][0] == "animation"


def test_telegram_sends_an_image_with_no_text_on_its_own():
    http = FakeHttp()
    channel = TelegramChannel()
    channel._ctx = _context("telegram", http)

    channel.send(OutboundMessage("telegram", "42", "", images=_images()[:1]))

    assert [call["url"].rsplit("/", 1)[-1] for call in http.calls] == ["sendPhoto"]


def test_discord_sends_every_image_in_one_message_after_the_text():
    http = FakeHttp(body="{}")
    channel = DiscordChannel()
    channel._ctx = _context("discord", http)

    channel.send(OutboundMessage("discord", "777", "here it is", images=_images()))

    text, upload = http.calls
    assert "files" not in text
    assert [f[:3] for f in upload["files"]] == [
        ("files[0]", "image1.png", "image/png"), ("files[1]", "image2.gif", "image/gif"),
    ]
    payload = json.loads(upload["fields"]["payload_json"])
    assert payload["attachments"][0] == {"id": 0, "filename": "image1.png", "description": "the route"}
    assert payload["allowed_mentions"] == {"parse": []}
    assert upload["headers"]["Authorization"] == "Bot 123:secret"


def test_a_form_upload_names_its_fields_and_files():
    body, content_type = _multipart({"chat_id": "42"}, [("photo", 'a"b.png', "image/png", PNG)])

    boundary = content_type.split("boundary=", 1)[1]
    assert content_type.startswith("multipart/form-data; ")
    assert b'name="chat_id"\r\n\r\n42\r\n' in body
    assert b'name="photo"; filename="ab.png"\r\nContent-Type: image/png\r\n\r\n' + PNG in body
    assert body.endswith(f"--{boundary}--\r\n".encode())
