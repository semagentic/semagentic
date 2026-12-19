"""The project's managed chat container, editor preview and optional sharing port."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import select
import shutil
import socket
import socketserver
import subprocess
import tempfile
import threading

import chat_serv
from chat_serv.app import check_public_url
from chat_serv.tunnel import TunnelError, open_tunnel

from ..constants import AGENT_RUNTIME_IMAGE
from ..graph import confined
from ..home import instance_id, project_root
from ..relay.channel_http import connect_chat_socket
from ..relay.spec import CHAT_SERVER
from ..runtime.errors import EigenError
from .channel_store import channel_dir
from .chat_preview import ChatPreview
from .httprequest import http_response
from .launcher import INSTANCE_LABEL, SESSION_LABEL, container_cli


class _Forward(socketserver.BaseRequestHandler):
    """Copy bytes, leaving HTTP parsing to the isolated server."""

    def handle(self):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
                peer.settimeout(40)
                self.request.settimeout(40)
                connect_chat_socket(peer, self.server.path)
                while not self.server.closed.is_set():
                    ready, _, _ = select.select([peer, self.request], [], [], 1)
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        (peer if source is self.request else self.request).sendall(data)
        except OSError:
            return


class _Listener(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 64
    allow_reuse_address = True

    def __init__(self, path):
        super().__init__(("127.0.0.1", 0), _Forward)
        self.path = path
        self.port = self.server_address[1]
        self.closed = threading.Event()
        self.slots = threading.BoundedSemaphore(128)
        threading.Thread(target=self.serve_forever, args=(0.1,), daemon=True).start()

    def verify_request(self, request, client_address):
        return self.slots.acquire(blocking=False)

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
                "python", "-m", "chat_serv.forward", self.server.endpoint]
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


class BuiltinChat:
    """Owned by root. The relay receives only the private socket path."""

    def __init__(self):
        self.process = self.links = self.remote = self.tunnel = None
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
                stream = self.process.stdout
                if select.select([stream], [], [], 15)[0] and os.read(stream.fileno(), 16) == b"ready\n":
                    return
        except (OSError, ValueError):
            pass
        raise EigenError("The built-in chat server did not respond. Check Docker and the server log.",
                         code="supervisor.builtin_chat.no_response")

    def start(self, *, require_signin=False, interactive_maps=False, task_name="", voice=None):
        if self.running:
            return
        self.close()
        data = channel_dir(CHAT_SERVER) / "builtin" / "data"
        try:
            confined.make_dirs(project_root(), data)
            data.chmod(0o700)
            self.links = tempfile.TemporaryDirectory(prefix="semagentic-chat-", dir="/tmp")
            links = Path(self.links.name)
            self.relay_socket = str(links / "relay.sock")
            project = instance_id()
            self.prefix = "/chat/" + hashlib.sha256(project.encode()).hexdigest()[:20]
            # The runtime image supplies Python. Only the installed chat
            # package, its data directory and its private sockets are mounted.
            package = Path(chat_serv.__file__).resolve().parent
            container = "semagentic-chat-" + secrets.token_hex(8)
            desktop = _desktop_sockets()
            sockets = ["--tmpfs", "/links:rw,noexec,nosuid,size=1m,mode=1777"] if desktop else ["-v", f"{links}:/links:rw"]
            self.process = subprocess.Popen([
                container_cli(), "run", "--rm", "-i", "--network", "none",
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--pids-limit", "160", "--memory", "384m", "--cpus", "1",
                "--label", f"{INSTANCE_LABEL}={project}", "--label", f"{SESSION_LABEL}=chat",
                "--user", f"{os.getuid()}:{os.getgid()}",
                "-v", f"{package}:/app/chat_serv:ro", "-v", f"{data}:/data:rw",
                "--name", container, *sockets, AGENT_RUNTIME_IMAGE, "python", "-m", "chat_serv.builtin",
            ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
            self._command(prefix=self.prefix, require_signin=require_signin, interactive_maps=interactive_maps,
                          task_name=task_name, voice=voice)
            if desktop:
                for endpoint in ("visitor", "public", "relay"):
                    self.bridges.append(_DesktopSocket(links, container, endpoint, voice=bool(voice)))
            socket_path = str(links / "visitor.sock")
            self.preview = ChatPreview(self.prefix, socket_path)
            if not require_signin:
                self.local_preview = ChatPreview(self.prefix, socket_path, anonymous=True)
        except EigenError:
            self.close()
            raise
        except (OSError, RuntimeError) as error:
            self.close()
            raise EigenError(f"Cannot start the built-in chat server: {error}",
                             code="supervisor.builtin_chat.start_failed") from error

    def status(self):
        if self.tunnel and self.tunnel.process.poll() is not None:
            self.unpublish()
        return {"public_url": self.public_url,
                "port": self.remote.port if self.remote else None,
                "temporary": self.tunnel is not None}

    @property
    def public_url(self):
        return self.origin + self.prefix + "/" if self.origin and self.running else ""

    def publish(self, mode):
        if self.remote or not self.running:
            raise EigenError("Start a local chat server and stop any existing sharing first.",
                             code="supervisor.builtin_chat.cannot_publish")
        if mode != "temporary":
            raise EigenError("Built-in chat sharing requires a temporary Cloudflare tunnel.",
                             code="supervisor.builtin_chat.invalid_publish")
        try:
            self.remote = _Listener(Path(self.links.name) / "public.sock")
            installed = Path.home() / "cloudflared"
            program = shutil.which("cloudflared") or (str(installed) if installed.is_file() else "")
            self.tunnel = open_tunnel(self.remote.port, program)
            origin = check_public_url(self.tunnel.url)
            self._command(origin=origin)
            self.origin = origin
        except (ValueError, OSError, TunnelError, EigenError) as error:
            self.unpublish()
            raise EigenError(f"Cannot share chat: {error}", code="supervisor.builtin_chat.publish_failed") from error

    @staticmethod
    def _account(account):
        if (not isinstance(account, str) or not account.strip() or len(account) > 120
                or any(ord(c) < 32 or ord(c) == 127 for c in account)):
            raise EigenError("Enter a stable account ID of up to 120 characters.",
                             code="supervisor.builtin_chat.invalid_account")
        return account.strip()

    def signin_link(self, account, *, connection=None):
        if connection not in (None, "local", "remote"):
            raise EigenError("Choose Local only or Remote access for visitor sign-in.",
                             code="supervisor.builtin_chat.invalid_connection")
        # Channel settings follow the current sharing state. The launch dialog
        # can request an editor link even while a public tunnel is running.
        public = "" if connection == "local" else self.status()["public_url"]
        if connection == "remote" and not public:
            raise EigenError("Remote access has stopped. Reopen chat options to create a new link.",
                             code="supervisor.builtin_chat.sharing_stopped")
        code = secrets.token_urlsafe(32)
        self._command(account=self._account(account), code=code, remote=bool(public))
        return (public or self.preview.url) + "#signin=" + code

    def revoke_signin(self, account):
        self._command(revoke=self._account(account))

    def unpublish(self):
        was_shared = bool(self.origin)
        if self.remote:
            self.remote.close()
            self.remote = None
        if self.tunnel:
            self.tunnel.close()
            self.tunnel = None
        self.origin = ""
        if was_shared and self.running:
            self._command(origin="")

    def close(self):
        self.origin = ""
        self.unpublish()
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
