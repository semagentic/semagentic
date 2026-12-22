"""The tool gateway as a child process of the supervisor.

This is a handle on a process, not a way to call it. It can start the gateway,
register sessions with it, revoke one of them and stop it — and it has no method
that spends a credential, because the supervisor has no business spending one.
A runtime reaches the gateway on its own connection, through
:class:`~semagentic.runtime.socket_gateway_link.SocketGatewayLink`.

The two routes are what make registration safe. This process created the pipe
below and is its only writer, so a frame arriving on it came from the
supervisor by construction. That is why the gateway will honour
``register_session`` there and nowhere else: registration is how tokens come to
exist, so anything able to ask for one could issue itself a grant.
"""

from __future__ import annotations

import base64
import binascii
import json
import secrets
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager
from typing import Callable, Iterator, List, Optional, Sequence, Set, Tuple

from ..gateway.bind import DEFAULT_BIND_HOST, bind_host_argv

from ..conversation_log import audited, current_tag
from ..graph.spec import valid_node_name
from ..index.store import index_path
from ..logger import log_message, message_entry, write_entry
from ..mcp.spec import McpServerSpec
from ..mcp.store import session_grant
from ..memory.grant import MemoryGrant
from ..runtime.errors import FatalError, GatewayClientError, reply_code
from .log_drain import LogDrain

# How long a review waits for the gateway's answer. Longer than the gateway
# gives the server, so the gateway's own error is the one that is reported.
_REVIEW_TIMEOUT_SECONDS = 300.0
# How long a build waits for the vectors of one batch of chunks. Longer than
# the gateway gives the embedding model, for the same reason.
_EMBED_TIMEOUT_SECONDS = 150.0
# How long the editor waits for a model server to describe its model.
_MODEL_LISTING_TIMEOUT_SECONDS = 10.0

# The labels ``logger`` uses for these hops, so one log reads end to end:
# cli -> super -> gate, with agent -> gate alongside on the other route.
_SUPERVISOR = "super"
_GATEWAY = "gate"

# How long to let a child answer ``shutdown`` before giving up on its reply and
# stopping it outright.
SHUTDOWN_REPLY_TIMEOUT = 2.0


def read_last_reply(proc: subprocess.Popen, sender: str, receiver: str) -> None:
    """Read and log a child's answer to ``shutdown``.

    Both children answer and then exit, so waiting for the exit first means the
    reply is already sitting in the pipe and this read cannot block on a child
    that is wedged mid-work. A child still running after the timeout is left for
    the caller to terminate, unread.

    Without this the supervisor writes ``shutdown`` and never reads what comes
    back, which leaves the last frame of every session logged as a send with no
    matching receive — while ``end_session`` on the same rid pairs, because it
    goes through :meth:`GatewayProcess._call`, which does read.
    """
    try:
        proc.wait(timeout=SHUTDOWN_REPLY_TIMEOUT)
    except subprocess.TimeoutExpired:
        return
    if proc.stdout is None:
        return
    try:
        line = proc.stdout.readline()
    except (OSError, ValueError):
        return  # the pipe closed with the child
    if not line.strip():
        return  # it exited without answering; nothing to record
    try:
        reply = json.loads(line)
    except json.JSONDecodeError:
        return
    log_message(sender, receiver, reply, "receive")


