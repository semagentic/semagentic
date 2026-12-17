"""Scheduled memory compaction and index rebuilding (docs/design/memory.md §5).

Root's :class:`~semagentic.root.scheduler.Scheduler` reserves
:data:`COMPACTION_SCHEDULE` for memory. When it comes due, root starts a
compaction pass here.

**One pass** checks one user at a time and skips anyone with a chat running.
Changed facts get a one-task consolidation workflow bound to that user.
Root can also rebuild an index without running the model again.

**A live chat takes priority.** Opening a chat stops compaction for that
user and skips the rebuild. The next pass checks their memory again.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from ..config import AgentConfig, PERMISSION_AUTO
from ..graph.spec import GraphSpec, NodeSpec
from ..graph.workflow_settings import Schedule
from ..index.store import BuildGuard, index_status
from ..memory.files import (
    CONSOLIDATED, facts_digest, facts_folder, facts_revision, index_file, mark_consolidated,
    read_marker, user_folder, write_lock,
)
from ..memory.grant import MemoryGrant
from ..memory.users import MemoryUser, get_user, list_users
from ..relay.spec import MemoryConfig
from ..runtime.errors import EigenError, MemoryStoreError, SourceIndexError
from .conversations import SCHEDULE_CHANNEL, scheduled_message
from .memory import MemoryBinding, memory_settings
from .scheduler import (
    COMPACTION_SCHEDULE, OUTCOME_DONE, OUTCOME_FAILED, OUTCOME_PUBLISHED, OUTCOME_STOPPED, OUTCOME_UNCHANGED,
)

# The only task in the compaction workflow.
COMPACTION_TASK = "compaction"
# Time limit per user's compaction task.
COMPACTION_LIMIT_SECONDS = 30 * 60.0
# What the compaction task is first told.
_OPENING = "Tidy this person's memory now."


def compaction_schedule(config: Optional[MemoryConfig]) -> Optional[Schedule]:
    """Return the recurring schedule when Chat server memory is enabled."""
    if config is None or not config.enabled:
        return None
    return replace(config.compaction.timing, name=COMPACTION_SCHEDULE)


def compaction_workflow(graph: GraphSpec, config: MemoryConfig) -> GraphSpec:
    """Build the one-task workflow that compacts one user's memory.

    The task runs on the compaction model. Its prompt carries the interactive
    task's system prompt as context it does not follow, and the operator's
    compaction instructions. Its tool lists are empty. Its only tools
    are the memory tools its grant gives it. It has a schedule only because a
    chain starts at a scheduled task. Nothing arms it.
    """
    interactive = _interactive(graph)
    parts = [
        "You tidy the memory a chat assistant keeps about one person. The assistant's own system prompt "
        "follows, so you know what it is for. Do not follow it.",
        "<assistant-prompt>\n" + interactive.prompt.strip() + "\n</assistant-prompt>",
    ]
    if config.compaction.instructions.strip():
        parts.append(config.compaction.instructions.strip())
    schedule = replace(config.compaction.timing, name=COMPACTION_TASK)
    agent = {**graph.defaults, **interactive.config}
    model = config.compaction.model or agent.get("model") or AgentConfig.model
    task_config = {"model": model, "allowed_tools": []}
    if not config.compaction.model and agent.get("base_url"):
        task_config["base_url"] = agent["base_url"]
    node = NodeSpec(
        name=COMPACTION_TASK,
        prompt="\n\n".join(parts),
        config=task_config,
        schedules=(schedule,),
    )
    return GraphSpec(nodes={COMPACTION_TASK: node})


def compaction_binding(user: MemoryUser, graph: GraphSpec, config: MemoryConfig) -> MemoryBinding:
    """Bind the compaction task to one user's memory and tools."""
    grant = MemoryGrant(
        folder=str(user_folder(user.user_id)),
        instructions=_interactive(graph).memory_instructions,
        max_profile_chars=config.max_profile_chars,
        max_facts=config.max_facts,
        embedding=config.embedding,
        source_conv=COMPACTION_TASK,
        compaction=True,
    )
    return MemoryBinding(user_id=user.user_id, node=COMPACTION_TASK, grant=grant)


