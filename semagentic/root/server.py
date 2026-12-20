"""Serve a project editor and manage its server, the running instance of its workflow.

``serve_clients`` owns the editor listener and the project's shared services.
It also starts and stops the server, which handles channel input, conversations
and scheduled runs according to the authored workflow. The shared services
remain available to the editor across server starts.

Each active conversation has its own child
:class:`~semagentic.root.supervisor_process.SupervisorProcess` and outlives
the editor connection. :class:`Root` handles editor requests through a
transport-independent dispatcher. It keeps the task Test session across
editor reconnects.
"""

from __future__ import annotations

import argparse
import itertools
import os
import signal
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - not a POSIX terminal
    # Windows, where this runs inside a WSL2 distribution and therefore has
    # these anyway. Absent means the quit key is simply not offered.
    termios = tty = None

from .. import __version__
from ..constants import AGENT_RUNTIME_IMAGE, PUBLISHED_IMAGES
from ..logger import clear_log, set_output_type, write_entry
from ..runtime.errors import (
    EXIT_ERROR,
    EXIT_FATAL,
    EXIT_OK,
    EigenError,
    GraphError,
    PeerGoneError,
    WorkflowRefused,
    error_code,
)
from ..egress import effective_allowlist
from ..runtime.live_providers import live_provider_class
from ..supervisor.backends import (
    SandboxBackend,
    CONTAINER,
    build_backend,
    gateway_bind_host_for,
)
from ..supervisor.builtin_chat import BuiltinChat
from ..supervisor.channel_driver import ChannelDriver
from ..supervisor.channel_store import (
    channel_problems, create_invite, ensure_channel, read_channel_config, read_channel_state,
    read_chats, set_channel_admission, set_channel_credential, set_channel_max_open_chats, set_channel_memory,
    set_channel_rendering, set_channel_service_url, set_chat_hosting, write_channel_state,
)
from ..supervisor.gateway_process import GatewayProcess
from ..supervisor.launcher import pull_published_images
from ..supervisor.models import local_model_info
from ..supervisor.dispatcher import Dispatcher
from ..supervisor.proxy_process import EgressProxy, egress_proxy_for
from ..supervisor.relay_process import RelayProcess
from ..supervisor.runner import mint_session_token
from ..supervisor.session import INTERACTIVE_NODE, Session, interactive_node  # noqa: F401
from ..supervisor.settings import load_system_settings
from ..supervisor.workspace import (
    DOCS_DIR,
    chat_server_problems,
    grants_needing_review,
    prepare_workflow_code,
    read_graph,
    reset_project as clear_project,
    source_problems,
)
from ..home import semagentic_home
from ..graph.problems import Problem
from ..graph.spec import GraphSpec
from ..graph.workflow_settings import INPUT_LOCAL, Schedule
from . import recurrence
from .conversations import BROWSER_CHANNEL, ConversationSupervisors, new_browser_job_id, scheduled_message
from .events import EventDelivery
from .compaction import Compactor, compaction_schedule
from .memory import (
    forget_user_memory,
    get_user_memory,
    has_visitor_memory,
    list_memory_users,
    memory_settings,
    read_user_memory_fact,
    set_user_memory_profile,
)
from .scheduler import COMPACTION_SCHEDULE, Scheduler
from ..index.embed import embedding_model
from ..memory.files import facts_folder, index_file
from ..mcp.admin import METHODS as MCP_METHODS, McpAdmin, approved_tool_names
from .sources import METHODS as SOURCE_METHODS, SourcesAdmin, build_embedded_index, embedding_model_choices
from .project_file import open_project_import, read_project, write_project_file
from .request_ids import REQUEST_ID_FILE, RequestIds
from .services import RootServices
from .unattended import (
    PASSPHRASE_OPTION,
    StatusWriter,
    last_start,
    read_option_file,
    read_token_file,
    remember_running,
    require_passphrase_store,
    unlock_with_file,
)
from ..relay.message import InboundMessage
from ..relay.spec import ADMIT_ANYONE, CHAT_SERVER, DEFAULT_SECRET_KEYS, MemoryConfig, default_channel_spec
from ..supervisor.transport import (
    SupervisorListener,
    Transport,
)
from .project import (
    claim_first_attach,
    init_project_from_import,
    is_project,
    listen_address,
    lock_project,
    open_project,
)

# Root's record of each schedule, in the project's state folder.
SCHEDULES_FILE = "schedules.json"
# How long one scheduled run may take before it is stopped.
SCHEDULED_RUN_LIMIT_SECONDS = 60 * 60.0
# How many coming runs a schedule's preview lists.
_PREVIEW_COUNT = 3
CALL_METHODS = frozenset({"call_info", "start_call", "end_call"})
SCHEDULE_METHODS = frozenset({"list_schedules", "preview_schedule", "time_zone_offsets", "run_schedule_now", "resume_schedule"})
# The editor's requests about per-user memory: its settings, and the users it keeps.
MEMORY_METHODS = frozenset({"set_channel_memory", "has_visitor_memory", "list_memory_users", "get_user_memory",
                            "read_user_memory_fact", "set_user_memory_profile", "forget_user_memory"})


def scheduled_prompt(schedule: Schedule, started_at: float) -> str:
    """What the scheduled task receives when ``schedule`` starts a run at ``started_at``.

    The time is the schedule's own wall-clock time, so a task working out
    "since the last run" reads it in the zone its author thinks in.
    """
    when = datetime.fromtimestamp(started_at, tz=recurrence.time_zone(schedule.timezone))
    line = f'This run was started by the schedule "{schedule.name}" at {when.isoformat(timespec="minutes")}.'
    message = schedule.message.strip()
    return f"{line}\n\n{message}" if message else line


def gateway_bind_host(backend, proxy: Optional[EgressProxy]) -> str:
    """Where the gateway listens, given who will be connecting to it.

    With a managed proxy in front of a containerized runtime, the only process
    that ever connects to the gateway is the proxy: the sandbox reaches it by
    asking for a tunnel. So the address is the one the proxy can reach this
    machine on — its uplink network's gateway — rather than the one a sandbox
    could have used, which on an internal network is no address at all.

    Without a managed proxy, the container reaches the gateway directly on the
    bridge address.
    """
    if proxy is not None and proxy.managed:
        return proxy.gateway_address()
    return backend.gateway_bind_host()


def gateway_bind_host_for_name(name: str, proxy: Optional[EgressProxy]) -> str:
    """The same decision as :func:`gateway_bind_host`, from the backend's name.

    A server chooses this before it has built anything, and building a backend
    only to ask it one question would leave one made and never used.
    """
    if proxy is not None and proxy.managed:
        return proxy.gateway_address()
    return gateway_bind_host_for(name)


def start_proxy(
    proxy: Optional[EgressProxy],
    gateway: GatewayProcess,
    rid: Optional[int] = None,
    allowlist=None,
) -> None:
    """Start the egress proxy against the gateway that is already running.

    In that order and not the other: the ACL that lets a sandbox tunnel to the
    gateway names the port the OS gave it, which is not known until it has
    bound. Called again after a gateway restart, where it notices the port
    changed and re-renders rather than leaving an ACL pointing at a socket that
    is gone.

    ``allowlist`` is the running workflow's, when there is one. The proxy comes
    up with the editor, so it starts on Semagentic's own hosts and
    :func:`~semagentic.supervisor.proxy_process.apply_workflow_allowlist` sets
    the workflow's policy.
    """
    if proxy is None or not proxy.managed:
        return
    host, port = gateway.get_endpoint(rid)
    proxy.start(host, port, allowlist=effective_allowlist(allowlist))


def _relay_session_id(channel: str) -> str:
    return f"relay/{channel}"


def _relay_cursors(specs) -> dict[str, str]:
    cursors = {}
    for spec in specs:
        cursor = read_channel_state(spec.channel).get("cursor")
        if cursor:
            cursors[spec.key] = str(cursor)
        elif spec.builtin:
            # The local queue is ours from creation, including any messages
            # that arrived before the first poll.
            cursors[spec.key] = "0"
    return cursors


def _relay_proxies(proxy: Optional[EgressProxy], specs, tokens: dict[str, str]) -> dict[str, str]:
    proxies = {}
    for spec in specs:
        if not spec.provider_hosts:
            # An empty proxy allowlist would grant every host. Built-in chat
            # uses only its private socket and gets no proxy grant.
            proxies[spec.key] = ""
            continue
        token = tokens.setdefault(spec.channel, mint_session_token())
        session_id = _relay_session_id(spec.channel)
        if proxy is not None:
            proxy.register_session(
                session_id,
                token,
                channel=spec.channel,
                allowlist=spec.provider_hosts,
            )
            proxies[spec.key] = proxy.gateway_proxy_url(session_id, token)
        else:
            proxies[spec.key] = ""
    return proxies


def _end_relay_proxies(proxy: Optional[EgressProxy], tokens: dict[str, str]) -> None:
    if proxy is None:
        return
    for channel in list(tokens):
        proxy.end_session(_relay_session_id(channel))
    tokens.clear()


def _remember_relay_event(event: dict) -> None:
    kind = event.get("type")
    channel = str(event.get("channel") or "")
    if not channel:
        return
    state = read_channel_state(channel)
    if kind == "cursor":
        state["cursor"] = str(event.get("value") or "")
    elif kind == "channel_state":
        state["last_state"] = str(event.get("state") or "")
        detail = event.get("detail")
        if detail:
            state["detail"] = str(detail)
        else:
            state.pop("detail", None)
    else:
        return
    write_channel_state(channel, state)


def _require_tool_reviews(graph: GraphSpec, params: dict) -> None:
    """Check the saved workflow against editor confirmations before accepting input."""
    grants = grants_needing_review(graph)
    confirmed = params.get("confirmed_bash") if isinstance(params, dict) else None
    approved = approved_tool_names() if any(tool != "Bash" for _, tool in grants) else set()
    problems = []
    for task, tool in sorted(grants):
        if tool == "Bash":
            if not isinstance(confirmed, list) or task not in confirmed:
                problems.append(Problem(
                    "bash_unconfirmed", f"Confirm Bash for task '{task}' in the editor before starting the server.",
                    task=task,
                ))
        elif tool not in approved:
            problems.append(Problem(
                "mcp_unapproved", f"Task '{task}' needs '{tool}'. Review and approve it in the editor or remove it.",
                task=task, tool=tool,
            ))
    if problems:
        raise WorkflowRefused(problems)


