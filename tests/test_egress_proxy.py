"""The egress proxy: what it decides, and what it hands squid to decide with.

The proxy answers *may this leave?* for every socket a sandbox opens, which is
the half the tool gateway cannot see (architecture §1.3). Squid enforces it;
the two helpers here decide it, out of a file the supervisor writes. These tests
cover that decision and the file's lifecycle. The parts that need a running
container are in ``test_egress_container.py``.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from semagentic.egress import (  # noqa: E402
    KNOWN_EGRESS_HOSTS,
    effective_allowlist,
    host_allowed,
    host_matches,
)
from semagentic.graph.workflow_settings import WorkflowSettings, normalized_allowlist  # noqa: E402
from semagentic.runtime.errors import EigenError, GraphError  # noqa: E402
from semagentic.proxy import session_acl, session_auth  # noqa: E402
from semagentic.proxy.sessions import SessionFile  # noqa: E402
from semagentic.supervisor.proxy_process import EgressProxy, sessions_path  # noqa: E402


# -- the matcher the managed proxy uses -------------------------------------


def test_a_glob_covers_subdomains_and_not_the_domain_itself():
    """Worth pinning: a domain and its subdomains are two entries, not one."""
    assert host_matches("foo.example.com", "*.example.com")
    assert not host_matches("example.com", "*.example.com")


def test_a_plain_domain_also_covers_its_www_host_and_no_other_subdomain():
    assert host_matches("www.espn.com", "espn.com")
    assert host_matches("espn.com", "espn.com")
    assert not host_matches("site.api.espn.com", "espn.com")
    assert not host_matches("www.www.espn.com", "www.espn.com")


def test_matching_ignores_case_and_surrounding_space():
    assert host_matches("API.Example.COM", "  api.example.com  ")


def test_an_empty_allowlist_allows_everything():
    """The matcher alone. A workflow's policy always carries semagentic's own hosts."""
    assert host_allowed("anywhere.example", [])
    assert host_allowed("anywhere.example", None)


def test_a_non_empty_allowlist_refuses_what_it_does_not_name():
    assert host_allowed("api.anthropic.com", ["api.anthropic.com"])
    assert not host_allowed("evil.example", ["api.anthropic.com"])


# -- a workflow's allowlist --------------------------------------------------


def test_a_workflow_allowlist_is_lowercased_and_blank_entries_dropped():
    """What the editor sends is what a user typed, spacing and capitals and all."""
    assert normalized_allowlist(["API.Example.com ", "", "  ", "*.wikipedia.org"]) == [
        "api.example.com",
        "*.wikipedia.org",
    ]


@pytest.mark.parametrize("typed", [
    "https://mcp.liteapi.travel/api/mcp?apiKey=x",
    "mcp.liteapi.travel/api/mcp",
    "MCP.liteapi.travel:443",
    "http://mcp.liteapi.travel",
])
def test_an_entry_typed_as_a_url_is_cut_back_to_its_host(typed):
    """The proxy matches hosts only, so a path left on an entry would match nothing."""
    assert normalized_allowlist([typed]) == ["mcp.liteapi.travel"]


@pytest.mark.parametrize("typed, problem", [
    ("mcp liteapi.travel", "contains ' '"),
    ("mcp.liteapi..travel", "empty part between dots"),
    ("mcp.liteapi.travel.", "empty part between dots"),
    ("mcp_lite.travel", "contains '_'"),
    ("[ab].example.com", "contains '[' ']'"),
    ("-mcp.example.com", "starts or ends with '-'"),
    ("a" * 64 + ".com", "longer than 63"),
    ("api.ex\u00e4mple.com", "contains"),
])
def test_an_entry_that_is_not_a_host_name_is_refused_with_why(typed, problem):
    with pytest.raises(GraphError, match="is not a host name: it .*" + re.escape(problem)):
        WorkflowSettings.from_data({"egress_allowlist": [typed]}, "workflow.yaml")


@pytest.mark.parametrize("typed", ["*.example.com", "api?.example.com", "localhost", "10.0.0.5", "*"])
def test_wildcards_bare_names_and_addresses_are_host_patterns(typed):
    assert WorkflowSettings.from_data({"egress_allowlist": [typed]}, "workflow.yaml").egress_allowlist == (typed,)


def test_a_workflow_with_no_allowlist_reaches_only_semagentics_own_hosts():
    assert normalized_allowlist(None) == []
    policy = effective_allowlist(normalized_allowlist([]))
    assert policy == list(KNOWN_EGRESS_HOSTS)
    assert host_allowed("api.anthropic.com", policy)
    assert not host_allowed("example.com", policy)


def test_effective_allowlist_keeps_known_hosts_and_adds_user_entries():
    allowed = effective_allowlist(["docs.example.com", "api.openai.com"])

    assert set(KNOWN_EGRESS_HOSTS).issubset(allowed)
    assert allowed.count("api.openai.com") == 1
    assert "docs.example.com" in allowed


def test_the_running_workflows_allowlist_becomes_the_proxy_policy(tmp_path):
    """A workflow declares what its tasks may reach; the proxy is what enforces it."""
    from semagentic.graph.workflow_settings import WorkflowSettings
    from semagentic.supervisor.proxy_process import apply_workflow_allowlist

    proxy = EgressProxy(url="")
    apply_workflow_allowlist(proxy, WorkflowSettings(egress_allowlist=("docs.example.com",)))

    allowed = json.loads(sessions_path().read_text(encoding="utf-8"))["allow"]
    assert "docs.example.com" in allowed
    # The curated hosts are still there, so a workflow naming one site does not
    # cut its own tasks off from the model they run on.
    assert set(KNOWN_EGRESS_HOSTS).issubset(allowed)


def test_an_org_proxy_is_not_given_a_workflows_allowlist(tmp_path):
    """That proxy decides what a node may reach, and semagentic enforces nothing."""
    from semagentic.graph.workflow_settings import WorkflowSettings
    from semagentic.supervisor.proxy_process import apply_workflow_allowlist

    proxy = EgressProxy(url="http://proxy.example:8080")
    apply_workflow_allowlist(proxy, WorkflowSettings(egress_allowlist=("docs.example.com",)))

    assert not sessions_path().exists()


def test_map_navigator_test_uses_the_saved_workflows_hosts_before_any_graph_run(monkeypatch):
    from semagentic.graph.workflow_config import write_workflow
    from semagentic.root.project_file import load_project_file
    from semagentic.supervisor.session import Session
    from semagentic.supervisor.workspace import graph_file
    from test_agent_workspace import CapturingBackend, StubGateway

    project = load_project_file(Path(__file__).parents[1] / "playbook/map_nav.yaml")
    write_workflow(project.graph, graph_file())
    proxy = EgressProxy(url="")
    monkeypatch.setattr(proxy, "network_for", lambda _: None)
    proxy.set_allowlist(effective_allowlist(["other.example"]))
    proxy.register_session("other", "token")
    reader = SessionFile(sessions_path())
    session = Session(CapturingBackend(), gateway=StubGateway(), graph_path=str(graph_file()), proxy=proxy)
    session.start_node("navigator", {}, 1, approver=None, test=True)
    sid = session.session_id
    try:
        assert reader.allows(sid, "mcp.mapbox.com")
        assert reader.allows(sid, "api.openai.com")
        assert not reader.allows(sid, "api.mapbox.com")
        assert not reader.allows(sid, "other.example")
        assert reader.allows("other", "other.example")
        assert not reader.allows("other", "mcp.mapbox.com")
        proxy.set_allowlist(effective_allowlist())
        assert reader.allows(sid, "mcp.mapbox.com")
    finally:
        session.teardown(2)
    assert not reader.allows(sid, "mcp.mapbox.com")


def test_gateway_and_sandbox_reach_a_managed_proxy_at_their_own_addresses():
    proxy = EgressProxy(url="")

    assert proxy.proxy_url("sid", "token") == "http://sid:token@semagentic-proxy:3128"
    assert proxy.gateway_proxy_url("sid", "token") == f"http://sid:token@127.0.0.1:{proxy.host_port}"


def test_each_project_has_its_own_proxy_names_and_host_port(monkeypatch, tmp_path):
    """Two projects on one machine each run a proxy, and neither may touch the other's."""
    from semagentic import home as home_mod
    from semagentic.root.project import init_project

    first = EgressProxy(url="")
    monkeypatch.setattr(home_mod, "_project", init_project(tmp_path / "other"))
    second = EgressProxy(url="")

    assert first.container_name != second.container_name
    assert first.uplink_network != second.uplink_network
    assert first.host_port != second.host_port
    # Kept for the life of the object, so sessions registered earlier still
    # name the port a restarted proxy comes back on.
    assert first.host_port == first.host_port


