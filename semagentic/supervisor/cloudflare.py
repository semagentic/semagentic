"""Operator-owned Cloudflare tunnels for the built-in visitor listener."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
from uuid import UUID

from chat_serv.tunnel import START_TIMEOUT_SECONDS, Tunnel, TunnelError, cloudflared_path, open_tunnel

from ..home import instance_id, project_root
from ..runtime.errors import EigenError
from .chat_sharing import SharingStatus


def _hostname(value):
    host = value.strip().lower().removeprefix("https://").removesuffix("/") if isinstance(value, str) else ""
    labels = host.split(".")
    if (len(host) > 253 or len(labels) < 2 or labels[-1] in {"local", "localhost"}
            or host == "trycloudflare.com" or host.endswith(".trycloudflare.com") or labels[-1].isdigit()
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in labels)):
        raise EigenError("Enter an unused public hostname such as chat.example.com.",
                         code="supervisor.cloudflare.invalid_hostname")
    return host


def _program():
    installed = Path.home() / "cloudflared"
    return shutil.which("cloudflared") or (str(installed) if installed.is_file() else "")


def _directory():
    # A copied project must not inherit the operator's tunnel.
    key = f"{project_root()}\0{instance_id()}"
    return Path.home() / ".cloudflared" / "semagentic" / hashlib.sha256(key.encode()).hexdigest()


def _command(home, *args):
    # Ignore ambient tunnel tokens, override flags and the user's CLI config.
    program = str(Path(cloudflared_path(_program())).absolute())
    return dict(args=[program, "tunnel", "--config", str(home / "config.yml"), "--no-autoupdate", *args],
                env={"HOME": str(home), "PATH": ""}, cwd=home, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")


def _launch(home, *args, pattern, timeout):
    process = subprocess.Popen(**_command(home, *args))
    ready = threading.Event()
    matches = []

    def drain():
        # Never echo CLI output. Login prints a private authorization URL.
        with process.stdout as output:
            for line in output:
                if not matches and (match := pattern.fullmatch(line.strip())):
                    matches.append(match[0])
                    ready.set()
        ready.set()

    threading.Thread(target=drain, daemon=True).start()
    if not ready.wait(timeout) or not matches:
        Tunnel("", process).close()
        raise EigenError("Cloudflare did not connect. Check cloudflared and your network, then retry.",
                         code="supervisor.cloudflare.connection_failed")
    return process, matches[0]


def _provision(home, hostname):
    folder = home / ".cloudflared"
    cert = folder / "cert.pem"
    if not cert.is_file():
        raise EigenError("Cloudflare authorization failed. Start setup again.",
                         code="supervisor.cloudflare.authorization_failed")

    def run(*args):
        return subprocess.run(**_command(home, "--origincert", str(cert), *args), check=True, timeout=30)

    name = f"semagentic-{hostname[:40]}-{secrets.token_hex(6)}"
    run("create", name)
    credential = next(folder.glob("*.json"), None)
    if not credential:
        raise EigenError("Cloudflare did not provide tunnel credentials. Check your Cloudflare tunnels.",
                         code="supervisor.cloudflare.missing_credential")
    tunnel_id = str(UUID(credential.stem))
    try:
        # Never overwrite DNS. Cloudflare can suffix a name with the
        # authorized zone if the operator selected a different site.
        reply = run("route", "dns", tunnel_id, hostname)
        if not re.search(r"(?<![\w.-])" + re.escape(hostname) + r"(?![\w.-])", reply.stdout):
            raise EigenError("Check the DNS record in Cloudflare and authorize the matching domain.",
                             code="supervisor.cloudflare.dns_mismatch")
        directory = _directory()
        with tempfile.TemporaryDirectory(dir=directory.parent) as staging:
            saved = Path(staging) / credential.name
            shutil.copyfile(credential, saved)
            saved.chmod(0o600)
            (Path(staging) / "hostname").write_bytes(hostname.encode())
            Path(staging).rename(directory)
    except (OSError, subprocess.SubprocessError, EigenError) as error:
        try:
            run("delete", tunnel_id)
        except (OSError, subprocess.SubprocessError):
            pass
        if isinstance(error, EigenError):
            raise
        raise EigenError(f"Could not save the route for {hostname}. Check DNS and tunnel {name} in Cloudflare. "
                         "Use an unused hostname on the domain you authorized.",
                         code="supervisor.cloudflare.route_failed") from error


@dataclass
class _Setup:
    id: str
    hostname: str
    workspace: tempfile.TemporaryDirectory
    process: subprocess.Popen
    timer: threading.Timer


class Cloudflare:
    """Keep the account certificate only during setup, outside the project."""

    def __init__(self):
        self._tunnel = self._setup = self._workspace = None
        self._saved_host = ""
        self._lock = threading.RLock()

    def status(self):
        # While sharing, the listener checks liveness without filesystem I/O.
        tunnel = self._tunnel
        if tunnel:
            return SharingStatus("Cloudflare", self._saved_host, tunnel.process.poll() is None, "cloudflared")
        try:
            host = _hostname((_directory() / "hostname").read_text(encoding="ascii"))
        except (OSError, ValueError, RuntimeError, EigenError):
            host = ""
        return SharingStatus("Cloudflare", host, False, "cloudflared")

    def configure(self, hostname):
        host = _hostname(hostname)
        with self._lock:
            directory = _directory()
            if directory.exists():
                raise EigenError("Disconnect the existing permanent address before connecting another.",
                                 code="supervisor.cloudflare.configuration_conflict")
            if directory.resolve().is_relative_to(project_root()):
                raise EigenError("Use a project folder that does not contain your Cloudflare credentials.",
                                 code="supervisor.cloudflare.unsafe_directory")
            self.cancel()
            workspace = None
            try:
                directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                workspace = tempfile.TemporaryDirectory(prefix="semagentic-authorization-", dir="/tmp")
                home = Path(workspace.name)
                (home / "config.yml").write_bytes(b"{}\n")
                process, url = _launch(home, "login", timeout=10,
                                       pattern=re.compile(r"https://dash\.cloudflare\.com/argotunnel/?\?\S+"))
            except (OSError, TunnelError, EigenError) as error:
                if workspace:
                    workspace.cleanup()
                if isinstance(error, EigenError):
                    raise
                raise EigenError("Cannot start Cloudflare login. Install cloudflared and check your home directory.",
                                 code="supervisor.cloudflare.login_failed") from error
            setup_id = secrets.token_urlsafe(24)
            timer = threading.Timer(300, self.cancel, args=(setup_id,))
            timer.daemon = True
            self._setup = _Setup(setup_id, host, workspace, process, timer)
            timer.start()
            return {"url": url, "setup_id": setup_id, "hostname": host}

    def cancel(self, setup_id=None):
        with self._lock:
            setup = self._setup
            if setup and (setup_id is None or setup_id == setup.id):
                self._setup = None
                setup.timer.cancel()
                Tunnel("", setup.process).close()
                setup.workspace.cleanup()

    def finish(self, setup_id):
        with self._lock:
            setup = self._setup
            if not setup or setup.id != setup_id:
                raise EigenError("Cloudflare setup expired. Start setup again.",
                                 code="supervisor.cloudflare.setup_expired")
            if setup.process.poll() is None:
                raise EigenError("Finish authorization in Cloudflare, then try again.",
                                 code="supervisor.cloudflare.authorization_pending")
            try:
                if setup.process.returncode:
                    raise EigenError("Cloudflare authorization failed. Start setup again.",
                                     code="supervisor.cloudflare.authorization_failed")
                _provision(Path(setup.workspace.name), setup.hostname)
            except (OSError, ValueError, subprocess.SubprocessError, TunnelError) as error:
                raise EigenError("Could not create a tunnel. Check your Cloudflare account and network.",
                                 code="supervisor.cloudflare.create_failed") from error
            finally:
                self.cancel()

    def start(self, port, hostname):
        try:
            self._saved_host = self.status().hostname
            if not hostname:
                self._tunnel = open_tunnel(port, _program())
            else:
                if hostname != self._saved_host:
                    raise EigenError("Refresh chat settings and choose the configured hostname.",
                                     code="supervisor.cloudflare.unknown_hostname")
                directory = _directory()
                credential = next(directory.glob("*.json"), None)
                if not credential:
                    raise EigenError("Missing Cloudflare tunnel credentials. Reconnect the address.",
                                     code="supervisor.cloudflare.missing_credential")
                tunnel_id = str(UUID(credential.stem))
                config = {
                    "tunnel": tunnel_id, "credentials-file": str(credential),
                    "ingress": [{"hostname": hostname, "service": f"http://127.0.0.1:{port}"},
                                {"service": "http_status:404"}],
                }
                self._workspace = tempfile.TemporaryDirectory(prefix="semagentic-tunnel-", dir="/tmp")
                home = Path(self._workspace.name)
                (home / "config.yml").write_bytes(json.dumps(config).encode())
                process, _ = _launch(home, "--metrics", "127.0.0.1:0", "run", tunnel_id,
                                     pattern=re.compile(r".*Registered tunnel connection.*"),
                                     timeout=START_TIMEOUT_SECONDS)
                self._tunnel = Tunnel("https://" + hostname, process)
            return self._tunnel.url
        except (OSError, ValueError, TunnelError) as error:
            raise EigenError("Cannot open the Cloudflare tunnel. Check cloudflared and your network.",
                             code="supervisor.cloudflare.start_failed") from error

    def stop(self):
        if self._tunnel:
            self._tunnel.close()
            self._tunnel = None
        if self._workspace:
            self._workspace.cleanup()
            self._workspace = None

    def disconnect(self, hostname):
        if not hostname or hostname != self.status().hostname:
            raise EigenError("Refresh chat settings and choose the configured hostname.",
                             code="supervisor.cloudflare.unknown_hostname")
        try:
            directory = _directory()
            for credential in directory.glob("*.json"):
                credential.unlink()
            (directory / "hostname").unlink()
            directory.rmdir()
        except OSError as error:
            raise EigenError("Could not remove the local Cloudflare tunnel credentials.",
                             code="supervisor.cloudflare.disconnect_failed") from error
