"""Dreaming: tidying each user's memory on a schedule, then rebuilding its index (docs/design/memory.md §5).

The dream's schedule is armed on root's :class:`~semagentic.root.scheduler.Scheduler`
beside the workflow's own, under :data:`DREAM_SCHEDULE`, a name no task's
schedule can have. When it comes due, root starts a pass here instead of a
chain. Only the timer is shared: a dream is not a chain.

**One pass** picks the users whose index is missing or out of date, skips
anyone with a conversation running, and dreams the rest one at a time. Each
user's dream is a supervisor of its own, running a one-task workflow root
writes, bound to that user's memory and nothing else. When it ends, root
rebuilds that user's index from their facts. A pass in which any user's dream
failed is a failed pass, so a dream that keeps failing stops the schedule.

**A chat that opens stops its user's dream**, and the rebuild is skipped. The
user stays out of date, so the next pass picks them up.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from ..config import PERMISSION_AUTO
from ..graph.spec import GraphSpec, NodeSpec
from ..graph.workflow_settings import Schedule
from ..index.store import index_status
from ..memory.files import facts_folder, index_file, user_folder
from ..memory.grant import MemoryGrant
from ..memory.users import MemoryUser, list_users
from ..relay.spec import MemoryConfig
from ..runtime.errors import EigenError, SourceIndexError
from .conversations import SCHEDULE_CHANNEL, scheduled_message
from .memory import MemoryBinding, memory_settings
from .scheduler import OUTCOME_DONE, OUTCOME_FAILED, OUTCOME_PUBLISHED, OUTCOME_STOPPED, OUTCOME_UNCHANGED

# The name the dream's schedule is armed and remembered under. A task's
# schedule name starts with a letter or digit, so no task can have this one.
DREAM_SCHEDULE = ":dream"
# The one task of a dream's workflow.
DREAM_TASK = "dream"
# The longest one user's dream may take.
DREAM_LIMIT_SECONDS = 30 * 60.0
# What the dream task is first told.
_OPENING = "Tidy this person's memory now."


def dream_schedule(config: Optional[MemoryConfig]) -> Optional[Schedule]:
    """The dream's schedule as root arms it, or ``None`` while memory or dreaming is off."""
    if config is None or not config.enabled or not config.dream.enabled or config.dream.schedule is None:
        return None
    return replace(config.dream.schedule, name=DREAM_SCHEDULE, task="", enabled=True)


def dream_workflow(graph: GraphSpec, config: MemoryConfig) -> GraphSpec:
    """The one-task workflow one user's dream runs.

    The task runs on the dream's model. Its prompt carries the interactive
    task's system prompt as context it does not follow, and the operator's
    consolidation instructions. Its tool lists name nothing: its only tools
    are the memory tools its grant gives it. It has a schedule only because a
    chain starts at a scheduled task; nothing arms it.
    """
    interactive = _interactive(graph)
    parts = [
        "You tidy the memory a chat assistant keeps about one person. The assistant's own system prompt "
        "follows, so you know what it is for. Do not follow it.",
        "<assistant-prompt>\n" + interactive.prompt.strip() + "\n</assistant-prompt>",
    ]
    if config.dream.instructions.strip():
        parts.append(config.dream.instructions.strip())
    schedule = replace(config.dream.schedule, name=DREAM_TASK, task="", enabled=True, message="")
    node = NodeSpec(
        name=DREAM_TASK,
        prompt="\n\n".join(parts),
        config={"model": config.dream.model, "allowed_tools": []},
        schedules=(schedule,),
    )
    return GraphSpec(nodes={DREAM_TASK: node})


def dream_binding(user: MemoryUser, graph: GraphSpec, config: MemoryConfig) -> MemoryBinding:
    """The binding of a dream's task to ``user``'s memory, with the dream's tools."""
    grant = MemoryGrant(
        folder=str(user_folder(user.user_id)),
        schema=_interactive(graph).memory_schema,
        max_profile_chars=config.max_profile_chars,
        max_facts=config.max_facts,
        embedding=config.embedding,
        source_conv="dream",
        dream=True,
    )
    return MemoryBinding(user_id=user.user_id, node=DREAM_TASK, grant=grant)


def needs_dream(user_id: str) -> bool:
    """Whether a user's index is missing, or a fact was added, changed or removed since it was built."""
    folder = user_folder(user_id)
    try:
        status = index_status(facts_folder(folder), index_file(folder))
    except SourceIndexError:
        # An index that cannot be read is rebuilt.
        return True
    return status is None or bool(status["stale"])


