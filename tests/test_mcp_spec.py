"""What an MCP server's configuration may say, and what its tools are called."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from semagentic.mcp.spec import (  # noqa: E402
    McpServerSpec,
    normalize_tools,
    split_tool_name,
    tool_name,
    tools_hash,
)
from semagentic.runtime.errors import EigenError  # noqa: E402


def _spec(**fields) -> McpServerSpec:
    return McpServerSpec.from_dict({"name": "acme", "url": "https://mcp.acme.com/mcp", **fields})


def test_a_server_is_a_name_a_url_and_optionally_a_secret():
    spec = _spec(secret="ACME_API_KEY", header="X-Api-Key")

    assert spec.host == "mcp.acme.com"
    assert McpServerSpec.from_dict(spec.to_dict()) == spec


@pytest.mark.parametrize("name", ["Acme", "ac_me", "-acme", "a" * 25, "", None, "ac me"])
def test_a_server_name_has_no_underscore_and_no_capital(name):
    """No underscore, so the first ``__`` in a tool's name always ends the server's."""
    with pytest.raises(EigenError) as raised:
        McpServerSpec.from_dict({"name": name, "url": "https://mcp.acme.com/mcp"})
    assert raised.value.code == "mcp.spec.not_mcp_server_name"


@pytest.mark.parametrize(
    "url, code",
    [
        ("", "mcp.spec.mcp_server_needs_url"),
        ("ftp://mcp.acme.com/mcp", "mcp.spec.mcp_server_url_must_2"),
        ("https://user:pw@mcp.acme.com/mcp", "mcp.spec.mcp_server_url_may"),
        ("https://mcp.acme.com/mcp#frag", "mcp.spec.mcp_server_url_may_2"),
        ("http://mcp.acme.com/mcp", "mcp.spec.mcp_server_url_must_3"),
        ("https://mcp.acmé.com/mcp", "mcp.spec.mcp_server_url_must"),
    ],
)
def test_a_url_that_is_not_a_plain_https_address_is_refused(url, code):
    with pytest.raises(EigenError) as raised:
        _spec(url=url)
    assert raised.value.code == code


def test_plain_http_is_allowed_for_a_server_on_this_machine():
    assert _spec(url="http://localhost:8931/mcp").host == "localhost"
    assert _spec(url="http://127.0.0.1:8931/mcp", secret="ACME_API_KEY").secret == "ACME_API_KEY"


@pytest.mark.parametrize("header", ["Host", "content-length", "Mcp-Session-Id", "X Api Key", "Proxy-Authorization"])
def test_the_secrets_header_may_not_be_one_the_client_sets(header):
    with pytest.raises(EigenError) as raised:
        _spec(secret="ACME_API_KEY", header=header)
    assert raised.value.code == "mcp.spec.mcp_server_cannot_used"


def test_a_secret_may_be_sent_in_a_query_parameter_instead_of_a_header():
    spec = _spec(secret="ACME_API_KEY", query="apiKey")

    assert spec.to_dict()["query"] == "apiKey"
    assert McpServerSpec.from_dict(spec.to_dict()) == spec


def test_a_server_with_no_query_parameter_is_described_by_four_keys():
    """An approval records the dictionary, so one made without a query parameter stays valid."""
    assert set(_spec(secret="ACME_API_KEY").to_dict()) == {"name", "url", "secret", "header"}


@pytest.mark.parametrize(
    "fields, code",
    [
        ({"query": "apiKey"}, "mcp.spec.mcp_server_query_parameter"),
        ({"secret": "ACME_API_KEY", "query": "apiKey", "header": "X-Api-Key"}, "mcp.spec.mcp_server_send_secret"),
        ({"secret": "ACME_API_KEY", "query": "api key"}, "mcp.spec.mcp_server_cannot_used_2"),
        ({"secret": "ACME_API_KEY", "query": "apiKey", "url": "https://mcp.acme.com/mcp?apiKey=abc"},
         "mcp.spec.mcp_server_take_out"),
    ],
)
def test_a_query_parameter_is_refused_where_it_could_not_carry_the_secret(fields, code):
    with pytest.raises(EigenError) as raised:
        _spec(**fields)
    assert raised.value.code == code


def test_a_header_with_no_secret_is_refused():
    with pytest.raises(EigenError) as raised:
        _spec(header="X-Api-Key")
    assert raised.value.code == "mcp.spec.mcp_server_header_needs"


def test_a_key_the_spec_does_not_take_is_refused():
    with pytest.raises(EigenError) as raised:
        _spec(tools=[])
    assert raised.value.code == "mcp.spec.mcp_server_does_not"


def test_a_tools_name_carries_its_server_and_splits_back():
    assert tool_name("acme", "get_weather") == "mcp__acme__get_weather"
    assert split_tool_name("mcp__acme__get__weather") == ("acme", "get__weather")
    assert split_tool_name("WebSearch") is None
    assert split_tool_name("mcp__acme") is None
    assert split_tool_name(7) is None


def test_a_tool_list_is_kept_as_name_description_and_schema_sorted_by_name():
    kept, skipped = normalize_tools("acme", [
        {"name": "zeta", "description": "last", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
        {"name": "alpha", "title": "First"},
    ])

    assert skipped == []
    assert kept == [
        {"name": "alpha", "description": "", "input_schema": {"type": "object", "properties": {}}},
        {"name": "zeta", "description": "last", "input_schema": {"type": "object"}},
    ]


def test_a_tool_no_model_could_be_offered_is_left_out_with_a_reason():
    kept, skipped = normalize_tools("acme", [
        {"name": "ok"},
        {"name": "has.dot"},
        {"name": "x" * 60},
        {"name": "wordy", "description": "d" * 5000},
    ])

    assert [tool["name"] for tool in kept] == ["ok"]
    assert [item["name"] for item in skipped] == ["has.dot", "x" * 60, "wordy"]


@pytest.mark.parametrize("listed", ["tools", [{"description": "nameless"}], [{"name": "a"}, {"name": "a"}], [7]])
def test_a_tool_list_that_is_not_one_is_refused(listed):
    with pytest.raises(EigenError):
        normalize_tools("acme", listed)


def test_the_fingerprint_covers_every_name_description_and_schema():
    tools, _ = normalize_tools("acme", [{"name": "a", "description": "one"}, {"name": "b"}])
    reordered = list(reversed(tools))
    reworded, _ = normalize_tools("acme", [{"name": "a", "description": "one."}, {"name": "b"}])
    reshaped, _ = normalize_tools("acme", [{"name": "a", "description": "one", "inputSchema": {"type": "object", "required": ["x"]}}, {"name": "b"}])

    assert tools_hash(tools) == tools_hash(reordered)
    assert len({tools_hash(tools), tools_hash(reworded), tools_hash(reshaped), tools_hash(tools[:1])}) == 4
