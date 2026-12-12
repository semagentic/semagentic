"""What a node is, what an edge is, and what makes a graph runnable.

A graph is read from files and checked before anything runs. ``problems``
returns every fault as a sentence naming the node and the port it concerns,
rather than raising at the first one, so a caller can report them together
against the graph they came from. It is what stands between a bad graph and a
run that half-starts.

**A node is not always an agent.** The two kinds differ in what runs, not in how
they take turns or how their inputs and outputs travel — an agent, or a python
function, both consume envelopes on input ports and produce them on output
ports. That is what lets the runner treat them alike and what lets a graph mix
them.

**A port is an edge, named.** Nothing declares one. Every edge carries a name
and that name is the port at both of its ends, so two edges sharing a name are
one port and two edges with different names are two — which is the whole of how
an author says whether a node joins its inputs or takes a turn on either. The one kind
a node does declare is an open port, because there is no edge to name it: it is
where the graph meets whatever is outside it.

**A node's name is its identity.** It names the spec file, the prompt file, the
workspace folder, and both ends of every edge. Nothing is minted, so a node is
found again by the name it was given.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Tuple

from ..config import PERMISSION_AUTO
from ..runtime.errors import GraphError
from ..runtime.live_providers import live_provider_class
from ..runtime.tools import ToolRegistry
from .events import EVENT_FINISH_TURN, EVENTS, EventRef
from .problems import Problem, problem_details
from .task_code import CODE_TOOL, TaskCode
from .workflow_settings import INPUT_LOCAL, Schedule, WorkflowSettings, schedules_from

# What a name may be. A node's name is a folder under the workspace root and a
# filename under the nodes directory, and a port's name is a folder in a node's
# inbox, outbox and queue, so both are held to what is safe on every platform
# this runs on rather than to what JSON allows.
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

def valid_node_name(name: str) -> bool:
    return isinstance(name, str) and bool(_NAME.match(name)) and len(name) <= 64


def valid_port_name(name: str) -> bool:
    return valid_node_name(name)


def _dedup(ports: List["Port"]) -> List["Port"]:
    """Ports by name, first mention winning.

    Two edges naming one port is the ordinary case rather than a fault, so this
    is how a name becomes one port however many edges carry it.
    """
    seen = set()
    kept = []
    for port in ports:
        if port.name in seen:
            continue
        seen.add(port.name)
        kept.append(port)
    return kept


@dataclass(frozen=True)
class VoiceSpec:
    """How a task on a voice model talks. Neither field makes it a voice task: its model does.

    ``prompt`` is added to the task's own prompt during a call, for what only
    speech needs: how long to talk, what to do with a number read aloud.
    """

    voice_name: str = ""
    prompt: str = ""

    @staticmethod
    def from_data(data, task: str) -> "VoiceSpec":
        if data is None:
            return VoiceSpec()
        if not isinstance(data, dict):
            raise GraphError(f"task '{task}': 'voice' must be an object", code="graph.spec.voice_must_object")
        unknown = sorted(set(data) - {"voice_name", "prompt"})
        if unknown:
            raise GraphError(f"task '{task}': 'voice' has unknown keys: {', '.join(unknown)}", code="graph.spec.voice_unknown_keys")
        return VoiceSpec(
            voice_name=str(data.get("voice_name") or ""),
            prompt=str(data.get("prompt") or ""),
        )

    def to_dict(self) -> dict:
        data = {}
        if self.voice_name:
            data["voice_name"] = self.voice_name
        if self.prompt:
            data["prompt"] = self.prompt
        return data


class NodeKind(str, Enum):
    """What runs when a node is scheduled.

    An agent node runs the agent loop, which is what calls tools — a tool call
    is something an agent decides to make, not a kind of node. A function node
    runs a python function instead, for work that needs no model.

    Both run inside the sandbox. A function node's code is as steerable by a
    model as an agent's next tool call, since a model may have written it, so
    putting it anywhere else would be putting model-authored code outside the
    boundary that exists for exactly that (architecture §1).
    """

    AGENT = "agent"
    FUNCTION = "function"


# What a node's two communication ports are called. They are where the workflow
# meets whatever is outside it, and the names are deliberately channel-neutral:
# a prompt typed in the browser and a chat message arrive on the same port as
# the same envelope. The node cannot tell which, and does not need to.
COMM_IN = "input"
COMM_OUT = "output"

# The tool a task produces its outputs with. Named here because the graph is
# what decides a task has outputs at all, and so is what can tell that a task
# granted no way to use them will never say anything.
EMIT_TOOL = "Emit"

# The tool a task searches its indexed source folders with. The gateway offers
# it only to a task that has an index, so it is granted by an indexed entry in
# ``sources`` and is not a tool an author picks.
DOCUMENT_SEARCH_TOOL = "DocumentSearch"

# The tool a task publishes files with. Granting it is what makes a task
# publish: root gives the task a folder to publish in only when it has it.
PUBLISH_TOOL = "PublishFiles"

# The tools a task reads and writes one user's memory with
# (docs/design/memory.md). The gateway offers them only to a session root
# granted that user's memory: the interactive task of a Chat server
# conversation with a logged-in user, or that user's dream. They are never
# written in ``allowed_tools``: the grant is what gives them.
MEMORY_SEARCH_TOOL = "MemorySearch"
MEMORY_SAVE_TOOL = "MemorySave"
MEMORY_FORGET_TOOL = "MemoryForget"
MEMORY_UPDATE_PROFILE_TOOL = "MemoryUpdateProfile"
MEMORY_LIST_RECENT_TOOL = "MemoryListRecent"
# What the interactive task is given, and what a dream is given: the dream also
# lists a user's facts, newest first, to tidy them.
MEMORY_TOOLS = (MEMORY_SEARCH_TOOL, MEMORY_SAVE_TOOL, MEMORY_FORGET_TOOL, MEMORY_UPDATE_PROFILE_TOOL)
DREAM_TOOLS = MEMORY_TOOLS + (MEMORY_LIST_RECENT_TOOL,)


@dataclass(frozen=True)
class MemorySchemaSpec:
    """What the interactive task remembers about each user, as its author wrote it.

    ``profile_sections`` are the sections each user's profile is organized
    in. ``fact_categories`` are the kinds of dated facts it saves, and
    ``capture_rules`` says when to save one and when to fill in its dates.
    ``exclusions`` is what must never be stored. The live task and the dream
    both follow it.
    """

    profile_sections: Tuple[str, ...] = ()
    fact_categories: Tuple[str, ...] = ()
    capture_rules: str = ""
    exclusions: str = ""

    @property
    def empty(self) -> bool:
        return not (self.profile_sections or self.fact_categories
                    or self.capture_rules.strip() or self.exclusions.strip())

    @property
    def filled(self) -> bool:
        """Whether it says enough to remember anything: a profile section and a fact category."""
        return bool(self.profile_sections and self.fact_categories)

    @staticmethod
    def from_data(data, task: str) -> "MemorySchemaSpec":
        if data is None:
            return MemorySchemaSpec()
        if not isinstance(data, dict):
            raise GraphError(f"task '{task}': 'memory_schema' must be an object", code="graph.spec.memory_schema_must_object")
        unknown = sorted(set(data) - {"profile_sections", "fact_categories", "capture_rules", "exclusions"})
        if unknown:
            raise GraphError(f"task '{task}': 'memory_schema' has unknown keys: {', '.join(unknown)}",
                             code="graph.spec.memory_schema_unknown_keys")
        return MemorySchemaSpec(
            profile_sections=_names_list(data.get("profile_sections"), task, "profile_sections"),
            fact_categories=_names_list(data.get("fact_categories"), task, "fact_categories"),
            capture_rules=_text(data.get("capture_rules"), task, "capture_rules"),
            exclusions=_text(data.get("exclusions"), task, "exclusions"),
        )

    def to_dict(self) -> dict:
        data: dict = {}
        if self.profile_sections:
            data["profile_sections"] = list(self.profile_sections)
        if self.fact_categories:
            data["fact_categories"] = list(self.fact_categories)
        if self.capture_rules.strip():
            data["capture_rules"] = self.capture_rules
        if self.exclusions.strip():
            data["exclusions"] = self.exclusions
        return data


def _names_list(raw, task: str, key: str) -> Tuple[str, ...]:
    """A memory schema's list of names: each one line of text, without repeats."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise GraphError(f"task '{task}': 'memory_schema.{key}' must be a list of names",
                         code="graph.spec.memory_schema_list")
    names = []
    for item in raw:
        name = item.strip()
        if "\n" in name or "\r" in name:
            raise GraphError(f"task '{task}': each name in 'memory_schema.{key}' must be one line",
                             code="graph.spec.memory_schema_name_line")
        if name and name not in names:
            names.append(name)
    return tuple(names)


