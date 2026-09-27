"""Relay child process entry point."""

from __future__ import annotations

import sys

from ..logger import force_stream_output, log_fatal, log_message
from ..runtime.errors import EXIT_FATAL, EXIT_OK, EigenError, TransportError
from .message import OutboundMessage
from .protocol import decode_frame, encode_frame
from .registry import default_registry
from .relay import Relay
from .spec import ChannelSpec


_SUPERVISOR = "super"
_RELAY = "relay"


def _emit(frame: dict) -> None:
    log_message(_RELAY, _SUPERVISOR, frame, "send")
    sys.stdout.write(encode_frame(frame))
    sys.stdout.flush()


def main() -> int:
    relay = Relay(default_registry(), _emit, lambda line: print(line, file=sys.stderr, flush=True))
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
                relay.unlock(str(frame.get("passphrase") or ""))
                _emit({"type": "unlocked"})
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
                raise TransportError(f"unknown relay command: {kind}")
        except EigenError as error:
            if not error.recoverable:
                raise
            _emit({"type": "error", "error": str(error)})
    relay.close()
    return EXIT_OK


if __name__ == "__main__":
    force_stream_output()
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as error:
        log_fatal(_RELAY, repr(error))
        _emit({"type": "fatal", "error": f"unknown: {error!r}"})
        raise SystemExit(EXIT_FATAL)