def _configure_relay(relay: RelayProcess, proxy: Optional[EgressProxy], tokens: dict[str, str], active: bool,
                     chat_socket: str = "") -> list:
    # The relay and gateway live as long as the project is served, so their
    # keychains stay unlocked across server starts. Channel connections and
    # their proxy grants belong to the active server.
    channel = read_graph().settings.input if active else ""
    # Only the workflow's own channel is read: a setting left from a channel it
    # no longer uses, or one this version no longer has, does not stop it.
    specs = [ensure_channel(channel)] if channel in DEFAULT_SECRET_KEYS else []
    if not specs:
        relay.configure([], cursors={}, proxies={})
        _end_relay_proxies(proxy, tokens)
        return []
    relay.start()
    relay.configure(
        specs,
        cursors=_relay_cursors(specs),
        proxies=_relay_proxies(proxy, specs, tokens),
        **({"chat_socket": chat_socket} if chat_socket else {}),
    )
    return specs


class _RelayKeychain:
    """The relay's copy of the keychain, as the dispatcher's keychain verbs reach it.

    Both methods start the relay first. ``start`` leaves a running relay alone,
    and one that died since the last client attached comes back with its store
    locked, which is then what ``locked`` reports and what the client is
    prompted for.
    """

    def __init__(self, relay: RelayProcess, reconfigure: Callable[[], None]):
        self.relay = relay
        self.reconfigure = reconfigure

    def locked(self) -> bool:
        self.relay.start()
        return self.relay.locked()

    def unlock(self, passphrase: str) -> None:
        self.relay.start()
        if self.relay.unlock(passphrase):
            # A channel configured while the store was locked could not read
            # its credential, and one configured before a passphrase change
            # holds the old one. Configuring again after the unlock fixes both.
            self.reconfigure()


def _new_served_session(
    gateway: GatewayProcess,
    proxy: Optional[EgressProxy],
    conversation_handler: Optional[Callable[[dict], None]] = None,
    conversation_ender: Optional[Callable[[str, Optional[int]], None]] = None,
    server_starter: Optional[Callable[[GraphSpec], Optional[str]]] = None,
    server_stopper: Optional[Callable[[Optional[int]], Optional[str]]] = None,
    project_reset_guard: Optional[Callable[[], Optional[str]]] = None,
    channel_running: Optional[Callable[[str], bool]] = None,
    relay_keychain: Optional["_RelayKeychain"] = None,
    jobs: Optional[Callable[[], dict]] = None,
    project_reset_done: Optional[Callable[[], None]] = None,
    mint_rid: Optional[Callable[[], int]] = None,
    media: Optional[Callable[[str, str], dict]] = None,
    app: Optional[Callable[[str, str, str], dict]] = None,
    schedule_handler: Optional[Callable[[dict], None]] = None,
    server_running: Optional[Callable[[], bool]] = None,
    workflow_saved: Optional[Callable[[], None]] = None,
    call_handler: Optional[Callable[[dict], None]] = None,
    call_audio: Optional[Callable[[dict], None]] = None,
    memory_handler: Optional[Callable[[dict], None]] = None,
    builtin_chat: Optional[BuiltinChat] = None,
) -> Root:
    session = Root(
        build_backend(CONTAINER),
        gateway=gateway,
        proxy=proxy,
        owns_gateway=False,
        # A graph run needs a backend per node it runs at once, so it is given
        # the means to make them rather than the one above, which serves this
        # session itself.
        backend_factory=lambda: build_backend(CONTAINER),
        conversation_handler=conversation_handler,
        conversation_ender=conversation_ender,
        server_starter=server_starter,
        server_stopper=server_stopper,
        project_reset_guard=project_reset_guard,
        channel_running=channel_running,
        relay_keychain=relay_keychain,
        jobs=jobs,
        project_reset_done=project_reset_done,
        mint_rid=mint_rid,
        media=media,
        app=app,
        schedule_handler=schedule_handler,
        server_running=server_running,
        workflow_saved=workflow_saved,
        call_handler=call_handler,
        call_audio=call_audio,
        memory_handler=memory_handler,
        builtin_chat=builtin_chat,
    )
    session.start()
    return session