def _text(raw, task: str, key: str) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise GraphError(f"task '{task}': 'memory_schema.{key}' must be text", code="graph.spec.memory_schema_text")
    return raw


@dataclass(frozen=True)
class SourceSpec:
    """One folder of files a task needs, by its name under the task's sources.

    The name and never a path: the folder is ``docs/<task>/<name>/`` in
    whichever project the workflow is in. ``indexed`` says the task searches
    the folder, and ``embedding`` is the model its vectors come from, or ``""``
    for keyword search only.
    """

    name: str
    indexed: bool = False
    embedding: str = ""

    def to_dict(self) -> dict:
        data: dict = {"name": self.name}
        if self.indexed:
            data["index"] = {"embedding": self.embedding} if self.embedding else {}
        return data


@dataclass(frozen=True)
class Port:
    """One named input or output of a node.

    A port is not declared anywhere — it *is* the edges that reach it, named.
    Every edge carrying the same name at the same node is the same port, which
    is what makes a join and a shared queue two wirings rather than two
    concepts. The exception is a communication port, which has no edge to name
    it because the thing on its other end is outside the graph; those come from
    ``can_interact`` and from nothing else.
    """

    name: str
    description: str = ""
    # Output ports only: the input ports of this same node that what leaves here
    # can come back on. Derived from the wiring, because a node reads its own
    # spec and no edges — without it a task cannot tell that dispatching work
    # will give it another turn, and cannot plan past the turn it is in.
    returns: Tuple[str, ...] = ()

    @staticmethod
    def from_data(data) -> "Port":
        """Accept ``"draft"`` as well as ``{"name": "draft", ...}``.

        A port is usually just a name, so the short form is what most specs
        hold; the object form is there for the one thing a port can also carry.
        """
        if isinstance(data, str):
            return Port(name=data)
        if not isinstance(data, dict):
            raise GraphError(f"a port must be a name or an object, not {type(data).__name__}", code="graph.spec.port_must_name_object")
        name = data.get("name")
        if not isinstance(name, str) or not name:
            raise GraphError("a port needs a name", code="graph.spec.port_needs_name")
        return Port(
            name=name,
            description=str(data.get("description", "")),
            returns=tuple(str(p) for p in (data.get("returns") or [])),
        )

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "returns": list(self.returns),
        }