def test_reconcile_selects_this_projects_networks_only(monkeypatch):
    proxy = EgressProxy(url="")
    calls = []

    def docker(args, check=True):
        calls.append(args)

        class Done:
            returncode = 0
            stdout = ""
            stderr = ""

        return Done()

    monkeypatch.setattr(proxy, "_docker", docker)
    proxy.reconcile()

    assert calls[0][:4] == ["network", "ls", "--filter", f"label=semagentic.instance={proxy.instance}"]


def test_proxy_urls_escape_session_ids_used_for_relay_channels():
    proxy = EgressProxy(url="")

    assert proxy.gateway_proxy_url("relay/telegram", "tok") == (
        f"http://relay%2Ftelegram:tok@127.0.0.1:{proxy.host_port}"
    )


def test_a_loopback_gateway_is_configured_by_dockers_name_for_this_machine(monkeypatch):
    """Loopback inside squid's container is squid's container."""
    proxy = EgressProxy(url="")
    rendered = []
    for step in ("reconcile", "_network", "_run_container", "_await_ready"):
        monkeypatch.setattr(proxy, step, lambda *args, **kwargs: None)
    monkeypatch.setattr(proxy, "_render", lambda host, port: rendered.append((host, port)))

    proxy.start("127.0.0.1", 4242)

    assert rendered == [("host.docker.internal", 4242)]