class Root:
    """Root's own served connection: the gateway it owns, and the session it serves.

    Not a per-conversation supervisor: that is
    :class:`~semagentic.root.supervisor_process.SupervisorProcess`, spawned one
    per conversation by :class:`~semagentic.root.conversations.ConversationSupervisors`.
    This is root's single, reused handle on the browser connection --
    :func:`serve_clients` builds exactly one and wires it to whatever channels
    and jobs are active, but it runs no conversation of its own.

    What is here is what belongs to the *process* rather than to any session —
    the gateway, which is install-lifetime and shared (architecture §3.4), and
    the log, which covers this process's run. A :class:`Session` holds
    everything that belongs to the conversation itself, and outlives the
    connections watching it.

    One session for now, reached through :attr:`session`. The verbs a client
    sends are still the session's, and this delegates to it.
    """

    def __init__(
        self,
        backend: SandboxBackend,
        transport: Optional[Transport] = None,
        gateway: Optional[GatewayProcess] = None,
        owns_gateway: bool = True,
        backend_factory: Optional[Callable[[], SandboxBackend]] = None,
        graph_path: Optional[str] = None,
        proxy: Optional[EgressProxy] = None,
        conversation_handler: Optional[Callable[[dict], None]] = None,
        conversation_ender: Optional[Callable[[str, Optional[int]], None]] = None,
        server_starter: Optional[Callable[[GraphSpec], Optional[str]]] = None,
        server_stopper: Optional[Callable[[Optional[int]], Optional[str]]] = None,
        project_reset_guard: Optional[Callable[[], Optional[str]]] = None,
        channel_running: Optional[Callable[[str], bool]] = None,
        relay_keychain: Optional["_RelayKeychain"] = None,
        jobs: Optional[Callable[[], dict]] = None,
        project_reset_done: Optional[Callable[[], None]] = None,
        mint_rid: Optional[Callable[[], int]] = None,
        media: Optional[Callable[[str, str], dict]] = None,
        app: Optional[Callable[[str, str, str], dict]] = None,
        schedule_handler: Optional[Callable[[dict], None]] = None,
        memory_handler: Optional[Callable[[dict], None]] = None,
        server_running: Optional[Callable[[], bool]] = None,
        workflow_saved: Optional[Callable[[], None]] = None,
        call_handler: Optional[Callable[[dict], None]] = None,
        call_audio: Optional[Callable[[dict], None]] = None,
        builtin_chat: Optional[BuiltinChat] = None,
    ):
        self.builtin_chat = builtin_chat
        self.gateway = gateway or GatewayProcess()
        # The egress proxy has the gateway's lifetime and is owned by whoever
        # owns the gateway, for the same reason: both are install-lifetime, and
        # a session that stopped either would take it from the next one.
        # ``None`` where there is nothing for one to enforce — see
        # :func:`egress_proxy_for`.
        self.proxy = proxy if proxy is not None else egress_proxy_for()
        self.mcp = McpAdmin(self.gateway, self.proxy)
        self.sources = SourcesAdmin(self.gateway, self.proxy)
        # Whether starting and stopping the gateway is this process's to do.
        #
        # True for a supervisor that is the whole of its process's serving: the
        # gateway is install-lifetime, and for that process the install and the
        # session end together. False for one served by a server, where the
        # gateway was started before any client arrived and outlives this
        # session — stopping it there would take the keychain, the egress proxy
        # and the unlocked store away from the next client.
        #
        # It also decides who clears the log, for the same reason: the log
        # covers the run of the process that writes it, and on a server that
        # run is the server's rather than one session's.
        self.owns_gateway = owns_gateway
        self.conversation_handler = conversation_handler
        self.conversation_ender = conversation_ender
        # Each returns an error string to refuse the request with, or ``None``
        # to say it went through -- the same shape a client's own verbs answer
        # with, just decided outside this class.
        self.server_starter = server_starter
        self.server_stopper = server_stopper
        self.project_reset_guard = project_reset_guard
        self.channel_running = channel_running
        # Answers the conversations as they stand: running, frozen and ended.
        self.jobs = jobs
        # Answers one image a conversation's output named, by job and image id.
        self.media = media
        self.app = app
        # Answers the requests in SCHEDULE_METHODS, which are about the
        # schedules root runs rather than about any session.
        self.schedule_handler = schedule_handler
        # Answers the requests in MEMORY_METHODS, which need the conversations
        # and the compaction that root runs.
        self.memory_handler = memory_handler
        self._server_active = False
        self.server_running = server_running or (lambda: self._server_active)
        # Root rearms schedules when their saved definitions change.
        self.workflow_saved = workflow_saved
        # Answers the requests that start and end a voice call.
        self.call_handler = call_handler
        # Told once a reset has emptied the project, which takes every saved
        # conversation's folder with it.
        self.project_reset_done = project_reset_done
        # Two objects, two lifetimes' worth of concerns. The session is one
        # node's — its runtime, its identity at the gateway, what it runs with.
        # The dispatcher is the client seam: the connections watching, the
        # record they are caught up from, and the routing of every verb, most
        # of which are not a session's at all.
        self.session = Session(
            backend,
            gateway=self.gateway,
            backend_factory=backend_factory,
            graph_path=graph_path,
            proxy=self.proxy,
        )
        self.dispatcher = Dispatcher(
            self.session,
            request_handler=self.handle_request,
            gateway=self.gateway,
            transport=transport,
            graph_path=graph_path,
            relay_keychain=relay_keychain,
            first_attach=claim_first_attach,
            # Root numbers every request that arrives. The project's count when
            # it is served; one of its own otherwise.
            mint_rid=mint_rid if mint_rid is not None else itertools.count(1).__next__,
        )
        # Given each frame of a page's audio, on the thread reading the page.
        self.dispatcher.call_audio = call_audio

    # -- what a client asks of this supervisor ------------------------------

    @property
    def backend(self) -> SandboxBackend:
        return self.session.backend

    @property
    def ended(self) -> bool:
        return self.dispatcher.ended

    def attach(self, transport: Transport) -> None:
        self.dispatcher.attach(transport)

    def request_stop(self) -> None:
        self.dispatcher.request_stop()

    def handle_request(self, request: dict) -> None:
        """Route editor requests for the project and its server."""
        if request.get("method") == "list_jobs":
            listing = self.jobs() if self.jobs else {"active": self.server_running(), "jobs": []}
            self.dispatcher.send_result(request.get("rid"), listing)
            return
        if request.get("method") == "get_media":
            self._handle_media(request)
            return
        if request.get("method") == "get_mcp_app":
            self._handle_app(request)
            return
        if request.get("method") in {
            "get_channel", "create_channel_invite", "set_channel_admission", "set_channel_rendering",
            "set_channel_credential", "set_channel_service_url", "set_channel_max_open_chats",
            "set_chat_hosting", "publish_chat", "unpublish_chat", "chat_signin", "revoke_chat_signin", "open_chat",
        }:
            self._handle_channel(request)
            return
        if request.get("method") in MCP_METHODS:
            self._handle_mcp(request)
            return
        if request.get("method") in SOURCE_METHODS:
            self._handle_sources(request)
            return
        if request.get("method") == "delete_node":
            self._handle_delete_node(request)
            return
        if request.get("method") == "local_model_info":
            self._handle_local_model_info(request)
            return
        if request.get("method") == "reset_project":
            self._handle_reset_project(request)
            return
        if request.get("method") in {"start_server", "start_workflow"}:
            self._handle_start_server(request)
            return
        if request.get("method") in {"stop_server", "stop_workflow"}:
            self._handle_stop_server(request)
            return
        if request.get("method") == "end_workflow":
            self._handle_end_conversation(request)
            return
        if request.get("method") == "run_graph" and self.conversation_handler is not None:
            self.conversation_handler(request)
            return
        if request.get("method") in SCHEDULE_METHODS and self.schedule_handler is not None:
            self.schedule_handler(request)
            return
        if request.get("method") in MEMORY_METHODS and self.memory_handler is not None:
            self.memory_handler(request)
            return
        if request.get("method") in CALL_METHODS and self.call_handler is not None:
            self.call_handler(request)
            return
        self.dispatcher.dispatch_request(request, code_locked=self.server_running())
        if request.get("method") == "save_graph" and self.workflow_saved is not None:
            self.workflow_saved()

    def _handle_app(self, request: dict) -> None:
        rid = request.get("rid")
        params = request.get("params")
        try:
            if not isinstance(params, dict) or any(
                not isinstance(params.get(key), str) for key in ("job_id", "call_id", "node")
            ):
                raise EigenError("get_mcp_app needs a job_id, call_id and node", code="root.server.get_mcp_app_needs")
            if params["job_id"]:
                if self.app is None:
                    raise EigenError("this server keeps no app conversations", code="root.server.server_keeps_no_app")
                app = self.app(params["job_id"], params["call_id"], params["node"])
            else:
                app = self.dispatcher.app_result(params["node"], params["call_id"])
            result = self.mcp.read_app(app, rid)
        except EigenError as error:
            self.dispatcher.send_error(rid, str(error), code=error_code(error))
            return
        self.dispatcher._send({
            "rid": rid, "type": "result", "ok": True, "unlogged": True, "result": result,
        }, record=False)

    def _handle_media(self, request: dict) -> None:
        """One image of a conversation, for the page to draw.

        Answered over the WebSocket rather than from an HTTP route: the page's
        static files are served without the token, and an image of a
        conversation carries the same authority as its transcript. Not recorded,
        because the bytes are the image and the transcript already names it.
        """
        rid = request.get("rid")
        params = request.get("params") or {}
        try:
            job_id = params.get("job_id") if isinstance(params, dict) else None
            media_id = params.get("id") if isinstance(params, dict) else None
            if not isinstance(job_id, str) or not isinstance(media_id, str):
                raise EigenError("get_media needs a job_id and an id", code="root.server.get_media_needs_job")
            if self.media is None:
                raise EigenError("this server keeps no conversations", code="root.server.server_keeps_no_conversations")
            result = self.media(job_id, media_id)
        except EigenError as error:
            self.dispatcher.send_error(rid, str(error), code=error_code(error))
            return
        self.dispatcher._send({"rid": rid, "type": "result", "ok": True, "unlogged": True, "result": result},
                              record=False)

    def _handle_channel(self, request: dict) -> None:
        rid = request.get("rid")
        method = request.get("method")
        params = request.get("params") or {}
        try:
            if not isinstance(params, dict):
                raise EigenError("channel settings must be an object", code="root.server.channel_settings_must_object")
            channel = params.get("channel")
            if not isinstance(channel, str) or channel not in DEFAULT_SECRET_KEYS:
                raise EigenError(f"unknown channel: {channel}", code="root.server.unknown_channel")
            spec = read_channel_config(channel)
            running = self.channel_running(channel) if getattr(self, "channel_running", None) else False
            if method == "set_chat_hosting":
                builtin = params.get("builtin")
                if channel != CHAT_SERVER or type(builtin) is not bool or running:
                    raise EigenError("Choose hosting for a stopped chat server.", code="root.server.invalid_hosting")
                spec = set_chat_hosting(builtin)
            if method in {"publish_chat", "unpublish_chat", "chat_signin", "revoke_chat_signin", "open_chat"}:
                chat = self.builtin_chat
                if channel != CHAT_SERVER or not spec or not spec.builtin or not chat or not chat.running:
                    raise EigenError("Start the built-in chat server first.", code="root.server.chat_not_running")
                if method == "publish_chat":
                    chat.publish(params.get("mode"))
                elif method == "unpublish_chat":
                    chat.unpublish()
                elif method == "revoke_chat_signin":
                    chat.revoke_signin(params.get("account"))
                    self.dispatcher.send_result(rid, {})
                    return
                else:
                    if method == "chat_signin":
                        url = chat.signin_link(params.get("account"), connection=params.get("connection"))
                    else:
                        url = chat.url
                    self.dispatcher._send({"rid": rid, "type": "result", "ok": True, "unlogged": True,
                                           "result": {"url": url}}, record=False)
                    return
            if method == "create_channel_invite":
                label = params.get("label", "")
                if not isinstance(label, str) or len(label) > 120:
                    raise EigenError("invite label must be at most 120 characters", code="root.server.invite_label_must_most")
                ensure_channel(channel)
                code, invite = create_invite(channel, label=label.strip())
                self.dispatcher._send({
                    "rid": rid, "type": "result", "ok": True, "unlogged": True,
                    "result": {"code": code, "expires_at": invite.expires_at},
                }, record=False)
                return
            if method == "set_channel_admission":
                admission = params.get("admission")
                if not isinstance(admission, str):
                    raise EigenError("admission must be a string", code="root.server.admission_must_string")
                spec = set_channel_admission(channel, admission)
            if method == "set_channel_rendering":
                if channel == CHAT_SERVER and running:
                    raise EigenError("Stop the chat server before changing its rendering mode.",
                                     code="root.server.chat_rendering_running")
                rendering = params.get("rendering")
                if not isinstance(rendering, str):
                    raise EigenError("rendering must be a string", code="root.server.rendering_must_string")
                spec = set_channel_rendering(channel, rendering)
            if method == "set_channel_credential":
                role, name = params.get("role"), params.get("name")
                if not isinstance(role, str) or not isinstance(name, str):
                    raise EigenError("a credential needs a token role and name", code="root.server.channel_credential_name")
                if running:
                    raise EigenError("stop the server before changing its channel credentials",
                                     code="root.server.channel_credential_running")
                spec = set_channel_credential(channel, role, name.strip() or role)
            if method == "set_channel_service_url":
                url = params.get("service_url")
                if not isinstance(url, str):
                    raise EigenError("the chat server address must be text", code="root.server.service_url_type")
                if running:
                    # The address decides the host the relay's proxy grant names.
                    raise EigenError("stop the server before changing its chat server address",
                                     code="root.server.service_url_running")
                spec = set_channel_service_url(channel, url)
            if method == "set_channel_max_open_chats":
                spec = set_channel_max_open_chats(channel, params.get("max_open_chats"))
            state = read_channel_state(channel)
            channel_spec = spec or default_channel_spec(channel)
            credentials = channel_spec.credential_names()
            managed = getattr(self, "builtin_chat", None) if channel_spec.builtin else None
            self.dispatcher.send_result(rid, {
                "configured": spec is not None,
                "token_present": channel_spec.builtin or all(
                    self.gateway.secret_present(rid, name) for name in credentials.values()
                ),
                "credentials": credentials,
                "admission": channel_spec.admission,
                "rendering": channel_spec.rendering,
                "service_url": channel_spec.service_url,
                "max_open_chats": channel_spec.max_open_chats,
                "allow_from": list(spec.allow_from) if spec else [],
                "running": running,
                "state": state.get("last_state", ""),
                "detail": state.get("detail", ""),
                **({
                    "builtin": channel_spec.builtin,
                    "sharing": managed.status() if managed and managed.running else None,
                    "memory": channel_spec.memory.to_dict(),
                    "embedding_models": embedding_model_choices(self.gateway, rid),
                } if channel == CHAT_SERVER else {}),
            })
        except EigenError as error:
            self.dispatcher.send_error(rid, str(error), code=error_code(error))

    def _handle_local_model_info(self, request: dict) -> None:
        rid = request.get("rid")
        params = request.get("params") or {}
        try:
            if not isinstance(params, dict):
                raise EigenError("model info must be asked for with an object", code="root.server.model_info_must_asked")
            result = local_model_info(
                self.gateway, self.proxy, params.get("model"), params.get("base_url"),
                params.get("max_tokens"), rid,
            )
        except EigenError as error:
            self.dispatcher.send_error(rid, str(error), code=error_code(error))
            return
        self.dispatcher.send_result(rid, result)

    def _handle_mcp(self, request: dict) -> None:
        rid = request.get("rid")
        try:
            if self.server_running() and request.get("method") in {
                "save_mcp_server", "review_mcp_server", "approve_mcp_server",
            }:
                raise EigenError("Stop the server before changing MCP settings or reviewing or approving tools.",
                                 code="root.server.mcp_review_locked")
            result = self.mcp.handle(request.get("method"), request.get("params") or {}, rid)
        except EigenError as error:
            self.dispatcher.send_error(rid, str(error), code=error_code(error))
            return
        self.dispatcher.send_result(rid, result)

    def _handle_sources(self, request: dict) -> None:
        rid = request.get("rid")
        try:
            result = self.sources.handle(request.get("method"), request.get("params") or {}, rid)
        except EigenError as error:
            self.dispatcher.send_error(rid, str(error), code=error_code(error))
            return
        # Not recorded: a listing is what is on disk now, and a page asks for
        # it again while an index is being built. Unlogged when the request
        # was, and for every reply carrying a document's contents.
        self.dispatcher._send({
            "rid": rid, "type": "result", "ok": True, "result": result,
            **({"unlogged": True} if request.get("unlogged") is True or request.get("method") == "read_source_file" else {}),
        }, record=False)

    def _handle_delete_node(self, request: dict) -> None:
        rid = request.get("rid")
        try:
            result = self.sources.delete_node(request.get("params") or {}, self.dispatcher.graph_path,
                                              code_locked=self.server_running())
        except EigenError as error:
            self.dispatcher.send_error(rid, str(error), code=error_code(error))
            return
        self.dispatcher.send_result(rid, result)
        if self.workflow_saved is not None:
            self.workflow_saved()

    def _handle_reset_project(self, request: dict) -> None:
        rid = request.get("rid")
        if self.project_reset_guard is not None:
            error = self.project_reset_guard()
            if error:
                self.dispatcher.send_error(rid, error, code="root.server.reset_refused")
                return
        if self.session.started:
            self.dispatcher.send_error(rid, "end the session before resetting the project",
                                       code="root.server.session_still_open")
            return
        try:
            result = self.reset_project()
        except EigenError as e:
            self.dispatcher.send_error(rid, str(e), code=error_code(e))
            return
        if self.project_reset_done is not None:
            self.project_reset_done()
        self.dispatcher.send_result(rid, result)

    def _handle_end_conversation(self, request: dict) -> None:
        job_id = str((request.get("params") or {}).get("job_id") or "operator")
        if self.conversation_ender is not None:
            self.conversation_ender(job_id, request.get("rid"))
        self.dispatcher.close_workflow(job_id)
        self.dispatcher.send_result(request.get("rid"), {"closed": True})

    def _handle_start_server(self, request: dict) -> None:
        rid = request.get("rid")
        if self.server_running():
            self.dispatcher.send_result(rid, {"active": True})
            return
        # The page asks ``needs_unlock`` and unlocks before it sends this.
        # Checked here too because the server is what enforces it: on a locked
        # store neither the nodes' model calls nor the relay's channels run.
        try:
            locked = self.dispatcher.keychain_locked(rid)
        except EigenError as error:
            self.dispatcher.send_error(rid, str(error), code=error_code(error))
            return
        if locked:
            self.dispatcher.send_error(rid, "unlock the keychain before starting the server",
                                       code="root.server.keychain_locked")
            return
        try:
            error = None
            graph = read_graph(self.dispatcher.graph_path)
            _require_tool_reviews(graph, request.get("params") or {})
            if self.server_starter is not None:
                error = self.server_starter(graph)
            else:
                prepare_workflow_code(graph)
        except WorkflowRefused as refused:
            self.dispatcher.send_error(rid, str(refused), problems=refused.problems, code=error_code(refused))
            return
        except EigenError as failed:
            self.dispatcher.send_error(rid, str(failed), code=error_code(failed))
            return
        if error:
            self.dispatcher.send_error(rid, error, code="root.server.start_refused")
            return
        self._server_active = True
        self.dispatcher.send_result(rid, {"active": True})

    def _handle_stop_server(self, request: dict) -> None:
        error = self.server_stopper(request.get("rid")) if self.server_stopper is not None else None
        if error:
            self.dispatcher.send_error(request.get("rid"), error, code="root.server.stop_refused")
            return
        self._server_active = False
        self.dispatcher.send_result(request.get("rid"), {"active": False})

    def reset_project(self) -> dict:
        """Reset the project's files without leaving the managed proxy on stale mounts."""
        if self.proxy is not None and self.proxy.managed:
            self.proxy.close()
        result = clear_project()
        if self.proxy is not None and self.proxy.managed:
            start_proxy(self.proxy, self.gateway, self.dispatcher.last_rid)
        return result

    # -- the process's own lifecycle ---------------------------------------

    def start(self) -> None:
        """Start what this process owns, then the session it serves.

        The gateway first and once: a gateway that cannot start is a supervisor
        that cannot serve, said before any session exists rather than as a
        puzzling tool failure at some later first tool call.
        """
        if self.owns_gateway:
            # This process writes the log, so this process starts it. A session
            # on a server does not: the log there was started with the server,
            # and truncating it per client would throw away the record of the
            # gateway they all share.
            clear_log()
            self.gateway.start(bind_host=gateway_bind_host(self.session.backend, self.proxy))
            # After the gateway, because the ACL letting a sandbox tunnel to it
            # names the port the gateway has just been given.
            if self.proxy is not None:
                start_proxy(self.proxy, self.gateway)
        self.dispatcher.start()

    def finish(self) -> int:
        """End the session, then what this process owns. Returns its code.

        Strict reverse of :meth:`start`: the session goes before the gateway it
        was calling. A gateway this process did not start is left running — it
        belongs to the server, and the next client is about to need it.
        """
        code = self.dispatcher.finish()
        if self.owns_gateway:
            self.gateway.close(self.dispatcher.last_rid)
            if self.proxy is not None:
                self.proxy.close()
        return code

    def serve(self) -> int:
        """Serve one connection for the whole of this session's life.

        What a supervisor that is its own process does: its client started it,
        so that connection ending is the session ending, and there is no next
        client to keep anything for. A server keeps its sessions instead — see
        :func:`serve_clients`, which attaches connections to one that lives on.
        """
        self.start()
        try:
            return self.dispatcher.serve_one()
        finally:
            self.session.teardown(self.dispatcher.last_rid)
            # Strict reverse of startup: the session goes before the gateway it
            # was calling, and the gateway before this process's own transport.
            # A gateway this supervisor did not start is left running — it
            # belongs to the server, and the next client is about to need it.
            if self.owns_gateway:
                self.gateway.close(self.dispatcher.last_rid)
                if self.proxy is not None:
                    self.proxy.close()
            self._drain_client_logs()
            self.dispatcher.transport.close()

    def _drain_client_logs(self) -> None:
        """Write the client's last entries before this process stops writing.

        The client records receiving the final result only after this process
        has answered it and left the request loop, so that entry arrives with
        nothing left to collect it — the one hop in the system logged as a send
        with no receive.

        Reading on to end-of-file is what collects it. The client closes this
        pipe before waiting for the exit, so the end always comes; a client that
        died instead closes it by dying, which is the same end.

        Entries only. A session that ended fatally leaves this process reading
        here while its client is still working through its own shutdown, and a
        client blocked waiting for an answer never reaches the close that would
        end this loop. So anything that is not an entry ends it instead: the
        transport closes, and the client reads the end of the pipe rather than
        an answer this process is no longer serving.
        """
        while True:
            try:
                msg = self.dispatcher.transport.receive()
            except Exception:
                return  # the pipe is gone, and with it anything still unread
            if msg is None or msg.get("method") != "log":
                return
            write_entry((msg.get("params") or {}).get("entry") or {})




