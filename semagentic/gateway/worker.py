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

import base64
import hmac
import http.client
import json
import os
import secrets
import socket
import sys
import threading
import urllib.error
import urllib.request
from contextvars import ContextVar
from dataclasses import replace
from typing import IO, Callable, Dict, List, Optional

from ..logger import force_stream_output, log_fatal, log_message
from ..runtime.tools import ToolRegistry
from ..runtime.errors import (
    EXIT_OK,
    EigenError,
    GatewaySessionError,
    ProviderError,
    SecretStoreError,
    ToolError,
    error_code,
)
from ..runtime.types import ToolResultContent
from ..secrets import (
    SECRET_NAMES,
    custom_stored_name,
    get_secret,
    get_secrets,
    has_secret,
    known_secret_groups,
    secret_name_from_env,
    secret_store_needs_passphrase,
    secret_store_takes_passphrase,
    set_secrets,
    unlock_secret_store,
)
from . import default as gateway_default
from . import doc_search
from . import memory as user_memory
from .bind import resolve_bind_host
from .egress_opener import egress_as, urlopen as egress_urlopen
from .live import LIVE_OPEN, serve_live
from ..graph.spec import DOCUMENT_SEARCH_TOOL, COMPACTION_TOOLS
from ..index.embed import embed_texts
from ..mcp.tools import SessionGrant
from .request_preparer import GatewayRequest


# Who is on the other end of each channel, and the labels ``logger`` uses for
# these hops. Not read off the frame: the pipe's only writer is the supervisor
# and the socket exists for agent runtimes, so the channel already answers it.
_SUPERVISOR = "super"
_AGENT = "agent"

# What the socket will answer to. Everything else — registering a session,
# ending one, stopping this process — is the supervisor's, and reaches this
# process only over the pipe it owns.
_TOOL_METHODS = {"describe", "invoke", "proxy_http", "proxy_http_stream", "mcp_review", "mcp_app", "embed",
                 "memory_context", LIVE_OPEN}

# How long one embedding request may take.
_EMBED_TIMEOUT_SECONDS = 120.0

# How many interactive-app results one session may have waiting for the
# supervisor to take. Each is up to the snapshot limit in ``mcp/apps.py``.
_APPS_PER_SESSION = 4

# The conversation whose frame this thread is answering, stamped on the entries
# this process streams to root. One gateway serves every conversation, and its
# entries arrive at root on a shared pipe drained by a thread with no caller
# above it, so root has nothing else to file them by. Set per frame: the
# control loop reads it off the frame, a tool connection looks it up from the
# session the frame presents. Each thread reads its own value. ``None`` when
# the conversation has no audit log: root would drop its entries, so none are
# made.
_log_tag: ContextVar[Optional[str]] = ContextVar("log_tag", default="")


def _log(sender: str, receiver: str, payload: dict, status: str) -> None:
    tag = _log_tag.get()
    if tag is not None:
        log_message(sender, receiver, payload, status, tag)


def _emit(payload: dict, peer: str, writer: Optional[IO[str]] = None) -> None:
    """Answer whoever asked, on the channel they asked over.

    ``sys.stdout`` is resolved at call time rather than bound as a default, so
    a test that swaps it still sees what this process would have written.
    """
    if not payload.get("unlogged"):
        _log("gate", peer, payload, "send")
    out = sys.stdout if writer is None else writer
    out.write(json.dumps(payload, ensure_ascii=True) + "\n")
    out.flush()


