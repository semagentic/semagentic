"""Voice calls: the runner of a workflow with a voice task, and the call itself.

**Two objects, for two scopes.** :class:`VoiceEnabledRunner` is a whole-graph
runner like the :class:`GraphRunner` it extends: one per conversation, giving
every node its turns. :class:`Call` is one node's call: it holds the runtime's
``call`` verb open and passes things between it and the runner.

**Typed work is not touched by any of this.** A workflow with no voice task is run
by ``GraphRunner``. Here, a pass with no call is run by ``GraphRunner._schedule``,
and during a call the other nodes take ordinary turns through ``_take_turn``.

**A voice task works only during a call.** Its model cannot take a typed turn, so
:meth:`VoiceEnabledRunner._ready` never offers it one, and what reaches its ports
between calls stays queued until :meth:`Call.feed` passes it into the next call.

**A call is one pass, and each spoken exchange is one turn.** The pass stays open
until the call ends, so what a node publishes waits for the hang-up, and a node
that fails during the call keeps it from being published.

**Why :meth:`VoiceEnabledRunner._schedule` is a second loop.** The typed one has two
things a call cannot use. It ends when nothing is running, which a silence in a
call would be. And each node in it runs on the worker pool until its turn ends,
where a call would hold a ``max_parallel`` slot from its first word to its last,
which could leave no slot for the workers it is waiting on. What decides who takes
a turn stays shared: ``_ready``, ``_can_take_turn``, ``_take`` and ``_settle``.

**Why :meth:`Call.feed` does not use ``_take``.** ``_take`` empties the node's
mailbox to make it ready for a new turn, and during a call that could wipe out an
Emit nobody has collected yet. So messages go straight into the session, and
:meth:`Call._collect` removes only the outbox files it has handed over. It reads
envelopes only, and not the loose files ``Mailbox.harvest`` also picks up: an Emit
may be under way as it reads, and its payload file is written before its envelope.
"""

from __future__ import annotations

import queue
import threading
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Deque, Dict, List, Optional

from ..egress import LIVE_HOSTS
from ..graph.envelope import Envelope, read_envelope, read_envelopes
from ..graph.layout import outbox_dir
from ..graph.spec import NodeSpec
from ..runtime.errors import EigenError, GraphError
from ..runtime.live_providers import live_provider_class
from .runner import GraphRunner, NodeRuntime, _payload_beside, with_gateway_app
from .workspace import node_workspace, prepare_node_workspace, queue_root

# How many frames may wait to go to the runtime. Audio beyond this is dropped, so a
# stall on the way to the voice model costs a moment of speech rather than growing into a
# delay, and never holds up the wire to root that these frames arrive on.
_OUTGOING_FRAMES = 64
# How long any other frame waits for room before it is dropped, for the same reason.
# A hang-up lost this way ends the call anyway: the runtime stops getting audio.
_OUTGOING_WAIT_SECONDS = 5.0
# How long to wait for what is still queued to reach the runtime when a call ends.
_WRITER_JOIN_SECONDS = 2.0


def allow_live_hosts(proxy, specs) -> None:
    """Let the voice models of the tasks ``specs`` through the egress proxy."""
    if proxy is None:
        return
    providers = {live_provider_class(spec.voice_model) for spec in specs}
    for provider in sorted(filter(None, providers), key=lambda found: found.name):
        proxy.allow_provider_url(f"https://{LIVE_HOSTS[provider.name]}")