_STOPPING_NOTICE = b"\nstopping: finishing the session in hand, then shutting down.\n"
_FORCE_NOTICE = b"interrupt again to stop without an orderly shutdown.\n"


class _StopSignals:
    """Turn SIGINT and SIGTERM into the two endings this process already has.

    A server is stopped by a signal — Ctrl-C at a shell, SIGTERM from a service
    manager — and Python's default for SIGTERM ends the process where it
    stands, leaving the gateway and the runtime with no parent.

    This handler performs no teardown. It converts a signal into the exit
    conditions the two layers already own, and each layer then ends the way it
    ends every other time:

    * the **listener** is closed, which is how the accept loop learns there
      are no more clients;
    * the **supervisor** is asked to stop through ``request_stop``, which is
      how a session learns it is the last one. What that costs, and when it
      takes effect, is the supervisor's business — this end does not know
      whether a turn is running and does not need to.

    Nothing here touches a transport, a child process or a session. That is
    the point: the teardown sequence in ``Supervisor.serve`` predates the
    accept loop, is the only teardown, and stays the only teardown.

    A second signal restores the default disposition, so a third ends the
    process the way an unhandled interrupt always would. Notices go out with
    ``os.write``, which is a syscall — ``print`` would touch a buffered writer
    the interrupted thread may be holding.
    """

    def __init__(self, listener: SupervisorListener):
        self._listener = listener
        self._supervisor: Optional["Root"] = None
        self._signalled = False
        self._previous: dict = {}

    def serving(self, supervisor: Optional["Root"]) -> None:
        """Note the supervisor to ask, if a signal arrives while it is serving."""
        self._supervisor = supervisor

    def request_stop(self) -> None:
        """Ask the server to stop, whatever asked. Safe to call more than once.

        The two conditions the loops above already own, and nothing else: the
        listener is closed so the accept loop learns there are no more clients,
        and the supervisor is asked to stop so a session learns it is the last.
        No teardown happens here.

        Called from a signal handler and from the quit-key thread, so it takes
        no lock: both callers may pass the flag at once, and the cost of that
        is closing an already-closed listener and setting a flag twice. A lock
        held by a signal handler would be a worse trade.
        """
        if self._signalled:
            return
        self._signalled = True
        self._listener.close()
        supervisor = self._supervisor
        if supervisor is not None:
            supervisor.request_stop()

    def _stop(self, signum, frame) -> None:
        if self._signalled:
            self._restore()
            os.write(2, _FORCE_NOTICE)
            return
        os.write(2, _STOPPING_NOTICE)
        self.request_stop()

    def _restore(self) -> None:
        previous, self._previous = self._previous, {}
        for sig, handler in previous.items():
            signal.signal(sig, handler)

    def __enter__(self) -> "_StopSignals":
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                self._previous[sig] = signal.signal(sig, self._stop)
            except ValueError:
                # Not the main thread, so this process's signals are not ours
                # to take. A caller there is driving the loop itself.
                pass
        return self

    def __exit__(self, *exc) -> None:
        self._restore()


