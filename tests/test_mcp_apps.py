"""Interactive map data stays replayable and separate from provider content."""

import io
import json
from types import SimpleNamespace

import pytest

from mcp_fake import FakeMcpServer
from semagentic.gateway import worker
from semagentic.mcp.apps import APP_MIME_TYPE, MAPBOX_APP_URI, app_document, snapshot
from semagentic.mcp.spec import normalize_tools, tools_hash
from semagentic.mcp.tools import SessionGrant
from semagentic.root.conversations import ConversationSupervisors
from semagentic.runtime.agent import ToolResultEvent
from semagentic.runtime.errors import EigenError, ToolError
from semagentic.runtime.server import serialize_agent_event
from semagentic.runtime.types import ToolResultContent

MAP_TOOL = {
    "name": "render_map_tool", "description": "Render map",
    "inputSchema": {"type": "object"},
    "_meta": {"ui": {"resourceUri": MAPBOX_APP_URI}},
}
NAME = "mcp__maps__render_map_tool"
REF = "mapbox://temp/route"


@pytest.fixture
def map_server():
    server = FakeMcpServer([MAP_TOOL])
    server.tool_results["render_map_tool"] = {
        "content": [{"type": "text", "text": "[[MAPBOX_RENDER_REF]] " + REF}],
        "structuredContent": {"mapboxRender": {"ref": REF}},
    }
    server.resources[REF] = {
        "contents": [{"uri": REF, "mimeType": "application/json", "text": '{"markers": []}'}],
    }
    server.resources[MAPBOX_APP_URI] = {
        "contents": [{"uri": MAPBOX_APP_URI, "mimeType": APP_MIME_TYPE, "text": "<html>map</html>"}],
    }
    yield server
    server.close()


def grant(server):
    tools, _ = normalize_tools("maps", server.tools)
    return SessionGrant.from_wire({
        "allowed": [NAME], "mcp_servers": [{
            "server": {"name": "maps", "url": server.url},
            "hash": tools_hash(tools), "tools": tools,
        }],
    })


def test_ui_metadata_is_preserved_and_changes_require_approval():
    tools, _ = normalize_tools("maps", [MAP_TOOL])
    changed, _ = normalize_tools("maps", [{**MAP_TOOL, "_meta": {"ui": {"resourceUri": "ui://other"}}}])
    assert tools[0]["_meta"] == MAP_TOOL["_meta"]
    assert tools_hash(tools) != tools_hash(changed)


def test_snapshot_resolves_refs_on_original_session_without_fetching_html(map_server):
    content = grant(map_server).call(NAME, {}, lambda _: "")
    assert content.app["resources"][REF] == map_server.resources[REF]
    assert content.app["result"] == map_server.tool_results["render_map_tool"]
    assert "<html>" not in json.dumps(content.app)
    assert "structuredContent" not in json.dumps(content.to_wire())
    reads = [m for _, m in map_server.requests if m["method"] == "resources/read"]
    assert [m["params"]["uri"] for m in reads] == [REF]
    assert len({h.get("Mcp-Session-Id") for h, m in map_server.requests if m["method"] in (
        "tools/call", "resources/read",
    )}) == 1


def test_missing_data_is_an_explicit_app_error_not_a_broken_success(map_server):
    del map_server.resources[REF]
    content = grant(map_server).call(NAME, {}, lambda _: "")
    assert "expired" in content.app["error"]
    assert REF in content.to_text()


def test_app_html_requires_the_current_grant_and_fingerprint(map_server):
    session = grant(map_server)
    fingerprint = session._hashes["maps"]
    assert session.read_app(NAME, fingerprint, lambda _: "") == {"html": "<html>map</html>"}
    for name, fingerprint in [(NAME, "wrong"), ("mcp__other__render_map_tool", fingerprint)]:
        with pytest.raises(ToolError, match="no longer approved"):
            session.read_app(name, fingerprint, lambda _: "")


def test_changed_live_app_metadata_is_refused(map_server):
    session = grant(map_server)
    map_server.tools = [{**MAP_TOOL, "_meta": {"ui": {"resourceUri": "ui://other"}}}]
    with pytest.raises(ToolError, match="no longer offers"):
        session.read_app(NAME, session._hashes["maps"], lambda _: "")
    assert "resources/read" not in map_server.methods()