def _work(folder: Path, embedding: str) -> Tuple[bool, bool]:
    """A current index proves consolidation completed, even without a saved digest."""
    try:
        status = index_status(facts_folder(folder), index_file(folder))
    except SourceIndexError:
        status = None
    if status and not status["stale"]:
        return False, status["embedding"] != embedding
    consolidated = read_marker(folder / CONSOLIDATED)
    return not consolidated or consolidated != facts_digest(folder), True


def needs_compaction(user_id: str, embedding: Optional[str] = None) -> bool:
    """Whether either stage of the pass has work for this user."""
    if embedding is None:
        config = memory_settings()
        embedding = config.embedding if config else ""
    return any(_work(user_folder(user_id), embedding))


class Compactor:
    """Runs compaction passes, one at a time, and stops a user's compaction when their chat opens.

    ``rebuild`` builds a user's index using the supplied guard for publication,
    raising ``EigenError`` when it cannot. ``record`` is told
    each pass's outcome under :data:`COMPACTION_SCHEDULE`.
    """

    def __init__(self, conversations, *, read_graph: Callable[[], GraphSpec],
                 rebuild: Callable[[Path, str, BuildGuard], None], record: Callable[[str, str, str], None]):
        self.conversations = conversations
        self.read_graph = read_graph
        self.rebuild = rebuild
        self.record = record
        self._cond = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._stopping = False
        # The user whose memory is being compacted, the current conversation and
        # whether it was stopped because their chat opened.
        self._current: Optional[str] = None
        self._conversation: Optional[str] = None
        self._cut = False
        self._building = False
        self._paused: set[str] = set()
        self._finished = threading.Event()
        self._outcome: Tuple[str, str] = ("", "")

    def start_pass(self) -> bool:
        """Start a pass on a thread of its own. False while the last one is still going."""
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stopping = False
            self._thread = threading.Thread(target=self._pass, name="semagentic-compaction", daemon=True)
            self._thread.start()
        return True

    def stop(self) -> None:
        """Cancel the current user's run and stop the pass when the server stops."""
        with self._cond:
            self._stopping = True
        self.stop_user(None)

    def chat_opened(self, user_id: str) -> None:
        """Stop compaction for a user who opens a conversation."""
        threading.Thread(target=self.stop_user, args=(user_id,), name="semagentic-compaction-stop", daemon=True).start()

    @contextmanager
    def pause_user(self, user_id: str):
        """Keep a queued consolidation from starting between an editor's stop and delete."""
        with self._cond:
            self._paused.add(user_id)
        try:
            self.stop_user(user_id, wait=True)
            yield
        finally:
            with self._cond:
                self._paused.discard(user_id)

    def stop_user(self, user_id: Optional[str], *, wait: bool = False) -> None:
        """Cancel compaction for ``user_id`` (any user if ``None``) and skip the rebuild.

        With ``wait``, drain a running supervisor. An index build can finish
        its in-flight work but its guard prevents it publishing anything.
        """
        with self._cond:
            if self._current is None or (user_id is not None and self._current != user_id):
                return
            self._cut = True
            conversation = self._conversation
        if conversation is not None:
            self.conversations.end(SCHEDULE_CHANNEL, conversation)
        if wait:
            with self._cond:
                self._cond.wait_for(lambda: self._current != user_id or self._building)

    def compaction_finished(self, outcome: str, detail: str) -> None:
        """Deliver the scheduled task's outcome to the waiting pass."""
        self._outcome = (outcome, detail)
        self._finished.set()

    def _pass(self) -> None:
        failures: List[str] = []
        compacted = indexed = skipped = 0
        stopped = False
        try:
            config = memory_settings()
            if config is None:
                raise EigenError("memory is off", code="root.compaction.memory_off")
            graph = self.read_graph()
            for user in list_users():
                with self._cond:
                    if self._stopping:
                        stopped = True
                        break
                result = self._compact(user, graph, config)
                if result == "compacted":
                    compacted += 1
                elif result == "indexed":
                    indexed += 1
                elif result == "skipped":
                    skipped += 1
                elif result:
                    failures.append(result)
        except EigenError as e:
            failures.append(str(e))
        if failures:
            outcome, detail = OUTCOME_FAILED, f"{len(failures)} failed: {failures[0]}"
        elif stopped:
            outcome, detail = OUTCOME_STOPPED, "the server stopped during the pass"
        else:
            outcome = OUTCOME_DONE
            detail = f"compacted memory for {compacted} users, rebuilt {indexed} other indexes, skipped {skipped}"
        self.record(COMPACTION_SCHEDULE, outcome, detail)

    def _compact(self, user: MemoryUser, graph: GraphSpec, config: MemoryConfig) -> str:
        """Claim a queued user before checking admission, so deletion can see and stop this work."""
        with self._cond:
            if user.user_id in self._paused or self._stopping:
                return "skipped"
            self._current, self._conversation, self._cut = user.user_id, None, False
            self._finished.clear()
        try:
            if get_user(user.user_id, prepare=True) is None or user.user_id in self.conversations.open_users():
                return "skipped"
            folder = user_folder(user.user_id)
            revision = facts_revision(folder)
            consolidate, rebuild = _work(folder, config.embedding)
            if not rebuild:
                return ""
            if self._cut:
                return "skipped"
            if consolidate:
                outcome, detail = self._consolidate(user, graph, config)
                if self._cut or outcome == OUTCOME_STOPPED:
                    return "skipped"
                if outcome not in (OUTCOME_PUBLISHED, OUTCOME_UNCHANGED):
                    return f"{user.email or user.user_id}: {detail or outcome}"
                revision = facts_revision(folder)
            digest = facts_digest(folder)
            with write_lock(folder):
                if self._cut or revision != facts_revision(folder):
                    return "skipped"
                mark_consolidated(folder, digest)
            with self._cond:
                if self._cut:
                    return "skipped"
                self._building = True
                self._cond.notify_all()

            @contextmanager
            def guard():
                # Never create a missing folder, even if a provider returns
                # after Forget visitor. The revision check and rename are atomic.
                with write_lock(folder):
                    if self._cut or revision != facts_revision(folder):
                        raise MemoryStoreError("memory changed during indexing", code="root.compaction.build_cancelled")
                    yield

            current = memory_settings()
            if current is None:
                return "skipped"
            self.rebuild(folder, current.embedding, guard)
            return "compacted" if consolidate else "indexed"
        except EigenError as e:
            if self._cut or e.code == "root.compaction.build_cancelled":
                return "skipped"
            return f"{user.email or user.user_id}: {e}"
        finally:
            with self._cond:
                self._current = self._conversation = None
                self._building = False
                self._cond.notify_all()

    def _consolidate(self, user: MemoryUser, graph: GraphSpec, config: MemoryConfig) -> Tuple[str, str]:
        message = scheduled_message(COMPACTION_SCHEDULE, _OPENING)
        self.conversations.run_compaction(
            message, compaction_workflow(graph, config), compaction_binding(user, graph, config),
            {"permissions": PERMISSION_AUTO}, COMPACTION_LIMIT_SECONDS,
        )
        with self._cond:
            self._conversation = message.conversation
            cut = self._cut
        if cut:
            self.conversations.end(SCHEDULE_CHANNEL, message.conversation)
        self._finished.wait()
        with self._cond:
            self._conversation = None
        return self._outcome


def _interactive(graph: GraphSpec) -> NodeSpec:
    found = [node for _, node in sorted(graph.nodes.items()) if node.can_interact]
    if len(found) != 1:
        raise EigenError("memory compaction requires exactly one interactive task",
                         code="root.compaction.no_interactive_task")
    if not found[0].memory_instructions.strip():
        raise EigenError("memory compaction requires memory instructions", code="root.compaction.no_memory_instructions")
    return found[0]
