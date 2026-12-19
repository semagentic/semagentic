"""Credentialed reads for a published Mapbox map, executed only by the gateway."""

from __future__ import annotations

import base64
import http.client
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

from ..gateway.egress_opener import urlopen as egress_urlopen
from ..runtime.errors import ProviderError
from .apps import MAX_SNAPSHOT_BYTES, visitor_data

API_HOST = "api.mapbox.com"
_STYLES = {"streets": "streets-v12", "satellite": "satellite-streets-v12", "dark": "dark-v11"}
_PROFILES = ("mapbox/driving", "mapbox/driving-traffic", "mapbox/walking", "mapbox/cycling")


def _invalid():
    return ProviderError("Invalid or unsupported Mapbox map data", code="mcp.mapbox.invalid")


def _read(path, params, credential, limit=MAX_SNAPSHOT_BYTES):
    # Only fixed API paths reach this point. Never relay URLs, redirects, response
    # headers or exception text, all of which can contain the access token.
    query = urlencode({**params, "access_token": credential})
    request = Request(f"https://{API_HOST}/{path}?{query}")
    try:
        with egress_urlopen(request, timeout=10, follow_redirects=False) as reply:
            body = reply.read(limit + 1)
    except HTTPError as error:
        error.close()
        if error.code in (401, 403):
            raise ProviderError("Mapbox refused the map request", code="mcp.mapbox.access") from None
        if error.code == 429:
            raise ProviderError("Mapbox request limit reached", code="mcp.mapbox.limit") from None
        raise ProviderError("Mapbox request failed", code="mcp.mapbox.upstream") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise ProviderError("Cannot reach Mapbox", code="mcp.mapbox.upstream") from None
    if len(body) > limit or credential.encode() in body:
        raise _invalid()
    return body


def _tile(tile, credential):
    match = re.fullmatch(r"([a-z]+)/([0-9]{1,2})/([0-9]{1,7})/([0-9]{1,7})", tile or "")
    if not match or match[1] not in _STYLES:
        raise _invalid()
    z, x, y = map(int, match.groups()[1:])
    if z > 22 or max(x, y) >= 1 << z:
        raise _invalid()
    path = f"styles/v1/mapbox/{_STYLES[match[1]]}/tiles/512/{z}/{x}/{y}"
    body = _read(path, {}, credential, 1024 * 1024)
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "png"
    elif body.startswith(b"\xff\xd8\xff"):
        mime = "jpeg"
    else:
        raise _invalid()
    return {"image": f"data:image/{mime};base64," + base64.b64encode(body).decode("ascii")}


def _point(point):
    x, y = point["longitude"], point["latitude"]
    if (type(x) not in (int, float) or type(y) not in (int, float)
            or not -180 <= x <= 180 or not -90 <= y <= 90):
        raise _invalid()
    return [x, y]


def _directions(params, credential, data):
    points = params["coordinates"]
    profile = params.get("routing_profile") or "mapbox/driving-traffic"
    if profile not in _PROFILES or not isinstance(points, list) or not 2 <= len(points) <= 25:
        raise _invalid()
    coords = ";".join(f"{x},{y}" for x, y in map(_point, points))
    query = {"geometries": "geojson", "overview": "full",
             "alternatives": "true" if params.get("alternatives") else "false"}
    for key in ("max_height", "max_width", "max_weight", "exclude", "depart_at", "arrive_by"):
        value = params.get(key)
        if value and type(value) in (int, float, str) and len(str(value)) <= 256:
            query[key] = value
    if "depart_at" in query:
        query.pop("arrive_by", None)
    for key in ("depart_at", "arrive_by"):
        # Mapbox accepts a local time to the minute or a timestamp with a zone.
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}", str(query.get(key))):
            query[key] = query[key][:-3]
    routes = json.loads(_read(f"directions/v5/{profile}/{coords}", query, credential))["routes"]
    index = params.get("selectedRouteIndex", 0)
    route = routes[index if type(index) is int and 0 <= index < len(routes) else 0]
    geometry = route["geometry"]
    if geometry["type"] != "LineString" or len(geometry["coordinates"]) < 2:
        raise _invalid()
    data["layers"].append({"type": "line", "data": geometry, "route": True,
                           "distance": route.get("distance"), "duration": route.get("duration")})
    for i, name in ((0, "start"), (-1, "end")):
        data["markers"].append({"coordinates": geometry["coordinates"][i], "style": name, "popup": name.title()})


