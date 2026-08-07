"""Tool gateway worker process.

Runs credentialed tools out-of-process and communicates over JSON lines on
stdin/stdout.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

from ..logger import log_fatal, log_message
from ..runtime.tools import ToolRegistry
from ..runtime.errors import EXIT_OK, EigenError, ProviderError
from ..secrets import get_secret, secret_name_from_env
from . import default as gateway_default
from .proxy import GatewayProxy


def _emit(payload: dict) -> None:
    log_message("gate", "agent", payload, "send")
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _build_gateway_proxy() -> GatewayProxy:
    allowlist = set(os.environ.get("GATEWAY_EGRESS_ALLOWLIST", "").split(","))
    allowlist = {item.strip().lower() for item in allowlist if item.strip()}

    provider_headers = {}
    anthropic_key = get_secret(secret_name_from_env("ANTHROPIC_API_KEY")) or ""
    if anthropic_key:
        provider_headers["api.anthropic.com"] = {"x-api-key": anthropic_key}

    openai_key = get_secret(secret_name_from_env("OPENAI_API_KEY")) or ""
    if openai_key:
        provider_headers["api.openai.com"] = {"Authorization": f"Bearer {openai_key}"}

    return GatewayProxy(allowlist=allowlist or None, provider_headers=provider_headers)


def _describe(registry: ToolRegistry) -> list[dict]:
    """Catalog this process's tools as plain data for the runtime.

    This is the whole reason the runtime no longer builds the credentialed
    registry itself: it needs the tools' names, descriptions and schemas to
    show the model, and nothing more. Descriptions cross the boundary; the
    implementations that read the keychain do not.

    ``requires_approval`` is probed with an empty input because the runtime
    holds no tool object to re-evaluate it against. For credentialed tools it
    is a constant today; one that genuinely varies by input belongs behind the
    gateway's own approval round-trip.
    """
    rows = []
    for name in registry.names():
        tool = registry.get(name)
        if tool is None:  # pragma: no cover - names() and get() cannot disagree
            continue
        rows.append(
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.input_schema(),
                "requires_approval": bool(tool.requires_approval({})),
                "parallelizable": bool(tool.parallelizable()),
            }
        )
    return rows


def _handle_http_request(payload: dict) -> dict:
    method = payload.get("method")
    url = payload.get("url")
    headers = payload.get("headers") or {}
    body = payload.get("body")
    timeout = float(payload.get("timeout") or 60.0)

    if not isinstance(url, str) or not url:
        raise ProviderError("missing url")
    if method not in ("GET", "POST"):
        raise ProviderError(f"unsupported method: {method}")

    proxy = _build_gateway_proxy()
    decision = proxy.enforce(url, headers=headers)
    if not decision.allowed:
        raise ProviderError(f"egress proxy blocked {url}: {decision.reason}")

    effective_headers = dict(decision.headers)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in effective_headers.items():
        req.add_header(k, v)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return {"ok": True, "headers": dict(resp.headers.items()), "body": raw.decode("utf-8", "replace")}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
        raise ProviderError(f"HTTP {e.code} from {url}: {detail[:2000]}") from e
    except urllib.error.URLError as e:
        raise ProviderError(f"cannot reach {url}: {e.reason}") from e


def _emit_fatal(rid, error: str) -> None:
    """Report an unrecoverable failure and keep serving.

    The worker does not exit on its own. Its creator — the supervisor — reads
    ``fatal`` and tears it down through ``GatewayClient.close()``, so the
    handle on that side is released rather than left pointing at a corpse.
    """
    log_fatal("gate", error)
    _emit({"rid": rid, "ok": False, "fatal": True, "error": error})


def main() -> int:
    registry = gateway_default()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _emit({"rid": None, "ok": False, "error": "invalid JSON request"})
            continue

        log_message("agent", "gate", req, "receive")

        rid = req.get("rid")
        method = req.get("method")

        if method == "ping":
            _emit({"rid": rid, "ok": True, "result": "pong"})
            continue

        if method == "describe":
            _emit({"rid": rid, "ok": True, "tools": _describe(registry)})
            continue

        if method == "proxy_http":
            try:
                result = _handle_http_request(req.get("payload", {}))
                _emit({"rid": rid, "ok": True, **result})
            except EigenError as e:
                if e.recoverable:
                    _emit({"rid": rid, "ok": False, "error": str(e)})
                else:
                    _emit_fatal(rid, str(e))
            except Exception as e:
                _emit_fatal(rid, f"unknown: {e!r}")
            continue

        if method == "shutdown":
            _emit({"rid": rid, "ok": True, "result": "bye"})
            return EXIT_OK

        if method != "invoke":
            _emit({"rid": rid, "ok": False, "error": f"unknown method: {method}"})
            continue

        tool_name = req.get("tool")
        input_dict = req.get("input")
        if not isinstance(tool_name, str):
            _emit({"rid": rid, "ok": False, "error": "'tool' must be a string"})
            continue
        if not isinstance(input_dict, dict):
            input_dict = {}

        tool = registry.get(tool_name)
        if tool is None:
            _emit({"rid": rid, "ok": False, "error": f"unknown tool: {tool_name}"})
            continue

        try:
            content = tool.call_multimodal(input_dict)
            _emit({"rid": rid, "ok": True, "content": content.to_wire()})
        except EigenError as e:
            if e.recoverable:
                _emit({"rid": rid, "ok": False, "error": str(e)})
            else:
                _emit_fatal(rid, str(e))
        except Exception as e:
            _emit_fatal(rid, f"unknown: {e!r}")

    return EXIT_OK


if __name__ == "__main__":
    main()