def _build_gateway_request() -> GatewayRequest:
    provider_headers = {}
    anthropic_key = get_secret(secret_name_from_env("ANTHROPIC_API_KEY")) or ""
    if anthropic_key:
        provider_headers["api.anthropic.com"] = {"x-api-key": anthropic_key}

    openai_key = get_secret(secret_name_from_env("OPENAI_API_KEY")) or ""
    if openai_key:
        provider_headers["api.openai.com"] = {"Authorization": f"Bearer {openai_key}"}

    gemini_key = get_secret(secret_name_from_env("GEMINI_API_KEY")) or ""
    if gemini_key:
        provider_headers["generativelanguage.googleapis.com"] = {"x-goog-api-key": gemini_key}

    fireworks_key = get_secret(secret_name_from_env("FIREWORKS_API_KEY")) or ""
    if fireworks_key:
        provider_headers["api.fireworks.ai"] = {"Authorization": f"Bearer {fireworks_key}"}

    mistral_key = get_secret(secret_name_from_env("MISTRAL_API_KEY")) or ""
    if mistral_key:
        provider_headers["api.mistral.ai"] = {"Authorization": f"Bearer {mistral_key}"}

    return GatewayRequest(provider_headers=provider_headers)


def _read_custom_secret(name: str) -> str:
    """The custom secret an MCP server's configuration names, or "" when none is stored.

    Only a custom secret. The name comes from a server's configuration, and a
    built-in name there would send a model key or a channel token to that
    server.
    """
    try:
        stored = custom_stored_name(name)
    except SecretStoreError as e:
        # A name no custom secret can have is a mistake in one server's
        # configuration, not a keychain that cannot be read.
        raise ToolError(str(e))
    return get_secret(stored) or ""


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
    """One request, answered whole. What a caller wanting a document uses."""
    req, timeout, url = _open_upstream(payload)

    try:
        with egress_urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return {"ok": True, "headers": dict(resp.headers.items()), "body": raw.decode("utf-8", "replace")}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
        raise ProviderError(f"HTTP {e.code} from {url}: {detail[:2000]}", code="gateway.worker.http") from e
    except urllib.error.URLError as e:
        raise ProviderError(f"cannot reach {url}: {e.reason}", code="gateway.worker.cannot_reach") from e
    except TimeoutError as e:
        raise ProviderError(_silent(url, timeout), code="gateway.worker.no_answer") from e
    except (OSError, http.client.HTTPException) as e:
        raise ProviderError(_dropped(url, e), code="gateway.worker.connection_dropped") from e


def _post_json(url: str, body: dict) -> dict:
    """Send ``body`` to ``url`` with the user's key for that host, and return the JSON it answers."""
    reply = _handle_http_request(
        {"method": "POST", "url": url, "headers": {}, "body": body, "timeout": _EMBED_TIMEOUT_SECONDS}
    )
    try:
        data = json.loads(reply["body"])
    except ValueError:
        raise ProviderError(f"{url} did not answer with JSON", code="gateway.worker.embedding_not_json")
    if not isinstance(data, dict):
        raise ProviderError(f"{url} did not answer with a JSON object", code="gateway.worker.embedding_not_object")
    return data


def _embed(grant: SessionGrant, texts) -> dict:
    """The vectors of ``texts``, for a session registered to build an index.

    The model is the one the session was registered with over the pipe. A
    sandbox's session names none, so this is not a way for a task to spend the
    user's key on embeddings of its choosing.
    """
    if not grant.embedding:
        raise ToolError("this session was not registered to build an index")
    if not isinstance(texts, list) or not all(isinstance(text, str) for text in texts):
        raise ToolError("'texts' must be a list of strings")
    vectors = embed_texts(grant.embedding, texts, _post_json)
    return {"vectors": [base64.b64encode(vector).decode("ascii") for vector in vectors]}


def _silent(url: str, timeout: float) -> str:
    """The error for an upstream that sent nothing for ``timeout`` seconds.

    Caught by name because urllib does not wrap it: a timeout while waiting for
    the status line or reading the body is raised as the bare ``TimeoutError``.
    Left unnamed it would reach the fatal boundary, and a provider that went
    quiet is an ordinary failure of one request, not of the gateway.
    """
    return f"no response from {url} in {timeout:g} s"