@dataclass
class NodeSpec:
    """One node, as authored and as the runtime later reads it back.

    The same shape travels twice: the supervisor loads it from
    ``nodes/<name>.json`` plus ``prompts/<name>.md`` to schedule with, then
    writes it into that node's own workspace — as ``spec/node.json`` plus
    ``spec/prompt.md`` — for the runtime to build from. The same two files
    either side, because the split is the same one: structure in JSON, prose in
    markdown.

    ``prompt`` is therefore the one field no spec file carries. It is filled
    from the file beside it, wherever that pair is being read from, which is
    also what keeps a node's objective out of every other node's reach: the
    authored copy is outside every workspace, and the copy inside one is only
    ever that node's own.
    """

    name: str
    kind: NodeKind = NodeKind.AGENT
    description: str = ""
    prompt: str = ""
    entrypoint: str = ""            # function nodes: "<path in workspace>:<callable>"
    # Derived. Filled in by the graph this node belongs to, and written into the
    # node's workspace for the runtime to read: it is what decides whether the
    # node is offered an Emit tool and what its briefing describes.
    inputs: Tuple[Port, ...] = ()
    outputs: Tuple[Port, ...] = ()
    config: dict = field(default_factory=dict)
    can_interact: bool = False      # whether a counterpart may be bound to this node
    # When this task starts on its own: at most one schedule, kept as a list
    # because that is how the file holds it. A task with one is scheduled: it
    # and every task connected to it run apart from every conversation, once
    # each time it comes due (``GraphSpec.chain``).
    schedules: Tuple[Schedule, ...] = ()
    # The tasks whose published files this task reads, each mounted
    # read-only. Reading wakes nothing: the task reads them when its own work
    # calls for it.
    uses_files_from: Tuple[str, ...] = ()
    # The events of other tasks this task listens to (``graph.events``). When
    # one is raised, a conversation task that listens takes a turn in every
    # chat (``GraphSpec.listeners``). Listening grants nothing to read.
    listens_to: Tuple[EventRef, ...] = ()
    # The folders of files this task needs, each by its name under the task's
    # sources, and whether it is indexed for search. Left out of the file when
    # empty. Whether each is on disk is the project's to say, not the graph's.
    sources: Tuple[SourceSpec, ...] = ()
    code: Optional[TaskCode] = None
    shared_code: bool = False      # set only when loading an execution snapshot
    # How this task talks if it is on a voice model. Left out of the file when empty.
    voice: VoiceSpec = VoiceSpec()
    # What the interactive task remembers about each user, when the Chat server
    # channel has memory on. Left out of the file when empty.
    memory_schema: MemorySchemaSpec = MemorySchemaSpec()

    # -- accessors ---------------------------------------------------------

    @property
    def indexed_sources(self) -> Tuple[SourceSpec, ...]:
        """The sources this task searches."""
        return tuple(source for source in self.sources if source.indexed)

    @property
    def publishes(self) -> bool:
        """Whether this task publishes files: it is an agent whose ``allowed_tools`` names ``PublishFiles``.

        Root gives it a folder to publish in, and publishes what is there when
        the work it was part of finishes. Only a list that names the tool
        counts. What a task publishes is read in every conversation, so an
        absent ``allowed_tools``, which gives every other tool, does not turn
        publishing on.
        """
        if self.kind is not NodeKind.AGENT:
            return False
        allowed = self.config.get("allowed_tools")
        disallowed = self.config.get("disallowed_tools")
        return (isinstance(allowed, list) and PUBLISH_TOOL in allowed
                and not (isinstance(disallowed, list) and PUBLISH_TOOL in disallowed))

    @property
    def voice_model(self) -> str:
        """The voice model this task is on, or "" for a task on any other model.

        A task on a voice model works only during a call. A model the workflow's
        ``defaults`` name does not count: a voice task names its own.
        """
        model = str(self.config.get("model") or "")
        return model if self.kind is NodeKind.AGENT and live_provider_class(model) else ""

    def input_names(self) -> List[str]:
        return [p.name for p in self.inputs]

    def output_names(self) -> List[str]:
        return [p.name for p in self.outputs]

    def has_output(self, port: str) -> bool:
        return any(p.name == port for p in self.outputs)

    def has_input(self, port: str) -> bool:
        return any(p.name == port for p in self.inputs)

    def open_inputs(self) -> List[Port]:
        """The ports outside the graph may deliver to. Only an interactive node
        has any, and it has them by being one.

        **A workflow's interface is its interactive nodes and nothing else.**
        Every other port is an edge, so it has a supplier inside the graph and
        a consumer inside it. That is what makes "what reaches the outside" a
        question with one answer rather than a rule about which dangling port
        counts, and it is why nothing here is authored: a node opens onto the
        outside because somebody said it may be spoken to.
        """
        if not self.can_interact:
            return []
        return [Port(name=COMM_IN, description="what arrives from outside this workflow")]

    def open_outputs(self) -> List[Port]:
        if not self.can_interact:
            return []
        return [Port(name=COMM_OUT, description="what leaves this workflow")]

    # -- serialization -----------------------------------------------------

    @staticmethod
    def from_dict(name: str, data: dict) -> "NodeSpec":
        """Build a spec from what a spec file holds — which is not the prompt.

        A prompt is prose, and prose in a JSON string is a single escaped line
        nobody can read or diff. It lives beside this file instead, in
        ``prompts/<name>.md``, found by the node's own name; ``load_node`` reads
        it. Saying so here rather than ignoring the key is the difference
        between a prompt that is not applied and a prompt the user is told to
        move.
        """
        if not isinstance(data, dict):
            raise GraphError(f"task '{name}': the spec must be a JSON object", code="graph.spec.task_spec_must_json")

        for key in ("prompt", "prompt_file"):
            if key in data:
                raise GraphError(
                    f"task '{name}': '{key}' is not read from a spec file. A task's "
                    f"prompt is the file prompts/{name}.md, found by the task's name.", code="graph.spec.task_not_read_spec"
                )

        raw_kind = str(data.get("kind", NodeKind.AGENT.value))
        try:
            kind = NodeKind(raw_kind)
        except ValueError:
            kinds = ", ".join(k.value for k in NodeKind)
            raise GraphError(f"task '{name}': unknown kind '{raw_kind}' (expected one of: {kinds})", code="graph.spec.task_unknown_kind_expected")

        config = data.get("config") or {}
        if not isinstance(config, dict):
            raise GraphError(f"task '{name}': 'config' must be an object", code="graph.spec.task_config_must_object")

        # The derived ports, when this is the copy written into a node's
        # workspace rather than the authored file. Read back rather than
        # recomputed because the runtime has no graph to recompute them from —
        # it can see one workspace, which is the whole point of the boundary.
        try:
            inputs = tuple(Port.from_data(p) for p in (data.get("inputs") or []))
            outputs = tuple(Port.from_data(p) for p in (data.get("outputs") or []))
        except GraphError as e:
            raise GraphError(f"task '{name}': {e}", code="graph.spec.task")

        code = TaskCode.from_data(data.get("code"), name)
        if code is not None and kind is not NodeKind.AGENT:
            raise GraphError(f"task '{name}': only agent tasks can register code tools",
                             code="graph.spec.code_requires_agent")
        config = dict(config)
        allowed = config.get("allowed_tools")
        if code and code.entrypoint and isinstance(allowed, list) and CODE_TOOL not in allowed:
            config["allowed_tools"] = [*allowed, CODE_TOOL]
        return NodeSpec(
            name=name,
            kind=kind,
            description=str(data.get("description", "")),
            entrypoint=str(data.get("entrypoint", "")),
            inputs=inputs,
            outputs=outputs,
            config=config,
            can_interact=bool(data.get("can_interact", False)),
            schedules=schedules_from(data.get("schedules"), f"task '{name}'"),
            uses_files_from=_uses_files_from(data.get("uses_files_from"), name),
            listens_to=_listens_to(data.get("listens_to"), name),
            sources=_sources(data.get("sources"), name),
            code=code,
            voice=VoiceSpec.from_data(data.get("voice"), name),
            memory_schema=MemorySchemaSpec.from_data(data.get("memory_schema"), name),
        )

    @staticmethod
    def from_authored(data: dict) -> "NodeSpec":
        """One node arriving whole, as fields rather than as the two files it is kept in.

        ``name``, ``spec`` and ``prompt``: the same split those files are
        written in — structure apart from prose, paired by the node's name —
        carried in one object because a node is authored and sent in one piece.
        Reading that shape is this package's, not the caller's: a node is a node
        however it arrived, and the alternative is a second place that knows a
        prompt is not a key of a spec.

        The prompt is put on the spec, which is where :func:`load_node` puts the
        one it found beside a spec file, so both ways of arriving at a node hand
        back the same thing — and :func:`write_node` takes it from there either
        way.
        """
        if not isinstance(data, dict):
            raise GraphError(f"a task must be an object, not {type(data).__name__}", code="graph.spec.task_must_object_not")
        raw = data.get("spec") or {}
        name = str(data.get("name") or "")
        if isinstance(raw, dict):
            for key in ("inputs", "outputs", "open_inputs", "open_outputs"):
                if key in raw:
                    raise GraphError(
                        f"task '{name}': '{key}' is not authored. A task's ports are the "
                        "names of the edges that reach it, plus the two that "
                        "'can_interact' opens onto whatever is outside the workflow", code="graph.spec.task_not_authored_task"
                    )
        spec = NodeSpec.from_dict(name, raw)
        spec.prompt = str(data.get("prompt") or "")
        return spec

    def to_authored(self) -> dict:
        """This node in the shape :meth:`from_authored` reads.

        What a client is given back is what it may send again, so an editor that
        opens a node and saves it unchanged writes back what it opened.
        """
        return {"name": self.name, "spec": self.to_dict(), "prompt": self.prompt}

    def to_dict(self, *, include_code: bool = True) -> dict:
        data = {
            "name": self.name,
            "kind": self.kind.value,
            "description": self.description,
            "entrypoint": self.entrypoint,
            "config": self.config,
            "can_interact": self.can_interact,
            "schedules": [schedule.to_dict() for schedule in self.schedules],
            "uses_files_from": list(self.uses_files_from),
            "listens_to": [str(ref) for ref in self.listens_to],
        }
        if self.sources:
            data["sources"] = [source.to_dict() for source in self.sources]
        if include_code and self.code is not None:
            data["code"] = self.code.to_dict()
        voice = self.voice.to_dict()
        if voice:
            data["voice"] = voice
        memory_schema = self.memory_schema.to_dict()
        if memory_schema:
            data["memory_schema"] = memory_schema
        return data

    def to_workspace_dict(self) -> dict:
        """This node as its own workspace holds it: the authored fields, and the
        ports the graph derived for it.

        The derived ports are written down here and nowhere else that a node can
        reach. A runtime sees one workspace and no graph, so a port it was not
        told about is one it cannot have.
        """
        data = self.to_dict(include_code=False)
        data["inputs"] = [p.to_dict() for p in self.inputs]
        data["outputs"] = [p.to_dict() for p in self.outputs]
        return data

    # -- validation --------------------------------------------------------

    def problems(self, check_prompt: bool = True) -> List[str]:
        """What is wrong with this node on its own, without reference to a graph."""
        found: List[str] = []
        if not valid_node_name(self.name):
            found.append(Problem(
                "task_name_invalid",
                f"task '{self.name}': a name must be lowercase letters, digits, '-' or '_', "
                "start with a letter or digit, and be at most 64 characters",
                task=self.name,
            ))

        if check_prompt and self.kind is NodeKind.AGENT and not self.prompt.strip():
            found.append(Problem(
                "prompt_missing",
                f"task '{self.name}': an agent task needs a prompt — write one in "
                f"prompts/{self.name}.md. Its own objective is the whole of its system "
                "prompt, so there is no default to fall back on",
                task=self.name,
            ))
        if self.kind is NodeKind.FUNCTION and not self.entrypoint.strip():
            found.append(Problem(
                "entrypoint_missing",
                f"task '{self.name}': a function task needs an entrypoint, as "
                "'<path in the task's workspace>:<callable>'",
                task=self.name,
            ))
        if self.kind is NodeKind.FUNCTION and ":" not in self.entrypoint:
            if self.entrypoint.strip():
                found.append(Problem(
                    "entrypoint_no_callable",
                    f"task '{self.name}': entrypoint '{self.entrypoint}' names no callable "
                    "(expected '<path>:<callable>')",
                    task=self.name, entrypoint=self.entrypoint,
                ))

        found.extend(self._tool_grant_problems())
        found.extend(self._index_grant_problems())
        if self.voice_model and not self.can_interact:
            found.append(Problem(
                "voice_not_interactive",
                f"task '{self.name}': a task on a voice model takes calls, so it must be "
                "interactive. Turn on 'can_interact', or choose another model",
                task=self.name,
            ))
        if not self.memory_schema.empty and not self.can_interact:
            found.append(Problem(
                "memory_schema_not_interactive",
                f"task '{self.name}': only the interactive task remembers users, so this task "
                "cannot have a memory schema. Turn on 'can_interact', or remove 'memory_schema'",
                task=self.name,
            ))
        return found

    def tools_a_call_cannot_run(self, permissions: str) -> List[str]:
        """The tools this task names that cannot run on a voice call under ``permissions``.

        A call has nobody to ask for an approval, so a tool that would ask cannot run.
        External MCP tools are approved on their server's page. A task with no
        ``allowed_tools`` is given the tools that can run on a call.
        """
        allowed = self.config.get("allowed_tools")
        if permissions == PERMISSION_AUTO or not isinstance(allowed, list):
            return []
        disallowed = self.config.get("disallowed_tools") or []
        registry = ToolRegistry.default()
        found = []
        for name in allowed:
            tool = registry.get(name)
            # Neither is in the default registry: each is registered only for a
            # task that has it. Both ask for approval.
            refused = tool.requires_approval({}) if tool is not None else name in (CODE_TOOL, PUBLISH_TOOL)
            if refused and name not in disallowed:
                found.append(name)
        return found

    def _tool_grant_problems(self) -> List[str]:
        """Whether this task's tool grants leave it able to produce anything.

        ``allowed_tools`` is taken literally — a task may call what it names and
        nothing else — so a list that leaves out ``Emit`` describes a task that
        runs, ends its turn and delivers nothing, on every turn, for as long as
        the workflow exists. That is a silent failure, and the only moment it can
        be caught is here, before anything runs.

        Checked only for a task with an output port. One with none has nothing to
        emit, so ``Emit`` is not registered for it and naming it would be the
        error instead.
        """
        if self.kind is not NodeKind.AGENT or not self.outputs:
            return []
        allowed = self.config.get("allowed_tools")
        disallowed = self.config.get("disallowed_tools")
        ports = ", ".join(self.output_names())
        if isinstance(allowed, list) and EMIT_TOOL not in allowed:
            return [Problem(
                "emit_not_allowed",
                f"task '{self.name}': 'allowed_tools' does not include '{EMIT_TOOL}', so it "
                f"cannot produce anything on {ports}. Add '{EMIT_TOOL}', or remove "
                "'allowed_tools' to give it every tool",
                task=self.name, ports=ports,
            )]
        if isinstance(disallowed, list) and EMIT_TOOL in disallowed:
            return [Problem(
                "emit_withheld",
                f"task '{self.name}': 'disallowed_tools' withholds '{EMIT_TOOL}', so it cannot "
                f"produce anything on {ports}",
                task=self.name, ports=ports,
            )]
        return []


    def _index_grant_problems(self) -> List[str]:
        """Whether this task's tool grants let it search the folders it has indexed.

        ``allowed_tools`` is taken literally, as for ``Emit``: an index a task
        may not search is one it never uses, and nothing at run time says so.
        """
        if not self.indexed_sources:
            return []
        allowed = self.config.get("allowed_tools")
        disallowed = self.config.get("disallowed_tools")
        withheld = (isinstance(allowed, list) and DOCUMENT_SEARCH_TOOL not in allowed) or (
            isinstance(disallowed, list) and DOCUMENT_SEARCH_TOOL in disallowed
        )
        if not withheld:
            return []
        sources = ", ".join(source.name for source in self.indexed_sources)
        return [Problem(
            "source_search_not_allowed",
            f"task '{self.name}': it has indexed sources ({sources}) but may not call "
            f"'{DOCUMENT_SEARCH_TOOL}', so it cannot search them. Add '{DOCUMENT_SEARCH_TOOL}' to its "
            "'allowed_tools', or remove 'allowed_tools' to give it every tool",
            task=self.name, sources=sources,
        )]