def test_an_unreachable_gateway_stops_the_proxy_starting(monkeypatch):
    proxy = EgressProxy(url="")

    class Refused:
        returncode = 1
        stdout = ""
        stderr = ""

    monkeypatch.setattr(proxy, "_docker", lambda args, check=True: Refused())
    proxy._endpoint = ("host.docker.internal", 4242)

    with pytest.raises(EigenError) as caught:
        proxy.require_gateway_reachable()
    assert caught.value.code == "supervisor.proxy_process.gateway_unreachable"


@pytest.mark.parametrize("running", [True, False])
def test_proxy_readiness_retries_only_while_the_container_is_running(monkeypatch, running):
    proxy = EgressProxy(url="")
    probes = iter([subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0)])
    pauses = []

    def docker(args, check=True):
        if args[0] == "ps":
            return subprocess.CompletedProcess(args, 0, stdout=proxy.container_name if running else "")
        assert args[:2] == ["exec", proxy.container_name]
        return next(probes)

    monkeypatch.setattr(proxy, "_docker", docker)
    monkeypatch.setattr("semagentic.supervisor.proxy_process.time.sleep", pauses.append)

    if running:
        proxy._await_ready()
        assert pauses == [0.5]
    else:
        with pytest.raises(EigenError) as caught:
            proxy._await_ready()
        assert caught.value.code == "supervisor.proxy_process.egress_proxy_did_not"
        assert pauses == []


def test_the_managed_proxy_does_not_require_raw_socket_access():
    """The proxy runs with dropped capabilities, including the ones ICMP needs."""
    template = Path(__file__).resolve().parent.parent / "semagentic" / "proxy" / "squid.conf.in"

    assert "pinger_enable off" in template.read_text(encoding="utf-8")


def test_an_org_proxy_has_one_address_for_gateway_and_sandbox():
    proxy = EgressProxy(url="http://proxy.example:8080")

    assert proxy.proxy_url("sid", "token") == "http://proxy.example:8080"
    assert proxy.gateway_proxy_url("sid", "token") == "http://proxy.example:8080"


def test_a_configured_provider_host_is_added_but_loopback_is_not(tmp_path):
    proxy = EgressProxy(url="")
    proxy.set_allowlist(["api.openai.com"])
    proxy.allow_provider_url("https://models.example.com/v1")
    proxy.allow_provider_url("http://localhost:8000/v1")
    proxy.allow_provider_url("http://127.0.0.1:8000/v1")
    proxy.allow_provider_url("http://[::1]:8000/v1")

    allowed = json.loads(sessions_path().read_text(encoding="utf-8"))["allow"]
    assert allowed == ["api.openai.com", "models.example.com"]


# -- the file squid's helpers read ------------------------------------------


@pytest.fixture
def sessions(tmp_path):
    path = tmp_path / "sessions.json"

    def write(obj):
        tmp = path.with_suffix(".json.tmp")
        io.open(tmp, "w", encoding="utf-8", newline="\n").write(json.dumps(obj))
        os.replace(tmp, path)  # atomic, as the supervisor writes it

    write({
        "allow": ["api.example.com", "*.wikipedia.org"],
        "sessions": {"sid": {"token": "tok", "node": "researcher"}},
    })
    return SessionFile(str(path)), write


def test_a_live_session_presenting_its_own_token_authenticates(sessions):
    reader, _ = sessions
    assert session_auth.answer("sid tok", reader) == "OK"


def test_a_wrong_token_and_an_unknown_session_are_refused_alike(sessions):
    reader, _ = sessions
    assert session_auth.answer("sid wrong", reader) == "ERR"
    assert session_auth.answer("other tok", reader) == "ERR"


def test_a_malformed_helper_line_is_refused_rather_than_crashing(sessions):
    """A helper that dies takes the proxy's ability to answer with it."""
    reader, _ = sessions
    assert session_auth.answer("sid", reader) == "ERR"
    assert session_acl.answer("", reader) == "ERR"