class _QuitKey:
    """Stop the server when the terminal it was started in says ``q``.

    A convenience for the case where somebody is looking at the process they
    started, and nothing more: it converts a keystroke into the same
    ``request_stop`` a signal converts to, so there is still one way to stop
    and one teardown. A server with no terminal — under a service manager, or
    with its input piped — arms nothing and is stopped by SIGTERM as before.

    **cbreak, not raw.** cbreak leaves ``ISIG`` set, so Ctrl-C still raises
    SIGINT rather than arriving here as the byte ``0x03``. That is what keeps
    the two ways to stop independent: adding this one must not quietly take
    the other one away.

    The terminal's settings are restored on the way out. The reader thread is
    a daemon and may still be blocked in its read when that happens, which is
    why it never touches them itself — the thread that changed them is the one
    that puts them back.
    """

    def __init__(self, stop: Callable[[], None]):
        self._stop = stop
        self._fd: Optional[int] = None
        self._saved = None

    @property
    def armed(self) -> bool:
        """Whether a key will actually be read, and so worth telling a user about."""
        return self._saved is not None

    def __enter__(self) -> "_QuitKey":
        if termios is None or tty is None:
            return self
        try:
            if not sys.stdin.isatty():
                return self
            fd = sys.stdin.fileno()
            saved = termios.tcgetattr(fd)
            tty.setcbreak(fd)
        except Exception:
            # No terminal to put in cbreak, or one that will not have it. Not
            # a reason to fail a server whose other way to stop is unaffected.
            return self
        self._fd, self._saved = fd, saved
        threading.Thread(target=self._watch, name="quit-key", daemon=True).start()
        return self

    def _watch(self) -> None:
        while True:
            try:
                key = os.read(self._fd, 1)
            except (OSError, ValueError):
                return  # the terminal went, or its settings were put back
            if not key:
                return  # end of input: nothing more will be typed
            if key in (b"q", b"Q"):
                os.write(2, _STOPPING_NOTICE)
                self._stop()
                return

    def __exit__(self, *exc) -> None:
        fd, saved = self._fd, self._saved
        self._fd, self._saved = None, None
        if fd is None or saved is None:
            return
        try:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        except Exception:
            pass


