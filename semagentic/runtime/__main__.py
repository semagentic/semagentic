"""The agent runtime as a process.

Everything this module can reach is what ships inside the sandbox image: the
agent loop, the provider adapters, the workspace tools. It reads JSON lines on
stdin and writes them on stdout, which is the same shape the gateway worker
uses one level out, and the same shape a container gives for free.

Its method set is the supervisor's backend interface, so driving a runtime here
and driving one in a container differ in how the process is started and in
nothing else.

The runtime streams events to its parent during each turn.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from typing import IO, Optional

from ..config import AgentConfig
from ..logger import NO_LOG_FLAG, child_output, log_fatal, log_message
from .errors import EXIT_FATAL, EXIT_OK, EigenError, error_code
from .server import RuntimeServer
from .socket_gateway_link import GatewayEndpoint

_SUPERVISOR = "super"
_AGENT = "agent"

# What the supervisor sends during a voice call. Any of them may still be on the
# way when the call ends, and nothing answers them, so here they are dropped: a
# reply would be read as the answer to the next request.
_CALL_FRAMES = {"call_audio", "call_input", "call_end"}


def _send(writer: IO[str], payload: dict) -> None:
    log_message(_AGENT, _SUPERVISOR, payload, "send")
    writer.write(json.dumps(payload, ensure_ascii=True) + "\n")
    writer.flush()


class _Session:
    """One runtime, driven over stdio."""

    def __init__(self, reader: IO[str], writer: IO[str]):
        self.reader = reader
        self.writer = writer
        self.runtime = RuntimeServer()
        self._link = None

    # -- verbs -------------------------------------------------------------

    def start_session(self, rid: int, params: dict) -> dict:
        endpoint = GatewayEndpoint.from_wire(params.get("gateway") or {})
        self._link = endpoint.link()
        cfg = AgentConfig.from_dict(params.get("config") or {})
        self.runtime.start_session(cfg, self._link, rid)
        return self.status()

    def run_turn(self, rid: int, params: dict) -> dict:
        for event in self.runtime.run_turn(rid, str(params.get("prompt", ""))):
            _send(self.writer, {"rid": rid, "type": "event", "event": event})
        return {"done": True}

    def call(self, rid: int, params: dict) -> dict:
        """Hold one voice call. Reads stdin itself until the call ends (:mod:`.live`)."""
        from .live import SHUT_DOWN, LiveCall

        spec = self.runtime.spec
        if self.runtime.node is None or spec is None or not spec.voice_model or self._link is None:
            raise EigenError("this node does not take voice calls", code="runtime.call_not_voice_node")
        lock = threading.Lock()

        def send(frame: dict) -> None:
            with lock:
                _send(self.writer, frame)

        if LiveCall(rid, self.runtime, self.reader, send, self._link.open_live).run() == SHUT_DOWN:
            self.stop_session(rid, {})
            _send(self.writer, {"rid": rid, "ok": True, "result": {"bye": True}})
            sys.exit(EXIT_OK)
        return {"done": True}

    def stop_session(self, rid: int, params: dict) -> dict:
        self.runtime.stop_session()
        link, self._link = self._link, None
        if link is not None:
            link.close()
        return {"stopped": True}

    def clear_history(self, rid: int, params: dict) -> dict:
        self.runtime.clear_history()
        return {"cleared": True}

    def set_config(self, rid: int, params: dict) -> dict:
        self.runtime.update_config(AgentConfig.from_dict(params.get("config") or {}))
        return self.status()

    def status(self, rid: Optional[int] = None, params: Optional[dict] = None) -> dict:
        from dataclasses import asdict

        return asdict(self.runtime.status())

    def models(self, rid: int, params: dict) -> dict:
        return self.runtime.list_models(rid)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="semagentic-runtime")
    parser.add_argument("--stdio", action="store_true", help="serve the runtime over stdio")
    parser.add_argument(NO_LOG_FLAG, action="store_true", help="make no log entries")
    args = parser.parse_args(argv)

    if not args.stdio:
        print("Use --stdio to start the runtime server", file=sys.stderr)
        return 2

    session = _Session(sys.stdin, sys.stdout)
    verbs = {
        "start_session": session.start_session,
        "run_turn": session.run_turn,
        "call": session.call,
        "stop_session": session.stop_session,
        "clear_history": session.clear_history,
        "set_config": session.set_config,
        "status": session.status,
        "models": session.models,
    }

    while True:
        raw = session.reader.readline()
        if not raw:
            session.stop_session(None, {})
            return EXIT_OK
        line = raw.strip()
        if not line:
            continue

        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _send(session.writer, {"rid": None, "ok": False, "error": "invalid JSON request", "code": "runtime.invalid_json_request"})
            continue

        log_message(_SUPERVISOR, _AGENT, req, "receive")
        rid = req.get("rid")
        method = req.get("method")

        if method == "shutdown":
            # End the session before the process, so the gateway connection is
            # closed rather than reset by a dying process — and so the runtime
            # unbinds its link instead of leaving one pointing at a socket that
            # is about to disappear.
            try:
                session.stop_session(rid, {})
            except Exception:
                pass
            _send(session.writer, {"rid": rid, "ok": True, "result": {"bye": True}})
            return EXIT_OK

        if method in _CALL_FRAMES:
            continue

        verb = verbs.get(method)
        if verb is None:
            _send(session.writer, {"rid": rid, "ok": False, "error": f"unknown method: {method}", "code": "runtime.unknown_method"})
            continue

        try:
            result = verb(rid, req.get("params") or {})
            _send(session.writer, {"rid": rid, "ok": True, "result": result})
        except EigenError as e:
            if e.recoverable:
                _send(session.writer, {"rid": rid, "ok": False, "error": str(e), "code": error_code(e)})
                continue
            log_fatal(_AGENT, str(e))
            _send(session.writer, {"rid": rid, "ok": False, "fatal": True, "error": str(e), "code": error_code(e)})
            return EXIT_FATAL
        except Exception as e:
            # Unknown, so unrecoverable by definition — this process is in a
            # state nobody reasoned about.
            log_fatal(_AGENT, f"unknown: {e!r}")
            _send(session.writer, {"rid": rid, "ok": False, "fatal": True, "error": f"unknown: {e!r}", "code": "runtime.unexpected"})
            return EXIT_FATAL


if __name__ == "__main__":
    # Here rather than in ``main``, so a test driving ``main`` in-process keeps
    # its own output mode instead of inheriting a child's.
    child_output(sys.argv[1:])
    sys.exit(main())
