"""The map gateway accepts saved layers and tile coordinates, never visitor URLs."""

from io import BytesIO
import json
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from semagentic.mcp import mapbox
from semagentic.runtime.errors import EigenError

SECRET = "sk.example.credential"
PNG = b"\x89PNG\r\n\x1a\nimage"
PARAMS = {"coordinates": [{"longitude": -122.5, "latitude": 37.5}, {"longitude": -122, "latitude": 37}],
          "routing_profile": "mapbox/driving-traffic", "exclude": "", "alternatives": True,
          "selectedRouteIndex": 1, "max_height": 2.1, "depart_at": ""}
ROUTE = {"geometry": {"type": "LineString", "coordinates": [[-122.5, 37.5], [-122, 37]]},
         "distance": 37000, "duration": 3000}


def upstream(monkeypatch, body):
    calls = []

    def get(request, *, timeout, follow_redirects):
        url = urlsplit(request.full_url)
        assert url.scheme == "https" and url.netloc == "api.mapbox.com"
        assert not follow_redirects and 0 < timeout <= 15
        query = parse_qs(url.query)
        assert query.pop("access_token") == [SECRET]
        calls.append((url.path, query))
        return BytesIO(body)

    monkeypatch.setattr(mapbox, "egress_urlopen", get)
    return calls


def route_request(params):
    ref = "mapbox://temp/route"
    data = {"layers": [], "selfFetch": [{"tool": "directions", "params": params}]}
    return {"result": {"structuredContent": {"mapboxRender": {"ref": ref}}},
            "resources": {ref: {"contents": [{"mimeType": "application/json", "text": json.dumps(data)}]}}}


def test_directions_are_resolved_in_the_gateway(monkeypatch):
    calls = upstream(monkeypatch, json.dumps({"routes": [{}, ROUTE], "unrelated": "private"}).encode())
    result = mapbox.render(route_request(PARAMS), SECRET)
    assert result["map"]["layers"][0]["data"] == ROUTE["geometry"]
    assert [m["style"] for m in result["map"]["markers"]] == ["start", "end"]
    assert all(s not in json.dumps(result) for s in (SECRET, "private", "selfFetch", "mapbox://"))
    path, query = calls[0]
    assert path == "/directions/v5/mapbox/driving-traffic/-122.5,37.5;-122,37"
    assert query["geometries"] == ["geojson"] and query["max_height"] == ["2.1"]
    assert "exclude" not in query and "depart_at" not in query


def test_inline_places_and_deferred_layers_keep_only_display_data(monkeypatch):
    geometry = {"type": "Point", "coordinates": [2, 1]}
    feature = {"geometry": geometry, "properties": {"name": "Cafe", "unrelated": "private"}}
    calls = upstream(monkeypatch, json.dumps({"features": [feature]}).encode())
    payload = {"layers": [{"id": "point", "type": "circle"}],
               "defer": {"resourceUri": "mapbox://point", "layerId": "point"},
               "selfFetch": [{"tool": "ground_location", "params": {"longitude": 2, "latitude": 1}},
                             {"tool": "search", "params": {"q": "cafe & tea", "country": ["US"]}}]}
    request = {"result": {"structuredContent": {"mapboxRender": payload}},
               "resources": {"mapbox://point": {"contents": [
                   {"mimeType": "application/json", "text": json.dumps(geometry)}]}}}
    result = mapbox.render(request, SECRET)
    assert result["map"]["layers"][0]["data"] == geometry
    assert [m["popup"] for m in result["map"]["markers"]] == ["Location", "Cafe"]
    assert "private" not in json.dumps(result)
    assert calls == [("/search/searchbox/v1/forward", {"q": ["cafe & tea"], "country": ["US"], "limit": ["10"]})]


@pytest.mark.parametrize("change", [{"routing_profile": "../../tokens"}, {"coordinates": []},
                                     {"coordinates": [{"longitude": 181, "latitude": 1}] * 2}])
def test_bad_route_cannot_make_requests(monkeypatch, change):
    calls = upstream(monkeypatch, b"")
    with pytest.raises(EigenError):
        mapbox.render(route_request({**PARAMS, **change}), SECRET)
    assert not calls


