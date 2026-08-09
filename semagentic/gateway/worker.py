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

from ..logger import force_stream_output, log_fatal, log_message
from ..runtime.tools import ToolRegistry
from ..runtime.errors import EXIT_OK, EigenError, GatewaySessionError, ProviderError
from ..secrets import get_secret, secret_name_from_env
from . import default as gateway_default
from .proxy import GatewayProxy


# Two callers reach this process: the supervisor, for lifecycle, and the agent
# runtime, for anything that spends a credential. Every frame says which one it
# is in ``src``, and this end takes that at face value.
#
# It is a log label and only a log label. Nothing here decides anything on it —
# a sender's claim about itself could not carry that weight, and the session
# token is what actually authorizes. What it buys is a log that draws the real
# boundary: the supervisor owning the gateway's lifetime, and the runtime only
# ever spending through it.
_UNKNOWN_PEER = "unknown"


def _emit(payload: dict, peer: str = _UNKNOWN_PEER) -> None:
    log_message("gate", peer, payload, "send")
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


class _Sessions:
    """The sessions this gateway will answer to.

    The gateway serves credentialed tools, so "who is asking" has to be a
    question it can answer on its own rather than an assumption about who owns
    the other end of the pipe. Today the supervisor is the only writer; once a
    sandbox can open a socket to this process, this registry is the difference
    between a tool call and anyone's tool call.

    Deliberately one session at a time. Concurrent sessions arrive with
    per-agent grants (architecture §1.5), which is a policy question this stage
    does not answer — so it holds one and rejects the rest rather than
    pretending to isolate them.
    """

    def __init__(self):
        self.session_id: str | None = None
        self.token: str | None = None

    def register(self, session_id, token) -> None:
        if not isinstance(session_id, str) or not session_id:
            raise GatewaySessionError("register_session requires a session id")
        if not isinstance(token, str) or not token:
            raise GatewaySessionError("register_session requires a token")
        self.session_id = session_id
        self.token = token

    def end(self, session_id) -> None:
        if session_id != self.session_id:
            raise GatewaySessionError("end_session for a session that is not registered")
        self.session_id = None
        self.token = None

    def authorize(self, req: dict) -> None:
        """Raise unless this frame carries the registered session's token."""
        if self.token is None:
            raise GatewaySessionError("no session is registered with the gateway")
        if req.get("session_id") != self.session_id or req.get("token") != self.token:
            raise GatewaySessionError("session token is not valid for this gateway")


def _emit_fatal(rid, error: str, peer: str = _UNKNOWN_PEER) -> None:
    """Report an unrecoverable failure and keep serving.

    The worker does not exit on its own. Its creator — the supervisor — reads
    ``fatal`` and tears it down through ``SubprocessGatewayLink.close()``, so
    the handle on that side is released rather than left pointing at a corpse.
    """
    log_fatal("gate", error)
    _emit({"rid": rid, "ok": False, "fatal": True, "error": error}, peer)


def main() -> int:
    registry = gateway_default()
    sessions = _Sessions()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _emit({"rid": None, "ok": False, "error": "invalid JSON request"})
            continue

        rid = req.get("rid")
        method = req.get("method")

        # Required, not defaulted. A frame that does not name its sender is
        # malformed: filling one in here would be this end guessing, and a
        # guess that is wrong is worse in a log than an absence.
        src = req.get("src")
        if not isinstance(src, str) or not src:
            log_message(_UNKNOWN_PEER, "gate", req, "receive")
            _emit({"rid": rid, "ok": False, "error": "'src' must name the sending process"}, _UNKNOWN_PEER)
            continue

        log_message(src, "gate", req, "receive")

        if method == "ping":
            # Liveness only, so it is the one method that needs no session:
            # the supervisor asks it to decide whether this process came up.
            _emit({"rid": rid, "ok": True, "result": "pong"}, src)
            continue

        if method == "register_session":
            try:
                sessions.register(req.get("session_id"), req.get("token"))
                _emit({"rid": rid, "ok": True, "result": "registered"}, src)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e)}, src)
            continue

        if method == "end_session":
            try:
                sessions.end(req.get("session_id"))
                _emit({"rid": rid, "ok": True, "result": "ended"}, src)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e)}, src)
            continue

        if method == "shutdown":
            _emit({"rid": rid, "ok": True, "result": "bye"}, src)
            return EXIT_OK

        # Everything below this line spends the user's credentials, so every
        # one of them has to prove which session is asking first.
        try:
            sessions.authorize(req)
        except EigenError as e:
            _emit({"rid": rid, "ok": False, "error": str(e)}, src)
            continue

        if method == "describe":
            _emit({"rid": rid, "ok": True, "tools": _describe(registry)}, src)
            continue

        if method == "proxy_http":
            try:
                result = _handle_http_request(req.get("payload", {}))
                _emit({"rid": rid, "ok": True, **result}, src)
            except EigenError as e:
                if e.recoverable:
                    _emit({"rid": rid, "ok": False, "error": str(e)}, src)
                else:
                    _emit_fatal(rid, str(e), src)
            except Exception as e:
                _emit_fatal(rid, f"unknown: {e!r}", src)
            continue

        if method != "invoke":
            _emit({"rid": rid, "ok": False, "error": f"unknown method: {method}"}, src)
            continue

        tool_name = req.get("tool")
        input_dict = req.get("input")
        if not isinstance(tool_name, str):
            _emit({"rid": rid, "ok": False, "error": "'tool' must be a string"}, src)
            continue
        if not isinstance(input_dict, dict):
            input_dict = {}

        tool = registry.get(tool_name)
        if tool is None:
            _emit({"rid": rid, "ok": False, "error": f"unknown tool: {tool_name}"}, src)
            continue

        try:
            content = tool.call_multimodal(input_dict)
            _emit({"rid": rid, "ok": True, "content": content.to_wire()}, src)
        except EigenError as e:
            if e.recoverable:
                _emit({"rid": rid, "ok": False, "error": str(e)}, src)
            else:
                _emit_fatal(rid, str(e), src)
        except Exception as e:
            _emit_fatal(rid, f"unknown: {e!r}", src)

    return EXIT_OK


if __name__ == "__main__":
    # Here rather than in ``main``: reached only when this module is a real
    # child process, so the tests that drive ``main`` in-process keep their own
    # output mode instead of inheriting a child's.
    force_stream_output()
    main()