def _open_upstream(payload: dict):
    """The parts of an outbound request both the buffered and streamed paths need."""
    method = payload.get("method")
    url = payload.get("url")
    headers = payload.get("headers") or {}
    body = payload.get("body")
    timeout = float(payload.get("timeout") or 60.0)

    if not isinstance(url, str) or not url:
        raise ProviderError("missing url", code="gateway.worker.missing_url")
    if method not in ("GET", "POST"):
        raise ProviderError(f"unsupported method: {method}", code="gateway.worker.unsupported_method")

    gateway_request = _build_gateway_request()
    prepared = gateway_request.prepare(url, headers=headers)
    if not prepared.valid:
        raise ProviderError(f"invalid outbound URL {url}: {prepared.reason}", code="gateway.worker.invalid_outbound_url")

    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in prepared.headers.items():
        req.add_header(k, v)
    return req, timeout, url


def _dropped(url: str, error: Exception) -> str:
    """What a connection that failed after the request was sent is reported as.

    ``urllib`` wraps a failure to send the request in ``URLError``, but not one
    that happens while waiting for or reading the reply. A model server that
    accepts the connection and then closes it raises one of those, as Docker's
    port forwarding does while the server in its container is still starting.
    """
    return f"the connection to {url} failed: {error!r}"


def _stream_http_request(payload: dict, rid, writer: IO[str], live: Callable[[], bool]) -> None:
    """Proxy one response to the runtime as it arrives, a line at a time.

    The buffered path reads the whole body before it answers, which for a model
    that streams means every token of a turn lands on the runtime at once, when
    the turn is already over. This one writes a frame per line as the line is
    read, so a token reaches the agent loop — and the page watching it — while
    the model is still producing the next.

    Lines rather than byte blocks. Both formats this carries are line-oriented
    (server-sent events, and Ollama's newline-delimited JSON), and a block
    boundary can fall inside a UTF-8 sequence, which would corrupt a character
    for no gain.

    Failure has two shapes here, and they are not the same to the caller. Before
    the first chunk nothing has been promised, so it is an ordinary error frame.
    After one, the runtime is already consuming a stream, so the terminal frame
    carries the failure instead — the stream is always closed by exactly one
    frame saying how it ended.

    ``live`` is asked before each line is relayed. A stream can outlast the
    session that asked for it: the session is ended when its node is torn down,
    and a sandbox that is stopped by removing its container may never reset the
    connection, so writes to it keep succeeding into the socket buffer. Once
    the session has ended the upstream request is closed, which is what stops
    the provider generating, and billing for, a response nobody will read.
    """
    req, timeout, url = _open_upstream(payload)
    started = False
    try:
        with egress_urlopen(req, timeout=timeout) as resp:
            headers = dict(resp.headers.items())
            for raw in resp:
                if not live():
                    error = "the session this stream was for has ended"
                    break
                started = True
                _emit({"rid": rid, "chunk": raw.decode("utf-8", "replace")}, _AGENT, writer)
            else:
                _emit({"rid": rid, "ok": True, "done": True, "headers": headers}, _AGENT, writer)
                return
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace") if hasattr(e, "read") else ""
        error = f"HTTP {e.code} from {url}: {detail[:2000]}"
    except urllib.error.URLError as e:
        error = f"cannot reach {url}: {e.reason}"
    except TimeoutError:
        error = _silent(url, timeout)
    except (OSError, http.client.HTTPException) as e:
        error = _dropped(url, e)
    # Anything else is left to the fatal boundary in _serve_tool_frame. The
    # frame it emits carries no chunk, so a runtime part-way through this stream
    # reads it as the one that ends it, which is what the drain is looking for.

    if started:
        _emit({"rid": rid, "ok": False, "done": True, "error": error, "code": "gateway.worker.stream_failed"}, _AGENT, writer)
    else:
        raise ProviderError(error, code="gateway.worker.stream_failed")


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

    **What a session may call.** A token proves *which* session is calling.
    What that session may call is its :class:`~semagentic.mcp.tools.SessionGrant`, which
    the supervisor sends with the registration: the tool names the node was
    granted, and the approved tools of each MCP server among them. A session
    registered with no grant may call every built-in tool and no MCP tool.
    """

    def __init__(self):
        self._tokens: Dict[str, str] = {}
        # Each session's own proxy address, so a request made for it goes out
        # as it rather than as this process. Held here because this is already
        # the place that knows which session a frame belongs to.
        self._proxies: Dict[str, str] = {}
        # Which conversation each session belongs to. Held here for the same
        # reason the proxy address is: this is already the place that knows
        # which session a frame belongs to, and a tool frame names its session
        # rather than its conversation.
        self._tags: Dict[str, Optional[str]] = {}
        # What each session may call.
        self._grants: Dict[str, SessionGrant] = {}
        # A conversation can register another session from a binding made
        # before the editor changed the project's memory embedding model.
        self._memory_embedding: Optional[str] = None
        # The interactive-app results each session's tool calls produced, by
        # app id, until the supervisor takes them over the pipe. The sandbox is
        # given only the id, so the copy root shows is this process's and not
        # one the sandbox could rewrite on its way past.
        self._apps: Dict[str, Dict[str, dict]] = {}
        # The voice model provider each session may open a session with, which the
        # supervisor names for the nodes with a ``voice`` block, and how to close
        # each one they have open. Ending a session has to close them itself: the
        # proxy checks a tunnel once, when it is opened.
        self._voice: Dict[str, str] = {}
        self._live: Dict[str, List[Callable[[], None]]] = {}
        # The pipe and every socket connection touch this from their own
        # threads, and a half-applied registration would authorize the wrong
        # caller.
        self._lock = threading.Lock()

    def register(self, session_id, token, proxy: str = "", log_tag: Optional[str] = "", tools=None) -> None:
        if not isinstance(session_id, str) or not session_id:
            raise GatewaySessionError("register_session requires a session id", code="gateway.worker.register_session_requires_session")
        if not isinstance(token, str) or not token:
            raise GatewaySessionError("register_session requires a token", code="gateway.worker.register_session_requires_token")
        # Parsed before anything is stored, so a grant that is refused leaves
        # no session behind it.
        grant = SessionGrant.from_wire(tools)
        with self._lock:
            if grant.memory is not None and self._memory_embedding is not None:
                grant.memory = replace(grant.memory, embedding=self._memory_embedding)
            self._tokens[session_id] = token
            self._grants[session_id] = grant
            self._proxies[session_id] = proxy if isinstance(proxy, str) else ""
            self._tags[session_id] = log_tag if isinstance(log_tag, str) or log_tag is None else ""

    def set_memory_embedding(self, embedding: str) -> None:
        """Apply root's setting to searches in open chats and subsequent registrations."""
        if not isinstance(embedding, str):
            raise GatewaySessionError("the memory embedding model must be a name",
                                      code="gateway.worker.memory_embedding")
        with self._lock:
            self._memory_embedding = embedding
            for grant in self._grants.values():
                if grant.memory is not None:
                    grant.memory = replace(grant.memory, embedding=embedding)

    def end(self, session_id) -> None:
        with self._lock:
            if not isinstance(session_id, str) or session_id not in self._tokens:
                raise GatewaySessionError("end_session for a session that is not registered", code="gateway.worker.end_session_session_not")
            del self._tokens[session_id]
            self._proxies.pop(session_id, None)
            self._tags.pop(session_id, None)
            self._grants.pop(session_id, None)
            self._apps.pop(session_id, None)
            self._voice.pop(session_id, None)
            closers = self._live.pop(session_id, [])
        for close in closers:
            close()

    def grant_voice(self, session_id, provider) -> None:
        with self._lock:
            if not isinstance(session_id, str) or session_id not in self._tokens:
                raise GatewaySessionError("grant_voice for a session that is not registered", code="gateway.worker.grant_voice_session_not")
            self._voice[session_id] = str(provider)

    def may_use_voice(self, session_id, provider) -> bool:
        with self._lock:
            return isinstance(session_id, str) and self._voice.get(session_id) == provider

    def keep_live(self, session_id, close: Callable[[], None]) -> bool:
        """Note an open voice model session. False if ``session_id`` has already ended."""
        with self._lock:
            if session_id not in self._tokens:
                return False
            self._live.setdefault(session_id, []).append(close)
            return True

    def drop_live(self, session_id, close: Callable[[], None]) -> None:
        with self._lock:
            held = self._live.get(session_id)
            if held is not None and close in held:
                held.remove(close)

    def keep_app(self, session_id, app: dict) -> str:
        """Hold one app result for ``session_id`` and return the id that names it.

        At most ``_APPS_PER_SESSION`` are held, the oldest dropped first. The
        supervisor takes each one as the tool result that names it goes past,
        so more than one waiting means a sandbox is not passing its ids on.
        """
        app_id = secrets.token_hex(16)
        with self._lock:
            if session_id in self._tokens:
                held = self._apps.setdefault(session_id, {})
                held[app_id] = app
                while len(held) > _APPS_PER_SESSION:
                    del held[next(iter(held))]
        return app_id

    def take_app(self, session_id, app_id) -> dict:
        """The app result ``keep_app`` held under ``app_id``, removed from here."""
        with self._lock:
            held = self._apps.get(session_id) if isinstance(session_id, str) else None
            app = held.pop(app_id, None) if held is not None and isinstance(app_id, str) else None
        if app is None:
            raise GatewaySessionError("this session holds no such interactive app", code="gateway.worker.session_holds_no_such")
        return app

    def tag_for(self, session_id) -> Optional[str]:
        """The conversation this session runs for, or ``""`` if unregistered.

        ``None`` for a session registered without logging.
        """
        with self._lock:
            return self._tags.get(session_id, "")

    def live(self) -> int:
        with self._lock:
            return len(self._tokens)

    def holds(self, session_id) -> bool:
        """Whether ``session_id`` is still registered."""
        with self._lock:
            return isinstance(session_id, str) and session_id in self._tokens

    def grant_for(self, session_id) -> SessionGrant:
        """What this session may call. A session that has ended may call nothing."""
        with self._lock:
            grant = self._grants.get(session_id) if isinstance(session_id, str) else None
        return grant if grant is not None else SessionGrant(allowed=frozenset())

    def proxy_for(self, session_id) -> str:
        """The egress address to make this session's requests through."""
        with self._lock:
            return self._proxies.get(session_id, "") or ""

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
                raise GatewaySessionError("no session is registered with the gateway", code="gateway.worker.no_session_registered_gateway")
            session_id = req.get("session_id")
            token = req.get("token")
            known = self._tokens.get(session_id) if isinstance(session_id, str) else None
            if known is None or not isinstance(token, str):
                raise GatewaySessionError("session token is not valid for this gateway", code="gateway.worker.session_token_not_valid")
            # Constant-time, so how long the refusal takes does not report how
            # much of the token was right.
            if not hmac.compare_digest(known, token):
                raise GatewaySessionError("session token is not valid for this gateway", code="gateway.worker.session_token_not_valid")