def test_the_acl_answers_from_the_registered_allowlist(sessions):
    reader, _ = sessions
    assert session_acl.answer("sid api.example.com", reader) == "OK"
    assert session_acl.answer("sid en.wikipedia.org", reader) == "OK"
    assert session_acl.answer("sid evil.example", reader) == "ERR"


def test_a_session_allowlist_overrides_the_install_allowlist(sessions):
    reader, write = sessions
    write({
        "allow": ["api.example.com"],
        "sessions": {"relay/telegram": {"token": "tok", "allow": ["api.telegram.org"]}},
    })

    assert session_acl.answer("relay/telegram api.telegram.org", reader) == "OK"
    assert session_acl.answer("relay/telegram api.example.com", reader) == "ERR"


def test_the_discord_channel_reaches_discords_hosts_and_no_others(sessions):
    from semagentic.relay.spec import default_channel_spec

    reader, write = sessions
    write({
        "allow": ["api.example.com"],
        "sessions": {"relay/discord": {"token": "tok", "allow": list(default_channel_spec("discord").provider_hosts)}},
    })

    for host in ("discord.com", "gateway.discord.gg", "gateway-us-east1-b.discord.gg"):
        assert session_acl.answer(f"relay/discord {host}", reader) == "OK"
    for host in ("api.telegram.org", "api.example.com", "discord.gg.evil.example", "cdn.discordapp.com"):
        assert session_acl.answer(f"relay/discord {host}", reader) == "ERR"


def test_the_slack_channel_reaches_slacks_hosts_and_no_others(sessions):
    from semagentic.relay.spec import default_channel_spec

    reader, write = sessions
    write({
        "allow": ["api.example.com"],
        "sessions": {"relay/slack": {"token": "tok", "allow": list(default_channel_spec("slack").provider_hosts)}},
    })

    for host in ("slack.com", "wss-primary.slack.com", "files.slack.com"):
        assert session_acl.answer(f"relay/slack {host}", reader) == "OK"
    for host in ("discord.com", "api.example.com", "slack.com.evil.example", "slack-edge.com"):
        assert session_acl.answer(f"relay/slack {host}", reader) == "ERR"


def test_a_proxy_session_can_name_a_channel_and_own_allowlist(tmp_path):
    proxy = EgressProxy(url="")

    proxy.register_session(
        "relay/telegram",
        "tok",
        channel="telegram",
        allowlist=["api.telegram.org"],
    )

    session = json.loads(sessions_path().read_text(encoding="utf-8"))["sessions"]["relay/telegram"]
    assert session == {
        "token": "tok",
        "channel": "telegram",
        "allow": ["api.telegram.org"],
    }


def test_a_session_not_in_the_file_may_reach_nothing(sessions):
    """Ended or never registered are the same answer: nothing leaves for it."""
    reader, _ = sessions
    assert session_acl.answer("ghost api.example.com", reader) == "ERR"


def test_squids_url_encoding_is_decoded(sessions):
    reader, _ = sessions
    assert session_acl.answer("sid api%2Eexample%2Ecom", reader) == "OK"


def test_revocation_takes_effect_without_restarting_squid(sessions):
    """The property the whole arrangement rests on.

    A node run registers and revokes, and a graph run does that per node. If the
    helpers did not notice the file changing, every one of those would need a
    `squid -k reconfigure` in the middle of scheduling.
    """
    reader, write = sessions
    assert session_acl.answer("sid api.example.com", reader) == "OK"

    write({"allow": ["api.example.com", "*.wikipedia.org"], "sessions": {}})

    assert session_acl.answer("sid api.example.com", reader) == "ERR"
    assert session_auth.answer("sid tok", reader) == "ERR"


def test_an_empty_registered_allowlist_may_reach_anything(sessions):
    """A session registered with an empty list of its own is not confined by it."""
    reader, write = sessions
    write({"allow": [], "sessions": {"sid": {"token": "tok"}}})
    assert session_acl.answer("sid anywhere.example", reader) == "OK"


def test_a_missing_file_refuses_everything(tmp_path):
    """Before the supervisor has written one, no session exists to let out."""
    reader = SessionFile(str(tmp_path / "absent.json"))
    assert session_auth.answer("sid tok", reader) == "ERR"
    assert session_acl.answer("sid api.example.com", reader) == "ERR"


def test_an_unreadable_file_leaves_the_last_good_answer_standing(sessions):
    """Answering from a copy one moment old beats refusing every live session."""
    reader, _ = sessions
    assert session_acl.answer("sid api.example.com", reader) == "OK"

    path = Path(reader.path)
    io.open(path, "w", encoding="utf-8", newline="\n").write("{not json")

    assert session_acl.answer("sid api.example.com", reader) == "OK"