@dataclass(frozen=True)
class Edge:
    """One connection: what ``source`` produces under ``name`` reaches ``target``.

    The name is the edge's, and it is the port at both ends. That is the whole
    of how ports come to exist, and it is what lets one name do the work several
    separate declarations used to:

    * Two edges leaving one node under the same name are one output port. The
      producer emits once and every destination gets a copy — fan-out.
    * Two edges arriving at one node under *different* names are two input
      ports, and the node waits for both — a join.
    * Two edges arriving at one node under the *same* name are one input port
      fed from two places, and whichever arrives first gives the node a turn. That is
      also how feedback closes a cycle without adding a port the first pass
      would deadlock waiting on.
    """

    name: str
    source: str
    target: str

    @staticmethod
    def from_dict(data: dict) -> "Edge":
        if not isinstance(data, dict):
            raise GraphError("an edge must be a JSON object with 'name', 'from' and 'to'", code="graph.spec.edge_must_json_object")
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise GraphError("an edge needs a 'name', which is the port at both of its ends", code="graph.spec.edge_needs_name_port")
        return Edge(
            name=name.strip(),
            source=_node_end(data.get("from"), "from"),
            target=_node_end(data.get("to"), "to"),
        )

    def to_dict(self) -> dict:
        return {"name": self.name, "from": self.source, "to": self.target}

    def __str__(self) -> str:
        return f"{self.source} -{self.name}-> {self.target}"


def _sources(raw, name: str) -> Tuple[SourceSpec, ...]:
    """The source folders a task needs, each once. Absent means none.

    Each is checked as a name here, because it is a folder's. Whether the
    folder is there, and whether the embedding model is one this build knows,
    are checked where the project's files are.
    """
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise GraphError(f"task '{name}': 'sources' must be a list", code="graph.spec.task_sources_must_list")
    found: List[SourceSpec] = []
    for entry in raw:
        source = entry.get("name") if isinstance(entry, dict) else None
        index = entry.get("index") if isinstance(entry, dict) else None
        embedding = index.get("embedding", "") if isinstance(index, dict) else ""
        if not valid_node_name(source) or not (index is None or isinstance(index, dict)) or not isinstance(embedding, str):
            raise GraphError(
                f"task '{name}': 'sources' entry {entry!r} is not a source. Give the folder's 'name', "
                "and an 'index' object if the task searches it, with an 'embedding' model if it has one", code="graph.spec.task_sources_entry"
            )
        if any(known.name == source for known in found):
            raise GraphError(f"task '{name}': 'sources' names '{source}' twice", code="graph.spec.task_sources_twice")
        found.append(SourceSpec(source, indexed=index is not None, embedding=embedding))
    return tuple(found)


def _uses_files_from(raw, name: str) -> Tuple[str, ...]:
    """The task names a task reads the published files of, each once. Absent means none.

    Each is checked as a name here, because it becomes a folder name. Whether it
    names a task that publishes is the graph's to say (:meth:`GraphSpec.problems`).
    """
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise GraphError(f"task '{name}': 'uses_files_from' must be a list of task names", code="graph.spec.task_uses_files_must")
    names: List[str] = []
    for entry in raw:
        if not valid_node_name(entry):
            raise GraphError(f"task '{name}': 'uses_files_from' entry {entry!r} is not a task name", code="graph.spec.task_uses_files_entry")
        if entry not in names:
            names.append(entry)
    return tuple(names)


def _listens_to(raw, name: str) -> Tuple[EventRef, ...]:
    """The events a task listens to, each once, from ``<task>:<event>`` entries. Absent means none.

    Each half is checked as a name here, because the task's half becomes a
    folder name. Whether that task raises that event is the graph's to say
    (:meth:`GraphSpec.problems`).
    """
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise GraphError(f"task '{name}': 'listens_to' must be a list of events, each <task>:<event>", code="graph.spec.task_listens_must_list")
    refs: List[EventRef] = []
    for entry in raw:
        task, sep, event = entry.partition(":") if isinstance(entry, str) else ("", "", "")
        if not sep or not valid_node_name(task) or not valid_node_name(event):
            raise GraphError(
                f"task '{name}': 'listens_to' entry {entry!r} is not an event. Name one as "
                f"<task>:<event>, such as research:{EVENT_FINISH_TURN}", code="graph.spec.task_listens_entry_not"
            )
        ref = EventRef(task, event)
        if ref not in refs:
            refs.append(ref)
    return tuple(refs)


