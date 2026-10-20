"""The MCP client, against a server on loopback."""

from __future__ import annotations

import base64

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.mcp import client as mcp_client  # noqa: E402
from semagentic.mcp.client import McpClient, result_content  # noqa: E402
from semagentic.runtime.types import ImageBlock  # noqa: E402
from semagentic.runtime.errors import ToolError  # noqa: E402
from mcp_fake import ECHO, WEATHER, FakeMcpServer  # noqa: E402


@pytest.fixture
def server():
    fake = FakeMcpServer()
    yield fake
    fake.close()


def _headers(server, index):
    return {key.lower(): value for key, value in server.requests[index][0].items()}


# -- the handshake ----------------------------------------------------------

def test_the_first_call_opens_a_session_before_it(server):
    client = McpClient(server.url)

    assert [tool["name"] for tool in client.list_tools()] == ["get_weather", "echo"]

    assert server.methods() == ["initialize", "notifications/initialized", "tools/list"]


def test_initialize_declares_only_the_ui_extension(server):
    McpClient(server.url).initialize()

    params = server.requests[0][1]["params"]
    assert params["capabilities"] == {
        "extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}},
    }
    assert params["protocolVersion"] == mcp_client.PROTOCOL_VERSIONS[0]


def test_every_request_accepts_both_reply_forms(server):
    McpClient(server.url).list_tools()

    for index in range(len(server.requests)):
        accept = _headers(server, index)["accept"]
        assert "application/json" in accept and "text/event-stream" in accept


def test_the_session_id_and_version_are_sent_on_every_later_request(server):
    McpClient(server.url).list_tools()

    assert "mcp-session-id" not in _headers(server, 0)
    for index in (1, 2):
        assert _headers(server, index)["mcp-session-id"] == "session-1"
        assert _headers(server, index)["mcp-protocol-version"] == "2025-06-18"


def test_a_server_that_keeps_no_session_is_sent_no_session_id(server):
    server.session_id = None

    McpClient(server.url).list_tools()

    assert "mcp-session-id" not in _headers(server, 2)


def test_an_older_version_the_client_speaks_is_accepted(server):
    server.protocol_version = "2025-03-26"

    McpClient(server.url).list_tools()

    assert _headers(server, 2)["mcp-protocol-version"] == "2025-03-26"


def test_a_version_the_client_does_not_speak_is_refused(server):
    server.protocol_version = "2024-11-05"

    with pytest.raises(ToolError, match="speaks protocol version '2024-11-05'"):
        McpClient(server.url, name="acme").list_tools()


def test_the_configured_header_is_sent_on_every_request(server):
    server.requires = ("Authorization", "Bearer key-1")

    McpClient(server.url, {"Authorization": "Bearer key-1"}).list_tools()

    assert all(_headers(server, index)["authorization"] == "Bearer key-1" for index in range(3))


def test_a_refused_credential_says_to_check_the_secret(server):
    server.requires = ("Authorization", "Bearer key-1")

    with pytest.raises(ToolError, match="refused the request .HTTP 401.. Check the secret"):
        McpClient(server.url, name="acme").list_tools()


# -- replies ----------------------------------------------------------------

def test_a_tool_is_called_and_its_text_returned(server):
    result = McpClient(server.url).call_tool("get_weather", {"location": "Oslo"})

    assert _text(result) == "Sunny in Oslo"
    assert server.requests[-1][1]["params"] == {"name": "get_weather", "arguments": {"location": "Oslo"}}


def test_a_reply_sent_as_an_event_stream_is_read_the_same(server):
    server.stream = True

    client = McpClient(server.url)

    assert [tool["name"] for tool in client.list_tools()] == ["get_weather", "echo"]
    assert _text(client.call_tool("get_weather", {"location": "Oslo"})) == "Sunny in Oslo"


