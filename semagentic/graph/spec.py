"""What a node is, what an edge is, and what makes a graph runnable.

A graph is read from files and checked before anything runs. ``problems``
returns every fault as a sentence naming the node and the port it concerns,
rather than raising at the first one, so a caller can report them together
against the graph they came from. It is what stands between a bad graph and a
run that half-starts.

**A node is not always an agent.** The two kinds differ in what runs, not in how
they are scheduled or how their inputs and outputs travel — an agent, or a
python function, both consume envelopes on input ports and produce them on
output ports. That is what lets the runner treat them alike and what lets a
graph mix them.

**A node's name is its identity.** It names the spec file, the prompt file, the
workspace folder, and both ends of every edge. Nothing is minted, so a node is
found again by the name it was given.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..runtime.errors import GraphError

# What a name may be. It is a folder under the workspace root and a filename
# under the nodes directory, so it is held to what is safe on every platform
# this runs on rather than to what JSON allows.
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

# How an edge endpoint is written: ``node:port``.
_ENDPOINT = re.compile(r"^([^:]+):([^:]+)$")

DEFAULT_MAX_PARALLEL = 4


def valid_node_name(name: str) -> bool:
    return isinstance(name, str) and bool(_NAME.match(name)) and len(name) <= 64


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


@dataclass(frozen=True)
class Port:
    """One named input or output of a node.

    ``required`` is asked of input ports only, and asks whether the node can run
    without anything having arrived on it.
    """

    name: str
    required: bool = True
    description: str = ""

    @staticmethod
    def from_data(data) -> "Port":
        """Accept ``"draft"`` as well as ``{"name": "draft", ...}``.

        A port is usually just a name, so the short form is what most specs
        hold; the object form is there for the two things a port can also carry.
        Accepting both keeps the common case short without making the
        descriptive case a different concept.
        """
        if isinstance(data, str):
            return Port(name=data)
        if not isinstance(data, dict):
            raise GraphError(f"a port must be a name or an object, not {type(data).__name__}")
        name = data.get("name")
        if not isinstance(name, str) or not name:
            raise GraphError("a port needs a name")
        return Port(
            name=name,
            required=bool(data.get("required", True)),
            description=str(data.get("description", "")),
        )

    def to_dict(self) -> dict:
        return {"name": self.name, "required": self.required, "description": self.description}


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
    inputs: Tuple[Port, ...] = ()
    outputs: Tuple[Port, ...] = ()
    config: dict = field(default_factory=dict)

    # -- accessors ---------------------------------------------------------

    def input_names(self) -> List[str]:
        return [p.name for p in self.inputs]

    def output_names(self) -> List[str]:
        return [p.name for p in self.outputs]

    def has_output(self, port: str) -> bool:
        return any(p.name == port for p in self.outputs)

    def has_input(self, port: str) -> bool:
        return any(p.name == port for p in self.inputs)

    def required_inputs(self) -> List[Port]:
        return [p for p in self.inputs if p.required]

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
            raise GraphError(f"node '{name}': the spec must be a JSON object")

        for key in ("prompt", "prompt_file"):
            if key in data:
                raise GraphError(
                    f"node '{name}': '{key}' is not read from a spec file. A node's "
                    f"prompt is the file prompts/{name}.md, found by the node's name."
                )

        raw_kind = str(data.get("kind", NodeKind.AGENT.value))
        try:
            kind = NodeKind(raw_kind)
        except ValueError:
            kinds = ", ".join(k.value for k in NodeKind)
            raise GraphError(f"node '{name}': unknown kind '{raw_kind}' (expected one of: {kinds})")

        config = data.get("config") or {}
        if not isinstance(config, dict):
            raise GraphError(f"node '{name}': 'config' must be an object")

        try:
            inputs = tuple(Port.from_data(p) for p in (data.get("inputs") or []))
            outputs = tuple(Port.from_data(p) for p in (data.get("outputs") or []))
        except GraphError as e:
            raise GraphError(f"node '{name}': {e}")

        return NodeSpec(
            name=name,
            kind=kind,
            description=str(data.get("description", "")),
            entrypoint=str(data.get("entrypoint", "")),
            inputs=inputs,
            outputs=outputs,
            config=config,
        )

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind.value,
            "description": self.description,
            "entrypoint": self.entrypoint,
            "inputs": [p.to_dict() for p in self.inputs],
            "outputs": [p.to_dict() for p in self.outputs],
            "config": self.config,
        }

    # -- validation --------------------------------------------------------

    def problems(self) -> List[str]:
        """What is wrong with this node on its own, without reference to a graph."""
        found: List[str] = []
        if not valid_node_name(self.name):
            found.append(
                f"node '{self.name}': a name must be lowercase letters, digits, '-' or '_', "
                "start with a letter or digit, and be at most 64 characters"
            )

        for label, ports in (("input", self.inputs), ("output", self.outputs)):
            seen = set()
            for port in ports:
                if port.name in seen:
                    found.append(f"node '{self.name}': duplicate {label} port '{port.name}'")
                seen.add(port.name)

        if self.kind is NodeKind.AGENT and not self.prompt.strip():
            found.append(
                f"node '{self.name}': an agent node needs a prompt — write one in "
                f"prompts/{self.name}.md. Its own objective is the whole of its system "
                "prompt, so there is no default to fall back on"
            )
        if self.kind is NodeKind.FUNCTION and not self.entrypoint.strip():
            found.append(
                f"node '{self.name}': a function node needs an entrypoint, as "
                "'<path in the node's workspace>:<callable>'"
            )
        if self.kind is NodeKind.FUNCTION and ":" not in self.entrypoint:
            if self.entrypoint.strip():
                found.append(
                    f"node '{self.name}': entrypoint '{self.entrypoint}' names no callable "
                    "(expected '<path>:<callable>')"
                )
        return found


@dataclass(frozen=True)
class Edge:
    """One dependency: what ``source`` produced on a port reaches ``target``.

    Two edges out of the same output port is fan-out — the same envelope is
    delivered to both consumers, which is how one node hands N others the same
    thing to work on.
    """

    source: str
    source_port: str
    target: str
    target_port: str

    @staticmethod
    def from_dict(data: dict) -> "Edge":
        if not isinstance(data, dict):
            raise GraphError("an edge must be a JSON object with 'from' and 'to'")
        source, source_port = _endpoint(data.get("from"), "from")
        target, target_port = _endpoint(data.get("to"), "to")
        return Edge(source=source, source_port=source_port, target=target, target_port=target_port)

    def to_dict(self) -> dict:
        return {"from": f"{self.source}:{self.source_port}", "to": f"{self.target}:{self.target_port}"}

    def __str__(self) -> str:
        return f"{self.source}:{self.source_port} -> {self.target}:{self.target_port}"


def _endpoint(raw, side: str) -> Tuple[str, str]:
    if not isinstance(raw, str):
        raise GraphError(f"an edge's '{side}' must be written as 'node:port'")
    match = _ENDPOINT.match(raw.strip())
    if match is None:
        raise GraphError(f"'{raw}' is not a 'node:port' endpoint")
    return match.group(1).strip(), match.group(2).strip()


@dataclass
class GraphSpec:
    """The nodes in play and the edges between them."""

    nodes: Dict[str, NodeSpec] = field(default_factory=dict)
    edges: Tuple[Edge, ...] = ()
    max_parallel: int = DEFAULT_MAX_PARALLEL

    # -- topology ----------------------------------------------------------

    def edges_from(self, node: str) -> List[Edge]:
        return [e for e in self.edges if e.source == node]

    def edges_into(self, node: str) -> List[Edge]:
        return [e for e in self.edges if e.target == node]

    def upstream(self, node: str) -> List[str]:
        return sorted({e.source for e in self.edges_into(node)})

    def open_inputs(self) -> List[str]:
        """The ``node:port`` inputs no edge feeds, so a run has to supply them.

        Reported rather than refused: a graph is meant to have entry points, and
        which ones they are is something the user should be told before they are
        asked for them.
        """
        fed = {(e.target, e.target_port) for e in self.edges}
        return [
            f"{name}:{port.name}"
            for name, spec in sorted(self.nodes.items())
            for port in spec.inputs
            if (name, port.name) not in fed
        ]

    def sink_outputs(self) -> List[Tuple[str, str]]:
        """The output ports no edge carries away — the outcome of a run."""
        consumed = {(e.source, e.source_port) for e in self.edges}
        return [
            (name, port.name)
            for name, spec in sorted(self.nodes.items())
            for port in spec.outputs
            if (name, port.name) not in consumed
        ]

    def order(self) -> List[str]:
        """Node names in an order that respects every edge.

        Raises if the graph has a cycle, which ``problems`` reports first — this
        is for a graph already checked.
        """
        remaining = {name: set(self.upstream(name)) for name in self.nodes}
        ordered: List[str] = []
        while remaining:
            ready = sorted(n for n, deps in remaining.items() if not deps)
            if not ready:
                raise GraphError("the graph has a cycle: " + ", ".join(sorted(remaining)))
            for name in ready:
                ordered.append(name)
                del remaining[name]
            for deps in remaining.values():
                deps.difference_update(ready)
        return ordered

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

        seen = set()
        for edge in self.edges:
            if edge in seen:
                found.append(f"duplicate edge: {edge}")
            seen.add(edge)

            source = self.nodes.get(edge.source)
            target = self.nodes.get(edge.target)
            if source is None:
                found.append(f"edge {edge}: no node named '{edge.source}'")
            elif not source.has_output(edge.source_port):
                found.append(
                    f"edge {edge}: '{edge.source}' has no output port '{edge.source_port}' "
                    f"(it has: {', '.join(source.output_names()) or 'none'})"
                )
            if target is None:
                found.append(f"edge {edge}: no node named '{edge.target}'")
            elif not target.has_input(edge.target_port):
                found.append(
                    f"edge {edge}: '{edge.target}' has no input port '{edge.target_port}' "
                    f"(it has: {', '.join(target.input_names()) or 'none'})"
                )

        try:
            self.order()
        except GraphError as e:
            found.append(str(e))

        if seeded is not None:
            supplied = set(seeded)
            fed = {(e.target, e.target_port) for e in self.edges}
            for name in sorted(self.nodes):
                for port in self.nodes[name].required_inputs():
                    endpoint = f"{name}:{port.name}"
                    if (name, port.name) not in fed and endpoint not in supplied:
                        found.append(
                            f"node '{name}': required input '{port.name}' has no incoming edge "
                            "and was not supplied for this run"
                        )
        return found


# -- loading ---------------------------------------------------------------


def load_node(path: Path, prompts_dir: Optional[Path] = None) -> NodeSpec:
    """Read one node spec, and the prompt that belongs to it.

    A node's prompt is ``prompts/<name>.md``, found by the same name that names
    this file. There is no key pointing at it: one node, one spec, one prompt,
    and nothing to keep in step. A node with no such file has no prompt, which
    ``problems`` refuses for an agent node and allows for the other kinds.

    The prompt is read here, where the authored files are, and never by the
    runtime. A node is given its own prompt in its own workspace and has no path
    that reaches another's (§1.5).
    """
    name = path.stem
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise GraphError(f"could not read the spec for node '{name}' at {path}: {e}")
    except json.JSONDecodeError as e:
        raise GraphError(f"node '{name}': {path} is not valid JSON ({e})")

    spec = NodeSpec.from_dict(name, data)

    base = prompts_dir if prompts_dir is not None else path.parent
    prompt_path = (base / f"{name}.md").expanduser()
    if prompt_path.is_file():
        try:
            spec.prompt = prompt_path.read_text(encoding="utf-8")
        except OSError as e:
            raise GraphError(f"node '{name}': could not read {prompt_path}: {e}")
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
            raise GraphError(f"could not read the graph at {graph_file}: {e}")
        except json.JSONDecodeError as e:
            raise GraphError(f"{graph_file} is not valid JSON ({e})")
    if not isinstance(data, dict):
        raise GraphError(f"{graph_file} must hold a JSON object")

    named = data.get("nodes")
    if named is None:
        paths = sorted(nodes_dir.glob("*.json")) if nodes_dir.is_dir() else []
    else:
        if not isinstance(named, list):
            raise GraphError(f"{graph_file}: 'nodes' must be a list of node names")
        paths = []
        for name in named:
            path = nodes_dir / f"{name}.json"
            if not path.is_file():
                raise GraphError(
                    f"the graph names node '{name}', but there is no spec for it at {path}"
                )
            paths.append(path)

    nodes = {}
    for path in paths:
        spec = load_node(path, prompts_dir)
        nodes[spec.name] = spec

    raw_edges = data.get("edges") or []
    if not isinstance(raw_edges, list):
        raise GraphError(f"{graph_file}: 'edges' must be a list")
    edges = tuple(Edge.from_dict(e) for e in raw_edges)

    max_parallel = data.get("max_parallel", DEFAULT_MAX_PARALLEL)
    try:
        max_parallel = max(1, int(max_parallel))
    except (TypeError, ValueError):
        raise GraphError(f"{graph_file}: 'max_parallel' must be a whole number")

    return GraphSpec(nodes=nodes, edges=edges, max_parallel=max_parallel)