class _CallLine:
    """How frames reach the runtime during a call, from any thread."""

    def __init__(self) -> None:
        self._outgoing: "queue.Queue[Optional[dict]]" = queue.Queue(_OUTGOING_FRAMES)
        self._writer: Optional[threading.Thread] = None

    def send(self, frame: dict) -> None:
        """Pass one frame to the runtime. Audio is dropped when the way there is backed up."""
        try:
            if frame.get("method") == "call_audio":
                self._outgoing.put_nowait(frame)
            else:
                self._outgoing.put(frame, timeout=_OUTGOING_WAIT_SECONDS)
        except queue.Full:
            pass

    def _write_outgoing(self, backend) -> None:
        while True:
            frame = self._outgoing.get()
            if frame is None:
                return
            try:
                backend.call_write(frame)
            except EigenError:
                # The runtime has gone, and the thread reading its output says so.
                # This goes on taking frames so that nothing waits on a full queue.
                pass

    def _start_writer(self, backend) -> None:
        self._writer = threading.Thread(target=self._write_outgoing, args=(backend,), name="voice-write", daemon=True)
        self._writer.start()

    def _stop_writer(self) -> None:
        self._outgoing.put(None)
        if self._writer is not None:
            self._writer.join(_WRITER_JOIN_SECONDS)


def _collect_outbox(spec: NodeSpec) -> Dict[str, List[Envelope]]:
    workspace = node_workspace(spec.name)
    return {
        port: read_envelopes(outbox_dir(workspace, port), root=workspace)
        for port in spec.output_names()
    }


def _forget_outbox(spec: NodeSpec, produced: Dict[str, List[Envelope]]) -> None:
    """Remove what has now been delivered, and nothing an Emit has written since."""
    workspace = node_workspace(spec.name)
    for port, envelopes in produced.items():
        directory = outbox_dir(workspace, port)
        for envelope in envelopes:
            (directory / (envelope.basename() + ".json")).unlink(missing_ok=True)
            if envelope.file:
                (directory / envelope.file).unlink(missing_ok=True)


class Call(_CallLine):
    """One open call on one node. Runs on threads of its own, off the worker pool."""

    def __init__(self, runner: "VoiceEnabledRunner", rid: int, spec: NodeSpec):
        super().__init__()
        self.runner = runner
        self.rid = rid
        self.spec = spec
        self.over = False
        # Done whenever there is something for the runner's loop to look at. A new
        # one replaces it each time the loop looks (:meth:`take_finished`).
        self.wake: Future = Future()
        self._lock = threading.Lock()
        self._finished: Deque[Future] = deque()
        self._backend = None

    def start(self) -> None:
        threading.Thread(target=self._run, name="voice-call", daemon=True).start()

    # -- to the runtime ----------------------------------------------------

    def feed(self) -> None:
        """Pass what has reached this node's ports into the session, under the usual rule."""
        if self._backend is None or self.over:
            return
        runner = self.runner
        name = self.spec.name
        root = queue_root()
        while runner._can_take_turn(name):
            moved = False
            for port in self.spec.input_names():
                waiting = runner._queued(name, port)
                if not waiting:
                    continue
                path = waiting[0]
                envelope = read_envelope(path, root=root)
                text = envelope.read_text(path.parent, root)
                payload = _payload_beside(path, envelope)
                path.unlink(missing_ok=True)
                if payload is not None:
                    payload.unlink(missing_ok=True)
                self.send({
                    "rid": self.rid,
                    "method": "call_input",
                    "params": {"port": port, "from": f"{envelope.node}:{envelope.port}", "text": text},
                })
                moved = True
            if not moved:
                return

    # -- from the runtime --------------------------------------------------

    def _run(self) -> None:
        name = self.spec.name
        try:
            runtime = self._runtime()
            with self.runner._cancel_lock:
                if self.runner._cancelled:
                    raise GraphError("the call was stopped", code="supervisor.call.workflow_stopped")
                self.runner._in_turn.add(name)
            backend = runtime.backend
            events = backend.call(self.rid, self.runner.gateway.call_audio)
            self._start_writer(backend)
            self._backend = backend
            self.runner.send(name, {"type": "call_started"})
            self._nudge()
            for event in events:
                kind = event.get("type")
                if kind == "call_turn_done":
                    self._finish_turn()
                elif kind == "call_over":
                    self.send({"rid": self.rid, "method": "call_end"})
                else:
                    event = with_gateway_app(event, self.runner.gateway, runtime.session_id, self.rid)
                    self.runner.send(name, event)
            self._close()
            self._finish_turn(last=True)
        except EigenError as e:
            self._close()
            self._fail(e)

    def _close(self) -> None:
        """Let go of the runtime. Before the last turn is handed over, which can end the pass.

        The writer is waited for because the node may take a typed turn next, and
        that writes to the same pipe with no lock.
        """
        self._stop_writer()
        with self.runner._cancel_lock:
            self.runner._in_turn.discard(self.spec.name)
        self.runner.send(self.spec.name, {"type": "call_ended"})

    def _runtime(self) -> NodeRuntime:
        """This node's runtime, started if it has none. The same one its typed turns use."""
        runner = self.runner
        name = self.spec.name
        prepare_node_workspace(self.spec, runner.graph.settings)
        runtime = runner.runtimes.get(name)
        if runtime is not None and runtime.backend.ended():
            runner._release(runner.runtimes.pop(name), self.rid)
            runtime = None
        if runtime is None:
            runtime = runner._start_runtime(self.rid, self.spec, node_workspace(name))
            runner.runtimes[name] = runtime
            runner.send(name, {"type": "agent_started"})
        return runtime

    def _finish_turn(self, last: bool = False) -> None:
        """Hand the runner what this turn emitted, the way a finished worker turn hands it."""
        done: Future = Future()
        done.set_result(self._collect())
        self._push(done, last)

    def _fail(self, error: EigenError) -> None:
        done: Future = Future()
        done.set_exception(error)
        self._push(done, True)

    def _collect(self) -> Dict[str, List[Envelope]]:
        return _collect_outbox(self.spec)

    def forget_collected(self, produced: Dict[str, List[Envelope]]) -> None:
        _forget_outbox(self.spec, produced)

    # -- to the runner's loop ----------------------------------------------

    def _push(self, done: Future, last: bool) -> None:
        with self._lock:
            self._finished.append(done)
            if last:
                self.over = True
            if not self.wake.done():
                self.wake.set_result(None)

    def _nudge(self) -> None:
        with self._lock:
            if not self.wake.done():
                self.wake.set_result(None)

    def take_finished(self) -> List[Future]:
        """The turns that have ended since the loop last looked."""
        with self._lock:
            finished = list(self._finished)
            self._finished.clear()
            if self.wake.done():
                self.wake = Future()
            return finished