def serve_clients(
    address: str,
    *,
    token: Optional[str] = None,
    allowed_origins=(),
    passphrase_file: Optional[str] = None,
    start: bool = False,
    status_file: Optional[str] = None,
) -> int:
    """Serve the project editor and host its workflow server.

    While active, the server accepts messages on the configured channel,
    runs schedules, and owns its conversations across editor reconnects.
    Stopping the server suspends conversations and disconnects channels.
    The gateway, relay, and any managed proxy are shared across server
    starts, so starting the server can reuse the editor's keychain unlock.

    Each editor connection is read on its own thread. A signal, the terminal
    quit key, or closing the listener ends the serving loop and shuts down the
    project's processes.

    **Running with nobody at the editor** takes the options in
    :mod:`semagentic.root.unattended`. ``token`` and ``allowed_origins`` go to
    the listener. ``passphrase_file`` unlocks both stores at startup, and again
    when a client connects after the gateway or the relay restarted with its
    store locked. ``start`` starts the server if it was active when the project
    last shut down. ``status_file`` is kept current while the project is served.
    """
    print("Preparing project...", file=sys.stderr, flush=True)
    builtin_chat = BuiltinChat()
    listener = SupervisorListener(address, token=token, allowed_origins=allowed_origins,
                                  visitor_handler=builtin_chat.visitor_response)
    # Root does not retain a process-wide log. Conversation transport entries
    # are routed to their owning instance audit log by ``conversations`` below.
    set_output_type("none")
    gateway = GatewayProcess()
    proxy = egress_proxy_for()
    # Asked once, from the backend name, because the gateway binds its socket
    # at startup and every session here runs on the same kind of backend.
    bind_host = gateway_bind_host_for_name(CONTAINER, proxy)
    # The session being served, kept across connections. A client closing its
    # tab is a detach, so the session it was watching outlives it and the next
    # client attaches to that rather than starting a second one.
    session: Optional[Root] = None
    relay_tokens: dict[str, str] = {}
    # The relay has a configured channel while the server is active and uses
    # an external channel.
    relay_channels: list = []
    channel_driver: Optional[ChannelDriver] = None

    def on_job_event(event: dict) -> None:
        if session is not None:
            session.dispatcher.send_job_event(event)

    root_services = RootServices(gateway, proxy)
    # One count for the whole project, shared by the page's requests and the
    # channels' messages, so a rid names one request wherever it is logged.
    request_ids = RequestIds(semagentic_home() / REQUEST_ID_FILE)
    conversations = ConversationSupervisors(
        service=root_services, relay=None, on_job_event=on_job_event, mint_rid=request_ids.next,
    )
    # Before the relay starts, so a message from a chat frozen by the last run
    # of the server thaws it rather than starting a conversation beside it.
    conversations.restore()
    root_services.route_gateway_log()
    # The server is active after Start server or a successful --start. It
    # accepts chat and channel input and runs schedules.
    server_active = False

    def start_scheduled_run(schedule: Schedule, started_at: float) -> bool:
        if schedule.name == COMPACTION_SCHEDULE:
            return compactor.start_pass()
        # Read from the authored workflow at each run, the same document the
        # run's folder is given a copy of.
        graph = read_graph()
        problems = graph.problems()
        if problems:
            raise EigenError("this workflow cannot run: " + "; ".join(problems), code="root.server.workflow_cannot_run")
        if schedule.task not in graph.scheduled_tasks():
            raise EigenError(f"no task in this workflow has the schedule '{schedule.name}'", code="root.server.no_task_workflow_schedule")
        return conversations.run_scheduled(
            scheduled_message(schedule.name, scheduled_prompt(schedule, started_at)),
            schedule.task,
            SCHEDULED_RUN_LIMIT_SECONDS,
        )

    def event_targets(channel: str) -> list:
        """The chats an event is delivered in, for a server using ``channel``.

        A chat service's are the chats it has admitted a message from, reached
        only while its relay runs. The browser's is its most recently active
        conversation, or a new one when it has none.
        """
        if channel == INPUT_LOCAL:
            return [(BROWSER_CHANNEL, conversations.latest_browser_conversation() or new_browser_job_id())]
        if channel_running(channel):
            return [(channel, chat["conversation"]) for chat in read_chats(channel)]
        return []

    event_delivery = EventDelivery(conversations, graph=read_graph, targets=event_targets,
                                    active=lambda: server_active)
    conversations.on_events = event_delivery.deliver

    def schedule_listing() -> dict:
        try:
            compaction = current_compaction_schedule()
            schedules = read_graph().schedules() + ([compaction] if compaction is not None else [])
        except EigenError:
            schedules = []
        return {"active": server_active, "schedules": scheduler.status(schedules)}

    def push_schedules() -> None:
        if session is not None:
            session.dispatcher.send_job_event({"type": "schedules", **schedule_listing()})

    scheduler = Scheduler(start_scheduled_run, semagentic_home() / SCHEDULES_FILE, on_change=push_schedules)

    def rebuild_memory_index(folder: Path, embedding: str, guard) -> None:
        model = embedding_model(embedding) if embedding else None
        build_embedded_index(gateway, proxy, facts_folder(folder), index_file(folder), model,
                             request_ids.next(), guard=guard)

    compactor = Compactor(conversations, read_graph=read_graph, rebuild=rebuild_memory_index, record=scheduler.record)
    conversations.on_user_opened = compactor.chat_opened

    def scheduled_outcome(name: str, outcome: str, detail: str) -> None:
        # A compaction pass reports one outcome after all its per-user runs.
        if name == COMPACTION_SCHEDULE:
            compactor.compaction_finished(outcome, detail)
        else:
            scheduler.record(name, outcome, detail)

    conversations.on_scheduled_outcome = scheduled_outcome

    def current_compaction_schedule() -> Optional[Schedule]:
        """Only a Chat server workflow with memory enabled has a compaction schedule."""
        if read_graph().settings.input != CHAT_SERVER:
            return None
        return compaction_schedule(memory_settings())

    def arm_schedules() -> None:
        """Arm the workflow schedules and any memory compaction schedule.

        Raises :class:`WorkflowRefused` when the workflow itself cannot run, and
        :class:`GraphError` when a schedule cannot be armed.
        """
        graph = read_graph()
        compaction = current_compaction_schedule()
        schedules = graph.schedules() + ([compaction] if compaction is not None else [])
        if not schedules:
            scheduler.disarm()
            return
        if graph.schedules():
            problems = graph.problems()
            if problems:
                raise WorkflowRefused(problems)
        scheduler.arm(schedules)

    def workflow_saved() -> None:
        if server_active:
            try:
                arm_schedules()
            except EigenError:
                pass  # A save with scheduling problems leaves the existing schedule armed.

    def handle_schedule(request: dict) -> None:
        rid = request.get("rid")
        method = request.get("method")
        params = request.get("params") or {}
        try:
            if method == "list_schedules":
                session.dispatcher.send_result(rid, schedule_listing())
            elif method == "time_zone_offsets":
                names = params.get("timezones")
                if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
                    raise EigenError("timezones must be a list of time-zone names", code="root.server.timezones_must_list_time")
                offsets: dict[str, int] = {}
                problems: dict[str, str] = {}
                now = datetime.now(timezone.utc)
                for name in dict.fromkeys(names):
                    try:
                        offsets[name] = recurrence.standard_offset_minutes(name, now)
                    except GraphError as e:
                        problems[name] = str(e)
                session.dispatcher.send_result(rid, {"offsets": offsets, "problems": problems})
            elif method == "preview_schedule":
                # The schedule as the editor holds it, which may be one it has
                # not saved yet.
                upcoming: list = []
                try:
                    schedule = Schedule.from_data(params.get("schedule"), "this schedule")
                    problem = recurrence.problem(schedule)
                    if not problem:
                        upcoming = [moment.timestamp() for moment in recurrence.upcoming(
                            recurrence.recurrence(schedule), datetime.now(timezone.utc), _PREVIEW_COUNT)]
                except GraphError as e:
                    problem = str(e)
                session.dispatcher.send_result(rid, {"problem": problem, "next": upcoming})
            elif method == "run_schedule_now":
                if not server_active:
                    raise EigenError("start the server before running a schedule", code="root.server.start_workflow_before_running")
                name = str(params.get("name") or "")
                if name == COMPACTION_SCHEDULE:
                    schedule = current_compaction_schedule()
                else:
                    schedule = next((s for s in read_graph().schedules() if s.name == name), None)
                if schedule is None:
                    raise EigenError(f"this workflow has no schedule called '{name}'", code="root.server.workflow_no_schedule_called")
                problem = recurrence.problem(schedule)
                if problem:
                    raise EigenError(f"schedule '{name}': {problem}", code="root.server.schedule")
                session.dispatcher.send_result(rid, {"started": scheduler.run_now(schedule)})
            elif method == "resume_schedule":
                scheduler.resume(str(params.get("name") or ""))
                session.dispatcher.send_result(rid, schedule_listing())
        except EigenError as e:
            session.dispatcher.send_error(rid, str(e), code=error_code(e))

    def memory_listing() -> dict:
        """The accounts shown in System > Visitors."""
        return {"active": server_active, "users": list_memory_users()}

    def handle_memory(request: dict) -> None:
        rid = request.get("rid")
        method = request.get("method")
        params = request.get("params") or {}
        try:
            if not isinstance(params, dict):
                raise EigenError("a memory request must be an object", code="root.server.memory_request_object")
            user_id = params.get("user_id")
            if method == "set_channel_memory":
                data = params.get("memory")
                was = (read_channel_config(CHAT_SERVER) or default_channel_spec(CHAT_SERVER)).memory
                if server_active and MemoryConfig.from_data(data).enabled != was.enabled:
                    # The start check and every conversation's binding are
                    # made with memory on or off as it was at the start.
                    raise EigenError("stop the server before turning memory on or off",
                                     code="root.server.memory_switch_running")
                updated = set_channel_memory(CHAT_SERVER, data)
                gateway.set_memory_embedding(updated.memory.embedding, rid)
                if server_active:
                    arm_schedules()
                result = {"active": server_active}
            elif method == "has_visitor_memory":
                result = {"has_memory": has_visitor_memory()}
            elif method == "list_memory_users":
                result = memory_listing()
            elif method == "get_user_memory":
                result = get_user_memory(user_id)
            elif method == "read_user_memory_fact":
                result = {"text": read_user_memory_fact(user_id, params.get("fact_id"))}
            elif method == "set_user_memory_profile":
                set_user_memory_profile(user_id, params.get("profile"), params.get("profile_revision"))
                result = get_user_memory(user_id)
            elif method == "forget_user_memory":
                forget_user_memory(
                    user_id,
                    end_conversations=lambda user: conversations.end_user(user.chats, rid),
                    stop_compaction=lambda user: compactor.stop_user(user, wait=True),
                )
                result = memory_listing()
            # Not logged and not recorded: replies can carry users' emails,
            # profiles or facts, and Forget visitor must leave no copy of them.
            session.dispatcher._send({"rid": rid, "type": "result", "ok": True, "unlogged": True, "result": result},
                                     record=False)
        except EigenError as e:
            session.dispatcher.send_error(rid, str(e), code=error_code(e))

    def route_browser_conversation(request: dict) -> None:
        if session is None:
            return
        if not server_active:
            session.dispatcher.send_error(request.get("rid"), "start the server before beginning a chat",
                                          code="root.server.workflow_not_running")
            return
        params = request.get("params") or {}
        # Names one browser conversation among possibly several -- the job
        # queue's own identity for it, and this process's conversation key on
        # ``conversations`` right alongside a real channel's.
        job_id = str(params.get("job_id") or "operator")
        inputs = params.get("inputs") or {}
        endpoints = list(inputs)
        if len(endpoints) > 1:
            session.dispatcher.send_error(request.get("rid"), "a server conversation has one open input",
                                          code="root.server.not_one_open_input")
            return
        if endpoints:
            values = inputs[endpoints[0]]
            values = values if isinstance(values, list) else [values]
            text = "\n".join(str(value) for value in values)
            endpoint = str(endpoints[0])
        else:
            open_inputs = read_graph().open_inputs()
            if len(open_inputs) != 1:
                session.dispatcher.send_error(request.get("rid"), "this workflow does not have exactly one open input",
                                              code="root.server.not_one_open_input")
                return
            text = ""
            endpoint = open_inputs[0]
        rid = request.get("rid")
        message = InboundMessage(
            channel="browser",
            conversation=job_id,
            sender="operator",
            message_id=f"browser-{rid}",
            text=text,
            sender_label="operator",
        )
        if conversations.typed_into_call(message):
            session.dispatcher.send_result(rid, {"job_id": job_id, "in_call": True})
            return
        # Answered once the pass is accepted, not when it ends. What the pass
        # does, its end included, reaches the page as updates to the job, the
        # same way a channel job's do.
        try:
            task = read_graph().nodes.get(endpoint.partition(":")[0])
            if task is not None and task.voice_model:
                raise EigenError("this task works only on a call. Press Call to talk to it", code="root.server.voice_task_call_only")
            conversations.submit(message, endpoint, rid)
        except EigenError as e:
            session.dispatcher.send_error(rid, str(e), code=error_code(e))
            return
        session.dispatcher.send_result(rid, {"job_id": job_id})

    def call_info(rid, graph, node: str) -> None:
        """What the page needs before it opens the microphone: the audio's rates."""
        spec = graph.nodes.get(node)
        provider = live_provider_class(spec.voice_model) if spec is not None else None
        if provider is None:
            session.dispatcher.send_error(rid, "this task's voice model is not one this build has", code="root.server.unknown_voice_model")
            return
        session.dispatcher.send_result(rid, {
            "node": node,
            "input_rate": provider.input_rate, "output_rate": provider.output_rate,
        })

    def handle_call(request: dict) -> None:
        if session is None:
            return
        rid = request.get("rid")
        job_id = str((request.get("params") or {}).get("job_id") or "")
        if request.get("method") == "end_call":
            conversations.hang_up(job_id, rid)
            session.dispatcher.send_result(rid, {"job_id": job_id})
            return
        node = str((request.get("params") or {}).get("node") or "")
        if request.get("method") == "call_info" and node:
            # A Test session can place a call with the server stopped.
            call_info(rid, read_graph(), node)
            return
        if not server_active:
            session.dispatcher.send_error(rid, "start the server before starting a call", code="root.server.workflow_not_running")
            return
        graph = read_graph()
        voice = sorted(graph.voice_tasks() & graph.conversation_tasks())
        if not voice:
            session.dispatcher.send_error(rid, "no task in this workflow takes voice calls", code="root.server.no_voice_task")
            return
        if request.get("method") == "call_info":
            call_info(rid, graph, voice[0])
            return
        message = InboundMessage(
            channel="browser",
            conversation=job_id,
            sender="operator",
            message_id=f"browser-{rid}",
            text="",
            sender_label="operator",
        )
        # One call at a time per conversation. A call started during a pass waits
        # for it, like a message would.
        try:
            conversations.submit(message, "", rid, call=voice[0])
        except EigenError as e:
            session.dispatcher.send_error(rid, str(e), code=error_code(e))
            return
        session.dispatcher.send_result(rid, {"job_id": job_id, "node": voice[0]})

    def call_audio(params: dict) -> None:
        conversations.call_audio(str(params.get("job_id") or ""), params.get("data"))

    def end_conversation(job_id: str, rid: Optional[int]) -> None:
        conversations.end_job(job_id, rid)

    def job_snapshot() -> dict:
        return {"active": server_active, "revision": conversations.revision, "jobs": conversations.jobs()}

    map_reads = threading.BoundedSemaphore(4)
    tile_reads = threading.BoundedSemaphore(8)

    def resolve_map(event: dict, slots) -> None:
        conversation = event["conversation"]

        def current():
            spec = read_channel_config(CHAT_SERVER)
            if (server_active and spec and spec.builtin and spec.rendering == "html"
                    and (spec.admission == ADMIT_ANYONE or conversation in spec.allow_from)):
                return conversations.visitor_map(conversation, event["id"])
            return None

        result = {}
        try:
            owner = session
            app = current()
            if owner is not None and app is not None:
                tile = event.get("tile", "")
                document = owner.mcp.read_app(app, request_ids.next(), visitor=True, tile=tile)
                if owner is session and current() is app:
                    field = "image" if tile else "map"
                    result = {field: document[field]}
        except EigenError as error:
            # Only a fixed failure category can cross into the visitor response.
            code = error_code(error)
            if code.startswith("mcp.mapbox."):
                result = {"failure": code.rsplit(".", 1)[-1]}
        except KeyError:
            pass
        finally:
            slots.release()
            relay.send_content(event, result)

    def on_relay_event(event: dict) -> None:
        if event.get("type") in ("visitor_audio", "visitor_hangup"):
            conversations.visitor_call_frame(event)
            return
        if event.get("type") == "content_request":
            # The relay reader also carries messages and end markers.
            slots = tile_reads if event.get("tile") else map_reads
            if slots.acquire(blocking=False):
                threading.Thread(target=resolve_map, args=(event, slots), daemon=True).start()
            else:
                relay.send_content(event, {})
            return
        _remember_relay_event(event)
        if event.get("type") == "channel_state" and session is not None:
            session.dispatcher.send_job_event(event)
        if channel_driver is not None:
            channel_driver.on_event(event)

    relay = RelayProcess(on_event=on_relay_event)
    conversations.relay = relay
    relay_keychain = _RelayKeychain(relay, lambda: configure_channels())

    def channel_running(channel: str) -> bool:
        return any(spec.channel == channel for spec in relay_channels) and relay.is_running()

    def start_builtin_chat(graph, chat) -> None:
        # Use the same single open input that ChannelDriver routes messages to.
        inputs = graph.open_inputs()
        task_name = inputs[0].partition(":")[0] if len(inputs) == 1 else ""
        task = graph.nodes.get(task_name)
        provider = live_provider_class(task.voice_model) if task and task.voice_model else None
        voice = {"input_rate": provider.input_rate, "output_rate": provider.output_rate} if provider else None
        builtin_chat.start(require_signin=chat.memory.enabled, interactive_maps=chat.rendering == "html",
                           task_name=task_name, voice=voice)

    def configure_channels() -> None:
        nonlocal session, channel_driver, relay_channels
        graph = read_graph() if server_active else None
        channel = graph.settings.input if graph is not None else ""
        specs = [ensure_channel(channel)] if channel in DEFAULT_SECRET_KEYS else []
        if specs:
            if session is None:
                session = _new_served_session(
                    gateway,
                    proxy,
                    route_browser_conversation,
                    end_conversation,
                    start_server,
                    stop_server,
                    project_reset_guard=reset_server_guard,
                    channel_running=channel_running,
                    relay_keychain=relay_keychain,
                    jobs=job_snapshot,
                    project_reset_done=conversations.drop_saved,
                    mint_rid=request_ids.next,
                    media=conversations.media,
                    app=conversations.app,
                    schedule_handler=handle_schedule,
                    server_running=lambda: server_active,
                    workflow_saved=workflow_saved,
                    call_handler=handle_call,
                    call_audio=call_audio,
                    memory_handler=handle_memory,
                    builtin_chat=builtin_chat,
                )
            if channel_driver is None:
                channel_driver = ChannelDriver(
                    relay,
                    {spec.key: spec for spec in specs},
                    conversations=conversations,
                )
            else:
                channel_driver.specs = {spec.key: spec for spec in specs}
        elif channel_driver is not None:
            # An empty map disables channel admission.
            channel_driver.specs = {}
        use_builtin = bool(specs and specs[0].builtin)
        conversations.interactive_maps = use_builtin and specs[0].rendering == "html"
        if use_builtin:
            start_builtin_chat(graph, specs[0])
        try:
            relay_channels = _configure_relay(relay, proxy, relay_tokens, active=server_active,
                                              chat_socket=builtin_chat.relay_socket if use_builtin else "")
        finally:
            # Tell the relay to stop polling before closing its private socket.
            if not use_builtin:
                builtin_chat.close()

    def start_server(graph: GraphSpec) -> Optional[str]:
        nonlocal server_active
        # Workflow validation and schedule setup must succeed before the
        # server can take input.
        # A task whose files or index are not here would run without what its
        # author gave it, and nothing in its answers would say so. A channel
        # that cannot connect would take no messages, and say so only in its
        # status line.
        missing = source_problems(graph) + chat_server_problems(graph) + channel_problems(graph.settings.input)
        if missing:
            raise WorkflowRefused(missing)
        conversations.wait_for_ended()
        prepare_workflow_code(graph)
        arm_schedules()
        server_active = True
        try:
            configure_channels()
        except EigenError:
            server_active = False
            scheduler.disarm()
            configure_channels()
            raise
        remember_running(True, confirmed_bash=tuple(sorted(name for name, tool in grants_needing_review(graph)
                                                         if tool == "Bash")))
        return None

    def stop_server(rid: Optional[int]) -> Optional[str]:
        nonlocal server_active
        server_active = False
        remember_running(False)
        # Disarm schedules before freezing conversations so no run starts
        # during server shutdown.
        scheduler.disarm()
        compactor.stop()
        if channel_driver is not None:
            channel_driver.specs = {}
        # Frozen rather than ended, browser and channel alike, so each carries
        # on when its user next writes after the server restarts.
        conversations.freeze_all(rid)
        configure_channels()
        return None

    def reset_server_guard() -> Optional[str]:
        # Stop the server before deleting the workflow it serves.
        if server_active:
            return "stop the server before resetting the project"
        if conversations.active_count() > 0:
            return "there are still running conversations; stop the server before resetting the project"
        # A saved conversation's child may still be stopping in the folder the
        # reset is about to delete.
        conversations.wait_for_ended()
        return None

    def resume_server(previous: dict) -> None:
        """Start the server at launch if requested by ``--start``.

        If the keychain is locked or the workflow cannot run, report the
        problem and keep the editor available. The caller configures the
        relay after this check.
        """
        nonlocal server_active
        rid = request_ids.next()
        if gateway.needs_unlock(rid) or relay.locked():
            print(
                "not starting the server: the keychain is locked. Unlock it in the editor, "
                f"or start with {PASSPHRASE_OPTION}", file=sys.stderr,
            )
            return
        try:
            graph = read_graph()
            _require_tool_reviews(graph, previous)
            if graph.settings.input == CHAT_SERVER:
                problems = chat_server_problems(graph)
                if problems:
                    raise WorkflowRefused(problems)
                chat = ensure_channel(CHAT_SERVER)
                if chat.builtin:
                    start_builtin_chat(graph, chat)
            prepare_workflow_code(graph)
            arm_schedules()
        except EigenError as e:
            builtin_chat.close()
            print(f"not starting the server: {e}", file=sys.stderr)
            return
        server_active = True
        print("started the server because it was active at the last shutdown", file=sys.stderr)

    def status_snapshot() -> dict:
        """What ``--status-file`` holds: enough to tell whether stopping the machine would cost anything."""
        channel = ""
        if server_active:
            try:
                channel = read_graph().settings.input
            except (EigenError, OSError):
                channel = ""
        return {
            "version": __version__,
            "updated": time.time(),
            "server_running": server_active,
            "workflow_running": server_active,  # Alias for existing status readers.
            "input": channel,
            "conversations_running": conversations.active_count(),
            "next_schedule": scheduler.next_due(),
        }

    status_writer: Optional[StatusWriter] = None

    # Armed until shutdown is done, not only while serving. With Python's
    # default handler back in place, one Ctrl-C during shutdown would raise
    # inside the ``finally`` and skip every step after it, the proxy included.
    with _StopSignals(listener) as signals:
        try:
            # Before anything needs them, so the first run shows the download
            # here rather than failing at the proxy or at the first node.
            if PUBLISHED_IMAGES:
                print("Checking Docker images...", file=sys.stderr, flush=True)
            pull_published_images(
                [AGENT_RUNTIME_IMAGE, *([proxy.image] if proxy is not None and proxy.managed else [])]
            )
            # Before the first client, so a gateway that cannot start is reported
            # by the process that failed to start it rather than by whoever
            # happened to connect first.
            print("Starting tool gateway...", file=sys.stderr, flush=True)
            gateway.start(bind_host=bind_host)
            # After it, because the proxy is configured against the port the gateway
            # was just given.
            if proxy is not None and proxy.managed:
                print("Starting egress proxy...", file=sys.stderr, flush=True)
            start_proxy(proxy, gateway)
            if proxy is not None:
                proxy.require_gateway_reachable()
            # Start the relay with the editor so one passphrase at attach
            # opens both stores and relay startup errors surface at launch.
            print("Starting channel relay...", file=sys.stderr, flush=True)
            relay.start()
            # After both are up, because each opens its own copy of the store.
            # A passphrase that does not open it stops the server here, before
            # it says it is listening.
            if passphrase_file is not None:
                require_passphrase_store(gateway, request_ids.next(), passphrase_file)
                unlock_with_file(passphrase_file, gateway, relay, request_ids.next())
            if start and (previous := last_start()) is not None:
                resume_server(previous)
            with _QuitKey(signals.request_stop) as quit_key:
                configure_channels()
                if session is not None:
                    signals.serving(session)
                if status_file is not None:
                    status_writer = StatusWriter(status_file, status_snapshot)
                    status_writer.start()
                # Printed from inside the contexts, so what it says about stopping
                # is what is actually armed rather than what was hoped for.
                print(f"semagentic.root listening on {listener.host}:{listener.port}", file=sys.stderr)
                # The token is in the URL because that is how it reaches a browser:
                # the user opens this, and the page hands it back on the socket it
                # opens. A client that was never given this address cannot have it.
                print(f"  open {listener.url}", file=sys.stderr)
                stop_key = "press q to stop, or Ctrl-C" if quit_key.armed else "press Ctrl-C to stop"
                print(f"  {stop_key}", file=sys.stderr)
                while True:
                    transport = listener.accept()
                    if transport is None:
                        return EXIT_OK
                    # Idempotent while it is running, and a restart for one that
                    # died under the previous client — which is the only thing that
                    # makes a shared gateway safe to depend on. A restarted gateway
                    # has a locked store again, and the next client is asked for
                    # the passphrase, which is the truthful answer.
                    gateway.start(bind_host=bind_host)
                    # A gateway that was restarted is on a different port, so the
                    # proxy's tunnel ACL is re-rendered against the new one rather
                    # than left pointing at a socket that has gone.
                    start_proxy(proxy, gateway)
                    # Idempotent for the same reason as the gateway. A relay that
                    # died comes back with its store locked, and this client is
                    # asked for the passphrase.
                    relay.start()
                    # Unless the passphrase is in a file, and then the store
                    # a restart locked is opened from it before the client
                    # asks. A file that no longer opens it leaves the store
                    # locked, and the client is asked as it would have been.
                    if passphrase_file is not None:
                        try:
                            unlock_with_file(passphrase_file, gateway, relay, request_ids.next())
                        except EigenError as e:
                            print(f"keychain: {e}", file=sys.stderr)
                    if session is not None and session.ended:
                        # Collected here rather than on the thread that ended it:
                        # that thread is one attachment among several, and the
                        # session is not its to bury.
                        code = session.finish()
                        session = None
                        channel_driver = None
                        if code == EXIT_FATAL:
                            return code
                    if session is None:
                        session = _new_served_session(
                            gateway,
                            proxy,
                            route_browser_conversation,
                            end_conversation,
                            start_server,
                            stop_server,
                            reset_server_guard,
                            channel_running,
                            relay_keychain,
                            job_snapshot,
                            conversations.drop_saved,
                            mint_rid=request_ids.next,
                            media=conversations.media,
                            app=conversations.app,
                            schedule_handler=handle_schedule,
                            server_running=lambda: server_active,
                            workflow_saved=workflow_saved,
                            call_handler=handle_call,
                            call_audio=call_audio,
                            memory_handler=handle_memory,
                            builtin_chat=builtin_chat,
                        )
                        signals.serving(session)
                    configure_channels()
                    # On a thread, so this loop goes straight back to accepting.
                    threading.Thread(
                        target=_attach, args=(session, transport), daemon=True
                    ).start()
        except KeyboardInterrupt:
            return EXIT_OK
        finally:
            # Each step runs whatever the ones before it did. The proxy is last
            # and owns the containers and networks most likely to outlive this
            # process, so a failure earlier must not skip it.
            _shut_down([
                # Remove the published status before shutting down the project.
                ("status file", lambda: status_writer.close() if status_writer is not None else None),
                # Finish any editor Test session and revoke its runtime grant.
                ("session", lambda: session.finish() if session is not None else None),
                # Before the conversations, so no run starts while they close.
                ("scheduler", scheduler.disarm),
                ("conversations", conversations.close),
                ("relay", relay.close),
                ("built-in chat", builtin_chat.close),
                ("relay proxy grants", lambda: _end_relay_proxies(proxy, relay_tokens)),
                # Close the gateway and proxy after the sessions they serve.
                ("gateway", lambda: gateway.close(None)),
                ("egress proxy", lambda: proxy.close() if proxy is not None else None),
                ("listener", listener.close),
            ])