def _emit_fatal(rid, error: str, peer: str, writer: Optional[IO[str]] = None, *, code: str) -> None:
    """Report an unrecoverable failure and keep serving.

    The worker does not exit on its own. Its creator — the supervisor — reads
    ``fatal`` and tears it down through ``GatewayProcess.close()``, so
    the handle on that side is released rather than left pointing at a corpse.
    """
    log_fatal("gate", error)
    _emit({"rid": rid, "ok": False, "fatal": True, "error": error, "code": code}, peer, writer)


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
        _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _AGENT, writer)
        return

    # Everything below this line egresses as the session that asked, not as
    # this process. One connection is served on one thread, so the binding
    # covers the whole of this frame's handling and nothing else's.
    session_id = req.get("session_id")
    with egress_as(sessions.proxy_for(session_id)):
        _serve_tool_frame(
            registry, req, rid, method, writer, lambda: sessions.holds(session_id),
            sessions.grant_for(session_id), lambda app: sessions.keep_app(session_id, app),
        )


def _serve_tool_frame(
    registry,
    req: dict,
    rid,
    method,
    writer: IO[str],
    live: Callable[[], bool],
    grant: Optional[SessionGrant] = None,
    keep_app: Optional[Callable[[dict], str]] = None,
) -> None:
    """The work of one authorized frame, with its caller's egress in force.

    ``keep_app`` holds a tool's interactive-app result for the supervisor and
    returns the id the reply carries in its place. Without it the result is
    dropped.

    ``grant`` is what the calling session may call. Every built-in tool is
    described to every session, because the runtime refuses to start on an
    empty catalog and those descriptions are this build's own. An MCP tool is
    described only to a session granted it: its description is a third party's
    text. What a session may *call* is checked for both kinds.
    """
    if grant is None:
        grant = SessionGrant()

    # Offered only to a session whose task has an index and may search it.
    searches = bool(grant.indexes) and grant.permits(DOCUMENT_SEARCH_TOOL)

    if method == "describe":
        tools = _describe(registry) + grant.describe()
        if searches:
            tools.append(doc_search.describe(grant.indexes))
        if grant.memory is not None:
            tools.extend(user_memory.describe(grant.memory))
        _emit({"rid": rid, "ok": True, "tools": tools}, _AGENT, writer)
        return

    if method in ("mcp_review", "mcp_app", "embed", "memory_context"):
        try:
            if method == "embed":
                result = _embed(grant, req.get("texts"))
            elif method == "memory_context":
                # The part of the system prompt the memory tools come with,
                # read once when the session starts.
                if grant.memory is None:
                    raise GatewaySessionError("this session has no memory grant",
                                              code="gateway.worker.no_memory_grant")
                result = user_memory.session_context(grant)
            elif method == "mcp_review":
                result = grant.review_tools(_read_custom_secret)
            else:
                result = grant.read_app(req.get("tool"), req.get("hash"), _read_custom_secret,
                                        map_request=req.get("map_request"))
            _emit({
                "rid": rid, "ok": True, "result": result,
                **({"unlogged": True} if method != "mcp_review" else {}),
            }, _AGENT, writer)
        except EigenError as e:
            if e.recoverable:
                _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _AGENT, writer)
            else:
                _emit_fatal(rid, str(e), _AGENT, writer, code=error_code(e))
        except Exception as e:
            _emit({"rid": rid, "ok": False, "error": f"unknown: {e!r}", "code": "gateway.worker.unexpected"}, _AGENT, writer)
        return

    if method in ("proxy_http", "proxy_http_stream"):
        try:
            if method == "proxy_http_stream":
                _stream_http_request(req.get("payload", {}), rid, writer, live)
            else:
                result = _handle_http_request(req.get("payload", {}))
                _emit({"rid": rid, "ok": True, **result}, _AGENT, writer)
        except EigenError as e:
            if e.recoverable:
                _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _AGENT, writer)
            else:
                _emit_fatal(rid, str(e), _AGENT, writer, code=error_code(e))
        except Exception as e:
            # Fatal here and recoverable for a tool call below, because this one
            # may already have written chunks: the stream's contract is that
            # exactly one frame closes it, and only the fatal frame is read as
            # that by a runtime part-way through a drain.
            _emit_fatal(rid, f"unknown: {e!r}", _AGENT, writer, code="gateway.worker.unexpected")
        return

    tool_name = req.get("tool")
    input_dict = req.get("input")
    if not isinstance(tool_name, str):
        _emit({"rid": rid, "ok": False, "error": "'tool' must be a string", "code": "gateway.worker.tool_not_string"}, _AGENT, writer)
        return
    if not isinstance(input_dict, dict):
        input_dict = {}

    # Checked here as well as in the runtime, which shares its sandbox with
    # whatever the model makes ``Bash`` do and so can be skipped.
    if not grant.permits(tool_name):
        _emit(
            {"rid": rid, "ok": False, "error": f"'{tool_name}' is not one of this node's tools", "code": "gateway.worker.tool_not_granted"},
            _AGENT,
            writer,
        )
        return

    tool = registry.get(tool_name)
    search = tool_name == DOCUMENT_SEARCH_TOOL and searches
    # ``permits`` passed it, so the grant holds memory and this tool.
    remembers = tool_name in COMPACTION_TOOLS
    if tool is None and tool_name not in grant.tools and not search and not remembers:
        _emit({"rid": rid, "ok": False, "error": f"unknown tool: {tool_name}", "code": "gateway.worker.unknown_tool"}, _AGENT, writer)
        return

    try:
        if search:
            content = doc_search.search(grant.indexes, input_dict, _post_json)
        elif remembers:
            content = user_memory.invoke(grant, tool_name, input_dict, _post_json)
        elif tool is not None:
            content = tool.call_multimodal(input_dict)
        else:
            content = grant.call(tool_name, input_dict, _read_custom_secret)
        _emit({
            "rid": rid, "ok": True, "content": content.to_wire(),
            **({"app": {"id": keep_app(content.app)}} if content.app is not None and keep_app else {}),
        }, _AGENT, writer)
    except EigenError as e:
        if e.recoverable:
            _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _AGENT, writer)
        else:
            _emit_fatal(rid, str(e), _AGENT, writer, code=error_code(e))
    except Exception as e:
        # A tool raising something it does not describe is a defect in that tool,
        # not a gateway that can no longer say what state it is in: one frame
        # failed and this process is intact. So the turn is told and the session
        # lives, because what reaches a tool is in part what a model chose to
        # send, and a bad argument must not be able to end a conversation. A
        # failure that really does end one says so as an unrecoverable
        # ``EigenError`` above. ``_emit`` logs the frame, so the repr is on the
        # record either way.
        _emit({"rid": rid, "ok": False, "error": f"unknown: {e!r}", "code": "gateway.worker.unexpected"}, _AGENT, writer)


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
                        if not self._serve_frame(raw, writer, reader, conn):
                            return
            except OSError:
                return

    def _serve_frame(self, raw: str, writer: IO[str], reader: IO[str], conn: socket.socket) -> bool:
        """Answer one frame. False ends the connection."""
        line = raw.strip()
        if not line:
            return True
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _emit({"rid": None, "ok": False, "error": "invalid JSON request", "code": "gateway.worker.invalid_json_request"}, _AGENT, writer)
            return True

        # From the session rather than from the frame: a sandbox declaring its
        # own conversation could file its entries in somebody else's log. The
        # session was registered over the pipe, which only the supervisor writes.
        _log_tag.set(self._sessions.tag_for(req.get("session_id")))
        logged = req
        if req.get("method") == "mcp_app" and "map_request" in req:
            logged = {k: v for k, v in req.items() if k != "map_request"}
        _log(_AGENT, "gate", logged, "receive")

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
                    "code": "gateway.worker.not_served_tool_channel",
                },
                _AGENT,
                writer,
            )
            return True

        if method == LIVE_OPEN:
            # The connection is the session's from here on, so nothing more is
            # served on it.
            serve_live(
                req, self._sessions, reader, writer, conn,
                lambda reply: _emit(reply, _AGENT, writer),
                lambda name: get_secret(secret_name_from_env(name)) or "",
            )
            return False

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
            _emit({"rid": None, "ok": False, "error": "invalid JSON request", "code": "gateway.worker.invalid_json_request"}, _SUPERVISOR)
            continue

        rid = req.get("rid")
        method = req.get("method")

        # Declared by the supervisor on the frame, which is safe here because
        # this pipe has one writer: root itself. The tool channel takes no such
        # declaration -- see ``_serve_frame``.
        _log_tag.set(None if req.get("log") is False else str(req.get("log_tag") or ""))
        _log(_SUPERVISOR, "gate", req, "receive")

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
                _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _SUPERVISOR)
            continue

        if method == "secrets_status":
            # What the "Manage secrets" dialog needs before it draws anything:
            # the fields to offer, and whether opening it should ask for a
            # passphrase first.
            _emit(
                {
                    "rid": rid,
                    "ok": True,
                    "result": {
                        "groups": known_secret_groups(),
                        "takes_passphrase": secret_store_takes_passphrase(),
                        "has_stored": not secret_store_needs_passphrase() and any(get_secrets().values()),
                    },
                },
                _SUPERVISOR,
            )
            continue

        if method == "secret_present":
            # Whether one secret is stored, built-in or custom, and nothing
            # about its value.
            name = str(req.get("name") or "")
            try:
                stored = secret_name_from_env(name) if name in SECRET_NAMES else custom_stored_name(name)
            except SecretStoreError as e:
                _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _SUPERVISOR)
                continue
            _emit({"rid": rid, "ok": True, "result": {"present": has_secret(stored)}}, _SUPERVISOR)
            continue

        if method == "get_secrets":
            # Read only after the dialog has unlocked the store (or the store
            # takes no passphrase), so a value reaching this reply is one the
            # caller is already entitled to see.
            _emit({"rid": rid, "ok": True, "result": {"values": get_secrets()}}, _SUPERVISOR)
            continue

        if method == "set_secrets":
            # Written from the dialog's fields as a whole set: a blank field
            # clears that secret, so resetting every field and calling this is
            # how all of them are removed. A passphrase that does not unlock
            # the store leaves every secret untouched, which is what makes
            # this fatal-free — the client retries with the field it typed
            # wrong rather than losing the connection over it.
            try:
                raw_values = req.get("values")
                values = raw_values if isinstance(raw_values, dict) else {}
                stored = set_secrets(values, str(req.get("passphrase") or ""))
                _emit({"rid": rid, "ok": True, "result": {"secrets_stored": stored}}, _SUPERVISOR)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _SUPERVISOR)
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
                sessions.register(
                    req.get("session_id"),
                    req.get("token"),
                    req.get("proxy") or "",
                    _log_tag.get(),
                    req.get("tools"),
                )
                _emit({"rid": rid, "ok": True, "result": "registered"}, _SUPERVISOR)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _SUPERVISOR)
            continue

        if method == "set_memory_embedding":
            try:
                sessions.set_memory_embedding(req.get("embedding"))
                _emit({"rid": rid, "ok": True, "result": "updated"}, _SUPERVISOR)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _SUPERVISOR)
            continue

        if method == "end_session":
            try:
                sessions.end(req.get("session_id"))
                _emit({"rid": rid, "ok": True, "result": "ended"}, _SUPERVISOR)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _SUPERVISOR)
            continue

        if method == "grant_voice":
            try:
                sessions.grant_voice(req.get("session_id"), req.get("provider"))
                _emit({"rid": rid, "ok": True, "result": "granted"}, _SUPERVISOR)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _SUPERVISOR)
            continue

        if method == "take_mcp_app":
            # On the pipe and not the socket: the sandbox that made the call
            # holds the app's id, and could otherwise read back the copy it is
            # kept from rewriting.
            try:
                app = sessions.take_app(req.get("session_id"), req.get("app_id"))
                _emit({"rid": rid, "ok": True, "result": app}, _SUPERVISOR)
            except EigenError as e:
                _emit({"rid": rid, "ok": False, "error": str(e), "code": error_code(e)}, _SUPERVISOR)
            continue

        if method == "shutdown":
            _emit({"rid": rid, "ok": True, "result": "bye"}, _SUPERVISOR)
            return EXIT_OK

        # Anything that spends a credential arrives on the tool channel, with a
        # token. Refusing it here keeps the two routes from converging: a bug
        # that let a sandbox write this pipe must not also hand it the tools.
        _emit(
            {"rid": rid, "ok": False, "error": f"'{method}' is not served on the control channel",
             "code": "gateway.worker.not_served_control_channel"},
            _SUPERVISOR,
        )

    return EXIT_OK


if __name__ == "__main__":
    # Here rather than in ``main``: reached only when this module is a real
    # child process, so the tests that drive ``main`` in-process keep their own
    # output mode instead of inheriting a child's.
    force_stream_output()
    main()