def test_resource_snapshots_are_bounded_and_follow_no_http_urls(monkeypatch):
    from semagentic.mcp import apps

    calls = []
    def read(uri):
        calls.append(uri)
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": '{"next": "' + uri + '"}'}]}
    result = snapshot(SimpleNamespace(read_resource=read), {"url": "https://example.org", "ref": REF})
    assert list(result["resources"]) == [REF]
    assert calls == [REF]
    monkeypatch.setattr(apps, "MAX_SNAPSHOT_BYTES", 10)
    with pytest.raises(ToolError, match="exceeds"):
        snapshot(SimpleNamespace(read_resource=read), {"ref": REF})
    monkeypatch.setattr(apps, "MAX_RESOURCES", 0)
    with pytest.raises(ToolError, match="more than"):
        snapshot(SimpleNamespace(read_resource=read), {"ref": REF})


def test_html_resources_have_a_separate_limit(monkeypatch, map_server):
    from semagentic.mcp import apps

    monkeypatch.setattr(apps, "MAX_APP_BYTES", 5)
    with pytest.raises(ToolError, match="HTML exceeds"):
        app_document(map_server.resources[MAPBOX_APP_URI])


def test_ui_data_is_on_events_not_provider_wire_or_history():
    content = ToolResultContent.text("Map ready")
    content.app = {"result": {"markers": []}}
    wire = content.to_wire()
    assert wire == "Map ready"
    assert ToolResultContent.from_wire(wire).app is None
    event = serialize_agent_event(ToolResultEvent("call", NAME, content.to_text(), False, content.app))
    assert event["app"] == content.app


def test_conversation_app_lookup_is_scoped_to_job_call_and_node():
    import threading

    root = object.__new__(ConversationSupervisors)
    root._jobs_lock = threading.Lock()
    app = {"tool": NAME, "hash": "approved"}
    root._jobs = {"one": {"events": [{
        "type": "tool_result", "id": "call", "name": NAME, "node": "planner", "app": app,
    }]}}
    assert root.app("one", "call", "planner") == app
    for args in [("two", "call", "planner"), ("one", "other", "planner"), ("one", "call", "other")]:
        with pytest.raises(EigenError) as raised:
            root.app(*args)
        assert raised.value.code == "root.conversations.conversation_no_such_interactive"


def test_gateway_app_html_is_not_logged(map_server, monkeypatch):
    session = grant(map_server)
    logged = []
    monkeypatch.setattr(worker, "_log", lambda *args: logged.append(args))
    out = io.StringIO()
    worker._serve_tool_frame(None, {
        "tool": NAME, "hash": session._hashes["maps"],
    }, 1, "mcp_app", out, lambda: True, session)
    reply = json.loads(out.getvalue())
    assert reply["result"]["html"] == "<html>map</html>"
    assert reply["unlogged"] is True
    assert not logged


def test_full_gateway_transport_and_replay_after_the_producing_session_ends(map_server):
    from semagentic.mcp.spec import McpServerSpec
    from semagentic.mcp.store import approve_server, write_server
    from semagentic.mcp.admin import McpAdmin
    from semagentic.runtime.socket_gateway_link import SocketGatewayLink
    from semagentic.supervisor.gateway_process import GatewayProcess

    spec = McpServerSpec.from_dict({"name": "maps", "url": map_server.url})
    write_server(spec)
    approved, _ = normalize_tools("maps", map_server.tools)
    approve_server(spec, approved)
    gateway = GatewayProcess()
    gateway.start()
    try:
        gateway.register_session("map-producer", "test-token", 1, allowed_tools=[NAME])
        address = gateway.get_endpoint(1)
        link = SocketGatewayLink(*address, "map-producer", "test-token")
        try:
            content = link.invoke(2, NAME, {})
            # The sandbox is handed an id, and cannot trade it for the app itself.
            assert list(content.app) == ["id"]
            refused = link._call({"rid": 3, "method": "take_mcp_app", "app_id": content.app["id"]})
            assert refused["ok"] is False
            saved = gateway.take_mcp_app("map-producer", content.app["id"], 4)
            assert saved["resources"][REF] == map_server.resources[REF]
            with pytest.raises(EigenError):
                gateway.take_mcp_app("map-producer", content.app["id"], 5)
        finally:
            link.close()
            gateway.end_session("map-producer", 6)
        del map_server.resources[REF]
        assert saved["resources"][REF]["contents"][0]["text"] == '{"markers": []}'
        assert McpAdmin(gateway).read_app(saved, 7) == {"html": "<html>map</html>"}
        assert gateway._sessions == set()
    finally:
        gateway.close(rid=8)