def _shut_down(steps: list) -> None:
    """Run each ``(name, step)`` in order, whatever the steps before it raised.

    A failure is reported and the next step runs. This process is exiting, so
    there is nobody to hand the error to, and stopping at it would leave every
    later step's processes, containers and networks running with no owner.
    """
    for name, step in steps:
        try:
            step()
        except Exception as e:
            print(f"shutdown: stopping the {name} failed: {e}", file=sys.stderr)


def _attach(session: "Root", transport: Transport) -> None:
    """Read one connection into a session, and let go of it when it ends.

    Nothing here ends the session. A client's connection dying — cleanly or
    otherwise — is a detach: the runtime, the history and any turn in flight
    stay with the session for whoever attaches next.
    """
    try:
        session.attach(transport)
    except PeerGoneError as e:
        # The connection died in a way that could not be read as an ordinary
        # end. Still only this client's affair.
        print(f"client gone: {e}", file=sys.stderr)
    except Exception as e:
        # This runs on a thread of its own, so an exception escaping here would
        # be lost and take nothing but this attachment with it. Said out loud
        # instead, and the session goes on serving whoever attaches next.
        print(f"attachment ended: {e!r}", file=sys.stderr)


@contextmanager
def _zip_progress():
    """Print archive progress on stderr, updating one line on a terminal."""
    terminal = sys.stderr.isatty()
    last_update = None

    def update(written: int, total: int) -> None:
        nonlocal last_update
        finished = written == total
        now = time.monotonic()
        if 0 < written < total and (not terminal or (last_update is not None and now - last_update < 0.1)):
            return
        filled = 24 * written // total
        bar = "#" * filled + "-" * (24 - filled)
        print(f"Creating ZIP [{bar}] {100 * written // total:3}% ({written}/{total} files)",
              end="\r" if terminal and not finished else "\n", file=sys.stderr, flush=True)
        last_update = now if terminal and not finished else None

    try:
        yield update
    finally:
        if last_update is not None:
            print(file=sys.stderr)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="semagentic",
        description="Author and serve a semagentic workflow project.",
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.required = True

    init = commands.add_parser(
        "init",
        help="make a folder a semagentic project",
        description=(
            "Make DIR a project: a workflow.yaml the editor saves to, a docs/ "
            "folder for what each node runs, and a .semagentic/ folder for what "
            "running it produces. A DIR that is already a project is cleared "
            "first: its workflow, sources, settings and state are deleted, and "
            "its stored secrets are kept. Without --from, every file and folder "
            "inside an existing project is deleted. A project file is what semagentic "
            "export writes. A ZIP restores code and documents. A light YAML "
            "export needs its source files uploaded after import."
        ),
    )
    init.add_argument("directory", metavar="DIR", help="the project folder; created if it does not exist")
    init.add_argument(
        "--from",
        dest="source",
        metavar="FILE",
        default=None,
        help="import a full .zip or light .yaml project export",
    )

    export = commands.add_parser(
        "export",
        help="write a project export",
        description=(
            "Export the project in DIR (default: the current folder) as a ZIP "
            "with code and documents. Use --light to export only the YAML "
            "configuration. Missing destination folders are created. "
            "The output file is replaced if it exists. "
            "Secret values, admitted senders, and generated indexes are excluded."
        ),
    )
    export.add_argument(
        "directory",
        metavar="DIR",
        nargs="?",
        default=".",
        help="the project folder (default: the current folder)",
    )
    export.add_argument(
        "--to",
        dest="target",
        metavar="FILE",
        required=True,
        help="where to write the export (adds .zip, or .yaml with --light, if needed)",
    )
    export.add_argument(
        "-l",
        "--light",
        action="store_true",
        help="export YAML without code bundles or document files",
    )

    serve = commands.add_parser(
        "serve",
        help="serve a project's editor and host its workflow server",
        description="Serve the project in DIR (default: the current folder) and print the editor's URL.",
    )
    serve.add_argument(
        "directory",
        metavar="DIR",
        nargs="?",
        default=".",
        help="the project folder (default: the current folder)",
    )
    # Optional because a project remembers the port it last served on, and
    # picks a free one when that is taken.
    serve.add_argument(
        "--listen",
        metavar="ADDRESS",
        default=None,
        help=(
            "serve clients on this address instead of the project's remembered port. "
            "Loopback only: clients elsewhere reach it through an SSH tunnel."
        ),
    )
    # The options below are for a server nobody watches start, such as one a
    # service manager or a hosting platform starts. Each does nothing unless given.
    serve.add_argument(
        "--allow-origin",
        dest="allowed_origins",
        metavar="ORIGIN",
        action="append",
        default=[],
        help=(
            "also accept the editor's connection from a page served at ORIGIN, such as "
            "https://app.example.com, by a front end that forwards to this address. Repeatable."
        ),
    )
    serve.add_argument(
        "--token-file",
        metavar="FILE",
        default=None,
        help="use the client token in FILE instead of a new one each run. FILE must be readable by its owner only.",
    )
    serve.add_argument(
        PASSPHRASE_OPTION,
        dest="passphrase_file",
        metavar="FILE",
        default=None,
        help=(
            "unlock the secret store with the passphrase in FILE instead of asking in the editor. "
            "FILE must be readable by its owner only."
        ),
    )
    serve.add_argument(
        "--start",
        action="store_true",
        help="start the server at launch if it was active at the last shutdown",
    )
    serve.add_argument(
        "--status-file",
        metavar="FILE",
        default=None,
        help="write the server status to FILE and remove it when serve exits",
    )
    args = parser.parse_args(argv)

    try:
        if args.command == "init":
            existing = is_project(os.path.expanduser(args.directory))
            with open_project_import(args.source) as (imported, documents):
                root = init_project_from_import(
                    args.directory, imported, documents, empty=args.source is None,
                )
                made = "cleared and re-created the" if existing else "created a"
                print(f"{made} semagentic project in {root}", file=sys.stderr)
                for channel, settings in sorted(imported.channels.items()):
                    anyone = settings.admission == ADMIT_ANYONE
                    who = "anyone who can message the bot" if anyone else "invited senders only"
                    print(f"  channel {channel} admits {who}", file=sys.stderr)
                    if settings.service_url:
                        print(f"    it reads its messages from the chat server at {settings.service_url}",
                              file=sys.stderr)
                for server in imported.mcp_servers:
                    sends = f"is sent the secret {server.secret}" if server.secret else "is sent no secret"
                    print(f"  MCP server {server.name} at {server.url} {sends}", file=sys.stderr)
                    print("    review it under System → MCP servers before a task can use it", file=sys.stderr)
                for name in sorted(imported.graph.nodes):
                    for needed in imported.graph.nodes[name].sources:
                        if documents is not None and (documents / name / needed.name).is_dir():
                            if needed.indexed:
                                print(f"  build the index for task {name}'s source {needed.name} on Documents → Index",
                                      file=sys.stderr)
                            continue
                        folder = root / DOCS_DIR / name / needed.name
                        then = ", then build its index on Documents → Index" if needed.indexed else ""
                        print(f"  task {name} needs its source {needed.name}, whose files are not in the export", file=sys.stderr)
                        print(f"    copy them to {folder}, or upload them on Documents → Files{then}", file=sys.stderr)
            print(f"  serve it with: semagentic serve {root}", file=sys.stderr)
            return EXIT_OK

        if args.command == "export":
            root = open_project(args.directory)
            project = read_project()
            if args.light:
                target = write_project_file(project, args.target, light=True)
            else:
                with _zip_progress() as progress:
                    target = write_project_file(project, args.target, progress=progress)
            print(f"exported the project in {root} to {target.absolute()}", file=sys.stderr)
            return EXIT_OK

        # In this order, and before anything resolves a path or an interval.
        # The project says where the settings file is; the settings say where
        # the log goes and what every node is told.
        open_project(args.directory)
        # Read before anything starts, so a file that is missing or that others
        # may read is reported before an image is pulled or a container started.
        # The passphrase is read again when it is spent, and not kept.
        token = read_token_file(args.token_file) if args.token_file else None
        if args.passphrase_file:
            read_option_file(args.passphrase_file, PASSPHRASE_OPTION)
        lock_project()
        load_system_settings()
        return serve_clients(
            listen_address(args.listen),
            token=token,
            allowed_origins=args.allowed_origins,
            passphrase_file=args.passphrase_file,
            start=args.start,
            status_file=args.status_file,
        )
    except EigenError as e:
        print(str(e), file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    main()