@pytest.mark.parametrize("tile", ["streets/3/8/1", "streets/23/1/1", "satellite/0/0/-1",
                                  "https://example.com", "../tokens", "", None])
def test_bad_tile_cannot_make_requests(monkeypatch, tile):
    calls = upstream(monkeypatch, b"")
    with pytest.raises(EigenError):
        mapbox.render({"tile": tile}, SECRET)
    assert not calls


def test_only_tile_bytes_are_returned(monkeypatch):
    calls = upstream(monkeypatch, PNG)
    image = mapbox.render({"tile": "streets/3/0/4"}, SECRET)
    assert calls == [("/styles/v1/mapbox/streets-v12/tiles/512/3/0/4", {})]
    assert image["image"].startswith("data:image/png;base64,")
    for body in (PNG + SECRET.encode(), b"<svg/>", PNG + b"x" * 1048576):
        upstream(monkeypatch, body)
        with pytest.raises(EigenError) as error:
            mapbox.render({"tile": "streets/3/0/4"}, SECRET)
        assert SECRET not in str(error.value)


def test_mapbox_errors_never_echo_key_or_upstream_url(monkeypatch):
    def refused(request, **kwargs):
        raise HTTPError(request.full_url, 403, SECRET, {}, BytesIO(SECRET.encode()))

    monkeypatch.setattr(mapbox, "egress_urlopen", refused)
    with pytest.raises(EigenError) as error:
        mapbox.render(route_request(PARAMS), SECRET)
    assert error.value.code == "mcp.mapbox.access"
    assert SECRET not in str(error.value)


def test_visitor_snapshot_and_tiles_traverse_the_gateway_socket(monkeypatch):
    from semagentic.gateway import worker
    from semagentic.mcp.admin import McpAdmin
    from semagentic.mcp.apps import MAPBOX_ENDPOINT, app_context
    from semagentic.mcp.client import McpClient
    from semagentic.mcp.spec import McpServerSpec, normalize_tools
    from semagentic.mcp.store import approve_server, write_server
    from semagentic.supervisor.gateway_process import GatewayProcess
    from test_mcp_apps import MAP_TOOL, NAME

    spec = McpServerSpec.from_dict({"name": "maps", "url": MAPBOX_ENDPOINT, "secret": "MAPBOX_API_KEY"})
    write_server(spec)
    approved, _ = normalize_tools("maps", [MAP_TOOL])
    fingerprint = approve_server(spec, approved)
    app = {"tool": NAME, "hash": fingerprint, "context": app_context(spec.to_dict(), fingerprint),
           **route_request(PARAMS)}
    sessions = worker._Sessions()
    channel = worker.ToolChannel(None, sessions)
    channel.start()
    gateway = GatewayProcess()
    logged, handshakes = [], []

    def control(frame):
        if frame["method"] == "register_session":
            sessions.register(frame["session_id"], frame["token"], tools=frame["tools"])
        elif frame["method"] == "endpoint":
            return {"ok": True, "result": {"host": channel.host, "port": channel.port}}
        else:
            assert frame["method"] == "end_session"
            sessions.end(frame["session_id"])
        return {"ok": True}

    def review(client):
        handshakes.append(client.url)
        return [MAP_TOOL]

    monkeypatch.setattr(gateway, "_call", control)
    monkeypatch.setattr(worker, "_read_custom_secret", {"MAPBOX_API_KEY": SECRET}.__getitem__)
    monkeypatch.setattr(worker, "_log", lambda *args: logged.append(args))
    monkeypatch.setattr(McpClient, "list_tools", review)
    admin = McpAdmin(gateway)
    try:
        upstream(monkeypatch, json.dumps({"routes": [ROUTE]}).encode())
        document = admin.read_app(app, 1, visitor=True)
        assert document["map"]["layers"][0]["data"] == ROUTE["geometry"]
        upstream(monkeypatch, PNG)
        tile = admin.read_app(app, 2, visitor=True, tile="satellite/0/0/0")
        assert tile["image"].startswith("data:image/png;base64,")
        assert handshakes == [MAPBOX_ENDPOINT]
        assert not gateway._sessions and not sessions.live()
        assert SECRET not in json.dumps([logged, document, tile])
        assert "map_request" not in str(logged) and "base64" not in str(logged)
    finally:
        channel._sock.close()