def test_a_request_the_server_makes_on_the_stream_is_not_answered(server):
    """Sampling is how a server would spend the user's model key. Nothing answers it."""
    server.stream = True
    server.before_reply = [
        {"jsonrpc": "2.0", "id": 99, "method": "sampling/createMessage", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/progress", "params": {}},
    ]

    client = McpClient(server.url)
    client.list_tools()

    assert set(server.methods()) == {"initialize", "notifications/initialized", "tools/list"}


def test_a_long_tool_list_is_read_page_by_page(server):
    server.tools = [dict(ECHO, name=f"tool_{n}") for n in range(5)]
    server.page_size = 2

    assert len(McpClient(server.url).list_tools()) == 5
    assert server.methods().count("tools/list") == 3


def test_a_tool_the_server_does_not_have_is_a_tool_error(server):
    with pytest.raises(ToolError, match="refused tools/call: Unknown tool: nope"):
        McpClient(server.url, name="acme").call_tool("nope", {})


def test_a_tool_that_reports_a_failure_is_a_tool_error(server):
    result = McpClient(server.url).call_tool("broken", {})

    with pytest.raises(ToolError, match="rate limited"):
        _text(result)


def test_content_that_is_not_text_or_an_image_is_named_and_left_out():
    result = {"content": [
        {"type": "text", "text": "a chart:"},
        {"type": "audio", "data": "aGVsbG8=", "mimeType": "audio/wav"},
        "not a block",
    ]}

    assert _text(result).startswith("a chart:"), "the server's own text is kept"


_PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def test_an_image_is_kept_beside_the_text():
    result = {"content": [
        {"type": "text", "text": "a map:"},
        {"type": "image", "data": base64.b64encode(_PNG).decode(), "mimeType": "image/png"},
    ]}

    content = result_content("acme", result, 1000)

    assert content.is_blocks()
    image = content.value[1]
    assert isinstance(image, ImageBlock)
    assert image.source.media_type == "image/png"
    assert base64.b64decode(image.source.data) == _PNG


def test_an_image_is_typed_by_its_bytes_not_by_what_the_server_declared():
    result = {"content": [{"type": "image", "data": base64.b64encode(_PNG).decode(), "mimeType": "image/svg+xml"}]}

    assert result_content("acme", result, 1000).value[0].source.media_type == "image/png"


def test_an_image_that_is_not_one_this_accepts_is_left_out():
    svg = base64.b64encode(b"<svg onload='alert(1)'/>").decode()
    result = {"content": [{"type": "image", "data": svg, "mimeType": "image/svg+xml"}]}

    assert not result_content("acme", result, 1000).is_blocks()


def _text(result: dict) -> str:
    content = result_content("acme", result, 100_000)
    assert not content.is_blocks()
    return content.value


def test_a_result_with_no_text_uses_its_structured_content():
    assert _text({"structuredContent": {"t": 22}}) == '{"t": 22}'
    assert _text({"content": []}) == "(no output)"


# -- a server that does not behave ------------------------------------------

def test_a_session_the_server_ended_is_opened_again_once(server):
    client = McpClient(server.url)
    client.list_tools()
    server.ended.add("session-1")

    assert _text(client.call_tool("get_weather", {"location": "Oslo"})) == "Sunny in Oslo"
    assert server.methods().count("initialize") == 2


def test_a_redirect_is_refused_and_the_credential_goes_nowhere_else(server):
    other = FakeMcpServer()
    try:
        server.canned = (307, {"Location": other.url}, b"")

        with pytest.raises(ToolError, match="A redirect is not followed"):
            McpClient(server.url, {"Authorization": "Bearer key-1"}, name="acme").list_tools()

        assert other.requests == []
    finally:
        other.close()


@pytest.mark.parametrize("status", [301, 302, 303])
def test_a_redirect_urllib_would_follow_for_a_post_is_refused_too(server, status):
    other = FakeMcpServer()
    try:
        server.canned = (status, {"Location": other.url}, b"")

        with pytest.raises(ToolError, match="A redirect is not followed"):
            McpClient(server.url, {"Authorization": "Bearer key-1"}).list_tools()

        assert other.requests == []
    finally:
        other.close()


def test_a_reply_that_is_not_json_is_a_tool_error(server):
    server.canned = (200, {"Content-Type": "application/json"}, b"<html>hello</html>")

    with pytest.raises(ToolError, match="not JSON"):
        McpClient(server.url).list_tools()


def test_a_reply_of_another_content_type_is_a_tool_error(server):
    server.canned = (200, {"Content-Type": "text/html"}, b"<html>hello</html>")

    with pytest.raises(ToolError, match="neither JSON nor an event stream"):
        McpClient(server.url).list_tools()


def test_a_reply_over_the_size_limit_is_refused(server, monkeypatch):
    monkeypatch.setattr(mcp_client, "MAX_REPLY_BYTES", 64)

    with pytest.raises(ToolError, match="a reply over 64 bytes"):
        McpClient(server.url).list_tools()


def test_a_stream_over_the_size_limit_is_refused(server, monkeypatch):
    server.stream = True
    monkeypatch.setattr(mcp_client, "MAX_REPLY_BYTES", 64)

    with pytest.raises(ToolError, match="a reply over 64 bytes"):
        McpClient(server.url).list_tools()


def test_a_reply_over_the_size_limit_says_how_to_get_one_under_it(server, monkeypatch):
    monkeypatch.setattr(mcp_client, "MAX_REPLY_BYTES", 1024 * 1024)
    server.canned = (200, {"Content-Type": "application/json"}, b"[" + b" " * (1024 * 1024) + b"]")

    with pytest.raises(ToolError, match=r"a reply over 1 MiB.*fewer results"):
        McpClient(server.url).list_tools()


def test_a_stream_that_ends_without_the_reply_is_a_tool_error(server):
    server.canned = (200, {"Content-Type": "text/event-stream"}, b"event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":77,\"result\":{}}\n\n")

    with pytest.raises(ToolError, match="did not answer initialize"):
        McpClient(server.url, name="acme").list_tools()


def test_a_tool_list_that_is_not_a_list_is_a_tool_error(server):
    server.tools = "all of them"

    with pytest.raises(ToolError, match="did not return a list of tools"):
        McpClient(server.url).list_tools()


def test_a_server_that_is_not_there_is_a_tool_error():
    with pytest.raises(ToolError, match="cannot reach MCP server acme"):
        McpClient("http://127.0.0.1:9/mcp", name="acme").list_tools()


def test_the_proxys_refusal_names_the_allowlist():
    client = McpClient("https://mcp.example.com/mcp", name="acme")

    assert "host allowed list" in client._unreachable(OSError("Tunnel connection failed: 403 Forbidden"))


def test_the_listed_tools_come_back_as_the_server_sent_them(server):
    assert McpClient(server.url).list_tools() == [WEATHER, ECHO]
