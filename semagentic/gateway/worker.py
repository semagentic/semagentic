"""Tool gateway worker process.

Two callers reach this process, and they reach it by two different routes.

* **The supervisor, over stdin/stdout.** It started this process, so it is the
  only writer of that pipe — which is what makes ``register_session`` safe to
  honour without a credential of its own. Registration is how tokens come to
  exist, so anything that could ask for it could mint itself a grant.
* **An agent runtime, over a listening socket.** It runs in a sandbox and may
  be on the other side of a container boundary, so it cannot share the pipe.
  Every frame it sends carries the session token the supervisor registered.

The split is structural rather than checked: lifecycle methods are dispatched
only from the pipe and tool methods only from the socket, so a sandbox has no
frame it could send that would register a session.

The route also says who is calling, which is why no frame carries a sender
name. The pipe has one writer and the socket serves one kind of caller, so this
end derives the label — and a label derived from the channel cannot be wrong
the way one a sender declares about itself can.
"""

from __future__ import annotations

import hmac
import json
import os
import socket
import sys
import threading
import urllib.error
import urllib.request
from typing import IO, Dict, Optional

from ..logger import force_stream_output, log_fatal, log_message
from ..runtime.tools import ToolRegistry
from ..runtime.errors import EXIT_OK, EigenError, GatewaySessionError, ProviderError
from ..secrets import (
    get_secret,
    secret_name_from_env,
    secret_store_needs_passphrase,
    unlock_secret_store,
)
from . import default as gateway_default
from .bind import resolve_bind_host
from .proxy import GatewayProxy


# Who is on the other end of each channel, and the labels ``logger`` uses for
# these hops. Not read off the frame: the pipe's only writer is the supervisor
# and the socket exists for agent runtimes, so the channel already answers it.
_SUPERVISOR = "super"
_AGENT = "agent"

# What the socket will answer to. Everything else — registering a session,
# ending one, stopping this process — is the supervisor's, and reaches this
# process only over the pipe it owns.
_TOOL_METHODS = {"describe", "invoke", "proxy_http"}


def _emit(payload: dict, peer: str, writer: Optional[IO[str]] = None) -> None:
    """Answer whoever asked, on the channel they asked over.

    ``sys.stdout`` is resolved at call time rather than bound as a default, so
    a test that swaps it still sees what this process would have written.
    """
    log_message("gate", peer, payload, "send")
    out = sys.stdout if writer is None else writer
    out.write(json.dumps(payload, ensure_ascii=True) + "\n")
    out.flush()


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
    """Which callers this gateway will spend the user's credentials for.

    Every tool call this process accepts costs the user something real: a search
    billed to their account, a page fetched with their token, a model request
    they pay for. Those calls arrive over a TCP socket, and a socket says
    nothing about who opened it — any process on the machine can connect to a
    loopback port. So this class is what stands in place of knowing: a frame is
    served only if it carries the id and the token of a session that was
    registered here.

    **How a session comes to be registered, and who may do it.** The two halves
    arrive by different routes, and the split is what makes the check worth
    anything:

    * The **supervisor** registers one over the control pipe — the pipe it
      created and is the only writer of. It mints the id and token itself, one
      pair for each node it is about to start, and gives the token to that
      node's sandbox in the frame that starts it. The token never goes in the
      environment, so it appears neither in ``docker inspect`` nor in what
      ``Bash`` reads from ``env``.
    * The **sandbox** presents that pair on every tool frame it sends over the
      socket, and can do nothing else with this registry: ``register_session``
      is not in ``_TOOL_METHODS``, so a sandbox that can reach this process
      still cannot issue itself a grant.

    **Why this is a dict and not one session.** A graph run starts every node
    whose dependencies are met, so several sandboxes are alive at the same time
    and all of them call here. Were this a single id and token, the second node
    to start would overwrite the first one's, and the first would begin failing
    its tool calls part-way through its turn — with nothing in that node to
    explain why. One entry per session is what lets nodes run concurrently at
    all.

    It is also what lets a node that has finished give up its own grant and
    only its own: ``end`` is told which session ended, so the nodes still
    working keep theirs.

    **What it decides, and what it does not.** A token proves *which* session is
    calling, and no more than that: every registered session may call every
    tool. Per-agent grants (architecture §1.5) would be a rule about what each
    caller may do, applied to the identity this registry establishes.
    """

    def __init__(self):
        self._tokens: Dict[str, str] = {}
        # The pipe and every socket connection touch this from their own
        # threads, and a half-applied registration would authorize the wrong
        # caller.
        self._lock = threading.Lock()

    def register(self, session_id, token) -> None:
        if not isinstance(session_id, str) or not session_id:
            raise GatewaySessionError("register_session requires a session id")
        if not isinstance(token, str) or not token:
            raise GatewaySessionError("register_session requires a token")
        with self._lock:
            self._tokens[session_id] = token

    def end(self, session_id) -> None:
        with self._lock:
            if not isinstance(session_id, str) or session_id not in self._tokens:
                raise GatewaySessionError("end_session for a session that is not registered")
            del self._tokens[session_id]

    def live(self) -> int:
        with self._lock:
            return len(self._tokens)

    def authorize(self, req: dict) -> None:
        """Raise unless this frame carries a live session's own token.

        Called on every frame off the socket, before anything is run, so this is
        the point every credentialed call passes through.

        The two refusals say the same thing on purpose. Which session exists and
        which token belongs to it are both facts a caller is trying to guess at,
        and answering "that session is real but the token is wrong" would
        confirm half the guess.
        """
        with self._lock:
            if not self._tokens:
                raise GatewaySessionError("no session is registered with the gateway")
            session_id = req.get("session_id")
            token = req.get("token")
            known = self._tokens.get(session_id) if isinstance(session_id, str) else None
            if known is None or not isinstance(token, str):
                raise GatewaySessionError("session token is not valid for this gateway")
            # Constant-time, so how long the refusal takes does not report how
            # much of the token was right.
            if not hmac.compare_digest(known, token):
                raise GatewaySessionError("session token is not valid for this gateway")