class TestCall(_CallLine):
    """A call in a task's Test session: that task alone, with no workflow around it.

    On a thread of its own, because a call lasts minutes and the dispatcher's worker
    has to stay free: hanging up is itself a request, and so is whatever else the page
    sends meanwhile. Nothing can answer what the task emits, so it is only shown, as it
    is in a typed test.
    """

    def __init__(self, backend, spec: NodeSpec, rid: int, on_event, audio, on_end):
        super().__init__()
        self.backend = backend
        self.spec = spec
        self.rid = rid
        self.on_event = on_event
        self.audio = audio
        self.on_end = on_end
        self._thread = threading.Thread(target=self._run, name="voice-test-call", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout: float) -> None:
        self._thread.join(timeout)

    def hang_up(self) -> None:
        self.send({"rid": self.rid, "method": "call_end"})

    def typed(self, text: str) -> None:
        self.send({"rid": self.rid, "method": "call_input", "params": {"text": text}})

    def spoken_audio(self, data) -> None:
        self.send({"method": "call_audio", "params": {"data": data}, "unlogged": True})

    def _run(self) -> None:
        failure: Optional[EigenError] = None
        try:
            events = self.backend.call(self.rid, self.audio)
            self._start_writer(self.backend)
            self.on_event({"type": "call_started"})
            for event in events:
                kind = event.get("type")
                if kind == "call_turn_done":
                    self._show_emitted()
                elif kind == "call_over":
                    self.hang_up()
                else:
                    self.on_event(event)
            self._show_emitted()
        except EigenError as e:
            failure = e
        finally:
            # In a finally, because the page is waiting for this call's last frame.
            self._stop_writer()
            self.on_event({"type": "call_ended"})
            self.on_end(failure)

    def _show_emitted(self) -> None:
        produced = _collect_outbox(self.spec)
        workspace = node_workspace(self.spec.name)
        open_outputs = {port.name for port in self.spec.open_outputs()}
        for port, envelopes in produced.items():
            for envelope in envelopes:
                message = {
                    "node": self.spec.name,
                    "port": port,
                    "id": envelope.id,
                    "content_type": envelope.content_type,
                    "text": envelope.read_text(outbox_dir(workspace, port), workspace),
                }
                if port not in open_outputs:
                    message["unreachable"] = True
                self.on_event({"type": "output", "output": message})
        _forget_outbox(self.spec, produced)