class GatewayProcess:
    """A gateway worker running as a separate OS process.

    Started once by the supervisor and shared by every session, so the keychain
    is opened once rather than per turn, and a failure to start is a startup
    failure rather than a mysterious tool error later.
    """

    def __init__(self, command: Optional[List[str]] = None):
        self.command = command or [sys.executable, "-m", "semagentic.gateway.worker"]
        self._proc: Optional[subprocess.Popen] = None
        # Every session registered here and not yet ended. Several at a time,
        # because a graph run schedules independent nodes at the same time and
        # each is its own session with its own grant.
        self._sessions: Set[str] = set()
        self._log_drain: Optional[LogDrain] = None
        self._log_writer: Optional[Callable[[dict], None]] = None
        # One pipe, and now several threads with a session to register or
        # revoke. A frame and its reply have to stay together: two writers
        # interleaving would leave each thread reading the other's answer, and
        # the id check below would turn that into a spurious mismatch.
        self._pipe = threading.Lock()

    # -- lifecycle: the supervisor's half ---------------------------------

    def start(self, bind_host: str = DEFAULT_BIND_HOST) -> None:
        """Start the gateway. Idempotent.

        Explicit rather than lazy: the architecture makes the gateway
        install-lifetime (§3.4), so the supervisor brings it up before any
        session exists and finds out immediately if it cannot.

        ``bind_host`` comes from the backend, which is the only thing that
        knows whether the runtime will be connecting from inside a container.
        It is appended to the command rather than put in the environment: a
        variable a shell could also set would let something outside this
        install decide who can reach the gateway, and the worker could not tell
        the two apart. A caller who supplied its own command receives the flag
        the same way.
        """
        if self.is_running():
            return
        try:
            self._proc = subprocess.Popen(
                self.command + bind_host_argv(bind_host),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                # Captured rather than inherited: this is the gateway's log
                # channel, and letting it reach the terminal directly would put
                # a second writer in front of the same output.
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                # setsid, so a terminal's Ctrl-C reaches the supervisor and not
                # this process. When it stops is the supervisor's to sequence.
                start_new_session=True,
            )
        except OSError as e:
            raise GatewayClientError(f"failed to start gateway worker: {e}", code="supervisor.gateway_process.failed_start_gateway_worker")

        self._log_drain = LogDrain(self._proc.stderr, name=_GATEWAY, write=self._write_entry)
        self._log_drain.start()

    def set_log_writer(self, write: Optional[Callable[[dict], None]]) -> None:
        """Route gateway transport entries to the active conversation audit log."""
        self._log_writer = write

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def pid(self) -> Optional[int]:
        return self._proc.pid if self._proc is not None else None

    def ping(self) -> bool:
        resp = self._call({"method": "ping"})
        return bool(resp.get("ok") and resp.get("result") == "pong")

    def get_endpoint(self, rid: Optional[int]) -> Tuple[str, int]:
        """Where a runtime should call this gateway.

        The gateway binds port 0 and the OS chooses, so this is the only way to
        learn the address; the supervisor asks once and hands the answer to
        each sandbox it starts.
        """
        resp = self._call({"rid": rid, "method": "endpoint"})
        self._raise_for_status(resp, "gateway would not report its endpoint")
        result = resp.get("result") or {}
        host, port = result.get("host"), result.get("port")
        if not isinstance(host, str) or not isinstance(port, int):
            raise GatewayClientError("gateway reported no usable endpoint", code="supervisor.gateway_process.gateway_reported_no_usable")
        return host, port

    def needs_unlock(self, rid: int) -> bool:
        """Whether the gateway's secret store is waiting for a passphrase."""
        resp = self._call({"rid": rid, "method": "needs_unlock"})
        self._raise_for_status(resp, "gateway would not report its keychain state")
        return bool((resp.get("result") or {}).get("needed"))

    def unlock(self, passphrase: str, rid: int) -> None:
        """Hand the gateway the passphrase for a locked keychain file.

        Passed through rather than used: this process reads no secret, and
        keeps no copy of what unlocks one. The gateway either opens its store
        with it or reports why it could not.
        """
        resp = self._call({"rid": rid, "method": "unlock", "passphrase": passphrase})
        self._raise_for_status(resp, "gateway could not unlock the keychain")

    def secrets_status(self, rid: int) -> dict:
        """What the "Manage secrets" dialog needs before it draws anything:
        the fields to offer, and whether the store takes a passphrase at all.
        """
        resp = self._call({"rid": rid, "method": "secrets_status"})
        self._raise_for_status(resp, "gateway would not report the keychain status")
        result = resp.get("result") or {}
        return {
            "groups": list(result.get("groups") or []),
            "takes_passphrase": bool(result.get("takes_passphrase")),
            "has_stored": bool(result.get("has_stored")),
        }

    def secret_present(self, rid: int, name: str) -> bool:
        """Ask the gateway whether the secret set as ``name`` is stored, without reading it."""
        resp = self._call({"rid": rid, "method": "secret_present", "name": name})
        self._raise_for_status(resp, f"gateway would not report whether {name} is stored")
        return bool((resp.get("result") or {}).get("present"))

    def get_secrets(self, rid: int) -> dict:
        """Every secret's current value: built-in ones by env var name, custom ones by their own.

        Called only once the store is unlocked (or takes no passphrase at
        all): this process holds no secret itself, only the gateway that
        decrypts them.
        """
        resp = self._call({"rid": rid, "method": "get_secrets"})
        self._raise_for_status(resp, "gateway could not read the stored secrets")
        return dict((resp.get("result") or {}).get("values") or {})

    def set_secrets(self, values: dict, passphrase: str, rid: int) -> bool:
        """Write the "Manage secrets" dialog's fields to the gateway's keychain.

        Passed through rather than held: this process keeps neither the field
        values nor the passphrase past the call, and the gateway is the one
        process that reads the store they land in.
        """
        resp = self._call({"rid": rid, "method": "set_secrets", "values": values, "passphrase": passphrase})
        self._raise_for_status(resp, "gateway could not store the secrets")
        return bool((resp.get("result") or {}).get("secrets_stored"))

    def register_session(
        self,
        session_id: str,
        token: str,
        rid: Optional[int],
        proxy: str = "",
        allowed_tools: Optional[list] = None,
        disallowed_tools: Optional[list] = None,
        node: str = "",
        indexes: Sequence[str] = (),
        memory: Optional[MemoryGrant] = None,
        visitor: str = "",
    ) -> None:
        """Tell the gateway a session exists, what will prove it, and what it may call.

        ``allowed_tools`` and ``disallowed_tools`` are the node's own lists.
        The approved tools of each MCP server the node may use are added here,
        from the user's store: every path that registers a session ends in
        this call, in root, which is the process that keeps that store.

        ``indexes`` names the source folders of ``node`` that are indexed. The
        file of each is named here, from the node's name, so a session is
        granted its own node's indexes whatever the caller says about files.

        ``memory`` is the one visitor's memory the session reads and writes. Root
        gives it only to the task it bound that visitor to.

        Called before the runtime can make its first call. The token is the
        gateway's whole answer to "who is asking" once a sandbox is calling it
        over a socket, so this must reach the gateway first or that sandbox's
        first tool call is correctly refused.

        The token is not kept here. This end issues one and hands it to the
        runtime that will present it; holding a copy afterwards would be a
        second place to leak it from and no use to anybody.
        """
        # Each becomes part of a file's path, and a child supervisor sent them.
        if indexes and not all(valid_node_name(name) for name in (node, *indexes)):
            raise GatewayClientError("an index is named by a task and a source folder", code="supervisor.gateway_process.index_names_invalid")
        resp = self._call(
            {
                "rid": rid,
                "method": "register_session",
                "session_id": session_id,
                "token": token,
                # Where this session's outbound requests should go. The gateway
                # makes them as the caller, so the proxy's access log names the
                # node that caused the request.
                "proxy": proxy,
                "tools": {
                    **session_grant(allowed_tools, disallowed_tools),
                    "indexes": [
                        {"name": source, "path": str(index_path(node, source))} for source in indexes
                    ],
                    **({"memory": memory.to_wire()} if memory is not None else {}),
                    **({"visitor": visitor} if visitor else {}),
                },
            },
        )
        self._raise_for_status(resp, "gateway refused the session registration")
        self._sessions.add(session_id)

    def set_memory_embedding(self, embedding: str, rid: Optional[int]) -> None:
        """Update the model used for memory searches, including in open chats."""
        resp = self._call({"rid": rid, "method": "set_memory_embedding", "embedding": embedding})
        self._raise_for_status(resp, "gateway refused the memory embedding model")

    def grant_voice(self, session_id: str, provider: str, rid: Optional[int]) -> None:
        """Let ``session_id`` open sessions with one voice model provider. Over the pipe, so no sandbox can ask for it."""
        resp = self._call({"rid": rid, "method": "grant_voice", "session_id": session_id, "provider": provider})
        self._raise_for_status(resp, "gateway refused the voice grant")

    def take_mcp_app(self, session_id: str, app_id: str, rid: Optional[int]) -> dict:
        """The interactive-app result the gateway holds under ``app_id`` for ``session_id``.

        Taken over the pipe, so what comes back is the gateway's copy, whatever
        the sandbox that was handed ``app_id`` did with its own.
        """
        resp = self._call({"rid": rid, "method": "take_mcp_app", "session_id": session_id, "app_id": app_id})
        self._raise_for_status(resp, "the tool gateway holds no such interactive app")
        result = resp.get("result")
        if not isinstance(result, dict):
            raise GatewayClientError("the tool gateway returned an invalid interactive app", code="supervisor.gateway_process.tool_gateway_returned_invalid")
        return result

    def review_mcp_server(self, spec: McpServerSpec, rid: Optional[int], proxy: str = "") -> dict:
        """Fetch the server's live tools for admin review."""
        return self._mcp_request(spec, rid, proxy)

    def read_mcp_app(
        self, spec: McpServerSpec, tool: str, fingerprint: str,
        rid: Optional[int], proxy: str = "", *, visitor: bool = False, map_request: Optional[dict] = None,
    ) -> dict:
        """Read a granted tool's editor document or a visitor map through the gateway."""
        return self._mcp_request(spec, rid, proxy, app_tool=tool, app_hash=fingerprint,
                                 visitor=visitor, map_request=map_request)

    def _mcp_request(
        self, spec: McpServerSpec, rid: Optional[int], proxy: str = "",
        *, app_tool: Optional[str] = None, app_hash: str = "", visitor: bool = False,
        map_request: Optional[dict] = None,
    ) -> dict:
        """Review tools or read an approved app through a temporary socket grant.

        The fetch runs on the gateway's tool socket, not on the control pipe.
        The pipe serves one call at a time, and a server that is slow to answer
        would hold up every node waiting to register. The socket serves each
        connection on its own thread.

        The server is bound to a session of its own over the pipe, and the
        socket frame names no server. That is what keeps the socket's method
        from being a way for a sandbox to have a secret sent to a URL it chose.
        """
        session_id = "mcp-review/" + secrets.token_hex(8)
        token = secrets.token_urlsafe(32)
        grant = session_grant([app_tool], []) if app_tool is not None else {"allowed": [], "review": spec.to_dict()}
        if visitor:
            grant["visitor_viewer"] = True
        resp = self._call({
            "rid": rid,
            "method": "register_session",
            "session_id": session_id,
            "token": token,
            "proxy": proxy,
            "tools": grant,
        })
        self._raise_for_status(resp, "gateway refused to start the review")
        self._sessions.add(session_id)
        try:
            host, port = self.get_endpoint(rid)
            frame = {
                "rid": rid, "method": "mcp_app" if app_tool is not None else "mcp_review",
                "session_id": session_id, "token": token,
                **({"tool": app_tool, "hash": app_hash} if app_tool is not None else {}),
                **({"map_request": map_request} if visitor else {}),
            }
            try:
                with socket.create_connection((host, port), timeout=_REVIEW_TIMEOUT_SECONDS) as conn:
                    conn.sendall((json.dumps(frame, ensure_ascii=True) + "\n").encode("utf-8"))
                    with conn.makefile("r", encoding="utf-8") as reader:
                        line = reader.readline()
            except OSError as e:
                raise GatewayClientError(f"could not reach the tool gateway for MCP server {spec.name}: {e}", code="supervisor.gateway_process.could_not_reach_tool")
        finally:
            self.end_session(session_id, rid)
        try:
            reply = json.loads(line)
        except ValueError:
            raise GatewayClientError("the tool gateway returned an invalid MCP response", code="supervisor.gateway_process.tool_gateway_returned_invalid_2")
        self._raise_for_status(reply, f"MCP server {spec.name} request failed")
        result = reply.get("result")
        if not isinstance(result, dict):
            raise GatewayClientError("the tool gateway returned an invalid MCP response", code="supervisor.gateway_process.tool_gateway_returned_invalid_2")
        return result

    def model_listing(self, url: str, rid: Optional[int], proxy: str = "", body: Optional[dict] = None) -> dict:
        """What a model server answers at ``url`` about its models, fetched by the gateway.

        A GET, such as a ``/models`` listing, or a POST of ``body`` for a server
        that is asked about one model, such as Ollama's ``/api/show``.

        The gateway is what holds a key the server may ask for, so the request
        is made there, as a session of its own with no tools. Like a review it
        runs on the tool socket, so a slow server holds up nothing else.
        """
        session_id = "model-listing/" + secrets.token_hex(8)
        token = secrets.token_urlsafe(32)
        resp = self._call({
            "rid": rid,
            "method": "register_session",
            "session_id": session_id,
            "token": token,
            "proxy": proxy,
            "tools": {"allowed": []},
        })
        self._raise_for_status(resp, "gateway refused to ask the model server")
        self._sessions.add(session_id)
        try:
            host, port = self.get_endpoint(rid)
            frame = {
                "rid": rid, "method": "proxy_http", "session_id": session_id, "token": token,
                "payload": {
                    "method": "GET" if body is None else "POST", "url": url, "headers": {},
                    **({} if body is None else {"body": body}), "timeout": _MODEL_LISTING_TIMEOUT_SECONDS,
                },
            }
            try:
                with socket.create_connection((host, port), timeout=_MODEL_LISTING_TIMEOUT_SECONDS + 5) as conn:
                    conn.sendall((json.dumps(frame, ensure_ascii=True) + "\n").encode("utf-8"))
                    with conn.makefile("r", encoding="utf-8") as reader:
                        line = reader.readline()
            except OSError as e:
                raise GatewayClientError(f"could not reach the tool gateway to ask {url}: {e}", code="supervisor.gateway_process.could_not_reach_tool_2")
        finally:
            self.end_session(session_id, rid)
        try:
            reply = json.loads(line)
        except ValueError:
            raise GatewayClientError(f"the tool gateway returned an invalid answer from {url}", code="supervisor.gateway_process.tool_gateway_returned_invalid_3")
        self._raise_for_status(reply, f"could not ask {url}")
        try:
            listing = json.loads(reply.get("body") or "")
        except ValueError:
            raise GatewayClientError(f"{url} did not answer with JSON", code="supervisor.gateway_process.did_not_answer_json")
        return listing if isinstance(listing, dict) else {}

    @contextmanager
    def embedder(self, model: str, rid: Optional[int], proxy: str = "") -> Iterator[Callable[[List[str]], List[bytes]]]:
        """A function that asks the gateway for the vectors of a list of texts, for one index build.

        The gateway holds the key the embedding model is paid with, so the
        requests are made there, as a session of its own that may call no tool.
        The model is bound to that session over the pipe and the socket frame
        names none, as a review's server is. The session is registered
        unlogged: its frames are the source text and its vectors.

        Like a review it runs on the tool socket, so a build holds up no node
        waiting to register. One connection carries every batch of the build.
        """
        session_id = "index-build/" + secrets.token_hex(8)
        token = secrets.token_urlsafe(32)
        resp = self._call({
            "rid": rid,
            "method": "register_session",
            "session_id": session_id,
            "token": token,
            "proxy": proxy,
            "log": False,
            "tools": {"allowed": [], "embedding": model},
        })
        self._raise_for_status(resp, "gateway refused to start the index build")
        self._sessions.add(session_id)
        try:
            host, port = self.get_endpoint(rid)
            try:
                conn = socket.create_connection((host, port), timeout=_EMBED_TIMEOUT_SECONDS)
            except OSError as e:
                raise GatewayClientError(f"could not reach the tool gateway to build the index: {e}", code="supervisor.gateway_process.could_not_reach_tool_3")
            with conn, conn.makefile("r", encoding="utf-8") as reader:

                def embed(texts: List[str]) -> List[bytes]:
                    frame = {"rid": rid, "method": "embed", "session_id": session_id, "token": token, "texts": texts}
                    try:
                        conn.sendall((json.dumps(frame, ensure_ascii=True) + "\n").encode("utf-8"))
                        reply = json.loads(reader.readline())
                    except (OSError, ValueError) as e:
                        raise GatewayClientError(f"the tool gateway did not answer the index build: {e}", code="supervisor.gateway_process.tool_gateway_no_embedding")
                    self._raise_for_status(reply, "the embedding request failed")
                    try:
                        return [base64.b64decode(vector, validate=True) for vector in reply["result"]["vectors"]]
                    except (KeyError, TypeError, ValueError, binascii.Error):
                        raise GatewayClientError("the tool gateway returned invalid vectors", code="supervisor.gateway_process.tool_gateway_returned_invalid_4")

                yield embed
        finally:
            self.end_session(session_id, rid)

    def end_session(self, session_id: Optional[str], rid: Optional[int]) -> None:
        """Revoke one session's grant, naming which.

        Named rather than implied, because several are live at once: the node
        that finished is the one whose grant goes, and the nodes still running
        keep theirs.

        Cleared on this side first, so a failure to reach the gateway cannot
        leave this end believing a session is still live.
        """
        if session_id is None or session_id not in self._sessions:
            return
        self._sessions.discard(session_id)
        resp = self._call({"rid": rid, "method": "end_session", "session_id": session_id})
        self._raise_for_status(resp, "gateway refused to end the session")

    def close(self, rid: int) -> None:
        if self._proc is None:
            return
        proc = self._proc
        self._proc = None
        # Whatever was still registered goes with the process holding it. A
        # restarted gateway has an empty registry, and this end believing
        # otherwise would have it refuse to re-register a live session.
        self._sessions.clear()

        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    frame = {"rid": rid, "method": "shutdown"}
                    self._log_message(_SUPERVISOR, _GATEWAY, frame, "send")
                    proc.stdin.write(json.dumps(frame, ensure_ascii=True) + "\n")
                    proc.stdin.flush()
                    read_last_reply(proc, _GATEWAY, _SUPERVISOR)
            except OSError:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

        # After the process is gone, so the entries it wrote on the way out —
        # the ones explaining why — are read rather than left in the pipe.
        if self._log_drain is not None:
            drain, self._log_drain = self._log_drain, None
            drain.join()

    # -- wire -------------------------------------------------------------

    @staticmethod
    def _raise_for_status(resp: dict, default: str) -> None:
        if resp.get("ok"):
            return
        if resp.get("fatal") is True:
            raise FatalError(str(resp.get("error", "gateway reported a fatal error")), code=reply_code(resp))
        raise GatewayClientError(str(resp.get("error", default)), code=reply_code(resp))

    def _write_entry(self, entry: dict) -> None:
        writer = self._log_writer
        if writer is not None:
            writer(entry)
        else:
            write_entry(entry)

    def _log_message(self, sender: str, receiver: str, message: dict, status: str) -> None:
        entry = message_entry(sender, receiver, message, status, current_tag())
        if entry is not None:
            self._write_entry(entry)

    def _call(self, payload: dict) -> dict:
        """Send one lifecycle frame and read its reply.

        No frame here names its sender or carries a token. The gateway knows
        both from the channel: this pipe has one writer, and this end issues
        tokens rather than presenting them.
        """
        if not self.is_running():
            raise GatewayClientError("the tool gateway is not running", code="supervisor.gateway_process.tool_gateway_not_running")
        assert self._proc is not None
        assert self._proc.stdin is not None
        assert self._proc.stdout is not None

        frame = dict(payload)
        # Carried into the worker so it can tag the entries it streams back for
        # this call. The worker serves every conversation over one pipe and one
        # stderr, and this is the only thing on the frame that says whose it is.
        tag = current_tag()
        if tag:
            frame["log_tag"] = tag
            # Nothing keeps this conversation's entries, so the worker makes
            # none, for this frame or for a session it registers.
            if not audited(tag):
                frame["log"] = False

        # Held across both halves, not just the write: the reply is identified
        # by arriving next, so a second thread reading between them would take
        # this one's answer.
        with self._pipe:
            try:
                self._log_message(_SUPERVISOR, _GATEWAY, frame, "send")
                self._proc.stdin.write(json.dumps(frame, ensure_ascii=True) + "\n")
                self._proc.stdin.flush()
            except OSError as e:
                raise GatewayClientError(f"failed to write gateway request: {e}", code="supervisor.gateway_process.failed_write_gateway_request")

            line = self._proc.stdout.readline()

        if not line:
            code = self._proc.poll()
            raise GatewayClientError(f"gateway worker stopped unexpectedly (exit={code})", code="supervisor.gateway_process.gateway_worker_stopped_unexpectedly")
        try:
            resp = json.loads(line)
        except json.JSONDecodeError:
            raise GatewayClientError("gateway worker returned invalid JSON", code="supervisor.gateway_process.gateway_worker_returned_invalid")

        self._log_message(_GATEWAY, _SUPERVISOR, resp, "receive")

        if resp.get("rid") != frame.get("rid"):
            raise GatewayClientError("gateway response id mismatch", code="supervisor.gateway_process.gateway_response_id_mismatch")
        return resp
