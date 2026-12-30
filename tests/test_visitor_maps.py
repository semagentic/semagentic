"""Visitor maps require both a publication and current authority to read it."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from chat_serv.core.app import Config, HttpError, PROTOCOL_VERSION, VERSION_HEADER
from chat_serv.builtin.server import BuiltinServer, BuiltinStore, preview_app, public_app
from chat_serv.builtin.content import ContentRequests
from semagentic.mcp import tools as gateway
from semagentic.mcp.admin import McpAdmin
from semagentic.mcp.apps import MAPBOX_APP_URI, MAPBOX_ENDPOINT, app_context, visitor_data
from semagentic.mcp.spec import McpServerSpec, normalize_tools, tools_hash
from semagentic.mcp.store import approve_server, remove_server, write_server
from semagentic.relay.message import InboundMessage, OutboundMessage
from semagentic.root.conversations import ConversationSupervisors
from semagentic.runtime.errors import EigenError, ToolError
from support import declare_graph
from test_mcp_apps import MAP_TOOL, NAME
from test_root_conversations import FakeProcess, FakeRelay


KEY = "m_" + "a" * 32
CHAT = "~c_" + "1" * 16


def test_voice_reply_publishes_the_calling_nodes_gateway_map_to_its_visitor():
    from test_voice_runner import Running, _wait_for

    declare_graph({"front": {"can_interact": True, "config": {"model": "gemini-3.8-live"}}}, input="chat_server")
    relay = FakeRelay()
    root = ConversationSupervisors(service=lambda *args: {}, relay=relay, process_factory=FakeProcess)
    root.interactive_maps = True
    root.submit(InboundMessage("chat_server", CHAT, CHAT, "1", "Voice call", starts_call=True),
                "front:input", call="front")
    child = FakeProcess.instances[-1]
    run = Running()
    saved = {"tool": NAME, "uri": MAPBOX_APP_URI, "result": {"summary": "Route"}, "resources": {}}
    taken = []

    def take(session_id, app_id, rid):
        taken.append((session_id, app_id))
        return saved

    def deliver(node, event):
        child.on_event({"type": "workflow_event", "event": {"event": {**event, "node": node}}})

    run.gateway.take_mcp_app = take
    run.runner.send = deliver
    run.start_call()
    try:
        run.world.calls.put({"type": "tool_result", "name": NAME, "is_error": False,
                             "app": {"id": "route", "result": "untrusted"}})
        run.emit("Directions", port="output")
        run.end_turn()
        assert _wait_for(lambda: any(isinstance(item, OutboundMessage) for item in relay.sent))
        [reply] = [item for item in relay.sent if isinstance(item, OutboundMessage)]
        assert taken == [(run.world.sessions["front"], "route")]
        [key] = reply.maps
        assert reply.conversation == CHAT and root.visitor_map(CHAT, key) == saved
    finally:
        run.hang_up()
        root.close()


def test_only_published_maps_of_the_interactive_task_can_be_opened():
    declare_graph({"assistant": {"can_interact": True}, "worker": {}}, input="chat_server")
    relay = FakeRelay()
    root = ConversationSupervisors(service=lambda *args: {}, relay=relay, process_factory=FakeProcess)
    root.interactive_maps = True
    root.submit(InboundMessage("chat_server", CHAT, CHAT, "1", "directions"), "assistant:input")
    child = FakeProcess.instances[-1]
    assert child.service.keywords["visitor"] == CHAT

    def send(event, node="assistant"):
        child.on_event({"type": "workflow_event", "event": {"event": {"node": node, **event}}})

    app = {"tool": NAME, "uri": MAPBOX_APP_URI, "result": {}, "resources": {}}
    render = {"type": "tool_result", "name": NAME, "app": app, "visitor_map": KEY}
    reply = {"type": "output", "published_maps": [KEY],
             "output": {"node": "assistant", "port": "output", "text": "Directions"}}
    send(render, node="worker")
    send(reply)
    assert not relay.sent[-1].maps
    send(render)
    key = root.jobs()[0]["events"][-1]["visitor_map"]
    assert key != KEY
    with pytest.raises(EigenError):
        root.visitor_map(CHAT, key)
    send(reply)
    assert relay.sent[-1].maps == (key,)
    assert root.visitor_map(CHAT, key) == app
    with pytest.raises(EigenError):
        root.visitor_map(CHAT + "2", key)
    send(reply)
    assert not relay.sent[-1].maps
    send({**render, "app": {"error": "private diagnostic"}})
    send(reply)
    assert "Map unavailable" in relay.sent[-1].text and "diagnostic" not in relay.sent[-1].text
    root.end("chat_server", CHAT)
    with pytest.raises(EigenError):
        root.visitor_map(CHAT, key)


@pytest.mark.parametrize("action", ["end", "revoke"])
@pytest.mark.parametrize("suffix", ["", "/tiles/streets/1/0/0"])
def test_authority_checked_again_after_map_read(tmp_path, monkeypatch, action, suffix):
    store = BuiltinStore(str(tmp_path / "chat.db"))
    app = BuiltinServer(Config(database=store.path), store, interactive_maps=True)
    store.issue("ana", "code")
    token = store.redeem("code")
    cookie, chat = store.new_visitor("ana")
    prompt = store.add_message(chat, "route")
    store.add_reply("reply", chat, "Map", content_id=KEY, in_reply_to=prompt)
    assert store.owns_content(chat, KEY)

    def during_load(owner, key, *, tile):
        assert (owner, key) == (chat, KEY)
        assert tile == suffix.removeprefix("/tiles/")
        if action == "end":
            store.end_chat(chat)
            store.add_message(chat, "next chat")
        else:
            store.revoke_account("ana")
        return {"image": "private"} if tile else {"map": "private"}

    monkeypatch.setattr(app.content, "load", during_load)
    env = {"REQUEST_METHOD": "GET", "PATH_INFO": "/chat/api/visitor/content/" + KEY + suffix,
           VERSION_HEADER: PROTOCOL_VERSION, "HTTP_COOKIE": f"semagentic_session={token}; semagentic_chat={cookie}"}
    with pytest.raises(HttpError) as refused:
        app._route(env)
    assert refused.value.code == ("identity_expired" if action == "revoke" else "not_found")


@pytest.mark.parametrize("local", [True, False])
def test_public_and_local_viewers_report_mapbox_refusals(tmp_path, local):
    store = BuiltinStore(str(tmp_path / "chat.db"))
    app = BuiltinServer(Config(database=store.path), store, interactive_maps=True)
    app.public = "https://visitor.example"
    cookie, chat = store.new_visitor("")
    prompt = store.add_message(chat, "route")
    store.add_reply("reply", chat, "Map", content_id=KEY, in_reply_to=prompt)
    visit = preview_app(app) if local else public_app(app)
    env = {"REQUEST_METHOD": "GET", "PATH_INFO": "/chat/api/visitor/content/" + KEY,
           VERSION_HEADER: PROTOCOL_VERSION, "HTTP_COOKIE": f"semagentic_chat={cookie}",
           "HTTP_HOST": "visitor.example"}
    response = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(visit, env, lambda status, headers: response.append(status))
        frame = app.content.take()
        app.content.complete({**frame, "result": {"failure": "access"}})
        body = json.loads(b"".join(future.result(timeout=1)))
    assert response[0].startswith("503")
    assert body["code"] == "map_access" and "MAPBOX_API_KEY" in body["error"]


def test_only_the_private_socket_can_complete_a_bound_request_and_loads_are_limited():
    queue = ContentRequests()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(queue.load, CHAT, KEY)
        frame = queue.take()
        queue.complete({**frame, "chat": "other", "result": {"html": "wrong chat"}})
        queue.complete({**frame, "id": "wrong", "result": {"html": "wrong map"}})
        queue.complete({**frame, "result": {"html": "right"}})
        assert future.result(timeout=1) == {"html": "right"}
        assert not queue.reads
    queue.recent.extend([queue.recent[0]] * 11)
    with pytest.raises(HttpError) as refused:
        queue.load(CHAT, KEY)
    assert refused.value.status == 429
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(queue.load, CHAT, KEY, tile="streets/0/0/0")
        frame = queue.take()
        assert frame["tile"] == "streets/0/0/0"
        queue.complete({**frame, "result": {"image": "tile"}})
        assert future.result(timeout=1) == {"image": "tile"}
    queue.tiles.extend([queue.tiles[0]] * 179)
    with pytest.raises(HttpError) as refused:
        queue.load(CHAT, KEY, tile="streets/0/0/0")
    assert refused.value.status == 429


def test_public_assets_are_installed_and_the_viewer_has_its_own_policy(tmp_path):
    store = BuiltinStore(str(tmp_path / "chat.db"))
    app = BuiltinServer(Config(database=store.path), store, interactive_maps=True)
    app.public = "https://visitor.example"
    visit = public_app(app)

    def get(route, status=200):
        answer = []
        body = visit({"HTTP_HOST": "visitor.example", "REQUEST_METHOD": "GET", "PATH_INFO": "/chat/" + route},
                     lambda code, headers: answer.extend([code, dict(headers)]))
        assert answer[0].startswith(str(status))
        return b"".join(body), answer[1]

    for route in ("", "visitor.js", "viewer.js", "maps.js", "settings.js", "semagentic-chat.js"):
        body, headers = get(route)
        assert body and "unsafe-inline" not in headers["Content-Security-Policy"]
        if route == "":
            assert b'rel="icon" href="chat.svg"' in body
        if route == "semagentic-chat.js":
            assert f'"Semagentic-Chat-Server": "{PROTOCOL_VERSION}"'.encode() in body
    body, headers = get("chat.svg")
    assert headers["Content-Type"].startswith("image/svg+xml") and b"<svg" in body
    body, headers = get("map-host.html")
    assert b"L.GridLayer" in body and b"/* vendor/" not in body
    assert "connect-src 'none'" in headers["Content-Security-Policy"]
    assert "api.mapbox.com" not in headers["Content-Security-Policy"]
    assert "sandbox allow-scripts;" in headers["Content-Security-Policy"]
    assert "allow-same-origin" not in headers["Content-Security-Policy"]
    for route in ("api/relay/content", "api/relay/messages", "app.js", "mcp-apps.js", "../app.py"):
        get(route, 404)


def test_only_a_dedicated_grant_can_read_map_data(monkeypatch):
    tools, _ = normalize_tools("maps", [MAP_TOOL])
    fingerprint = tools_hash(tools)
    entry = {"server": {"name": "maps", "url": MAPBOX_ENDPOINT, "secret": "MAPBOX_API_KEY"},
             "hash": fingerprint, "tools": tools}
    secrets = {"MAPBOX_API_KEY": "sk.server.credential"}
    # A map open checks the live approval without loading the hosted HTML.
    monkeypatch.setattr(gateway.SessionGrant, "_verified_client", lambda *args: object())

    def grant(**options):
        return gateway.SessionGrant.from_wire({"allowed": [NAME], "mcp_servers": [entry], **options})

    payload = {"layers": [], "markers": [{"coordinates": [0, 0], "popup": "Here"}]}
    request = {"result": {"structuredContent": {"mapboxRender": payload}}, "resources": {}}

    def read(session):
        return session.read_app(NAME, fingerprint, secrets.__getitem__, map_request=request)

    with pytest.raises(ToolError):
        read(grant(visitor=CHAT))
    with pytest.raises(ToolError):
        read(grant())
    viewer = grant(visitor_viewer=True)
    assert read(viewer)["map"]["markers"] == payload["markers"]
    with pytest.raises(ToolError, match="cannot call"):
        viewer.call(NAME, {}, secrets.__getitem__)
    for leaked in ("sk.server.credential", "pk.browser.token", "tk.temporary.token"):
        payload["markers"][0]["popup"] = leaked
        with pytest.raises(EigenError) as refused:
            read(viewer)
        assert leaked not in str(refused.value)
    entry["server"]["url"] = "https://other.example/mcp"
    with pytest.raises(ToolError, match="hosted"):
        read(grant(visitor_viewer=True))


@pytest.mark.parametrize("private", ["sk.hidden.token", "tk.temporary.token", "secret-bearing-value"])
def test_private_map_tokens_are_refused_even_in_saved_resources(private):
    with pytest.raises(ToolError) as refused:
        visitor_data({"contents": [{"text": json.dumps({"key": private})}]}, "secret-bearing-value")
    assert private not in str(refused.value)


def test_tool_budget_survives_new_grants_and_is_scoped_to_the_visitor(monkeypatch):
    monkeypatch.setattr(gateway, "_visitor_calls", deque())
    for _ in range(8):
        gateway._charge_visitor(CHAT, "render_map_tool")
    with pytest.raises(ToolError):
        gateway._charge_visitor(CHAT, "static_map_image_tool")
    gateway._charge_visitor("other", "render_map_tool")
    gateway._charge_visitor(CHAT, "directions_tool")


def test_approval_withdrawn_during_viewer_read():
    spec = McpServerSpec.from_dict({"name": "maps", "url": MAPBOX_ENDPOINT})
    write_server(spec)
    tools, _ = normalize_tools("maps", [MAP_TOOL])
    fingerprint = approve_server(spec, tools)
    app = {"tool": NAME, "hash": fingerprint, "context": app_context(spec.to_dict(), fingerprint)}

    class Gateway:
        def read_mcp_app(self, *args, **kwargs):
            remove_server(spec.name)
            return {"html": "private"}

    with pytest.raises(EigenError) as raised:
        McpAdmin(Gateway()).read_app(app, 1, visitor=True)
    assert raised.value.code == "mcp.admin.interactive_map_server_unavailable"


def test_hosted_mcp_refusal_cannot_echo_the_bearer_credential(monkeypatch):
    monkeypatch.setattr(gateway, "_visitor_calls", deque())
    tools, _ = normalize_tools("maps", [MAP_TOOL])
    session = gateway.SessionGrant.from_wire({
        "visitor": CHAT, "allowed": [NAME], "mcp_servers": [{
            "server": {"name": "maps", "url": MAPBOX_ENDPOINT, "secret": "MAPBOX_API_KEY"},
            "hash": tools_hash(tools), "tools": tools,
        }],
    })

    class Client:
        def call_tool(self, name, arguments):
            raise ToolError("Bearer original-key was refused")

    monkeypatch.setattr(session, "_verified_client", lambda *args: Client())
    with pytest.raises(ToolError) as refused:
        session.call(NAME, {}, {"MAPBOX_API_KEY": "original-key"}.get)
    assert "original-key" not in str(refused.value)