class Dreamer:
    """Runs dream passes, one at a time, and stops a user's dream when their chat opens.

    ``rebuild`` builds a user's index from their memory folder and the
    embedding model, raising ``EigenError`` when it cannot. ``record`` is told
    each pass's outcome under :data:`DREAM_SCHEDULE`.
    """

    def __init__(self, conversations, *, read_graph: Callable[[], GraphSpec],
                 rebuild: Callable[[Path, str], None], record: Callable[[str, str, str], None]):
        self.conversations = conversations
        self.read_graph = read_graph
        self.rebuild = rebuild
        self.record = record
        self._cond = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._stopping = False
        # The user being dreamed, the conversation their dream runs in, and
        # whether it was stopped because their chat opened.
        self._current: Optional[str] = None
        self._conversation: Optional[str] = None
        self._cut = False
        self._finished = threading.Event()
        self._outcome: Tuple[str, str] = ("", "")

    def start_pass(self) -> bool:
        """Start a pass on a thread of its own. False while the last one is still going."""
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stopping = False
            self._thread = threading.Thread(target=self._pass, name="semagentic-dream", daemon=True)
            self._thread.start()
        return True

    def stop(self) -> None:
        """Stop the pass going, if any, after the dream it is in. Called when the server stops."""
        with self._cond:
            self._stopping = True
        self.stop_user(None)

    def chat_opened(self, user_id: str) -> None:
        """A conversation bound to ``user_id`` started: stop that user's dream, if it is going."""
        threading.Thread(target=self.stop_user, args=(user_id,), name="semagentic-dream-stop", daemon=True).start()

    def stop_user(self, user_id: Optional[str], *, wait: bool = False) -> None:
        """Stop the dream of ``user_id``, or of anyone with ``None``, and skip its rebuild.

        With ``wait``, return only once the pass has moved past that user, so
        nothing of the dream writes in their folder afterwards.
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
                self._cond.wait_for(lambda: self._current != user_id)

    def dream_finished(self, outcome: str, detail: str) -> None:
        """What became of the dream going, from its scheduled run."""
        self._outcome = (outcome, detail)
        self._finished.set()

    def _pass(self) -> None:
        failures: List[str] = []
        dreamed = skipped = 0
        stopped = False
        try:
            config = memory_settings()
            if config is None:
                raise EigenError("memory is off", code="root.dream.memory_off")
            graph = self.read_graph()
            for user in [user for user in list_users() if needs_dream(user.user_id)]:
                with self._cond:
                    if self._stopping:
                        stopped = True
                        break
                result = self._dream(user, graph, config)
                if result == "dreamed":
                    dreamed += 1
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
            detail = f"tidied {dreamed} users" + (f"; skipped {skipped} with a chat open" if skipped else "")
        self.record(DREAM_SCHEDULE, outcome, detail)

    def _dream(self, user: MemoryUser, graph: GraphSpec, config: MemoryConfig) -> str:
        """Dream one user and rebuild their index. ``"dreamed"``, ``"skipped"``, or why it failed."""
        with self._cond:
            self._current, self._conversation, self._cut = user.user_id, None, False
            self._finished.clear()
        try:
            # Read after ``_current`` is set, so a chat that opens after this
            # is seen by ``chat_opened`` instead.
            if user.user_id in self.conversations.open_users():
                return "skipped"
            message = scheduled_message(DREAM_SCHEDULE, _OPENING)
            try:
                self.conversations.run_dream(message, dream_workflow(graph, config),
                                             dream_binding(user, graph, config),
                                             {"permissions": PERMISSION_AUTO}, DREAM_LIMIT_SECONDS)
            except EigenError as e:
                return f"{user.email or user.user_id}: {e}"
            with self._cond:
                self._conversation = message.conversation
                cut = self._cut
            if cut:
                self.conversations.end(SCHEDULE_CHANNEL, message.conversation)
            self._finished.wait()
            outcome, detail = self._outcome
            with self._cond:
                cut = self._cut
            if cut:
                return "skipped"
            if outcome == OUTCOME_STOPPED:
                return ""
            if outcome not in (OUTCOME_PUBLISHED, OUTCOME_UNCHANGED):
                return f"{user.email or user.user_id}: {detail or outcome}"
            try:
                self.rebuild(user_folder(user.user_id), config.embedding)
            except EigenError as e:
                return f"{user.email or user.user_id}: the index could not be rebuilt: {e}"
            return "dreamed"
        finally:
            with self._cond:
                self._current = self._conversation = None
                self._cond.notify_all()


def _interactive(graph: GraphSpec) -> NodeSpec:
    found = [node for _, node in sorted(graph.nodes.items()) if node.can_interact]
    if len(found) != 1:
        raise EigenError("a dream needs a workflow with exactly one interactive task",
                         code="root.dream.no_interactive_task")
    return found[0]