def _node_end(raw, side: str) -> str:
    """One end of an edge, which is a task name and nothing more.

    The port is the edge's name, so an endpoint that still carries one is a
    workflow written against the older shape rather than a typo — worth saying
    so, because the fix is to move the port name onto the edge.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise GraphError(f"an edge's '{side}' must name a task", code="graph.spec.edge_must_name_task")
    end = raw.strip()
    if ":" in end:
        raise GraphError(
            f"an edge's '{side}' is a task name, not '{end}': the port is the edge's "
            "own name, carried by both of its ends", code="graph.spec.edge_task_name_not"
        )
    return end


@dataclass
class GraphSpec:
    """The nodes in play and the edges between them."""

    nodes: Dict[str, NodeSpec] = field(default_factory=dict)
    edges: Tuple[Edge, ...] = ()
    settings: WorkflowSettings = field(default_factory=WorkflowSettings)
    defaults: dict = field(default_factory=dict)

    # -- topology ----------------------------------------------------------

    def edges_from(self, node: str) -> List[Edge]:
        return [e for e in self.edges if e.source == node]

    def edges_into(self, node: str) -> List[Edge]:
        return [e for e in self.edges if e.target == node]

    def upstream(self, node: str) -> List[str]:
        return sorted({e.source for e in self.edges_into(node)})

    # -- ports, which are the edges named --------------------------------

    def wired_inputs(self, node: str) -> List[Port]:
        """The input ports of ``node``: one per distinct name arriving at it."""
        return _dedup([Port(name=e.name) for e in self.edges_into(node)])

    def wired_outputs(self, node: str) -> List[Port]:
        return _dedup([Port(name=e.name) for e in self.edges_from(node)])

    def _downstream(self, start: str) -> set:
        """Every task the work reaches from ``start``, following the edges."""
        seen = set()
        frontier = [start]
        while frontier:
            node = frontier.pop()
            if node in seen:
                continue
            seen.add(node)
            for edge in self.edges_from(node):
                frontier.append(edge.target)
        return seen

    def _connected(self, start: str) -> set:
        """Every task joined to ``start`` by edges, followed either way."""
        seen = set()
        frontier = [start]
        while frontier:
            node = frontier.pop()
            if node in seen or node not in self.nodes:
                continue
            seen.add(node)
            for edge in self.edges:
                if edge.source == node:
                    frontier.append(edge.target)
                elif edge.target == node:
                    frontier.append(edge.source)
        return seen

    # -- what runs apart from the conversations ----------------------------

    def schedules(self) -> List[Schedule]:
        """Every task's schedules, each naming the task it starts, in task order."""
        return [
            replace(schedule, task=name)
            for name, spec in sorted(self.nodes.items())
            for schedule in spec.schedules
        ]

    def scheduled_tasks(self) -> List[str]:
        """The tasks that have at least one schedule, enabled or not."""
        return [name for name, spec in sorted(self.nodes.items()) if spec.schedules]

    def chain(self, task: str) -> FrozenSet[str]:
        """The tasks that run when ``task``'s schedule comes due: ``task`` and every task connected to it.

        Connected either way along the edges. A chain shares no edge with the
        rest of the workflow, because an edge between the two would join them
        into one chain, so what runs on a schedule and what serves a
        conversation never send each other messages.
        """
        return frozenset(self._connected(task))

    def background_tasks(self) -> FrozenSet[str]:
        """Every task in some scheduled task's chain."""
        found: set = set()
        for task in self.scheduled_tasks():
            found |= self.chain(task)
        return frozenset(found)

    def publishing_tasks(self) -> FrozenSet[str]:
        """The tasks that publish. These are the tasks root publishes for."""
        return frozenset(name for name, spec in self.nodes.items() if spec.publishes)

    def voice_tasks(self) -> FrozenSet[str]:
        """The tasks that take voice calls."""
        return frozenset(name for name, spec in self.nodes.items() if spec.voice_model)

    def listeners(self, task: str, event: str) -> FrozenSet[str]:
        """The conversation tasks listening to ``task``'s ``event``: the ones it starts a turn for, in every chat.

        A background task may listen too, but it runs only when its chain's
        schedule comes due, so an event does not start it.
        """
        ref = EventRef(task, event)
        return frozenset(
            name for name in self.conversation_tasks() if ref in self.nodes[name].listens_to
        )



    def conversation_tasks(self) -> FrozenSet[str]:
        """The tasks a conversation runs: every task not in a chain."""
        return frozenset(self.nodes) - self.background_tasks()

    def returns_on(self, node: str, port: str) -> Tuple[str, ...]:
        """The input ports of ``node`` that what it sends on ``port`` may return on.

        A task reads its own spec and no edges, so without this it cannot tell a
        connection that goes away from one that comes round. That is the
        difference between dispatching work and starting a loop, and between
        answering now and answering when the answer arrives.

        Only what is reachable counts as a return. Two connections may both
        leave and both arrive without either being an answer to the other; what
        makes this one a round trip is that following it leads back here.
        """
        reached = set()
        for edge in self.edges_from(node):
            if edge.name == port:
                reached |= self._downstream(edge.target)
        if node not in reached:
            return ()
        return tuple(sorted({e.name for e in self.edges_into(node) if e.source in reached}))

    def derive_ports(self) -> "GraphSpec":
        """Give every node the ports its wiring implies, and return this graph.

        Called wherever a graph is built, so no caller can hold one whose nodes
        disagree with its edges. The wired ports come first and the open ones
        after, so a node reads as what the graph asks of it and then what the
        outside does.

        An open port whose name an edge also carries is dropped rather than
        duplicated, and reported by :meth:`problems`: the author meant one port,
        and which of the two they meant is not for this to guess.
        """
        for name, spec in self.nodes.items():
            spec.inputs = tuple(_dedup(self.wired_inputs(name) + spec.open_inputs()))
            spec.outputs = tuple(
                replace(port, returns=self.returns_on(name, port.name))
                for port in _dedup(self.wired_outputs(name) + spec.open_outputs())
            )
        return self

    def open_inputs(self) -> List[str]:
        """The ``node:port`` inputs no edge feeds, so a pass has to supply them.

        Declared rather than deduced. A port with no edge on it used to be
        indistinguishable from wiring the author had not finished; now a port
        exists because an edge named it, so the ones left are the ones somebody
        asked for on purpose.
        """
        return [
            f"{name}:{port.name}"
            for name, spec in sorted(self.nodes.items())
            for port in spec.open_inputs()
        ]

    def sink_outputs(self) -> List[Tuple[str, str]]:
        """The output ports no edge carries away — the outcome of a run."""
        return [
            (name, port.name)
            for name, spec in sorted(self.nodes.items())
            for port in spec.open_outputs()
        ]

    # -- validation --------------------------------------------------------

    def problems(self, seeded: Optional[Tuple[str, ...]] = None) -> List[str]:
        """Everything wrong with this graph, by name.

        ``seeded`` is the ``node:port`` list a run will supply itself, and
        passing it is what asks the second question: are this graph's open
        inputs actually going to be filled? ``None`` asks only the first — what
        is wrong with the graph however it is run — which is what ``graph
        check`` wants, since an open input is something to report rather than a
        fault. An empty tuple is a run that supplies nothing, which is a
        different thing from not asking.
        """
        found: List[str] = []
        for name in sorted(self.nodes):
            found.extend(self.nodes[name].problems())

        # An edge names the port at both of its ends, so there is no port for it
        # to disagree with. What is left to check is that both ends name a task,
        # and that no two edges are the same edge.
        seen = set()
        for edge in self.edges:
            # The values every problem with a connection carries: its name and both ends.
            ends = {"connection": edge.name, "source": edge.source, "target": edge.target}
            if edge in seen:
                found.append(Problem("connection_duplicate", f"duplicate connection: {edge}", **ends))
            seen.add(edge)

            if not valid_port_name(edge.name):
                found.append(Problem(
                    "connection_name_invalid",
                    f"connection {edge}: '{edge.name}' is not a connection name. A name must be "
                    "lowercase letters, digits, '-' or '_', start with a letter or digit, and be "
                    "at most 64 characters",
                    **ends,
                ))
            for end in (edge.source, edge.target):
                if end not in self.nodes:
                    found.append(Problem(
                        "connection_no_task", f"connection {edge}: no task named '{end}'", missing=end, **ends,
                    ))

        # An edge named like a communication port is two intentions on one port:
        # the graph says it is fed from inside, `can_interact` says it is fed
        # from outside. Only the author knows which they meant.
        for name in sorted(self.nodes):
            spec = self.nodes[name]
            for side, declared, wired in (
                ("input", spec.open_inputs(), self.wired_inputs(name)),
                ("output", spec.open_outputs(), self.wired_outputs(name)),
            ):
                clash = {p.name for p in declared} & {p.name for p in wired}
                for port in sorted(clash):
                    found.append(Problem(
                        "port_clash",
                        f"task '{name}': '{port}' is both its communication {side} port and "
                        f"the name of a connection reaching it. Rename the connection, or "
                        f"turn off 'can_interact'",
                        task=name, port=port, side=side,
                    ))

        # A workflow with no interactive task has no interface. Nothing outside
        # it has anywhere to deliver, and nothing it produces has anywhere to go
        # — every port is an edge, so every message it makes is consumed inside
        # it. Such a graph may still run, which is exactly why this is checked
        # rather than left to be noticed: it runs, and then nobody is told
        # anything.
        #
        # Only the conversation part needs one. Work a schedule starts leaves
        # through the files it publishes.
        conversation = self.conversation_tasks()
        if conversation and not any(self.nodes[name].can_interact for name in conversation):
            found.append(Problem(
                "no_interactive_task",
                "this workflow has no interactive task, so nothing can reach it and "
                "nothing it produces can leave. Turn on 'can_interact' for the task the "
                "work arrives at and leaves from",
            ))

        found.extend(self._schedule_problems())
        found.extend(self._file_problems())
        found.extend(self._event_problems())
        found.extend(self._voice_problems())

        if seeded is not None:
            open_now = set(self.open_inputs())
            for endpoint in sorted(set(seeded)):
                if endpoint not in open_now:
                    where = ", ".join(sorted(open_now)) or "none"
                    found.append(Problem(
                        "input_not_open",
                        f"this pass was given '{endpoint}', which is not one of this "
                        f"workflow's open inputs ({where})",
                        endpoint=endpoint, inputs=where,
                    ))
        return found

    def _schedule_problems(self) -> List[str]:
        """Whether each scheduled task's chain can run on its own, apart from every conversation.

        A run starts the scheduled task with nothing in its inbox, so no edge
        may lead into it. Nothing in its chain may be interactive, because the
        chain has nobody on the other end. And a chain has one scheduled task:
        each run starts fresh, so a task waiting on two scheduled tasks
        would wait in every run for the one whose schedule did not come due.

        A task has one schedule. Two would start the same chain, and a run
        that comes due while that chain is running is skipped, so the second
        adds only skipped runs.

        A schedule's name is unique across the workflow, because root keeps
        what became of each schedule under its name.
        """
        found: List[str] = []
        owner: Dict[str, str] = {}
        for schedule in self.schedules():
            if schedule.name in owner:
                found.append(Problem(
                    "schedule_name_duplicate",
                    f"tasks '{owner[schedule.name]}' and '{schedule.task}' both have a schedule "
                    f"called '{schedule.name}'. Give one of them another name",
                    task=owner[schedule.name], other=schedule.task, schedule=schedule.name,
                ))
            else:
                owner[schedule.name] = schedule.task

        scheduled = self.scheduled_tasks()
        for task in scheduled:
            count = len(self.nodes[task].schedules)
            if count > 1:
                found.append(Problem(
                    "schedule_too_many",
                    f"task '{task}' has {count} schedules, and a task has one. Delete all but one",
                    task=task, count=count,
                ))
            senders = self.upstream(task)
            if senders:
                found.append(Problem(
                    "scheduled_has_senders",
                    f"task '{task}' runs on a schedule, so no task may send it messages. "
                    f"Remove the connections into it from {', '.join(repr(s) for s in senders)}",
                    task=task, senders=",".join(senders),
                ))
            chain = self.chain(task)
            for other in scheduled:
                if other > task and other in chain:
                    found.append(Problem(
                        "scheduled_tasks_connected",
                        f"tasks '{task}' and '{other}' both run on schedules and are connected. "
                        "Put both schedules on one of them, or disconnect them",
                        task=task, other=other,
                    ))
            for name in sorted(chain):
                if not self.nodes[name].can_interact:
                    continue
                if name == task:
                    found.append(Problem(
                        "scheduled_interactive",
                        f"task '{task}' runs on a schedule, so it cannot be interactive. "
                        "Turn off 'can_interact'",
                        task=task,
                    ))
                else:
                    found.append(Problem(
                        "interactive_in_scheduled_run",
                        f"task '{name}' is interactive but is connected to '{task}', which runs "
                        "on a schedule. Turn off 'can_interact', or disconnect it",
                        task=name, scheduled=task,
                    ))
        return found

    def _voice_problems(self) -> List[str]:
        """Whether each voice task can be reached, sends to one worker at most, and can run its tools.

        Voice tasks take calls through the editor's Chat channel.

        A tool the author ticked and a call cannot run would otherwise be missing with
        nothing to say so: the model is not told of it, and says it cannot do the work.

        A voice model cannot be relied on to say which of several a request is for,
        so a task that needs several puts one coordinating task in front of them.
        Held for every voice model, so changing a task's model cannot break its wiring.
        """
        found: List[str] = []
        for name in sorted(self.voice_tasks()):
            if self.settings.input != INPUT_LOCAL:
                found.append(Problem(
                    "voice_not_local",
                    f"task '{name}' is on a voice model, which takes calls only on the Chat channel",
                    task=name,
                ))
            edges = self.edges_from(name)
            if len(edges) > 1:
                workers = sorted({edge.target for edge in edges})
                found.append(Problem(
                    "voice_too_many_workers",
                    f"task '{name}' takes voice calls, so it can send to one task through one "
                    f"connection, and it has {len(edges)}: {', '.join(workers)}. Connect it to "
                    "one task, which can pass the work on to the others",
                    task=name, workers=",".join(workers),
                ))
            blocked = self.nodes[name].tools_a_call_cannot_run(self.settings.permissions)
            if blocked:
                found.append(Problem(
                    "voice_tools_need_auto",
                    f"task '{name}' is on a voice model, and with permissions '{self.settings.permissions}' a call "
                    f"cannot run {', '.join(blocked)}. Set permissions to auto, or remove them from allowed_tools",
                    task=name, tools=",".join(blocked), permissions=self.settings.permissions,
                ))
        return found

    def _event_problems(self) -> List[str]:
        """Whether every event listened to is an event there is, of another task.

        A task does not listen to itself: it is the one raising the event. A
        task in a scheduled chain does not listen to a task in the same chain:
        within a chain, work travels on the connections.
        """
        found: List[str] = []
        background = self.background_tasks()
        for name in sorted(self.nodes):
            spec = self.nodes[name]
            for ref in spec.listens_to:
                source = self.nodes.get(ref.task)
                # The values every problem with a listened-to event carries.
                about = {"task": name, "source": ref.task, "event": ref.event}
                if source is None:
                    found.append(Problem(
                        "listens_no_task",
                        f"task '{name}' listens to '{ref}', but there is no task called '{ref.task}'", **about,
                    ))
                elif ref.task == name:
                    found.append(Problem(
                        "listens_own_event",
                        f"task '{name}' listens to its own event '{ref}'. Take it out of its 'listens_to'", **about,
                    ))
                elif ref.event not in EVENTS:
                    known = ", ".join(sorted(EVENTS))
                    found.append(Problem(
                        "listens_unknown_event",
                        f"task '{name}' listens to '{ref}', but there is no event '{ref.event}' (there is: {known})",
                        known=known, **about,
                    ))
                elif name in background and ref.task in self._connected(name):
                    found.append(Problem(
                        "listens_within_run",
                        f"task '{name}' listens to '{ref}', but the two are connected and run "
                        "together. Send what it needs on a connection instead",
                        **about,
                    ))
        return found

    def _file_problems(self) -> List[str]:
        """Whether every task named in a ``uses_files_from`` publishes, and may be read by that task.

        A task does not use its own files: it already has them. A task in a
        scheduled chain does not use the files of a task in the same chain,
        because it would read what that task published last run, not this
        one: within a chain, work travels on the connections.
        """
        found: List[str] = []
        background = self.background_tasks()
        for name in sorted(self.nodes):
            for source in self.nodes[name].uses_files_from:
                spec = self.nodes.get(source)
                if spec is None:
                    found.append(Problem(
                        "files_no_task",
                        f"task '{name}' uses the files of '{source}', but there is no task called '{source}'",
                        task=name, source=source,
                    ))
                elif source == name:
                    found.append(Problem(
                        "files_own",
                        f"task '{name}' uses its own files. Take '{name}' out of its 'uses_files_from'",
                        task=name, source=source,
                    ))
                elif not spec.publishes:
                    found.append(Problem(
                        "files_not_published",
                        f"task '{name}' uses the files of '{source}', but '{source}' publishes nothing. "
                        f"Add '{PUBLISH_TOOL}' to its 'allowed_tools'",
                        task=name, source=source,
                    ))
                elif name in background and source in self._connected(name):
                    found.append(Problem(
                        "files_within_run",
                        f"task '{name}' uses the files of '{source}', but the two are connected and run "
                        "together. Send what it needs on a connection instead",
                        task=name, source=source,
                    ))
        return found


    # -- the authored form -------------------------------------------------

    @staticmethod
    def from_authored(data: dict) -> "GraphSpec":
        """A whole graph arriving as one object: every node whole, and the wiring.

        The nodes are here in full rather than by name, because this is the
        shape a graph is *authored* in and an editor holds the prompts it is
        about to write. Reading a graph from disk is the other way round —
        :func:`load_graph` is handed a file that names its nodes and finds each
        one's files beside it.

        Nothing is checked against anything else: an edge to a port no node has,
        or a cycle, is what :meth:`problems` reports and what a graph part-way
        through being authored is full of. What is refused here is a graph that
        could not be read back — two nodes under one name, which is one node
        with two sets of files.
        """
        if not isinstance(data, dict):
            raise GraphError(f"a workflow must be an object, not {type(data).__name__}", code="graph.spec.workflow_must_object_not")

        raw_nodes = data.get("nodes")
        if raw_nodes is None:
            raw_nodes = []
        if not isinstance(raw_nodes, list):
            raise GraphError("a workflow's 'nodes' must be a list of tasks", code="graph.spec.workflow_nodes_must_list")
        nodes: Dict[str, NodeSpec] = {}
        for raw in raw_nodes:
            spec = NodeSpec.from_authored(raw)
            if spec.name in nodes:
                raise GraphError(
                    f"two tasks are called '{spec.name}'. A task's name is its identity: "
                    "one name is one spec, one prompt and one workspace", code="graph.spec.two_tasks_called_task"
                )
            nodes[spec.name] = spec

        raw_edges = data.get("edges") or []
        if not isinstance(raw_edges, list):
            raise GraphError("a workflow's 'edges' must be a list", code="graph.spec.workflow_edges_must_list")

        return GraphSpec(
            nodes=nodes,
            edges=tuple(Edge.from_dict(e) for e in raw_edges),
            settings=WorkflowSettings.from_data(data, "a graph"),
            defaults=dict(data.get("defaults") or {}),
        ).derive_ports()

    def to_authored(self) -> dict:
        """This graph in the shape :meth:`from_authored` reads.

        What an editor is given back is what it may send again. It is not
        :meth:`describe`: that says what is in the graph and what is wrong with
        it, for a client that wants to know whether it will run; this is every
        node whole, for one that is about to change them.
        """
        authored = {
            "nodes": [spec.to_authored() for _, spec in sorted(self.nodes.items())],
            "edges": [edge.to_dict() for edge in self.edges],
            **self.settings.to_dict(),
        }
        if self.defaults:
            authored["defaults"] = dict(self.defaults)
        return authored

    # -- reporting ---------------------------------------------------------

    def describe(self) -> dict:
        """This graph as one object: what is in it, and whether it will run.

        One reading answers both questions, so what a caller is shown and what
        would be scheduled cannot disagree. ``problems`` is part of it rather
        than raised, because a graph being authored is wrong most of the time
        and a client draws it anyway.

        Ports are named and nothing else, and no prompt is here at all. This
        describes the graph, not the nodes in it — a node's objective is its
        own, and reading one is :func:`load_node`.
        """
        background = self.background_tasks()
        problems = self.problems()
        return {
            "nodes": [
                {
                    "name": name,
                    "kind": spec.kind.value,
                    "description": spec.description,
                    "inputs": spec.input_names(),
                    "outputs": spec.output_names(),
                    "open_inputs": [p.name for p in spec.open_inputs()],
                    "open_outputs": [p.name for p in spec.open_outputs()],
                    "can_interact": spec.can_interact,
                    "scheduled": bool(spec.schedules),
                    "background": name in background,
                    "publishes": spec.publishes,
                    "uses_files_from": list(spec.uses_files_from),
                    "listens_to": [str(ref) for ref in spec.listens_to],
                }
                for name, spec in sorted(self.nodes.items())
            ],
            "edges": [edge.to_dict() for edge in self.edges],
            "problems": problems,
            # The same problems with their codes, for a client that says them its own way.
            "problem_details": problem_details(problems),
            "open_inputs": self.open_inputs(),
            "outputs": [f"{node}:{port}" for node, port in self.sink_outputs()],
        }


