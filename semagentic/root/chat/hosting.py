"""The project's managed chat container, editor preview and optional sharing port."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import select
import socket
import socketserver
import subprocess
import tempfile
import threading
import time

import chat_serv
from chat_serv.core.app import check_public_url
from chat_serv.sharing.provider import SharingError, SharingProvider, client_directory

from ... import __version__
from ...constants import AGENT_RUNTIME_IMAGE
from ...graph import confined
from ...home import instance_id, project_root
from ...relay.channel_http import connect_chat_socket
from ...relay.spec import CHAT_SERVER
from ...runtime.errors import EigenError
from ...supervisor.channel_store import channel_dir
from ...supervisor.httprequest import http_response
from ...supervisor.launcher import INSTANCE_LABEL, SESSION_LABEL, container_cli
from .preview import ChatPreview
from .sharing import provider_errors


class _Forward(socketserver.BaseRequestHandler):
    """Copy bytes, leaving HTTP parsing to the isolated server."""

    def handle(self):
        try:
            path = self.server.path
            if path is None:
                # Hold the tunnel's port until the visitor socket is ready.
                # No HTTP parsing or routing into the editor while stopped.
                self.request.settimeout(5)
                if self.request.recv(65536):
                    self.request.sendall(http_response(
                        "503 Service Unavailable", "Chat is offline. Reload this page when the admin starts the server."))
                return
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
                peer.settimeout(40)
                self.request.settimeout(40)
                connect_chat_socket(peer, path)
                while not self.server.closed.is_set():
                    ready, _, _ = select.select([peer, self.request], [], [], 1)
                    for source in ready:
                        data = source.recv(65536)
                        if not data or self.server.closed.is_set() or self.server.expired:
                            return
                        (peer if source is self.request else self.request).sendall(data)
        except OSError:
            return


class _Listener(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 64
    allow_reuse_address = True

    def __init__(self, on_expire):
        super().__init__(("127.0.0.1", 0), _Forward)
        self.path = None
        self.expires_at = None
        self.on_expire = on_expire
        self.connected = None
        self.port = self.server_address[1]
        self.closed = threading.Event()
        self.slots = threading.BoundedSemaphore(128)
        threading.Thread(target=self.serve_forever, args=(0.1,), daemon=True).start()

    @property
    def expired(self):
        return self.expires_at is not None and time.time() >= self.expires_at

    def service_actions(self):
        # serve_forever checks the deadline even with no visitors or editor.
        # shutdown() has to run outside the listener's own thread.
        if not self.closed.is_set() and (self.expired or (self.connected and not self.connected())):
            self.closed.set()
            threading.Thread(target=self.on_expire, args=(self,), daemon=True).start()

    def verify_request(self, request, client_address):
        return not self.closed.is_set() and not self.expired and self.slots.acquire(blocking=False)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def close(self):
        self.closed.set()
        self.shutdown()
        self.server_close()


class _DesktopForward(socketserver.BaseRequestHandler):
    """On Docker Desktop a bind mount cannot carry a Unix socket across the VM."""

    def handle(self):
        args = [container_cli(), "exec", "-i", self.server.container,
                "python", "-m", "chat_serv.builtin.forward", self.server.endpoint]
        with subprocess.Popen(args, stdin=self.request, stdout=self.request) as proc:
            # During a call the bridge exits on EOF or 40 seconds without traffic.
            try:
                proc.wait(timeout=None if self.server.voice else 90)
            except subprocess.TimeoutExpired:
                proc.kill()


class _DesktopSocket(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, links, container, endpoint, *, voice):
        super().__init__(str(links / (endpoint + ".sock")), _DesktopForward)
        self.container = container
        self.endpoint = endpoint
        self.voice = voice
        threading.Thread(target=self.serve_forever, args=(0.1,), daemon=True).start()


def _desktop_sockets():
    return not hasattr(os, "O_PATH") or bool(os.environ.get("WSL_DISTRO_NAME"))


def _project_prefix():
    return "/chat/" + hashlib.sha256(instance_id().encode()).hexdigest()[:20]


def _container_command(*options):
    # The chat database stays inside the same isolation boundary for
    # one-off sign-in commands and for the running visitor service.
    data = channel_dir(CHAT_SERVER) / "builtin" / "data"
    confined.make_dirs(project_root(), data)
    data.chmod(0o700)
    package = Path(chat_serv.__file__).resolve().parent
    return [
        container_cli(), "run", "--rm", "-i", "--network", "none",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "160", "--memory", "384m", "--cpus", "1",
        "--label", f"{INSTANCE_LABEL}={instance_id()}", "--label", f"{SESSION_LABEL}=chat",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "-v", f"{package}:/app/chat_serv:ro", "-v", f"{data}:/data:rw",
        *options, AGENT_RUNTIME_IMAGE, "python", "-m", "chat_serv.builtin",
    ]


def _read_ready(stream):
    """Docker can split a single acknowledgement across several pipe reads."""
    expected = b"ready\n"
    deadline = time.monotonic() + 15
    while expected:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([stream], [], [], remaining)[0]:
            return False
        chunk = os.read(stream.fileno(), len(expected))
        if not chunk or not expected.startswith(chunk):
            return False
        expected = expected[len(chunk):]
    return True


class BuiltinChat:
    """Owned by root. The relay receives only the private socket path."""

    def __init__(self, provider: SharingProvider):
        self.provider = provider
        self._sharing_lock = threading.RLock()
        self.process = self.links = self.remote = None
        self.temporary = False
        self.preview = self.local_preview = None
        self.bridges = []
        self.prefix = self.origin = self.relay_socket = ""

    @property
    def running(self):
        return self.process is not None and self.process.poll() is None

    @property
    def url(self):
        preview = self.local_preview or self.preview
        return preview.url if preview else ""

    def visitor_response(self, request, reader, connection=None):
        preview = self.preview
        local = self.local_preview
        if local and request.path.startswith(local.prefix + "/"):
            preview = local
        if preview is None or not self.running:
            return http_response("404 Not Found", "Start the built-in chat server and open chat again.")
        host = request.header("host")
        visitor = "chat-" + preview.prefix.split("/")[-1] + ".localhost"
        local_host = re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(:[0-9]{1,5})?", host)
        if local_host and request.method == "GET" and request.path == preview.url:
            location = "http://" + visitor + (local_host[1] or "") + preview.url
            return http_response("303 See Other", "", headers=(("Location", location),))
        if host.partition(":")[0] != visitor:
            return http_response("403 Forbidden", "Open chat from a local editor port or use a shared visitor link.")
        return preview.response(request, reader, connection)

    def _command(self, **options):
        try:
            if self.running:
                self.process.stdin.write(json.dumps(options).encode() + b"\n")
                self.process.stdin.flush()
                if _read_ready(self.process.stdout):
                    return
        except (OSError, ValueError):
            pass
        raise EigenError("The built-in chat server did not respond. Check Docker and the server log.",
                         code="supervisor.builtin_chat.no_response")

    def start(self, *, require_signin=False, interactive_maps=False, task_name="", voice=None,
              memory_revision="", consent_message=""):
        with self._sharing_lock:
            self._start(require_signin, interactive_maps, task_name, voice, memory_revision, consent_message)

    def _start(self, require_signin, interactive_maps, task_name, voice, memory_revision, consent_message):
        if self.running:
            return
        self._stop_container()
        try:
            self.prefix = _project_prefix()
            self.links = tempfile.TemporaryDirectory(prefix="semagentic-chat-", dir="/tmp")
            links = Path(self.links.name)
            self.relay_socket = str(links / "relay.sock")
            container = "semagentic-chat-" + secrets.token_hex(8)
            desktop = _desktop_sockets()
            sockets = ["--tmpfs", "/links:rw,noexec,nosuid,size=1m,mode=1777"] if desktop else ["-v", f"{links}:/links:rw"]
            self.process = subprocess.Popen(_container_command("--name", container, *sockets),
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
            self._command(prefix=self.prefix, require_signin=require_signin, interactive_maps=interactive_maps,
                          task_name=task_name, voice=voice, semagentic_version=__version__,
                          memory_revision=memory_revision, consent_message=consent_message if memory_revision else "")
            if desktop:
                for endpoint in ("visitor", "public", "relay"):
                    self.bridges.append(_DesktopSocket(links, container, endpoint, voice=bool(voice)))
            socket_path = str(links / "visitor.sock")
            self.preview = ChatPreview(self.prefix, socket_path)
            if not require_signin:
                self.local_preview = ChatPreview(self.prefix, socket_path, anonymous=True)
            if self.status()["public_url"]:
                self._connect_public()
        except EigenError:
            self._stop_container()
            raise
        except (OSError, RuntimeError) as error:
            self._stop_container()
            raise EigenError(f"Cannot start the built-in chat server: {error}",
                             code="supervisor.builtin_chat.start_failed") from error

    def status(self):
        with self._sharing_lock:
            state = self.provider.status()
            if self.remote and (not state.active or self.remote.expired):
                self.unpublish()
            return {"public_url": self.public_url,
                    "port": self.remote.port if self.remote else None,
                    "provider": state.provider, "client": state.client, "hostname": state.hostname,
                    "install_version": state.install_version,
                    "temporary": self.temporary,
                    "expires_at": self.remote.expires_at if self.remote else None}

    @property
    def public_url(self):
        return self.origin + self.prefix + "/" if self.origin else ""

    def _connect_public(self):
        self._command(origin=self.origin, permanent=not self.temporary)
        self.remote.path = Path(self.links.name) / "public.sock"

    @staticmethod
    def _check_link_hours(link_hours):
        if type(link_hours) is not int or link_hours not in (24, 48, 72):
            raise EigenError("Choose a link lifetime of 24, 48 or 72 hours.",
                             code="supervisor.builtin_chat.invalid_link_hours")

    def _require_stopped(self):
        if self.status()["public_url"]:
            raise EigenError("Stop sharing before changing the remote address.",
                             code="supervisor.builtin_chat.already_sharing")

    def install_client(self, client, version):
        with self._sharing_lock, provider_errors():
            state = self.provider.status()
            if not state.install_version or client != state.client or version != state.install_version:
                raise EigenError("Refresh chat settings before installing the sharing client.",
                                 code="root.chat.invalid_client")
            if client_directory().resolve().is_relative_to(project_root()):
                raise EigenError("Use a project folder outside the sharing client's installation directory.",
                                 code="root.chat.unsafe_directory")
            self.provider.install_client()

    def configure(self, hostname):
        with self._sharing_lock, provider_errors():
            self._require_stopped()
            return self.provider.configure(hostname)

    def finish_setup(self, setup_id):
        with self._sharing_lock, provider_errors():
            self._require_stopped()
            self.provider.finish(setup_id)

    def cancel_setup(self, setup_id):
        with self._sharing_lock:
            if setup_id:
                self.provider.cancel(setup_id)

    def disconnect(self, hostname):
        with self._sharing_lock, provider_errors():
            self._require_stopped()
            self.provider.disconnect(hostname)

    def publish(self, mode, *, hostname="", link_hours=24, require_signin=False):
        if mode not in ("temporary", "permanent") or (mode == "temporary" and hostname):
            raise EigenError("Choose temporary sharing or a configured permanent address.",
                             code="supervisor.builtin_chat.invalid_publish")
        self._check_link_hours(link_hours)
        with self._sharing_lock:
            state = self.status()
            if mode == "permanent" and (not hostname or hostname != state["hostname"]):
                raise EigenError("Connect the permanent address before sharing.",
                                 code="supervisor.builtin_chat.unknown_hostname")
            if state["public_url"]:
                if self.temporary != (mode == "temporary") or (hostname and self.origin != "https://" + hostname):
                    self._require_stopped()
                return
            self.provider.cancel()
            self._publish(hostname, link_hours if mode == "temporary" and not require_signin else None)

    def _publish(self, hostname, link_hours):
        try:
            self.prefix = _project_prefix()
            self.remote = _Listener(self._expire_sharing)
            self.origin = check_public_url(self.provider.start(self.remote.port, hostname))
            if hostname and self.origin != "https://" + hostname:
                raise EigenError("The provider did not connect the selected address.",
                                 code="supervisor.builtin_chat.origin_mismatch")
            self.temporary = not hostname
            self.remote.connected = lambda: self.provider.status().active
            if link_hours is not None:
                self.remote.expires_at = time.time() + link_hours * 3600
            if self.running:
                self._connect_public()
        except (ValueError, OSError, RuntimeError, EigenError, SharingError) as error:
            self.unpublish()
            raise EigenError(f"Cannot share chat: {error}", code="supervisor.builtin_chat.publish_failed") from error

    @staticmethod
    def _account(account):
        if (not isinstance(account, str) or not account.strip() or len(account) > 120
                or any(ord(c) < 32 or ord(c) == 127 for c in account)):
            raise EigenError("Enter a stable account ID of up to 120 characters.",
                             code="supervisor.builtin_chat.invalid_account")
        return account.strip()

    def signin_link(self, account, *, connection=None, link_hours=24):
        self._check_link_hours(link_hours)
        if connection not in (None, "local", "remote"):
            raise EigenError("Choose Local only or Remote access for visitor sign-in.",
                             code="supervisor.builtin_chat.invalid_connection")
        # Channel settings follow the current sharing state. The launch dialog
        # can request an editor link even while a public tunnel is running.
        public = "" if connection == "local" else self.status()["public_url"]
        if connection == "remote" and not public:
            raise EigenError("Remote access has stopped. Reopen chat options to create a new link.",
                             code="supervisor.builtin_chat.sharing_stopped")
        if not public and not self.running:
            raise EigenError("Start the built-in chat server for a local sign-in link.",
                             code="supervisor.builtin_chat.local_stopped")
        code = secrets.token_urlsafe(32)
        self._login(account=self._account(account), code=code, remote=bool(public), link_hours=link_hours)
        return (public or self.preview.url) + "#signin=" + code

    def revoke_signin(self, account):
        self._login(revoke=self._account(account))

    def _login(self, **command):
        if self.running:
            with self._sharing_lock:
                return self._command(**command)
        # Issue or revoke immediately, with no visitor sockets or relay.
        try:
            subprocess.run(_container_command(), input=json.dumps({"login": command}).encode(),
                           check=True, timeout=15, capture_output=True)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            raise EigenError("Cannot update visitor sign-in. Check Docker and the chat data directory.",
                             code="supervisor.builtin_chat.login_failed") from error

    def _expire_sharing(self, listener):
        with self._sharing_lock:
            if self.remote is listener:
                self.unpublish()

    def unpublish(self):
        with self._sharing_lock:
            self._unpublish()

    def _unpublish(self):
        was_shared = bool(self.origin)
        if self.remote:
            self.remote.closed.set()
            self.provider.stop()
            self.remote.close()
            self.remote = None
        self.provider.cancel()
        self.temporary = False
        self.origin = ""
        if was_shared and self.running:
            self._command(origin="")

    def close(self):
        with self._sharing_lock:
            self.origin = ""
            self._unpublish()
            self._stop_container()

    def _stop_container(self):
        if self.remote:
            self.remote.path = None
        self.preview = self.local_preview = None
        for bridge in self.bridges:
            bridge.shutdown()
            bridge.server_close()
        self.bridges.clear()
        if self.process:
            process, self.process = self.process, None
            try:
                process.stdin.close()
                process.wait(timeout=4)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()
                process.wait()
            finally:
                process.stdout.close()
        if self.links:
            self.links.cleanup()
            self.links = None
        self.relay_socket = ""
