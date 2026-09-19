"""Offline tests for the WebFetch tool helpers and validation."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.errors import ToolError  # noqa: E402
from semagentic.gateway.web import WebFetchTool, truncate_for_bytes  # noqa: E402


def test_rejects_non_http_scheme():
    tool = WebFetchTool()
    try:
        tool.call({"url": "file:///etc/passwd"})
    except ToolError as e:
        assert "http or https" in str(e)
    else:
        raise AssertionError("expected ToolError for non-http scheme")


def test_a_url_with_a_character_it_cannot_send_is_a_tool_error():
    """The failure that ended a conversation: a model abbreviating a long URL.

    urllib puts the request line on the socket as ASCII and raises
    UnicodeEncodeError from inside http.client — not one of the two errors it
    documents, so it used to escape this tool and reach the gateway's
    unknown-exception boundary, which tore the session down. A bad argument has
    to come back as something the model can read and correct.
    """
    url = (
        "https://example.com/proxy_temp_file/x"
        "?OSSAccessKeyId=LTAI5t…QVZr&Signature=x73z7Z…c%3D"
    )
    try:
        WebFetchTool().call({"url": url})
    except ToolError as e:
        assert e.recoverable, "a bad argument must not end the session"
        assert "…" in str(e), "say which character, or the model cannot fix it"
    else:
        raise AssertionError("expected ToolError for a url that cannot be sent")


def test_truncate_respects_utf8_boundaries():
    text = "héllo world"
    out = truncate_for_bytes(text, 2)
    assert out.startswith("h")
    assert "[truncated" in out


def test_truncate_passthrough_when_within_budget():
    text = "small payload"
    assert truncate_for_bytes(text, 1024) == text


if __name__ == "__main__":
    test_rejects_non_http_scheme()
    test_truncate_respects_utf8_boundaries()
    test_truncate_passthrough_when_within_budget()
    print("all tests passed")