def _search(params, credential, data):
    query = {"q": params["q"], "limit": params.get("limit") or 10}
    for key in ("language", "types", "country", "poi_category"):
        value = params.get(key)
        if value:
            query[key] = ",".join(value) if isinstance(value, list) else value
    if params.get("proximity"):
        query["proximity"] = ",".join(map(str, _point(params["proximity"])))
    if params.get("bbox"):
        query["bbox"] = ",".join(str(params["bbox"][key]) for key in (
            "minLongitude", "minLatitude", "maxLongitude", "maxLatitude"))
    features = json.loads(_read("search/searchbox/v1/forward", query, credential))["features"]
    selected = params.get("selectedMapboxId")
    for feature in features[:10]:
        props = feature["properties"]
        if selected and props.get("mapbox_id") != selected:
            continue
        data["markers"].append({"coordinates": feature["geometry"]["coordinates"],
                                "popup": props.get("name") or props.get("full_address") or params["q"]})


def _payload(request):
    result = request["result"]
    payload = (result.get("structuredContent") or {}).get("mapboxRender")
    if not payload:
        payload = (result.get("_meta") or {}).get("ui", {}).get("payload")
    resources = request["resources"]

    def resource(uri):
        item = resources[uri]["contents"][0]
        if item.get("mimeType") != "application/json":
            raise _invalid()
        return json.loads(item["text"])

    if not payload or not any(key in payload for key in ("layers", "markers", "selfFetch", "camera")):
        ref = (payload or {}).get("ref")
        if not ref:
            ref = next((item["text"].split(" ", 1)[1] for item in result.get("content", [])
                        if item.get("text", "").startswith("[[MAPBOX_RENDER_REF]] ")), None)
        payload = resource(ref)
    data = {key: payload[key] for key in ("camera", "baseStyle", "summary") if key in payload}
    data.update(layers=[], markers=list(payload.get("markers") or []))
    deferred = payload.get("defer") or {}
    for layer in payload.get("layers") or []:
        geometry = layer.get("data")
        if deferred.get("resourceUri") and layer.get("id") == deferred.get("layerId"):
            geometry = resource(deferred["resourceUri"])
        if geometry:
            data["layers"].append({"type": layer.get("type"), "data": geometry, "paint": layer.get("paint")})
    return data, payload.get("selfFetch") or []


def render(request: dict, credential: str) -> dict:
    """Resolve the approved snapshot or one numeric tile. Never return viewer HTML."""
    if not credential:
        raise ProviderError("A Mapbox credential is required", code="mcp.mapbox.access")
    try:
        if "tile" in request:
            return _tile(request["tile"], credential)
        visitor_data(request, credential)
        data, fetches = _payload(request)
        if len(fetches) > 4:
            raise _invalid()
        for entry in fetches:
            params = entry["params"]
            if entry["tool"] == "directions":
                _directions(params, credential, data)
            elif entry["tool"] == "search":
                _search(params, credential, data)
            elif entry["tool"] == "ground_location":
                data["markers"].append({"coordinates": _point(params), "popup": "Location"})
            else:
                raise _invalid()
        if not (data["layers"] or data["markers"] or data.get("camera")):
            raise _invalid()
        if len(json.dumps(data, allow_nan=False)) > MAX_SNAPSHOT_BYTES:
            raise _invalid()
        return visitor_data({"map": data}, credential)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, RecursionError):
        raise _invalid() from None