def _emit_fatal(rid, error: str, peer: str, writer: Optional[IO[str]] = None) -> None:
    """Report an unrecoverable failure and keep serving.

    The worker does not exit on its own. Its creator — the supervisor — reads
    ``fatal`` and tears it down through ``GatewayProcess.close()``, so
    the handle on that side is released rather than left pointing at a corpse.
    """
    log_fatal("gate", error)
    _emit({"rid": rid, "ok": False, "fatal": True, "error": error}, peer, writer)


def _handle_tool_frame(registry, sessions: "_Sessions", req: dict, writer: IO[str]) -> None:
    """Serve one frame that spends the user's credentials.

    Reached only from the socket, and only after the frame proves which session
    is asking. The token is the whole of that proof: this process cannot see
    which container opened the connection, and would not be safer if it could.
    """
    rid = req.get("rid")
    method = req.get("method")

    try:
        sessions.authorize(req)
    except EigenError as e:
        _emit({"rid": rid, "ok": False, "error": str(e)}, _AGENT, writer)
        return

    if method == "describe":
        _emit({"rid": rid, "ok": True, "tools": _describe(registry)}, _AGENT, writer)
        return

    if method == "proxy_http":
        try:
            result = _handle_http_request(req.get("payload", {}))
            _emit({"rid": rid, "ok": True, **result}, _AGENT, writer)
        except EigenError as e:
            if e.recoverable:
                _emit({"rid": rid, "ok": False, "error": str(e)}, _AGENT, writer)
            else:
                _emit_fatal(rid, str(e), _AGENT, writer)
        except Exception as e:
            _emit_fatal(rid, f"unknown: {e!r}", _AGENT, writer)
        return

    tool_name = req.get("tool")
    input_dict = req.get("input")
    if not isinstance(tool_name, str):
        _emit({"rid": rid, "ok": False, "error": "'tool' must be a string"}, _AGENT, writer)
        return
    if not isinstance(input_dict, dict):
        input_dict = {}

    tool = registry.get(tool_name)
    if tool is None:
        _emit({"rid": rid, "ok": False, "error": f"unknown tool: {tool_name}"}, _AGENT, writer)
        return

    try:
        content = tool.call_multimodal(input_dict)
        _emit({"rid": rid, "ok": True, "content": content.to_wire()}, _AGENT, writer)
    except EigenError as e:
        if e.recoverable:
            _emit({"rid": rid, "ok": False, "error": str(e)}, _AGENT, writer)
        else:
            _emit_fatal(rid, str(e), _AGENT, writer)
    except Exception as e:
        _emit_fatal(rid, f"unknown: {e!r}", _AGENT, writer)