# -- loading ---------------------------------------------------------------


def load_node(path: Path, prompts_dir: Optional[Path] = None) -> NodeSpec:
    """Read one node spec, and the prompt that belongs to it.

    A node's prompt is ``prompts/<name>.md``, found by the same name that names
    this file. There is no key pointing at it: one node, one spec, one prompt,
    and nothing to keep in step. A node with no such file has no prompt, which
    ``problems`` reports for an agent node when checking whether the graph can run.

    The prompt is read here, where the authored files are, and never by the
    runtime. A node is given its own prompt in its own workspace and has no path
    that reaches another's (§1.5).
    """
    name = path.stem
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise GraphError(f"could not read the spec for task '{name}' at {path}: {e}", code="graph.spec.could_not_read_spec")
    except json.JSONDecodeError as e:
        raise GraphError(f"task '{name}': {path} is not valid JSON ({e})", code="graph.spec.task_not_valid_json")

    spec = NodeSpec.from_dict(name, data)

    base = prompts_dir if prompts_dir is not None else path.parent
    prompt_path = (base / f"{name}.md").expanduser()
    if prompt_path.is_file():
        try:
            spec.prompt = prompt_path.read_text(encoding="utf-8")
        except OSError as e:
            raise GraphError(f"task '{name}': could not read {prompt_path}: {e}", code="graph.spec.task_could_not_read")
    return spec


