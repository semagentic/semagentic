"""What lets a server run with nobody at the editor (architecture §5.3).

Each piece here belongs to one ``serve`` option, and does nothing unless that
option is given:

* ``--token-file`` and ``--passphrase-file`` name files holding a credential.
  :func:`read_option_file` reads them, and refuses a file anyone but its owner
  may read.
* ``--passphrase-file`` unlocks the gateway's and the relay's stores without
  the editor's prompt (:func:`unlock_with_file`).
* ``--start`` starts the server at launch if it was active at the last
  shutdown. The editor's Start server and Stop server record
  that in the project's state folder (:func:`remember_running`).
* ``--status-file`` keeps a small JSON file describing the server up to date,
  for a program that decides whether the machine may be stopped
  (:class:`StatusWriter`).

The passphrase is read from its file each time a store needs it rather than
kept: root reads no secret, and a passphrase held in its memory would be a key
to every one of them in a process that has no use for it.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable, Optional

from ..home import semagentic_home
from ..runtime.errors import EigenError, error_code

TOKEN_OPTION = "--token-file"
PASSPHRASE_OPTION = "--passphrase-file"

# Whether the server was active, in the project's state folder.
RUNNING_FILE = "running.json"
# How often the status file is rewritten, in seconds.
STATUS_INTERVAL_SECONDS = 5.0

# A token travels in the editor's URL, so it is made of the characters a URL
# carries unescaped, and it is long enough that it cannot be guessed. The
# minted one is 64 hex digits.
_TOKEN_SHAPE = re.compile(r"[A-Za-z0-9._~-]{32,}")


def read_option_file(path: str, option: str) -> str:
    """The value kept in the file ``option`` names, without its line ending.

    Refused when the file is missing, empty, or readable by anyone but its
    owner. The value is a credential, and a file others may read would make it
    theirs. Leading and trailing spaces are kept, since a passphrase may have
    them.
    """
    where = Path(path).expanduser()
    try:
        info = where.stat()
        text = where.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise EigenError(f"{option} {path}: cannot read it ({e})", code="root.unattended.option_file_unreadable")
    if os.name != "nt" and info.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise EigenError(
            f"{option} {path}: other users may read or change this file. Allow its owner alone, "
            f"for example with chmod 600", code="root.unattended.option_file_not_private"
        )
    value = text.rstrip("\r\n")
    if not value:
        raise EigenError(f"{option} {path}: the file is empty", code="root.unattended.option_file_empty")
    if "\n" in value or "\r" in value:
        raise EigenError(f"{option} {path}: the file holds more than one line", code="root.unattended.option_file_lines")
    return value


def read_token_file(path: str) -> str:
    """The client token kept in ``path``, refused when it could be guessed or cannot go in a URL."""
    token = read_option_file(path, TOKEN_OPTION)
    if not _TOKEN_SHAPE.fullmatch(token):
        raise EigenError(
            f"{TOKEN_OPTION} {path}: a token is at least 32 characters, each a letter, a digit, "
            f"or one of . _ ~ -", code="root.unattended.token_not_usable"
        )
    return token


def require_passphrase_store(gateway, rid: int, path: str) -> None:
    """Refuse ``--passphrase-file`` where the store is not opened with a passphrase.

    The macOS Keychain and the Windows Credential Manager are opened by the
    user's login, so a passphrase file would be read and never used.
    """
    if not gateway.secrets_status(rid)["takes_passphrase"]:
        raise EigenError(
            f"{PASSPHRASE_OPTION} {path}: this install's secret store is not opened with a passphrase",
            code="root.unattended.store_takes_no_passphrase",
        )


def unlock_with_file(path: str, gateway, relay, rid: int) -> bool:
    """Open the gateway's and the relay's stores with the passphrase kept in ``path``.

    Nothing is read when neither store is locked. The gateway is given the
    passphrase first, and checks it, so one that does not open the store never
    reaches the relay. The editor's unlock goes in the same order. Returns
    whether a passphrase was given.
    """
    if not gateway.needs_unlock(rid) and not relay.locked():
        return False
    passphrase = read_option_file(path, PASSPHRASE_OPTION)
    try:
        gateway.unlock(passphrase, rid)
    except EigenError as e:
        raise EigenError(f"{PASSPHRASE_OPTION} {path}: {e}", code=error_code(e))
    relay.unlock(passphrase)
    return True


def remember_running(running: bool, *, confirmed_bash: tuple[str, ...] = ()) -> None:
    """Record whether the server is running, for the next ``serve --start``.

    A record that cannot be written is reported and does not prevent the server from
    starting or stopping: what it costs is that the next ``serve --start``
    acts on the record before it.
    """
    try:
        _write_json(semagentic_home() / RUNNING_FILE, {"running": bool(running), "confirmed_bash": confirmed_bash})
    except OSError as e:
        print(f"could not record whether the server is running: {e}", file=sys.stderr)


def last_start() -> Optional[dict]:
    """Local author confirmations for a running server, or None after a stop."""
    try:
        data = json.loads((semagentic_home() / RUNNING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("running") is True else None


def was_running() -> bool:
    """Whether the server was active when the project last shut down."""
    return last_start() is not None


class StatusWriter:
    """Rewrite one JSON file with ``snapshot()`` every few seconds, until closed.

    The file says what the server is doing, for a program outside it that has
    to decide whether the machine may be stopped. Its ``updated`` time tells
    that program whether root is still writing it. Root removes it at shutdown.
    """

    def __init__(self, path: str, snapshot: Callable[[], dict], interval: float = STATUS_INTERVAL_SECONDS):
        self.path = Path(path).expanduser()
        self.snapshot = snapshot
        self.interval = interval
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """Write the file once, raising if it cannot be written, then keep it current."""
        try:
            self.write()
        except OSError as e:
            raise EigenError(f"--status-file {self.path}: cannot write it ({e})", code="root.unattended.status_file_unwritable")
        self._thread = threading.Thread(target=self._run, name="status-file", daemon=True)
        self._thread.start()

    def write(self) -> None:
        # Readable by others: it holds no secret, and its reader may be a
        # program running as another user.
        _write_json(self.path, self.snapshot(), mode=0o644)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.write()
            except (OSError, EigenError) as e:
                # The server goes on without it. The file's ``updated`` time
                # stops moving, which is what its reader watches for.
                print(f"status file: {e}", file=sys.stderr)

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.interval + 5)
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def _write_json(path: Path, data: dict, mode: Optional[int] = None) -> None:
    """Replace ``path`` with ``data`` in one step, so a reader never sees half of it.

    The file is its owner's alone unless ``mode`` says otherwise.
    """
    payload = (json.dumps(data, sort_keys=True) + "\n").encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    replaced = False
    try:
        with os.fdopen(fd, "wb") as stream:
            if mode is not None and os.name != "nt":
                os.fchmod(stream.fileno(), mode)
            stream.write(payload)
        os.replace(temporary, path)
        replaced = True
    finally:
        if not replaced:
            try:
                os.unlink(temporary)
            except OSError:
                pass