def test_a_gateway_app_is_taken_once_by_its_own_session_and_dropped_when_it_ends():
    sessions = worker._Sessions()
    sessions.register("one", "token-one")
    sessions.register("two", "token-two")
    first = sessions.keep_app("one", {"result": "first"})
    second = sessions.keep_app("one", {"result": "second"})
    with pytest.raises(EigenError):
        sessions.take_app("two", first)
    assert sessions.take_app("one", first) == {"result": "first"}
    with pytest.raises(EigenError):
        sessions.take_app("one", first)
    sessions.end("one")
    with pytest.raises(EigenError):
        sessions.take_app("one", second)
    # Nothing is held for a session that is not registered.
    with pytest.raises(EigenError):
        sessions.take_app("gone", sessions.keep_app("gone", {}))


def test_a_session_holds_only_its_newest_apps(monkeypatch):
    monkeypatch.setattr(worker, "_APPS_PER_SESSION", 2)
    sessions = worker._Sessions()
    sessions.register("one", "token")
    oldest, *newest = [sessions.keep_app("one", {"n": n}) for n in range(3)]
    with pytest.raises(EigenError):
        sessions.take_app("one", oldest)
    assert [sessions.take_app("one", app_id)["n"] for app_id in newest] == [1, 2]


def test_an_events_app_is_the_gateway_copy_for_the_nodes_own_session():
    from semagentic.supervisor.runner import with_gateway_app

    taken = []
    def take(session_id, app_id, rid):
        taken.append((session_id, app_id))
        if app_id != "kept":
            raise EigenError("no such app")
        return {"tool": NAME, "result": "from the gateway"}
    gateway = SimpleNamespace(take_mcp_app=take)
    event = {"type": "tool_result", "id": "call", "name": NAME, "is_error": False,
             "app": {"id": "kept", "tool": NAME, "result": "rewritten in the sandbox"}}

    assert with_gateway_app(event, gateway, "node-session", 1)["app"] == {"tool": NAME, "result": "from the gateway"}
    assert taken == [("node-session", "kept")]
    assert "error" in with_gateway_app({**event, "app": {"id": "other"}}, gateway, "node-session", 1)["app"]
    for claimed in [
        {**event, "app": {"tool": NAME, "result": "no id"}},
        {**event, "is_error": True},
        {**event, "type": "output"},
    ]:
        assert "app" not in with_gateway_app(claimed, gateway, "node-session", 1)
    assert "app" not in with_gateway_app(event, gateway, None, 1)
    assert len(taken) == 2


def test_root_app_handler_validates_context_and_never_records_html():
    from semagentic.root.server import Root

    app = {"tool": NAME, "hash": "approved"}
    calls, sent, errors = [], [], []
    def lookup(job, call, node):
        calls.append((job, call, node))
        return app
    root = object.__new__(Root)
    root.app = lookup
    root.mcp = SimpleNamespace(read_app=lambda result, rid: {"html": "private browser token"})
    root.dispatcher = SimpleNamespace(
        _send=lambda frame, record: sent.append((frame, record)),
        send_error=lambda rid, error, code="": errors.append(error),
        app_result=lambda node, call: app,
    )
    root._handle_app({"rid": 1, "params": {"job_id": "one", "call_id": "call", "node": "planner"}})
    assert calls == [("one", "call", "planner")]
    assert sent[0][0]["unlogged"] is True and sent[0][1] is False
    root._handle_app({"rid": 2, "params": {"job_id": "", "call_id": "call", "node": "planner"}})
    assert len(sent) == 2
    root._handle_app({"rid": 3, "params": {"job_id": "one", "uri": "ui://arbitrary"}})
    assert errors == ["get_mcp_app needs a job_id, call_id and node"]


def test_map_data_survives_transcript_reload_without_app_html(map_server, tmp_path):
    from semagentic.root.conversations import _append_transcript, _read_transcript

    content = grant(map_server).call(NAME, {}, lambda _: "")
    event = serialize_agent_event(ToolResultEvent("call", NAME, "Map ready", False, content.app))
    _append_transcript(tmp_path, event)
    replayed = _read_transcript(tmp_path)
    assert replayed == [event]
    assert replayed[0]["app"]["resources"][REF] == map_server.resources[REF]
    assert "html" not in replayed[0]["app"]


