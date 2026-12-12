"""A quick tunnel, for trying the chat server on one's own machine.

A Semagentic install reaches a chat server only at a public HTTPS address,
through its egress proxy, as it reaches Discord or Slack. A chat server on a laptop
has no such address. ``serve --demo`` gives it one by running Cloudflare's
``cloudflared tunnel --url``, which makes a quick tunnel with no account: a
random ``https://….trycloudflare.com`` address that forwards to this machine
for as long as the command runs.

This is for trying the chat server out. A real site gives ``serve`` its own HTTPS
address with ``--public-url``, and no tunnel is started.
"""

from __future__ import annotations

import platform
import re
import shutil
import subprocess
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

# The address a quick tunnel is given, as ``cloudflared`` prints it.
QUICK_TUNNEL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
START_TIMEOUT_SECONDS = 45.0
CLOUDFLARED_RELEASES = "https://github.com/cloudflare/cloudflared/releases"


def _install_hint() -> str:
    arch = None
    if platform.system() == "Linux":
        arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    if arch is None:
        return (
            f"install cloudflared for your operating system and CPU from {CLOUDFLARED_RELEASES}, "
            "then give its path with --cloudflared, or put it on PATH"
        )
    return (
        f"install cloudflared for Linux ({arch}):\n"
        f"  curl -fL -o ~/cloudflared {CLOUDFLARED_RELEASES}/latest/download/cloudflared-linux-{arch} &&\n"
        "  chmod +x ~/cloudflared\n"
        "then pass --cloudflared ~/cloudflared, or put it on PATH"
    )


class TunnelError(Exception):
    """The tunnel could not be started; the message says why and what to do."""


@dataclass
class Tunnel:
    """A running quick tunnel: its public address, and the process holding it open."""

    url: str
    process: subprocess.Popen

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


def cloudflared_path(given: str = "") -> str:
    """The ``cloudflared`` to run: the one given, or the one on ``PATH``."""
    if given:
        path = Path(given).expanduser()
        if path.is_file():
            return str(path)
        raise TunnelError(f"there is no cloudflared at {path}; {_install_hint()}")
    found = shutil.which("cloudflared")
    if found is None:
        raise TunnelError(f"cloudflared is not on PATH; {_install_hint()}")
    return found


def open_tunnel(port: int, cloudflared: str = "", command: Optional[List[str]] = None,
                timeout: float = START_TIMEOUT_SECONDS) -> Tunnel:
    """Start a quick tunnel to ``http://localhost:<port>`` and wait for its public address.

    ``command`` replaces the ``cloudflared`` command line, for a test.
    """
    command = command or [cloudflared_path(cloudflared), "tunnel", "--no-autoupdate",
                          "--url", f"http://localhost:{port}"]
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, text=True, bufsize=1)
    except OSError as e:
        raise TunnelError(f"could not run {command[0]}: {e}") from e
    found = threading.Event()
    seen = {"url": ""}
    last_lines: deque = deque(maxlen=8)

    def read() -> None:
        # Read to the end, so the process never blocks on a full pipe.
        for line in process.stdout:
            last_lines.append(line.rstrip())
            match = QUICK_TUNNEL.search(line)
            if match and not seen["url"]:
                seen["url"] = match.group(0)
                found.set()
        found.set()

    threading.Thread(target=read, name="tunnel-output", daemon=True).start()
    found.wait(timeout)
    if not seen["url"]:
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        stopped = process.poll() is not None
        Tunnel("", process).close()
        said = "\n  ".join(line for line in last_lines if line)
        why = "it stopped" if stopped else f"no address after {timeout:.0f} seconds"
        raise TunnelError(f"cloudflared gave no tunnel address ({why}). It said:\n  {said or '(nothing)'}")
    return Tunnel(seen["url"], process)