def load_graph(
    graph_file: Path, nodes_dir: Path, prompts_dir: Optional[Path] = None
) -> GraphSpec:
    """Read the graph and every node it names.

    ``nodes`` in the graph file is optional: absent, the graph is every spec in
    ``nodes_dir``. Naming them is how a spec is kept on disk without being in
    play.
    """
    data: dict = {}
    if graph_file.is_file():
        try:
            data = json.loads(graph_file.read_text(encoding="utf-8"))
        except OSError as e:
            raise GraphError(f"could not read the workflow at {graph_file}: {e}", code="graph.spec.could_not_read_workflow")
        except json.JSONDecodeError as e:
            raise GraphError(f"{graph_file} is not valid JSON ({e})", code="graph.spec.not_valid_json")
    if not isinstance(data, dict):
        raise GraphError(f"{graph_file} must hold a JSON object", code="graph.spec.must_hold_json_object")

    named = data.get("nodes")
    if named is None:
        paths = sorted(nodes_dir.glob("*.json")) if nodes_dir.is_dir() else []
    else:
        if not isinstance(named, list):
            raise GraphError(f"{graph_file}: 'nodes' must be a list of task names", code="graph.spec.nodes_must_list_task")
        paths = []
        for name in named:
            path = nodes_dir / f"{name}.json"
            if not path.is_file():
                raise GraphError(
                    f"the workflow names task '{name}', but there is no spec for it at {path}", code="graph.spec.workflow_names_task_no"
                )
            paths.append(path)

    nodes = {}
    for path in paths:
        spec = load_node(path, prompts_dir)
        nodes[spec.name] = spec

    raw_edges = data.get("edges") or []
    if not isinstance(raw_edges, list):
        raise GraphError(f"{graph_file}: 'edges' must be a list", code="graph.spec.edges_must_list")
    edges = tuple(Edge.from_dict(e) for e in raw_edges)

    return GraphSpec(
        nodes=nodes,
        edges=edges,
        settings=WorkflowSettings.from_data(data, str(graph_file)),
    ).derive_ports()


