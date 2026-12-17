"""Root's handle for one child supervisor process."""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

from ..conversation_log import forget, register, serving
from ..home import project_root
from ..logger import NO_LOG_FLAG, message_entry, write_entry_to
from ..runtime.errors import EigenError, error_code
from ..supervisor.log_drain import LogDrain

_ROOT = "root"
_SUPERVISOR = "super"
_STOP = object()

# How long a child is given to tear its session down once asked to stop. Its
# teardown stops the node containers, each given five seconds by the launcher.
_STOP_TIMEOUT = 30.0

# The root services that grant something to a child, each paired with the one
# that takes it back, in the order a child's own teardown takes them back.
_GRANTS = {
    "register_gateway_session": "end_gateway_session",
    "register_proxy_session": "end_proxy_session",
    "proxy_network": "release_proxy_network",
}
_REVOKES = {revoke: grant for grant, revoke in _GRANTS.items()}


class SupervisorProcess:
    """One child supervisor with an asynchronous root-services wire."""

    def __init__(self, execution_root: str, *, audit_log_path: Optional[str], log_path: str, service: Callable[[str, dict], dict], on_event: Callable[[dict], None], command: Optional[list[str]] = None):
        self.execution_root = execution_root
        self.audit_log_path = Path(audit_log_path) if audit_log_path is not None else None
        # What the gateway stamps on the entries it streams for this
        # conversation, so root can file them without a globally unique rid.
        self.log_tag = Path(execution_root).name
        self.log_path = log_path
        self.service = service
        self.on_event = on_event
        # Without an audit log nothing keeps this conversation's entries, so
        # the child is told to make none.
        self.command = command or [sys.executable, "-m", "semagentic.supervisor.server"] + (
            [] if self.audit_log_path is not None else [NO_LOG_FLAG]
        )
        self._proc: Optional[subprocess.Popen] = None
        self._queue: "queue.Queue[dict | object]" = queue.Queue(maxsize=128)
        self._writer: Optional[threading.Thread] = None
        self._reader: Optional[threading.Thread] = None
        self._log_drain: Optional[LogDrain] = None
        # What root has granted this child and the child has not yet given
        # back, by grant, as the session id each was granted for. Kept so a
        # child that is terminated, or dies, before its teardown runs does not
        # leave a gateway grant spending the user's credentials for a node that
        # is gone.
        self._held: dict[str, set[str]] = {grant: set() for grant in _GRANTS}
        self._held_lock = threading.Lock()

    def start(self, rid: Optional[int] = None) -> None:
        """Start the child. ``rid`` is the request it is started for."""
        if self.is_running():
            return
        try:
            self._proc = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True)
        except OSError as e:
            raise EigenError(f"failed to start child supervisor: {e}", code="root.supervisor_process.failed_start_child_supervisor")
        register(self.log_tag, self.audit_log_path)
        self._log_drain = LogDrain(
            self._proc.stderr,
            name=_SUPERVISOR,
            write=lambda entry: write_entry_to(self.audit_log_path, entry) if self.audit_log_path is not None else None,
        )
        self._log_drain.start()
        self._writer = threading.Thread(target=self._write_loop, name="child-supervisor-writer", daemon=True)
        self._reader = threading.Thread(target=self._read_loop, name="child-supervisor-reader", daemon=True)
        self._writer.start()
        self._reader.start()
        # The project as well as the execution root: a node's sources are the
        # project's, mounted from beside the authored workflow rather than
        # copied into the run, and the instance id that scopes the containers
        # this child starts is read from it.
        self._enqueue({
            "type": "configure",
            "rid": rid,
            "project": str(project_root()),
            "execution_root": self.execution_root,
            "log_path": self.log_path,
        })

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def run_graph(self, request: dict, rid: int) -> bool:
        """Hand one pass to the child, under the rid of the message it is for."""
        return self._enqueue({"type": "run_graph", "rid": rid, "request": request})

    def call_frame(self, frame: dict) -> bool:
        """Pass one frame to the voice call the child is running. Not logged: most are audio."""
        return self._enqueue({"type": "call_frame", "frame": frame, "unlogged": True})

    def answer_approval(self, approval_id: int, approved: bool) -> bool:
        return self._enqueue({
            "type": "approval_decision",
            "params": {"approval_id": approval_id, "approved": approved},
        })

    def close(self, *, forget_history: bool = True, rid: Optional[int] = None) -> None:
        """Ask the child to stop, and wait for it to finish its teardown.

        The child's teardown asks root to end its gateway grant and release its
        proxy network, so the writer stays up to carry the answers. The child
        says ``stopped`` when that teardown is done, the reader closes its stdin
        on seeing it, and the child exits on that end of input. A child that
        has not exited by :data:`_STOP_TIMEOUT` is terminated, and whatever its
        teardown had not reached is left for the proxy's own shutdown.

        ``forget_history`` false keeps each node's history in the execution root, for a
        frozen conversation that a later child will carry on. ``rid`` is the
        request that stopped it; a child stopped because it went idle has none.
        """
        proc = self._proc
        if proc is None:
            return
        self._enqueue({"type": "stop", "rid": rid, "forget": forget_history})
        try:
            proc.wait(timeout=_STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
            except OSError:
                pass
        self._proc = None
        self._end_writes()
        if self._writer is not None:
            writer, self._writer = self._writer, None
            writer.join(timeout=2.0)
        if self._reader is not None:
            reader, self._reader = self._reader, None
            reader.join(timeout=2.0)
        if self._log_drain is not None:
            drain, self._log_drain = self._log_drain, None
            drain.join()
        self._revoke_held(rid)
        forget(self.log_tag)

    def _revoke_held(self, rid: Optional[int]) -> None:
        """Take back whatever the child was granted and did not give back itself.

        Nothing is left when the child's own teardown ran. Before the log tag is
        forgotten, so the entries these calls make still reach this
        conversation's log.
        """
        with self._held_lock:
            held = {grant: sorted(ids) for grant, ids in self._held.items()}
            for ids in self._held.values():
                ids.clear()
        for grant, revoke in _GRANTS.items():
            for session_id in held[grant]:
                try:
                    with serving(self.log_tag):
                        self.service(revoke, {"session_id": session_id, "rid": rid})
                except EigenError:
                    # Best effort: one that fails must not keep the rest held.
                    pass

    def _enqueue(self, frame: dict) -> bool:
        if not self.is_running():
            return False
        try:
            self._queue.put_nowait(frame)
            return True
        except queue.Full:
            return False

    def _end_writes(self) -> None:
        """Let the writer finish what is queued, then close the child's stdin."""
        try:
            self._queue.put_nowait(_STOP)
        except queue.Full:
            pass

    def _write_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        try:
            while True:
                frame = self._queue.get()
                if frame is _STOP:
                    return
                self._write_message(_ROOT, _SUPERVISOR, frame, "send")
                proc.stdin.write(json.dumps(frame, ensure_ascii=True) + "\n")
                proc.stdin.flush()
        except OSError:
            return
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def _read_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for raw in proc.stdout:
            try:
                frame = json.loads(raw)
            except json.JSONDecodeError:
                self.on_event({"type": "fatal", "error": "child supervisor returned invalid JSON"})
                return
            if not isinstance(frame, dict):
                self.on_event({"type": "fatal", "error": "child supervisor returned invalid frame"})
                return
            self._write_message(_SUPERVISOR, _ROOT, frame, "receive")
            if frame.get("type") == "root_request":
                self._enqueue(self._service(frame))
            else:
                if frame.get("type") == "stopped":
                    # Every request the child's teardown made has been
                    # answered by now, because it waited for each answer.
                    self._end_writes()
                self.on_event(frame)

    def _write_message(self, sender: str, receiver: str, frame: dict, status: str) -> None:
        if self.audit_log_path is None:
            return
        entry = message_entry(sender, receiver, frame, status)
        if entry is not None:
            write_entry_to(self.audit_log_path, entry)

    def _service(self, frame: dict) -> dict:
        request_id = frame.get("id")
        # Echoed back as the child sent it, so the reply lands in the log under
        # the pass that asked. The child's own, never one invented here.
        rid = frame.get("rid")
        method = str(frame.get("method") or "")
        params = frame.get("params") or {}
        try:
            # This runs on this child's own reader thread, and the gateway call
            # it makes runs on the same one, so naming the conversation here is
            # what lets an entry written inside that call find its way back.
            with serving(self.log_tag):
                result = self.service(method, params)
            self._track(method, params)
            return {"type": "root_response", "rid": rid, "id": request_id, "ok": True, "result": result}
        except EigenError as e:
            return {"type": "root_response", "rid": rid, "id": request_id, "ok": False, "error": str(e), "code": error_code(e)}

    def _track(self, method: str, params: dict) -> None:
        """Note a grant made to the child, or one it has given back."""
        session_id = str(params.get("session_id") or "")
        if not session_id:
            return
        with self._held_lock:
            if method in _GRANTS:
                self._held[method].add(session_id)
            elif method in _REVOKES:
                self._held[_REVOKES[method]].discard(session_id)
