"""Offline tests for the WebFetch tool helpers and validation."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.runtime.errors import ToolError  # noqa: E402
from semagentic.gateway.html_text import html_to_text, looks_like_html  # noqa: E402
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


def test_an_html_page_is_reduced_to_its_text():
    page = (
        "<!doctype html><html><head><title> Bears 27-7 Eagles </title>"
        "<style>.x{color:red}</style><script>var tracking = 1;</script></head>"
        "<body><nav><ul><li><a href='/nfl'><span>NFL</span></a></li></ul></nav>"
        "<svg><title>logo</title></svg>"
        "<h1>Game recap</h1><p>Keenum   passed for\n two touchdowns.</p>"
        "<table><tr><th>C/ATT</th><th>YDS</th></tr><tr><td>24/34</td><td>247</td></tr></table>"
        "</body></html>"
    )
    assert html_to_text(page) == (
        "Title: Bears 27-7 Eagles\n\n"
        "- NFL\n\n"
        "# Game recap\n\n"
        "Keenum passed for two touchdowns.\n\n"
        "C/ATT | YDS\n\n"
        "24/34 | 247"
    )


def test_only_an_html_response_is_converted():
    assert looks_like_html("text/html; charset=utf-8", "")
    assert looks_like_html("", "  <!DOCTYPE html><html>")
    assert not looks_like_html("application/json", "<html>")
    assert not looks_like_html("text/plain", "<!doctype html>")


def test_webfetch_returns_a_page_as_text(monkeypatch):
    import io

    import semagentic.gateway.web as web_mod

    class Response(io.BytesIO):
        status = 200
        headers = {"Content-Type": "text/html; charset=utf-8"}

    monkeypatch.setattr(
        web_mod, "egress_urlopen",
        lambda req, timeout: Response(b"<html><body><script>x()</script><p>Final: 27-7</p></body></html>"),
    )
    out = WebFetchTool().call({"url": "https://example.com/recap"})

    assert out == (
        "URL: https://example.com/recap\nStatus: 200\n"
        "Content-Type: text/html; charset=utf-8 (converted to text)\n\nFinal: 27-7"
    )


if __name__ == "__main__":
    test_rejects_non_http_scheme()
    test_truncate_respects_utf8_boundaries()
    test_truncate_passthrough_when_within_budget()
    print("all tests passed")
