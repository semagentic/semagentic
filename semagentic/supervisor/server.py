"""One child supervisor process, owning one workflow execution root."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

from ..home import set_project
from ..logger import child_output, log_fatal, log_message
from ..runtime.errors import EXIT_FATAL, EXIT_OK, EigenError
from ..system_settings import SystemSettings, set_system_settings
from .backends import build_backend
from .dispatcher import Dispatcher
from .root_link import RootLink, RootRequests
from .session import Session
from .workspace import set_execution_root

_ROOT = "root"
_SUPERVISOR = "super"


def main() -> int:
    output_lock = threading.Lock()

    def emit(frame: dict) -> None:
        with output_lock:
            log_message(_SUPERVISOR, _ROOT, frame, "send")
            sys.stdout.write(json.dumps(frame, ensure_ascii=True) + "\n")
            sys.stdout.flush()

    requests = RootRequests(emit)
    root = RootLink(requests.request, emit)
    dispatcher = None
    stopping = None
    stop_code = EXIT_OK

    def stop(dispatcher, forget: bool, rid) -> None:
        nonlocal stop_code
        try:
            if dispatcher is not None:
                # Cancelled first: a conversation is stopped because its user,
                # or the workflow, wants it stopped, and the teardown would
                # otherwise wait for a running pass to finish.
                dispatcher.cancel()
                dispatcher.finish(forget=forget, rid=rid)
        except Exception as error:
            # Off the main thread, so ``__main__``'s handler never sees it.
            log_fatal(_SUPERVISOR, repr(error))
            stop_code = EXIT_FATAL
        emit({"type": "stopped", "rid": rid})

    for raw in sys.stdin:
        try:
            frame = json.loads(raw)
        except json.JSONDecodeError:
            emit({"type": "fatal", "error": "invalid child supervisor frame"})
            return EXIT_FATAL
        if not isinstance(frame, dict):
            emit({"type": "fatal", "error": "invalid child supervisor frame"})
            return EXIT_FATAL
        log_message(_ROOT, _SUPERVISOR, frame, "receive")
        kind = frame.get("type")
        if kind == "root_response":
            requests.deliver(frame)
            continue
        if kind == "configure":
            execution_root = Path(str(frame.get("execution_root") or ""))
            if not execution_root:
                emit({"type": "fatal", "error": "child supervisor needs an execution root"})
                return EXIT_FATAL
            project = str(frame.get("project") or "")
            if not project:
                emit({"type": "fatal", "error": "child supervisor needs a project"})
                return EXIT_FATAL
            set_project(project)
            set_execution_root(execution_root)
            set_system_settings(SystemSettings.from_dict({
                "log_path": str(frame.get("log_path") or "logs"),
            }))
            session = Session(build_backend("container"), gateway=root, backend_factory=lambda: build_backend("container"), proxy=_RootProxy(root))
            dispatcher = Dispatcher(session)
            dispatcher.workflow_approval_sink = emit
            dispatcher.add_workflow_sink(
                # Whatever pass the event belongs to, or nothing. A default
                # would be indistinguishable from a real pass id and would hide
                # an event that lost its way across the boundary.
                lambda event: emit({"type": "workflow_event", "rid": event.get("rid"), "event": event})
            )
            dispatcher.start()
            emit({"type": "ready", "rid": frame.get("rid")})
            continue
        if kind == "call_frame" and dispatcher is not None:
            session.call_frame(frame.get("frame") or {})
            continue
        if kind == "approval_decision" and dispatcher is not None:
            dispatcher.submit({"method": "approval_decision", "params": frame.get("params") or {}})
            continue
        if kind == "run_graph" and dispatcher is not None:
            # The rid root gave the message this pass is for. Every frame the
            # pass sends carries it.
            request = frame.get("request") or {}
            request["rid"] = frame.get("rid")
            requests.set_rid(request["rid"])
            dispatcher.submit(request)
            continue
        if kind == "stop":
            # On a thread of its own, because the teardown asks root to end the
            # session's gateway grant and release its proxy network, and root's
            # answers arrive on this loop. Root closes stdin once it reads
            # ``stopped``, which is what ends this loop.
            if stopping is None:
                # Anything but an explicit false forgets, so a frame that lost
                # the field ends the conversation rather than keeping it.
                forget = frame.get("forget") is not False
                # The teardown's requests to root are the stop's, not the last
                # pass's.
                requests.set_rid(frame.get("rid"))
                stopping = threading.Thread(
                    target=stop, args=(dispatcher, forget, frame.get("rid")), name="child-supervisor-stop"
                )
                stopping.start()
            continue
        emit({"type": "fatal", "error": "child supervisor is not configured"})
        return EXIT_FATAL
    if stopping is not None:
        stopping.join()
    return stop_code


class _RootProxy:
    """The proxy interface Session and GraphRunner need, delegated to root."""

    def __init__(self, root: RootLink):
        self.root = root

    managed = True
    def set_allowlist(self, allowlist): self.root.set_allowlist(allowlist)
    def allow_provider_url(self, url): self.root.allow_provider_url(url)
    def register_session(self, session_id, token, node=""): self.root.register_session_proxy(session_id, token, node)
    def end_session(self, session_id): self.root.end_session_proxy(session_id)
    def network_for(self, session_id): return self.root.network_for(session_id)
    def release_network(self, session_id): self.root.release_network(session_id)
    def gateway_proxy_url(self, session_id, token): return self.root.gateway_proxy_url(session_id, token)
    def proxy_url(self, session_id, token): return self.root.proxy_url(session_id, token)


if __name__ == "__main__":
    child_output(sys.argv[1:])
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as error:
        log_fatal(_SUPERVISOR, repr(error))
        raise SystemExit(EXIT_FATAL)