class VoiceEnabledRunner(GraphRunner):
    """The whole-graph runner of a workflow with a voice task, able to hold a call."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._call: Optional[Call] = None
        self._expected: str = ""

    def run_call(self, rid: int, node: str) -> dict:
        """Run one pass that is a call on ``node``."""
        spec = self.graph.nodes.get(node)
        if node not in self.tasks or spec is None or not spec.voice_model:
            raise GraphError(f"'{node}' is not a task here that takes voice calls", code="supervisor.call.not_voice_task")
        self._expected = node
        try:
            return self.run(rid, {}, {node: ""})
        finally:
            self._expected = ""

    def call_frame(self, frame: dict) -> None:
        """Pass one frame from the page to the call. With no call open there is nobody to give it to."""
        call = self._call
        if call is not None and not call.over:
            call.send(frame)

    def _ready(self, turns: Dict[str, int], busy: set) -> List[str]:
        """The nodes that may take a typed turn, which a voice task never does."""
        return [name for name in super()._ready(turns, busy) if not self.graph.nodes[name].voice_model]

    def _allow_model_host(self, spec, cfg) -> None:
        """A voice model's host is allowed by :func:`allow_live_hosts`, and it has no typed one."""
        if not spec.voice_model:
            super()._allow_model_host(spec, cfg)

    def _start_runtime(self, rid, spec, workspace) -> NodeRuntime:
        runtime = super()._start_runtime(rid, spec, workspace)
        if spec.voice_model:
            try:
                self.gateway.grant_voice(runtime.session_id, live_provider_class(spec.voice_model).name, rid)
            except EigenError:
                self._release(runtime, rid)
                raise
        return runtime

    def _schedule(self, rid: int) -> None:
        """Run a pass, as a call when one was asked for."""
        name, self._expected = self._expected, ""
        if not name:
            super()._schedule(rid)
            return

        # The call is this node's turn of its own. It is not given one of the typed kind.
        self._openings.pop(name, None)
        self.had_a_turn.add(name)
        call = self._call = Call(self, rid, self.graph.nodes[name])
        turns: Dict[str, int] = {task: 0 for task in self.tasks}
        running: Dict[Future, str] = {}
        call.start()

        with ThreadPoolExecutor(max_workers=self.max_parallel) as pool:
            while True:
                if call is not None:
                    call.feed()
                busy = set(running.values()) | ({name} if call is not None else set())
                for task in self._ready(turns, busy):
                    if len(running) >= self.max_parallel or self._cancelled:
                        break
                    turns[task] += 1
                    taken = self._take(task)
                    running[pool.submit(self._take_turn, rid, self.graph.nodes[task], taken)] = task

                waiting = list(running) + ([call.wake] if call is not None else [])
                if not waiting:
                    break

                finished, _ = wait(waiting, return_when=FIRST_COMPLETED)
                for future in finished:
                    if future in running:
                        task = running.pop(future)
                        self._settle(task, future, turns[task])

                if call is not None:
                    for done in call.take_finished():
                        turns[name] += 1
                        self._settle(name, done, turns[name])
                        if done.exception() is None:
                            call.forget_collected(done.result())
                    if call.over:
                        call = self._call = None