# -- authoring -------------------------------------------------------------


def write_node(spec: NodeSpec, nodes_dir: Path, prompts_dir: Path) -> Path:
    """Write one authored node, and return the spec file it went to.

    The other half of :func:`load_node`, and the same two files: structure in
    ``nodes/<name>.json``, prose in ``prompts/<name>.md``, paired by the node's
    own name with no key pointing either way. The prompt is taken from
    ``spec.prompt`` for the same reason ``load_node`` puts it there — one spec
    object either side, and nothing to keep in step.

    **Checked before anything is written**, by the structural part of the same
    validation every reader of a node applies. That is what stands between a
    client and the filesystem: a name is a filename and a folder name here, so
    one that is not a node name — ``..`` above all — is refused before it is
    ever joined onto a path. An agent node may have no prompt while it is being
    authored; run-time validation still requires one before execution.

    Which nodes are *in* the graph is not settled here. That is the graph file's,
    written by :func:`write_graph` from the graph it was handed, so a node's
    files and the list naming it are never two separate claims about the same
    thing.

    Handed paths, like every other function in this module. Where the install
    keeps its files is the supervisor's to know and never the sandbox's, and
    nothing here reaches a path a node could name: a node sees only its own
    workspace, and none of these are in it.

    These are the *authored* files. The copy a node runs from is made by
    :func:`~semagentic.graph.layout.prepare_workspace` from this one, before
    every run — writing the workspace copy instead would put a node's own scope
    inside its reach.
    """
    problems = spec.problems(check_prompt=False)
    if problems:
        raise GraphError("; ".join(problems), code="graph.spec.node_problems")

    try:
        nodes_dir.mkdir(parents=True, exist_ok=True)
        prompts_dir.mkdir(parents=True, exist_ok=True)
        path = nodes_dir / f"{spec.name}.json"
        path.write_text(
            json.dumps(spec.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (prompts_dir / f"{spec.name}.md").write_text(spec.prompt, encoding="utf-8")
    except OSError as e:
        raise GraphError(f"could not write task '{spec.name}' under {nodes_dir}: {e}", code="graph.spec.could_not_write_task")
    return path


def delete_node(
    name: str, graph_file: Path, nodes_dir: Path, prompts_dir: Path
) -> dict:
    """Remove one node: its two authored files, its name in the graph, and its edges.

    The one thing :func:`write_graph` deliberately cannot do. Saving a graph
    writes what it was given and leaves a spec it does not name on disk — which
    is right for a save, because a client holding half a graph must not delete
    the other half, and wrong as the only option, because then nothing removes a
    node at all.

    **Everything the name is attached to goes at once.** The spec, the prompt
    beside it, the name in the graph file, and every edge with this node at
    either end — an edge to a node that is gone is not an edge, and leaving one
    behind would make the next ``load_graph`` report a fault nobody caused.

    **The workspace is left.** ``mount/<name>/`` is what the node *did* —
    files it wrote, a repository it cloned — rather than what it was, and this
    package does not know where it is (:mod:`semagentic.supervisor.workspace`
    resolves that). Removing a node's definition is not a reason to delete its
    work, and the caller is told the folder is still there.

    Missing files are not an error. What is asked for is that the node be gone,
    and a node whose spec was already deleted by hand is gone.
    """
    if not valid_node_name(name):
        raise GraphError(
            f"'{name}' is not a task name. A name is lowercase letters, digits, '-' or "
            "'_', starting with a letter or digit", code="graph.spec.not_task_name_name"
        )

    removed = []
    try:
        for path in (nodes_dir / f"{name}.json", prompts_dir / f"{name}.md"):
            if path.is_file():
                path.unlink()
                removed.append(str(path))
    except OSError as e:
        raise GraphError(f"could not delete task '{name}': {e}", code="graph.spec.could_not_delete_task")

    edges_removed = _forget_in_graph(graph_file, name)
    return {"name": name, "removed": removed, "edges_removed": edges_removed}


def _forget_in_graph(graph_file: Path, name: str) -> int:
    """Take ``name`` out of the graph file, and every edge that touches it.

    Returns how many edges went with it. A graph file that will not parse is
    left alone: ``load_graph`` reports that against the file itself, which is a
    better error than one about whichever node was being deleted at the time.
    """
    if not graph_file.is_file():
        return 0
    try:
        data = json.loads(graph_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    if not isinstance(data, dict):
        return 0

    if isinstance(data.get("nodes"), list):
        data["nodes"] = [named for named in data["nodes"] if named != name]

    kept = []
    dropped = 0
    for raw in data.get("edges") or []:
        try:
            edge = Edge.from_dict(raw)
        except GraphError:
            kept.append(raw)
            continue
        if edge.source == name or edge.target == name:
            dropped += 1
        else:
            kept.append(raw)
    if "edges" in data or dropped:
        data["edges"] = kept

    try:
        graph_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError as e:
        raise GraphError(f"could not update the workflow at {graph_file}: {e}", code="graph.spec.could_not_update_workflow")
    return dropped


def write_graph(
    graph: GraphSpec, graph_file: Path, nodes_dir: Path, prompts_dir: Path
) -> Path:
    """Write a whole authored graph — every node, then the file wiring them together.

    The other half of :func:`load_graph`, and the same three paths. A node is
    written by :func:`write_node`, so the two authored files are the same two
    however many nodes are being saved at once.

    **Every node is checked before any file is written**, and the faults are
    reported together. A save that stopped at the first bad node would leave
    half a graph on disk, which is worse than the graph the client still holds.

    **The nodes are written first**, then the graph file that names them. That
    order is what keeps the graph readable: :func:`load_graph` refuses a graph
    naming a node with no spec beside it, so a graph file written first would be
    unreadable for as long as it took the rest of this function to run — and
    unreadable for good if it did not.

    **What is wrong *between* nodes is not refused here.** An edge to a port no
    node has, or a cycle, is what :meth:`GraphSpec.problems` reports and what a
    graph part-way through being authored is full of. Refusing to save one would
    mean an editor that cannot save until the graph is finished.

    Listing the nodes explicitly is deliberate: the graph a client saved is the
    graph it drew, and a spec left on disk that this graph does not name is out
    of play rather than silently back in it.
    """
    problems = [
        p for name in sorted(graph.nodes) for p in graph.nodes[name].problems(check_prompt=False)
    ]
    if problems:
        raise GraphError("; ".join(problems), code="graph.spec.node_problems")

    for name in sorted(graph.nodes):
        write_node(graph.nodes[name], nodes_dir, prompts_dir)

    data = {
        "nodes": sorted(graph.nodes),
        "edges": [edge.to_dict() for edge in graph.edges],
        **graph.settings.to_dict(),
    }
    try:
        graph_file.parent.mkdir(parents=True, exist_ok=True)
        graph_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError as e:
        raise GraphError(f"could not write the workflow at {graph_file}: {e}", code="graph.spec.could_not_write_workflow")
    return graph_file