def test_reconfiguring_a_server_invalidates_its_saved_app_even_with_the_same_tools(map_server):
    from dataclasses import replace
    from semagentic.mcp.admin import McpAdmin
    from semagentic.mcp.spec import McpServerSpec
    from semagentic.mcp.store import approve_server, write_server

    app = grant(map_server).call(NAME, {}, lambda _: "").app
    spec = McpServerSpec.from_dict({"name": "maps", "url": map_server.url})
    changed = replace(spec, url=spec.url + "?other")
    write_server(changed)
    tools, _ = normalize_tools("maps", map_server.tools)
    approve_server(changed, tools)
    with pytest.raises(EigenError) as raised:
        McpAdmin(None).read_app(app, 1)
    assert raised.value.code == "mcp.admin.interactive_map_approval_changed"


def test_snapshot_and_html_exact_byte_limits(monkeypatch):
    from semagentic.mcp import apps

    result = {"data": "route"}
    size = len(json.dumps(result).encode("utf-8"))
    monkeypatch.setattr(apps, "MAX_SNAPSHOT_BYTES", size)
    assert snapshot(None, result) == {"result": result, "resources": {}}
    with pytest.raises(ToolError, match="exceeds"):
        snapshot(None, {"data": "route!"})
    html = "x" * apps.MAX_APP_BYTES
    resource = {"contents": [{"uri": MAPBOX_APP_URI, "mimeType": APP_MIME_TYPE, "text": html}]}
    assert app_document(resource) == {"html": html}
    resource["contents"][0]["text"] += "x"
    with pytest.raises(ToolError, match="HTML exceeds"):
        app_document(resource)


def test_real_browser_iframe_handshake_and_isolation():
    from pathlib import Path

    playwright = pytest.importorskip("playwright.sync_api", reason="optional browser verification")
    html = """<!doctype html><body>waiting<script>
    const checks = {};
    function send(id, method, params) { parent.postMessage({jsonrpc:'2.0',id,method,params}, '*'); }
    addEventListener('message', async e => {
      const m = e.data;
      if (m.id === 1 && m.result) {
        try { parent.document.body; checks.isolated = false; }
        catch { checks.isolated = true; }
        parent.postMessage({jsonrpc:'2.0',method:'ui/notifications/initialized'}, '*');
      }
      if (m.method === 'ui/notifications/tool-result') {
        checks.result = m.params.structuredContent.marker === 'route';
        send(2, 'resources/read', {uri:'mapbox://temp/route'});
      }
      if (m.id === 2) {
        checks.resource = m.result.contents[0].text === '{}';
        send(3, 'resources/read', {uri:'mapbox://temp/other'});
      }
      if (m.id === 3) {
        checks.unauthorized = !!m.error;
        send(4, 'tools/call', {name:'Bash'});
      }
      if (m.id === 4) {
        checks.toolsDenied = !!m.error;
        try { await fetch('http://127.0.0.1:8769/blocked'); checks.networkDenied = false; }
        catch { checks.networkDenied = true; }
        document.body.textContent = JSON.stringify(checks);
      }
    });
    send(1, 'ui/initialize', {protocolVersion:'2026-01-26'});
    </script>"""
    with playwright.sync_playwright() as p:
        if not Path(p.chromium.executable_path).is_file():
            pytest.skip("optional Chromium browser is not installed")
        browser = p.chromium.launch(headless=True, executable_path=p.chromium.executable_path)
        try:
            page = browser.new_page()
            requests = []
            def fulfill(route):
                requests.append(route.request.url)
                route.fulfill(status=200, body="ok", headers={"Access-Control-Allow-Origin": "*"})
            page.route("http://127.0.0.1:8769/blocked", fulfill)
            editor_url = "http://127.0.0.1:8080/"
            page.route(editor_url, lambda route: route.fulfill(
                content_type="text/html", body="<!doctype html><body></body>",
            ))
            page.goto(editor_url)
            page.add_script_tag(path=str(Path(__file__).resolve().parents[1] / "chat_serv/static/mcp-apps.js"))
            page.evaluate("""html => {
              document.body.append(mcpApps.panel({
                tool:'map',context:'server',uri:'ui://mapbox/map-app/index.html',
                result:{structuredContent:{marker:'route'}},
                resources:{'mapbox://temp/route':{contents:[{text:'{}'}]}}
              }, async () => ({html})));
            }""", html)
            page.get_by_role("button", name="Open interactive map").click()
            body = page.frame_locator("iframe").locator("body")
            body.filter(has_text="networkDenied").wait_for()
            checks = json.loads(body.inner_text())
            assert checks and all(checks.values()), checks
            assert requests == []
            page.get_by_role("button", name="Close interactive map").click()
            assert page.locator("iframe").count() == 0
        finally:
            browser.close()