class ToolChannel:
    """The socket an agent runtime calls the gateway on.

    Bound on ``127.0.0.1:0`` so the OS picks the port and two installs cannot
    collide; the supervisor asks for the address and passes it to the runtime.
    Loopback is the local-mode form of this — the containerized runtime reaches
    it by the host's address, and Stage 4 replaces both with a Compose name.
    """

    def __init__(self, registry, sessions: "_Sessions", host: str = "127.0.0.1"):
        self._registry = registry
        self._sessions = sessions
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, 0))
        self._sock.listen(8)
        self.host, self.port = self._sock.getsockname()

    def start(self) -> None:
        threading.Thread(target=self._accept_loop, name="gateway-accept", daemon=True).start()

    def _accept_loop(self) -> None:
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return  # the socket is closed; this process is going away
            threading.Thread(
                target=self._serve, args=(conn,), name="gateway-conn", daemon=True
            ).start()

    def _serve(self, conn: socket.socket) -> None:
        """Answer one runtime until it goes away.

        A sandbox vanishing mid-connection is ordinary, not exceptional: a
        container is stopped, or a runtime is killed, and the peer resets
        rather than closing. This gateway outlives every session, so that has
        to end a thread quietly and nothing else.
        """
        with conn:
            try:
                reader = conn.makefile("r", encoding="utf-8")
                writer = conn.makefile("w", encoding="utf-8")
            except OSError:
                return
            try:
                with reader, writer:
                    for raw in reader:
                        if not self._serve_frame(raw, writer):
                            return
            except OSError:
                return

    def _serve_frame(self, raw: str, writer: IO[str]) -> bool:
        """Answer one frame. False ends the connection."""
        line = raw.strip()
        if not line:
            return True
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _emit({"rid": None, "ok": False, "error": "invalid JSON request"}, _AGENT, writer)
            return True

        log_message(_AGENT, "gate", req, "receive")

        method = req.get("method")
        if method not in _TOOL_METHODS:
            # Including ``register_session``. Refusing it here is what makes the
            # channel split a boundary rather than a convention: a sandbox that
            # could register would be a sandbox that could issue itself a grant.
            _emit(
                {
                    "rid": req.get("rid"),
                    "ok": False,
                    "error": f"'{method}' is not served on the tool channel",
                },
                _AGENT,
                writer,
            )
            return True

        try:
            _handle_tool_frame(self._registry, self._sessions, req, writer)
        except OSError:
            return False  # the peer hung up mid-answer
        return True


def main() -> int:
    registry = gateway_default()
    sessions = _Sessions()
    channel = ToolChannel(registry, sessions, host=resolve_bind_host())
    channel.start()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _emit({"rid": None, "ok": False, "error": "invalid JSON request"}, _SUPERVISOR)
            continue

        rid = req.get("rid")
        method = req.get("method")

        log_message(_SUPERVISOR, "gate", req, "receive")

        if method == "ping":
            # Liveness only, so it is the one method that needs no session:
            # the supervisor asks it to decide whether this process came up.
            _emit({"rid": rid, "ok": True, "result": "pong"}, _SUPERVISOR)
            continue

        if method == "needs_unlock":
            # Asked before the first session. The client cannot answer it
            # itself without importing the secret store, and the §4.2 table
            # says the client never sees one — so it asks the process that
            # reads the store instead.
            _emit(
                {"rid": rid, "ok": True, "result": {"needed": secret_store_needs_passphrase()}},
                _SUPERVISOR,
            )
            continue

        if method == "unlock":
            # The passphrase for a keychain file that is encrypted with it.
            # Collected by the client, because that is the only process with a
            # terminal to collect it on, and spent here, because this is the
            # only process that reads the keychain. It travels on this channel
            # rather than the socket for the same reason registration does:
            # the supervisor is the pipe's only writer.
            try:
                unlock_secret_store(str(req.get("passphrase") or ""))
                _emit({"rid": rid, "ok": True, "result": "unlocked"}, _SUPERVISOR)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e)}, _SUPERVISOR)
            continue

        if method == "endpoint":
            # Where a runtime should call. The supervisor asks once and hands
            # the answer to each sandbox it starts.
            _emit(
                {"rid": rid, "ok": True, "result": {"host": channel.host, "port": channel.port}},
                _SUPERVISOR,
            )
            continue

        if method == "register_session":
            try:
                sessions.register(req.get("session_id"), req.get("token"))
                _emit({"rid": rid, "ok": True, "result": "registered"}, _SUPERVISOR)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e)}, _SUPERVISOR)
            continue

        if method == "end_session":
            try:
                sessions.end(req.get("session_id"))
                _emit({"rid": rid, "ok": True, "result": "ended"}, _SUPERVISOR)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e)}, _SUPERVISOR)
            continue

        if method == "shutdown":
            _emit({"rid": rid, "ok": True, "result": "bye"}, _SUPERVISOR)
            return EXIT_OK

        # Anything that spends a credential arrives on the tool channel, with a
        # token. Refusing it here keeps the two routes from converging: a bug
        # that let a sandbox write this pipe must not also hand it the tools.
        _emit(
            {"rid": rid, "ok": False, "error": f"'{method}' is not served on the control channel"},
            _SUPERVISOR,
        )

    return EXIT_OK


if __name__ == "__main__":
    # Here rather than in ``main``: reached only when this module is a real
    # child process, so the tests that drive ``main`` in-process keep their own
    # output mode instead of inheriting a child's.
    force_stream_output()
    main()