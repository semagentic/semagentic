"""Relay child process entry point."""

from __future__ import annotations

import sys

from ..keychain_flag import keychain_from_argv
from ..logger import child_output, log_fatal, log_message
from ..runtime.errors import EXIT_FATAL, EXIT_OK, EigenError, TransportError
from .message import OutboundMessage
from .protocol import decode_frame, encode_frame
from .registry import default_registry
from .relay import Relay, use_project_keychain
from .spec import ChannelSpec


_SUPERVISOR = "super"
_RELAY = "relay"


def _emit(frame: dict) -> None:
    log_message(_RELAY, _SUPERVISOR, frame, "send")
    sys.stdout.write(encode_frame(frame))
    sys.stdout.flush()


def _emit_keychain(relay: Relay) -> None:
    # Whether this process's copy of the keychain still waits for a
    # passphrase. Root cannot read that itself without opening the store, and
    # asks the browser for one only when the gateway or the relay says so.
    _emit({"type": "keychain", "locked": relay.locked()})


def main() -> int:
    relay = Relay(default_registry(), _emit, lambda line: print(line, file=sys.stderr, flush=True))
    # The first frame, before any command is read. ``RelayProcess.start``
    # waits for it, so root knows the lock state of a relay it just started.
    _emit_keychain(relay)
    for raw in sys.stdin:
        if not raw.strip():
            continue
        try:
            frame = decode_frame(raw)
        except EigenError as e:
            _emit({"type": "error", "error": str(e)})
            continue
        log_message(_SUPERVISOR, _RELAY, frame, "receive")
        kind = frame.get("type")
        try:
            if kind == "unlock":
                try:
                    relay.unlock(str(frame.get("passphrase") or ""))
                finally:
                    _emit_keychain(relay)
            elif kind == "configure":
                specs = [ChannelSpec.from_dict(item) for item in frame.get("channels") or []]
                relay.configure(specs, cursors=frame.get("cursors") or {}, proxies=frame.get("proxy") or {})
            elif kind == "send":
                relay.send(OutboundMessage.from_wire(frame))
            elif kind == "stop":
                relay.close()
                _emit({"type": "stopped"})
                return EXIT_OK
            else:
                raise TransportError(f"unknown relay command: {kind}", code="relay.__main__.unknown_relay_command")
        except EigenError as error:
            if not error.recoverable:
                raise
            _emit({"type": "error", "error": str(error)})
    relay.close()
    return EXIT_OK


if __name__ == "__main__":
    child_output(sys.argv[1:])
    # The project's own store, named on the command line by root. Chosen here
    # rather than in ``main`` so a test driving ``main`` keeps the store it
    # set up.
    _instance = keychain_from_argv()
    if _instance:
        use_project_keychain(_instance)
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as error:
        log_fatal(_RELAY, repr(error))
        _emit({"type": "fatal", "error": f"unknown: {error!r}"})
        raise SystemExit(EXIT_FATAL)