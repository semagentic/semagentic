/* The workflow being authored, and the panels that draw it.
 *
 * A workflow is a graph of tasks. One task is one node
 * (`semagentic.graph.spec.NodeSpec`): a name that is its identity, a prompt
 * that is the whole of its objective, a model and the tools it may call, and
 * the ports its inputs and outputs travel on. A dependency between two tasks
 * is an edge. Nothing here invents a second vocabulary for any of that — the
 * fields below are the spec's fields, so writing one out is a rename and not
 * a translation.
 *
 * Authoring happens in a table, never on a canvas. The Graph tab is a *view*
 * derived from the dependencies, and there is nothing to draw on it: an edge
 * is added by naming a task in the Depends on picker, which is the same act
 * whether the graph has three nodes or thirty.
 *
 * The workflow lives in this page for now. Reading and writing
 * `~/.semagentic/workflow.yaml` is the supervisor's authored workflow document, and the one piece of it that
 * is wired is in `app.js`: testing a task saves the graph — the unit the
 * supervisor takes — before starting a session on that task, because a test of
 * an agent that is not the authored one is not a test.
 */

"use strict";

/* -- what a task may be made of ------------------------------------------ */

/** The sections the model picker offers, in the order it shows them.
 *
 * The ids themselves are the supervisor's — `list_known_models` for the curated
 * ones and `recent_models` for what this install has run — because a model id
 * belongs to the machine that runs it rather than to the tab that names one.
 * This page holds only the shape: what ran here first, then a section per
 * provider, then the way to name something neither list has.
 */
const USED_SECTION = "Recent";

// How many remembered ids the picker shows. The supervisor keeps more, but
// this section is the shortcut to the last few and not a history to read.
const RECENT_SHOWN = 3;

// What a new task runs with. The same id `AgentConfig` compiles in, so a task
// left alone behaves as an unconfigured node does.
const DEFAULT_MODEL = "gpt-5.6-luna";

// What one response may be, in tokens. `AgentConfig.max_tokens`'s own default,
// repeated here because a new task has to show a number and a blank box is not
// one — every provider is told this, so it is the user's cap rather than the
// provider's.
const DEFAULT_MAX_TOKENS = 8192;

// What is done with a conversation that outgrows the model's context window.
// `AgentConfig.context_management`'s two values, labelled as they read.
const CONTEXT_MODES = [
  { value: "compaction", label: "compaction" },
  { value: "default", label: "default" },
];

// What every task starts with, and `AgentConfig.context_management`'s default:
// the mode that summarises the oldest turns rather than letting a long
// conversation walk into the provider's refusal.
const DEFAULT_CONTEXT = "compaction";

// The picker's one entry that is not a model id.
const OTHER_MODEL = "__other";

/* -- where a locally served model is reached ------------------------------
 *
 * A model id says which model; it cannot say which port. An engine listens
 * wherever it was started, so the address is asked for beside the id and
 * written into the node's `base_url` — that is the authoritative copy, it goes
 * into the graph, and it is what the runtime dials.
 *
 * What is kept here is only the value the boxes are *seeded* with, so the
 * common case is a URL nobody has to type. It is in `localStorage` for the
 * reason the theme is: it is what this person usually runs, and two tabs on
 * two machines may honestly disagree without the supervisor arbitrating. It
 * decides nothing on its own — a task that has not been given an address has
 * none, whatever is stored here.
 */
const LOCAL_URL_KEY = "semagentic.localBaseUrl";
const DEFAULT_LOCAL_BASE_URL = "http://localhost:8000/v1";

/** What is done with a conversation that outgrows the model's context window.
 *
 * The install's answer, written into every task's `context_management` as the
 * graph is saved. It falls back rather than reading blank, because this is
 * asked while a task is being serialized and a page that had not yet been told
 * would otherwise save a task configured with nothing.
 */
function historyPolicy() {
  return (systemSettings().history_policy || "").trim() || "compaction";
}

function localBaseUrl() {
  let stored = null;
  try {
    stored = window.localStorage.getItem(LOCAL_URL_KEY);
  } catch (e) {
    stored = null;
  }
  return (stored || "").trim() || DEFAULT_LOCAL_BASE_URL;
}

function setLocalBaseUrl(url) {
  try {
    window.localStorage.setItem(LOCAL_URL_KEY, String(url || "").trim());
  } catch (e) {
    // An address that cannot be remembered still seeds the boxes on this page.
  }
}

// What the engine helper offers for "no prefix at all", which is how a bare
// Ollama tag and anything the runtime routes by name are typed. Empty because
// it is the prefix, and the prefix is nothing.
const NO_ENGINE = "";
const NO_ENGINE_LABEL = "<none>";

// What the address box is asking, which depends on whether the engine chosen
// has already said the model is served here.
const URL_ASK_ENGINE = "where that engine is listening";
const URL_ASK_NONE = "a URL, if this model is served here";

/** The tools a task may be held to, as the runtime and the gateway name them.
 *
 * These are `allowed_tools` in `AgentConfig`: an empty list is every tool the
 * runtime has, and naming any is what narrows a task to those. Each colour is a
 * pair — a deep end and a pale end of one hue — written here as the dark theme
 * uses them: pale text on the deep colour. The light theme is the same two
 * values the other way round, which is what `toolSwatch` does.
 *
 * No two tools share a pair. Tools of a kind sit next to each other on the
 * wheel — the six that touch files run from rust through gold to olive, the two
 * that go out to the network are the blues — so the list still reads as groups,
 * but a tool added to a task is a tag the eye can tell from the one beside it.
 * Hue alone would not do it at these steps, so tone carries half the work: the
 * deep ends alternate between the bottom of the ramp and a lighter, less
 * saturated shade of the same hue, and the pale ends alternate the other way.
 * That is also what keeps the light theme from being eleven near-black labels
 * on eleven near-white tags. Every pair holds at least 5:1 either way round.
 */
const TOOLS = {
  Bash:      { icon: "terminal-2",    bg: "#3c3489", fg: "#eeedfe" },
  Read:      { icon: "file-search",   bg: "#633806", fg: "#faeeda" },
  Write:     { icon: "file-pencil",   bg: "#6b1c0f", fg: "#fbe7e4" },
  Edit:      { icon: "file-pencil",   bg: "#754229", fg: "#f2dcd2" },
  Ls:        { icon: "folder",        bg: "#57550a", fg: "#fbfae2" },
  Glob:      { icon: "file-search",   bg: "#735d21", fg: "#f9eccb" },
  Grep:      { icon: "search",        bg: "#58692b", fg: "#eef3df" },
  TodoWrite: { icon: "align-left",    bg: "#72243e", fg: "#fbeaf0" },
  Emit:      { icon: "plug",          bg: "#085041", fg: "#e1f5ee" },
  WebSearch: { icon: "world-search",  bg: "#0c447c", fg: "#e6f1fb" },
  WebFetch:  { icon: "plug",          bg: "#246b7b", fg: "#d8f0f5" },
};

// What a new task is given to look like. Cycled rather than chosen, so two
// tasks made in a row are told apart at a glance without anyone picking.
/** One tool's colours, the way round this theme wants them.
 *
 * A tag is a hue's deep end against its pale end either way; which is the
 * background is the whole difference between the themes. Reversed here rather
 * than by keeping two tables, because two tables is two things to keep in step
 * and a tool that gained a colour in one would lose it in the other.
 */
function toolSwatch(name) {
  const tool = TOOLS[name];
  if (!tool) return { icon: "tool", bg: "var(--surface-1)", fg: "var(--text-primary)" };
  return activeTheme() === "light"
    ? { icon: tool.icon, bg: tool.fg, fg: tool.bg }
    : tool;
}

const TASK_COLORS = ["#8b82f0", "#6bb0ec", "#3ecb9d", "#ec7ba3", "#f08657", "#96c74a", "#a8a79f"];
const TASK_ICONS = ["clipboard-text", "puzzle", "wand", "analyze", "bolt", "brain", "chart-dots"];

// The two things a task can be waiting on. `gate` is a task a human has to
// approve before the graph goes past it.
const STATUS = {
  ready: { label: "ready", bg: "var(--bg-success)", fg: "var(--text-success)" },
  gate: { label: "human gate", bg: "var(--bg-warning)", fg: "var(--text-warning)" },
};

/* -- the workflow -------------------------------------------------------- */

const workflow = {
  name: "Untitled workflow",
  // Applied to every task's session. A permission mode is a property of the
  // run rather than of one node's prompt, which is why it is here and not on
  // the Agent tab.
  permissions: "ask",
  // Graph-level input type (e.g., "Prompt", "Discord", etc.)
  input: "Prompt",
  // The hosts this workflow's tasks may reach through the managed egress
  // proxy, on top of the ones semagentic always allows. It is written into the
  // graph file, so a workflow carries its own reach with it.
  egressAllowlist: [],
  tasks: [],
  // How many nodes a run may have going at once. The graph file's, carried
  // through a load and a save rather than authored here yet — dropping it
  // would answer a question this page never asked.
  maxParallel: 4,
  // Whether `load_graph` has answered. Saving writes the graph it is given, so
  // a page that never learned what was on disk must not offer to replace it:
  // this is what the Save button is held to.
  loaded: false,
  // Model ids this install has run before, as the supervisor remembers them.
  // Offered above the curated ones because the ones that matter on a machine
  // running its own server are exactly the ones nothing can be built knowing.
  recentModels: [],
  // The curated ids, as `{ provider, model }`, in the order the supervisor
  // gave them. Empty until a connection answers, and empty is a picker with
  // fewer rows rather than one that fails.
  knownModels: [],
  // The local engine names a model id may be prefixed with, as the supervisor
  // routes them. What a machine serves cannot be listed, so this is the part
  // of a local id that can be offered.
  engines: [],
};

/** What the page is showing: a task, or one of the workflow-level panels. */
const view = {
  panel: "task",     // "task" | "settings" | "system" | "history" | "status"
  taskId: null,      // which task, when panel is "task"
  tab: "agent",      // "agent" | "code" | "graph" | "test"
};

let nextTaskNumber = 1;

/** The icon and colour a node is drawn with, from the name that is its identity.
 *
 * Derived rather than stored. A look is not something the user authors and not
 * something the graph file has a place for, so deriving it is what makes a task
 * recognisable across a reload without inventing a key in the spec to keep it
 * in. The same name is the same look on every machine that opens the graph.
 */
function lookOf(node) {
  let hash = 0;
  for (let i = 0; i < node.length; i++) hash = (hash * 31 + node.charCodeAt(i)) >>> 0;
  return {
    icon: TASK_ICONS[hash % TASK_ICONS.length],
    color: TASK_COLORS[hash % TASK_COLORS.length],
  };
}

/** A node name from a display name: what `graph.spec.valid_node_name` allows.
 *
 * Lowercase, digits, `-` and `_`, starting with a letter or digit. A node's
 * name is its identity — it names the spec file, the prompt file and the
 * workspace folder — so it is minted once, when the task is made, and a later
 * rename of the display name leaves it alone.
 */
function slugify(text, fallback) {
  const slug = String(text)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 64);
  return /^[a-z0-9]/.test(slug) ? slug : fallback;
}

function addTask() {
  const n = nextTaskNumber++;
  const name = `Task ${n}`;
  const node = uniqueNodeName(slugify(name, `task-${n}`), null);
  const task = {
    node: node,
    name: name,
    ...lookOf(node),
    status: "ready",
    agent: {
      model: DEFAULT_MODEL,
      // Empty until the model is one served here. See `syncBaseUrl`.
      baseUrl: "",
      maxTokens: DEFAULT_MAX_TOKENS,
      thinking: true,
      thinkingBudget: undefined,
      context: DEFAULT_CONTEXT,
      prompt: "",
      tools: [],
      // Handoff policy: new tasks accept user handoffs by default
      canInteract: true,
      // New tasks default to no context sharing on handoff
      contextSharing: "none",
    },
    inputs: [{ name: "prompt", required: true, desc: "" }],
    outputs: [],
    deps: [],
    // Whether anything on disk answers to this node's name yet. Until it does,
    // renaming the task renames the node; after, the name is what the files are
    // called and stops following.
    saved: false,
    // Whether this task is part of the graph being authored. Every node the
    // load brought back is, prompt and config included. What is not is a node
    // the graph does not hold — the single agent an interactive session runs,
    // which the supervisor builds rather than reads — and a task standing for
    // one is drawn but never written.
    authored: true,
  };
  workflow.tasks.push(task);
  selectTask(task.node);
  // A task arrives called "Task 3", which is nobody's idea of what it is for.
  // The name is already selected, so the next thing typed replaces it — the
  // rename is where the user is looking rather than a field to go and find.
  nameTheTask();
  return task;
}

/** Put the cursor in the open task's title, with the placeholder name selected. */
function nameTheTask() {
  const title = document.getElementById("taskName");
  if (!title) return;
  title.focus();
  title.select();
}

/** A node name nothing else in this workflow is using.
 *
 * Two tasks with one name would be one node with two sets of files, and the
 * second to be tested would silently overwrite the first. `mine` is the name
 * the asking task already has, which is not a clash with itself.
 */
function uniqueNodeName(base, mine) {
  let name = base;
  for (let n = 2; taskByNode(name) && name !== mine; n++) name = `${base}-${n}`;
  return name;
}

/** Whether a task name would still be unique after it becomes a node name. */
function taskNameIsUnique(task, displayName) {
  const name = displayName.trim();
  const slug = slugify(name, "");
  if (!name || !slug) return false;
  return !workflow.tasks.some((other) => {
    if (other.node === task.node) return false;
    return slugify(other.name, "") === slug;
  });
}

/** Rename a task, and its node with it while nothing on disk answers to that name.
 *
 * A node's name is its identity — it names its workflow entry, workspace folder
 * and both ends of every edge — so it is fixed
 * from the moment those exist. Before then it is fixed to nothing, and a task
 * called "Chat" whose files would be `task-1.json` is a rename the user cannot
 * see the effect of.
 *
 * So the node name follows the display name until the first save, and stops
 * following it after. Renaming later would leave the files it was named for
 * behind, and this page has no verb to delete them.
 */
async function renameTask(task, displayName) {
  const next = displayName.trim();
  if (!taskNameIsUnique(task, next)) return false;

  const from = task.node;
  const to = uniqueNodeName(slugify(next, from), from);
  const before = { name: task.name, node: task.node };

  task.name = next;
  if (to === from) {
    task.name = next;
    return true;
  }

  task.node = to;
  Object.assign(task, lookOf(to));
  for (const other of workflow.tasks) {
    for (const dep of other.deps) {
      if (dep.node !== from) continue;
      dep.node = to;
      const port = other.inputs.find((p) => p.name === dep.to);
      if (port && dep.to === from) {
        port.name = to;
        dep.to = to;
      }
    }
  }
  if (view.taskId === from) view.taskId = to;

  if (task.saved && task.authored && session.conn) {
    try {
      await session.conn.request("rename_node", { from, to });
      return true;
    } catch (e) {
      task.name = before.name;
      task.node = before.node;
      Object.assign(task, lookOf(before.node));
      throw e;
    }
  }

  return true;
}

function taskByNode(node) {
  return workflow.tasks.find((t) => t.node === node) || null;
}

function currentTask() {
  return view.panel === "task" ? taskByNode(view.taskId) : null;
}

function removeTask(node) {
  workflow.tasks = workflow.tasks.filter((t) => t.node !== node);
  // An edge into a task that is gone is not an edge. Dropping them here is
  // what keeps the graph drawable and the dependency list honest.
  for (const task of workflow.tasks) {
    for (const dep of task.deps.filter((d) => d.node === node)) removeDep(task, dep.node);
  }
  if (view.taskId === node) {
    view.taskId = workflow.tasks.length ? workflow.tasks[0].node : null;
    view.tab = "agent";
  }
  render();
}

/* -- dependencies, and the ports they travel on -------------------------- */

// The output port a task is given when a dependency needs one and it has none.
// A task produces one thing unless somebody says otherwise, and that thing has
// to be called something for an edge to name it.
const DEFAULT_OUT_PORT = "out";

/** Make `task` depend on `node`, and give the edge between them its ports.
 *
 * A dependency in this page is a task naming another; an edge in the graph is
 * `node:port` to `node:port`. The ports are settled here, when the dependency
 * is made, rather than derived again at save time — because a graph loaded from
 * disk brings its own port names, and re-deriving them would rename somebody
 * else's edges into whatever this page would have called them.
 *
 * The upstream produces on its first output port, and this task receives on a
 * port named after it. One port per dependency is what keeps "depends on" a
 * single act: naming a task is the whole of it, and no port picker stands
 * between the user and an edge.
 */
function addDep(task, node) {
  if (task.node === node || task.deps.some((d) => d.node === node)) return;
  const up = taskByNode(node);
  if (!up) return;
  if (!up.outputs.length) {
    up.outputs.push({ name: DEFAULT_OUT_PORT, required: true, desc: "what this task produces" });
  }
  if (!task.inputs.some((p) => p.name === node)) {
    task.inputs.push({ name: node, required: true, desc: "from " + up.name });
  }
  task.deps.push({ node: node, from: up.outputs[0].name, to: node });
}

/** Drop a dependency, and the input port it brought with it.
 *
 * The upstream's output port stays: other tasks may be reading it, and a port
 * a task produces on is a fact about that task rather than about who listens.
 */
function removeDep(task, node) {
  const dropped = task.deps.filter((d) => d.node === node);
  task.deps = task.deps.filter((d) => d.node !== node);
  for (const dep of dropped) {
    task.inputs = task.inputs.filter((p) => p.name !== dep.to);
  }
}

function selectTask(node) {
  view.panel = "task";
  view.taskId = node;
  view.tab = "agent";
  render();
}

function selectPanel(panel) {
  view.panel = panel;
  render();
}

/* -- the workflow as a graph, and back ----------------------------------- */

/** The spec this task is, in the shape `NodeSpec.from_dict` reads.
 *
 * The prompt is part of the node entry in the authored YAML document, where a
 * block scalar keeps multiline prose readable and diffable.
 *
 * The display name goes in `description`, which is the spec's one field for
 * what a node is called in prose. A node's own name is `valid_node_name` and
 * cannot hold "Draft the brief"; the description can, and a task that comes
 * back from a load is called what it was called.
 */
function nodeSpec(task) {
  // `AgentConfig`'s field names, because this block *is* that config: the
  // supervisor merges it over the install's defaults and hands the result to
  // the runtime, so a key spelled differently here is a setting that silently
  // does nothing.
  const config = {
    model: task.agent.model,
    max_tokens: task.agent.maxTokens,
    context_management: historyPolicy(),
  };
  // Only for a model served here. A hosted id carries no address, so the key is
  // left out rather than sent empty — unset is what leaves the provider on its
  // own default, and `""` would be an address the node claims to have.
  if (task.agent.baseUrl) config.base_url = task.agent.baseUrl;
  // Thinking is one field, not two: `thinking_budget` unset leaves it to the
  // model's own default, `0` asks for none, and a positive number is a budget
  // to think within. Off has to be *said* as zero — saying nothing leaves the
  // default, which for a reasoning model is to reason.
  //
  // A budget written into the spec by hand is what "on" means for that node,
  // so it is carried through rather than flattened. There is no control for it
  // here; saving with the switch off replaces it with zero, as it should.
  if (!task.agent.thinking) config.thinking_budget = 0;
  else if (task.agent.thinkingBudget > 0) config.thinking_budget = task.agent.thinkingBudget;
  // An empty list is every tool the runtime has, which is what a node with no
  // `allowed_tools` already gets — so it is left unset rather than sent empty.
  if (task.agent.tools.length) config.allowed_tools = task.agent.tools.slice();

  const asPort = (port) => ({
    name: String(port.name || ""),
    required: port.required !== false,
    description: String(port.desc || ""),
  });

  return {
    kind: "agent",
    description: task.name,
    inputs: task.inputs.map(asPort),
    outputs: task.outputs.map(asPort),
    config: config,
    can_interact: task.agent.canInteract !== false,
    context_sharing: task.agent.contextSharing || "none",
  };
}

/** This workflow as one graph, in the shape `save_graph` takes.
 *
 * Only the tasks authored here. A task standing for a node this page does not
 * hold — the one an already-running session was found on — has no spec and no
 * prompt to write, and sending it with the blanks this page holds would replace
 * a real node with an empty one.
 *
 * An edge per dependency, carrying the ports settled when the dependency was
 * made. Both ends are written from what the tasks hold, so a graph loaded and
 * saved unchanged is the graph that was loaded.
 */
function workflowIntoGraph() {
  const authored = workflow.tasks.filter((task) => task.authored);
  const edges = [];
  for (const task of authored) {
    for (const dep of task.deps) {
      if (!authored.some((other) => other.node === dep.node)) continue;
      edges.push({ from: dep.node + ":" + dep.from, to: task.node + ":" + dep.to });
    }
  }
  return {
    nodes: authored.map((task) => ({
      name: task.node,
      spec: nodeSpec(task),
      prompt: task.agent.prompt,
    })),
    edges: edges,
    max_parallel: workflow.maxParallel,
    input: workflow.input,
    egress_allowlist: workflow.egressAllowlist.filter((host) => host.trim()),
  };
}

/** One authored node as a task this page can draw and edit. */
function taskFromNode(node) {
  const spec = node.spec || {};
  const config = spec.config || {};
  const port = (p) => ({
    name: p.name,
    required: p.required !== false,
    desc: p.description || "",
  });
  return {
    node: node.name,
    name: spec.description || node.name,
    ...lookOf(node.name),
    status: "ready",
    agent: {
      model: config.model || DEFAULT_MODEL,
      // Taken as written rather than filled in from this page's default: a
      // node authored against one port must not be moved to another by being
      // opened in a tab that usually runs a different one.
      baseUrl: config.base_url || "",
      maxTokens: config.max_tokens || DEFAULT_MAX_TOKENS,
      // Off is only ever an explicit zero. Absent means the model's own
      // default, which is thinking — so a node written before anyone thought
      // about this thinks, as it did then.
      thinking: config.thinking_budget !== 0,
      // Held so it can be written back. A budget is not authored here, and a
      // node that has one must not lose it to a switch being flipped twice.
      thinkingBudget: config.thinking_budget,
      context: contextMode(config.context_management),
      prompt: node.prompt || "",
      tools: (config.allowed_tools || []).slice(),
      // Handoff policy: whether users can be handed off to this node
      canInteract: spec.can_interact !== false,
      // Context sharing policy: what context to include on handoff
      contextSharing: spec.context_sharing || "none",
    },
    inputs: (spec.inputs || []).map(port),
    outputs: (spec.outputs || []).map(port),
    deps: [],
    saved: true,
    authored: true,
  };
}

/** Replace this workflow with the graph the supervisor holds.
 *
 * Every node in it is this page's to edit: the load brought each one's prompt
 * and config, so there is nothing left to write over blind. Dependencies are
 * read back out of the edges, ports and all, which is what lets a graph
 * authored elsewhere be saved from here without its wiring being renamed.
 */
function graphIntoWorkflow(graph) {
  workflow.tasks = (graph.nodes || []).map(taskFromNode);
  workflow.maxParallel = graph.max_parallel || workflow.maxParallel;
  workflow.input = graph.input || workflow.input;
  workflow.egressAllowlist = (graph.egress_allowlist || []).slice();
  for (const edge of graph.edges || []) {
    const from = splitEndpoint(edge.from);
    const to = splitEndpoint(edge.to);
    const task = taskByNode(to.node);
    if (!task || !taskByNode(from.node)) continue;
    if (task.deps.some((d) => d.node === from.node && d.to === to.port)) continue;
    task.deps.push({ node: from.node, from: from.port, to: to.port });
  }
  if (workflow.input === "Prompt") {
    for (const task of workflow.tasks) {
      if (task.inputs.length || task.deps.length) continue;
      task.inputs.push({ name: "prompt", required: true, desc: "" });
    }
  }
  workflow.loaded = true;
  // A task added after a load must not be called what one of these is called.
  nextTaskNumber = workflow.tasks.length + 1;
  if (view.panel === "task" && !taskByNode(view.taskId)) {
    view.taskId = workflow.tasks.length ? workflow.tasks[0].node : null;
    view.tab = "agent";
  }
}

/** One of the two context modes, whichever spelling the spec was written in.
 *
 * `config.context_mode` does the same on the other side, for the same reason: a
 * node written before these names existed says `auto` or `off`, and reading it
 * as neither would show the user a mode their node is not in.
 */
function contextMode(value) {
  const text = String(value || "").trim().toLowerCase();
  if (text === "auto") return "compaction";
  if (text === "off") return "default";
  return CONTEXT_MODES.some((mode) => mode.value === text) ? text : DEFAULT_CONTEXT;
}

/** `node:port`, split the way `graph.spec` writes it. */
function splitEndpoint(text) {
  const at = String(text || "").indexOf(":");
  return at === -1
    ? { node: String(text || ""), port: "" }
    : { node: text.slice(0, at), port: text.slice(at + 1) };
}

/* -- drawing helpers ----------------------------------------------------- */

/** Text on its way into a block of markup.
 *
 * Panels here are built as HTML strings, and a task's name, prompt and model
 * id are all typed by the user. Escaping at every interpolation is what keeps
 * a name containing a `<` from being markup — the same rule the transcript
 * follows by going through `textContent` instead.
 */
function esc(text) {
  return String(text === undefined || text === null ? "" : text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** A task's colour at the strength an icon's backing plate wants. */
function tint(color) {
  return color + "26";
}

function taskBadge(task, size) {
  const px = size || 22;
  return (
    '<span class="sb-icon" style="background:' + tint(task.color) + ";color:" + task.color +
    ";width:" + px + "px;height:" + px + 'px">' + icon(task.icon) + "</span>"
  );
}

function closeDropdown() {
  document.getElementById("dropdownPortal").innerHTML = "";
}

// The least room a menu is drawn in, for one anchored so low that the window
// leaves it almost none. Below this it scrolls rather than shrinking further:
// a menu two rows tall is not one the eye can pick from.
const MENU_MIN_HEIGHT = 160;

/** A menu under `anchor`, one row per choice.
 *
 * Positioned against the viewport and appended to the portal, so the panel
 * that opened it may scroll or redraw without carrying it along. It closes on
 * the next click anywhere, which is also the click that chose something —
 * hence the `once` listener armed a tick late, after this click has finished.
 *
 * A choice with `removable` gets a second button beside it. It is a sibling
 * rather than something inside the choosing button, because a button inside a
 * button is not markup a browser will keep, and because removing is a different
 * act from choosing: it takes the row away and leaves the menu open.
 */
function openDropdown(anchor, choices, chosen, remove) {
  closeDropdown();
  if (!choices.length) return;
  const box = anchor.getBoundingClientRect();
  const menu = document.createElement("div");
  menu.className = "dropdown";
  menu.style.left = box.left + "px";
  menu.style.top = box.bottom + 4 + "px";
  // As tall as the room under the anchor, and no taller. The menu opens
  // downward and does not flip, so anything past the bottom of the window is a
  // row that cannot be reached — and the model menu is long enough to get
  // there: three sections and the "Another id…" that ends it.
  menu.style.maxHeight = Math.max(MENU_MIN_HEIGHT, window.innerHeight - box.bottom - 16) + "px";
  // The heading the rows being added belong to, and how many are still under
  // it. Removable rows are what makes this worth tracking: a heading whose
  // last row has been dropped names a group of nothing.
  let section = null;
  for (const choice of choices) {
    // A section head names the rows under it and is not one of them, so it is
    // not a button: there is nothing there to choose.
    if (choice.heading) {
      const head = document.createElement("div");
      head.className = "dropdown-heading";
      head.textContent = choice.heading;
      menu.append(head);
      section = { head: head, rows: 0 };
      continue;
    }
    const owner = section;
    if (owner) owner.rows += 1;
    const row = document.createElement("div");
    // `divided` sets a row apart from the ones above it, for one that ends a
    // menu without belonging to the last section in it.
    row.className = "dropdown-row" + (choice.divider ? " divided" : "");
    const item = document.createElement("button");
    item.type = "button";
    item.innerHTML = (choice.markup || "") + esc(choice.label);
    item.onclick = (e) => {
      e.stopPropagation();
      closeDropdown();
      chosen(choice.value);
    };
    row.append(item);
    if (choice.removable && remove) {
      const drop = document.createElement("button");
      drop.type = "button";
      drop.className = "dropdown-drop";
      drop.title = "Forget this model id";
      drop.innerHTML = icon("trash");
      drop.onclick = (e) => {
        e.stopPropagation();
        row.remove();
        if (owner && --owner.rows === 0) owner.head.remove();
        remove(choice.value);
      };
      row.append(drop);
    }
    menu.append(row);
  }
  document.getElementById("dropdownPortal").append(menu);
  setTimeout(() => document.addEventListener("click", closeDropdown, { once: true }), 0);
}

/* -- the sidebar --------------------------------------------------------- */

const WORKFLOW_PANELS = [
  { panel: "settings", label: "Settings", icon: "adjustments" },
  { panel: "history", label: "Run history", icon: "history" },
];

// What belongs to the install rather than to the workflow open in this tab.
// A section of its own because these outlive every workflow opened here, and a
// workflow authored elsewhere carries none of them in.
const SYSTEM_PANELS = [
  { panel: "system", label: "Settings", icon: "adjustments" },
];

function renderSidebar() {
  const list = document.getElementById("sbList");
  list.innerHTML = "";
  for (const task of workflow.tasks) {
    const row = document.createElement("div");
    const active = view.panel === "task" && task.node === view.taskId;
    row.className = "sb-item" + (active ? " active" : "");
    row.innerHTML =
      taskBadge(task) +
      '<span class="label">' + esc(task.name) + "</span>" +
      (task.status === "gate"
        ? '<span style="color:var(--text-warning);font-size:13px">' + icon("hand-stop") + "</span>"
        : "");
    row.onclick = () => selectTask(task.node);
    list.append(row);
  }
  if (!workflow.tasks.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.style.padding = "6px 14px";
    empty.textContent = "No tasks yet.";
    list.append(empty);
  }

  const panels = document.getElementById("sbWorkflow");
  panels.innerHTML = "";

  const workflowStatusActive = session.workflowStatusOpen || session.workflowRunning || view.panel === "run" || view.panel === "status";
  if (workflowStatusActive) {
    const statusRow = document.createElement("div");
    statusRow.className = "sb-settings" + (view.panel === "status" || view.panel === "run" ? " active" : "");
    statusRow.innerHTML = icon("message-chatbot") + "Status";
    statusRow.onclick = () => {
      session.workflowStatusOpen = true;
      view.panel = "status";
      render();
    };
    panels.append(statusRow);
  }

  for (const entry of WORKFLOW_PANELS) {
    const row = document.createElement("div");
    const active = view.panel === entry.panel ||
      (entry.panel === "history" && view.panel === "history-run");
    row.className = "sb-settings" + (active ? " active" : "");
    row.innerHTML = icon(entry.icon) + esc(entry.label);
    row.onclick = () => selectPanel(entry.panel);
    panels.append(row);
  }

  const systemPanels = document.getElementById("sbSystem");
  systemPanels.innerHTML = "";
  for (const entry of SYSTEM_PANELS) {
    const row = document.createElement("div");
    row.className = "sb-settings" + (view.panel === entry.panel ? " active" : "");
    row.innerHTML = icon(entry.icon) + esc(entry.label);
    row.onclick = () => selectPanel(entry.panel);
    systemPanels.append(row);
  }

  const runBtn = document.getElementById("runBtn");
  if (runBtn) {
    runBtn.disabled = Boolean(
      !workflow.tasks.length ||
      session.workflowStatusOpen ||
      session.workflowRunning ||
      view.panel === "run" ||
      view.panel === "status" ||
      !session.conn
    );
    runBtn.onclick = () => {
      if (runBtn.disabled) return;
      session.workflowStatusOpen = true;
      view.panel = "run";
      render();
      runWorkflow();
    };
  }
}

/* -- the detail panel ---------------------------------------------------- */

function renderDetail() {
  const panel = document.getElementById("detailPanel");
  if (view.panel === "run" || view.panel === "status") return renderWorkflowRun(panel);
  if (view.panel === "history-run") return renderWorkflowRun(panel, true);
  if (view.panel === "settings") return renderSettingsPanel(panel);
  if (view.panel === "system") return renderSystemSettingsPanel(panel);
  if (view.panel === "history") return renderHistoryPanel(panel);

  const task = currentTask();
  if (!task) return renderNoTaskPanel(panel);

  const status = STATUS[task.status] || STATUS.ready;
  panel.innerHTML =
    '<div class="dt-hdr">' +
    taskBadge(task, 28) +
    '<input class="dt-title" id="taskName" spellcheck="false" value="' + esc(task.name) + '">' +
    '<span class="dt-node" title="' + esc(task.saved
      ? "The node this task is. Its spec, its prompt and its workspace are found by this name, " +
        "so it stays as it is now that those exist."
      : "The node this task will be. It follows the task's name until the first save, after " +
        "which the files answer to it and it stops changing.") + '">' +
    esc(task.node) + "</span>" +
    '<button class="dt-badge" id="statusBtn" title="Switch between a task that runs and one a human has to approve" ' +
    'style="border:none;cursor:pointer;font-family:var(--font-sans);background:' + status.bg + ";color:" + status.fg + '">' +
    esc(status.label) + "</button>" +
    '<button class="icon-btn" id="deleteTaskBtn" title="' + esc(task.saved
      ? "Delete this task, its spec and its prompt"
      : "Delete this task. Nothing has been saved for it yet.") + '">' + icon("trash") + "</button>" +
    "</div>" +
    '<div class="dt-body"><div class="tabs" id="tabBar"></div><div id="tabContent"></div></div>';

  const nameInput = document.getElementById("taskName");
  const applyTaskNameValidation = () => {
    const isUnique = taskNameIsUnique(task, nameInput.value);
    nameInput.setCustomValidity(isUnique ? "" : "Task names must be unique within this workflow.");
    return isUnique;
  };
  nameInput.oninput = () => {
    if (applyTaskNameValidation()) {
      task.name = nameInput.value.trim();
      renderSidebar();
    }
  };
  // The node name is settled when the typing stops, not per keystroke: a name
  // half-typed is not what the task is called, and every task depending on this
  // one is renamed along with it.
  nameInput.onchange = async () => {
    if (!applyTaskNameValidation()) {
      nameInput.value = task.name;
      nameInput.reportValidity();
      return;
    }
    try {
      await renameTask(task, nameInput.value);
      render();
    } catch (e) {
      nameInput.value = task.name;
      saveState("bad", String(e.message || e));
    }
  };
  // Return is how a one-line box says "done". Blurring is what commits it, and
  // going through `blur` rather than renaming here directly is what keeps one
  // path for both ways of finishing — otherwise Return would rename and the
  // blur that follows would rename again.
  nameInput.onkeydown = (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    nameInput.blur();
  };
  document.getElementById("statusBtn").onclick = () => {
    task.status = task.status === "gate" ? "ready" : "gate";
    render();
  };
  // `deleteTask` is in `app.js`: a task that has been saved has files on the
  // supervisor, and only that half of the page talks to it.
  document.getElementById("deleteTaskBtn").onclick = () => deleteTask(task);

  const tabs = [{ key: "agent", icon: "robot", label: "Agent" }];
  // The Code tab is a task's own files, so a task that produces none has no
  // tab rather than an empty one.
  if (task.outputs.some((port) => port.type === "file[]")) {
    tabs.push({ key: "code", icon: "code", label: "Code" });
  }
  tabs.push({ key: "graph", icon: "git-merge", label: "Graph" });
  tabs.push({ key: "test", icon: "flask", label: "Test" });
  if (!tabs.some((t) => t.key === view.tab)) view.tab = "agent";

  const bar = document.getElementById("tabBar");
  for (const tab of tabs) {
    const button = document.createElement("button");
    button.className = "tab" + (view.tab === tab.key ? " active" : "");
    button.innerHTML = icon(tab.icon) + esc(tab.label);
    button.onclick = () => {
      view.tab = tab.key;
      renderDetail();
    };
    bar.append(button);
  }

  if (view.tab === "agent") renderAgentTab(task);
  else if (view.tab === "code") renderCodeTab(task);
  else if (view.tab === "graph") renderGraphTab(task);
  else renderTestTab(task);   // in app.js: the one tab with a session behind it
}

function renderNoTaskPanel(panel) {
  panel.innerHTML =
    '<div class="dt-hdr"><span class="sb-icon" style="background:var(--bg-accent);color:var(--text-accent);' +
    'width:28px;height:28px;border-radius:6px;font-size:16px">' + icon("subtask") + "</span>" +
    '<span class="dt-title">No task selected</span></div>' +
    '<div class="dt-body"><p class="panel-note">Build a workflow by connecting tasks. Each task is an agent with ' +
    "its own instructions, model, and workspace. Add a task to get started.</p>" +
    '<div><button class="chat-btn" id="firstTaskBtn">' + icon("plus") + " Add task</button></div></div>";
  document.getElementById("firstTaskBtn").onclick = addTask;
}

/* -- Agent tab ----------------------------------------------------------- */

/** The sections the model picker offers: what ran here, then what is curated.
 *
 * Recent comes first because it is the shortcut — on a machine running its own
 * server the id that matters is one no build could have known, and having run
 * it once is what puts it within reach. An id can appear twice, once here and
 * once under its provider, which is what "recent" means in a picker: the top
 * section is where the last few are, not a list of the ones nowhere else.
 *
 * Only Recent is removable. `forget_model` takes an id out of what the install
 * noticed, and the curated rows are not that list — forgetting one would put it
 * straight back the next time it ran.
 */
function modelGroups() {
  const groups = [];
  const recent = workflow.recentModels.slice(0, RECENT_SHOWN);
  if (recent.length) groups.push({ section: USED_SECTION, ids: recent, removable: true });
  // One section per provider, in the order the supervisor gave them, which is
  // already grouped — so a provider changing is a new section.
  for (const known of workflow.knownModels) {
    const open = groups[groups.length - 1];
    if (open && !open.removable && open.section === known.provider) open.ids.push(known.model);
    else groups.push({ section: known.provider, ids: [known.model] });
  }
  return groups;
}

function modelCapabilities(model) {
  const known = workflow.knownModels.find((entry) =>
    typeof entry === "string" ? entry === model : entry.model === model
  );
  return known && typeof known === "object" ? known : null;
}

function modelCapabilityValue(model, field) {
  const capability = modelCapabilities(model)?.[field];
  return capability && typeof capability === "object" ? capability.value : capability;
}

function modelCapabilityEditable(model, field) {
  const capability = modelCapabilities(model)?.[field];
  return capability && typeof capability === "object" ? capability.editable === true : false;
}

function formatTokenLimit(value) {
  return Number.isInteger(value) && value > 0 ? value.toLocaleString() + " tokens" : "Unknown";
}

/** Split a model id into the local engine that serves it and the bare name.
 *
 * The inverse of what the "Another id…" helper composes, so opening it on an id
 * that already has a prefix puts the two halves back in the two controls rather
 * than making the user retype one. Only a prefix the supervisor routes counts:
 * a `/` in a name the runtime resolves on its own — `nvidia/Qwen3.6` under an
 * engine that already took its own prefix — is part of the name.
 */
function splitModelId(id) {
  const cut = id.indexOf("/");
  const head = cut > 0 ? id.slice(0, cut) : "";
  return workflow.engines.includes(head)
    ? { engine: head, name: id.slice(cut + 1) }
    : { engine: NO_ENGINE, name: id };
}

/** Settle the address when a ready-made id is picked out of the menu.
 *
 * For that path only. The rows in the menu are ids and nothing else — there is
 * nowhere on one to say which port it is served on — so the address has to be
 * derived from the id, and the two derivable cases are the two the menu holds:
 * an id under an engine is served here and needs a port, so it keeps the one
 * the task already had or takes the one this page offers; an id under none came
 * from a provider section and is reached at that provider's own address, so it
 * carries none.
 *
 * Which is what stops the two failures either way round: a `claude-…` node
 * dialling localhost, and a `vllm/…` node sent to the hosted API because nobody
 * typed a port. The "Another id…" helper does not come through here — it has a
 * box for the address and takes what is in it, which is how a bare local tag on
 * a port of its own gets one.
 */
function syncBaseUrl(task) {
  const local = splitModelId(task.agent.model).engine !== NO_ENGINE;
  task.agent.baseUrl = local ? task.agent.baseUrl || localBaseUrl() : "";
}

function renderAgentTab(task) {
  if (!task.authored) return renderExistingNodeTab(task);

  const toolTags = task.agent.tools.map((name) => {
    const tool = toolSwatch(name);
    return (
      '<span class="tool-tag" data-removable data-tool="' + esc(name) + '" title="Click to remove" ' +
      'style="background:' + tool.bg + ";color:" + tool.fg + '">' + icon(tool.icon) + esc(name) + "</span>"
    );
  }).join("");

  const depTags = task.deps.map((dep) => {
    const up = taskByNode(dep.node);
    return up
      ? '<span class="tool-tag tag-dep" data-removable data-dep="' + esc(dep.node) + '" title="Click to remove">' +
        esc(up.name) + "</span>"
      : "";
  }).join("");

  // A port is a name, whether it has to have arrived, and what it holds —
  // `graph.spec.Port`'s three fields, because a port drawn with anything else
  // would be a fourth thing to keep in step with the spec it is written into.
  const ioRows = (ports, emptyText) =>
    ports.length
      ? ports.map(
          (port) =>
            '<div class="io-row"><span class="io-name">' + esc(port.name) + "</span>" +
            '<span class="io-type">' + (port.required ? "required" : "optional") + "</span>" +
            '<span class="io-desc">' + esc(port.desc) + "</span></div>"
        ).join("")
      : '<span class="empty">' + esc(emptyText) + "</span>";

  document.getElementById("tabContent").innerHTML =
    '<div class="prop-grid">' +
    '<div class="prop-card"><div class="prop-card-label">' + icon("cpu") + " Model</div>" +
    '<button class="prop-input mono prop-picker" id="modelBtn" type="button">' +
    esc(task.agent.model) + "</button>" +
    '<div class="model-custom" id="modelCustom" hidden>' +
    '<div class="model-custom-row">' +
    '<button class="prop-picker prop-input" id="engineBtn" type="button" ' +
    'title="The local engine serving it, which becomes the id\'s prefix"></button>' +
    '<input class="prop-input mono" id="engineModel" spellcheck="false" placeholder="a model name">' +
    "</div>" +
    '<input class="prop-input mono model-custom-url" id="engineUrl" spellcheck="false" ' +
    'title="Where this model is served, if it is served on this machine">' +
    "</div></div>" +
    '<div class="prop-card"><div class="prop-card-label">' + icon("brain") + " Thinking</div>" +
    '<select class="prop-input" id="thinkingSelect">' +
    '<option value="on"' + (task.agent.thinking ? " selected" : "") + ">on</option>" +
    '<option value="off"' + (task.agent.thinking ? "" : " selected") + ">off</option>" +
    "</select></div>" +
    '<div class="prop-card"><div class="prop-card-label">' + icon("message-chatbot") + " Accept input</div>" +
    '<select class="prop-input" id="acceptUserSelect">' +
    '<option value="yes"' + (task.agent.canInteract ? " selected" : "") + ">Yes — this agent can accept input</option>" +
    '<option value="no"' + (!task.agent.canInteract ? " selected" : "") + ">No — this agent does not accept input</option>" +
    "</select></div>" +
    '<div class="prop-card" id="userPolicyCard"' + (task.agent.canInteract ? "" : " hidden") + '><div class="prop-card-label">' + icon("clipboard-text") + " Conversation history</div>" +
    '<select class="prop-input" id="userPolicySelect">' +
    '<option value="none"' + (task.agent.contextSharing === "none" ? " selected" : "") + ">None — begin without past history</option>" +
    '<option value="summary"' + (task.agent.contextSharing === "summary" ? " selected" : "") + ">Summary — begin with past conversation summarized</option>" +
    '<option value="full"' + (task.agent.contextSharing === "full" ? " selected" : "") + ">Full — begin with full transcript of past conversation</option>" +
    "</select></div>" +
    "</div>" +

    '<div class="sect-hdr" id="moreToggle" style="cursor:pointer;user-select:none">' +
    '<span id="moreIcon">▶</span> More options</div>' +
    '<div class="prop-grid" id="moreSection" hidden>' +
    '<div class="prop-card"><div class="prop-card-label">' + icon("align-left") + " Default output tokens</div>" +
    '<input class="prop-input" id="maxTokensInput" type="number" min="1" step="256" ' +
    (modelCapabilityValue(task.agent.model, "max_output_tokens")
      ? 'max="' + modelCapabilityValue(task.agent.model, "max_output_tokens") + '" '
      : "") +
    'value="' + esc(task.agent.maxTokens) + '"></div>' +
    '<div class="prop-card"><div class="prop-card-label">' + icon("align-left") + " Max output tokens</div>" +
    '<input class="prop-input' + (modelCapabilityEditable(task.agent.model, "max_output_tokens") ? "" : " readonly") + '" type="text" ' +
    (modelCapabilityEditable(task.agent.model, "max_output_tokens") ? "" : "readonly ") + 'value="' +
    esc(formatTokenLimit(modelCapabilityValue(task.agent.model, "max_output_tokens"))) + '"></div>' +
    '<div class="prop-card"><div class="prop-card-label">' + icon("history") + " Context window</div>" +
    '<input class="prop-input' + (modelCapabilityEditable(task.agent.model, "context_window") ? "" : " readonly") + '" type="text" ' +
    (modelCapabilityEditable(task.agent.model, "context_window") ? "" : "readonly ") + 'value="' +
    esc(formatTokenLimit(modelCapabilityValue(task.agent.model, "context_window"))) + '"></div>' +
    "</div>" +

    '<div class="field"><div class="field-label">' + icon("file-text") + " System prompt</div>" +
    '<textarea class="field-textarea" id="promptInput" style="min-height:110px" spellcheck="false" ' +
    'placeholder="Describe what the task is and what role the agent plays. This is the agent\'s system prompt, ' +
    'and a task cannot run without one.">' + esc(task.agent.prompt) + "</textarea></div>" +

    '<div class="field"><div class="field-label">' + icon("arrow-left") + " Depends on</div>" +
    '<div class="tool-list" id="depList">' + depTags +
    (task.deps.length ? "" : '<span class="empty">nothing — this is an entry point</span>') +
    '<button class="add-dep-btn" id="addDepBtn" title="Add a dependency">+</button></div></div>' +

    '<div class="field"><div class="field-label">' + icon("tool") + " Tools</div>" +
    '<div class="tool-list" id="toolList">' + toolTags +
    (task.agent.tools.length ? "" : '<span class="empty">every tool the runtime has</span>') +
    '<button class="add-dep-btn" id="addToolBtn" title="Hold this task to named tools">+</button></div></div>';

  const modelBtn = document.getElementById("modelBtn");
  const custom = document.getElementById("modelCustom");
  const engineBtn = document.getElementById("engineBtn");
  const engineModel = document.getElementById("engineModel");
  const engineUrl = document.getElementById("engineUrl");
  // The prefix the helper will put on whatever is typed beside it. It lives
  // here rather than on the task because it is half of an id being composed,
  // and only a whole id is a model.
  let engine = NO_ENGINE;

  /** Show the engine chosen, and what the address box is asking for under it.
   *
   * The box is the same under every engine and always filled in; what changes
   * is what an empty one would mean, which is what the hint says. Under a
   * prefix the model is served here and the address is simply wanted. Under
   * `<none>` the id may be a local `ollama pull` tag or a hosted model this
   * build does not list, so clearing the box is a real answer: it is how the
   * second kind says it is reached at its provider's own address.
   */
  const showEngine = () => {
    engineBtn.textContent = engine || NO_ENGINE_LABEL;
    engineUrl.placeholder = engine === NO_ENGINE ? URL_ASK_NONE : URL_ASK_ENGINE;
  };

  // What this task's address box starts at. The page default under every
  // engine, `<none>` included: a bare id is a local `ollama pull` tag often
  // enough that starting it empty makes the common case the one that is typed
  // out. Clearing the box is how a hosted id says it is reached at its
  // provider's own address.
  const seedUrl = () => localBaseUrl();

  /** Write the id the two controls compose, and show it, without redrawing.
   *
   * Never redraws, and that is what makes the helper usable in either order.
   * The two controls make one id between them, so moving from the name box to
   * the engine button is still mid-edit — a redraw there would replace the
   * button under the click that asked for it. So the id is composed as it is
   * typed and shown on the button above, and the row closes only when the user
   * says it is finished.
   *
   * An empty name composes nothing: a prefix on its own is not an id, and the
   * task keeps the model it had.
   */
  const compose = () => {
    const typed = engineModel.value.trim();
    if (!typed) return;
    task.agent.model = engine ? engine + "/" + typed : typed;
    // Written together with the id, because they are one decision: the id says
    // which model and the address says which of this machine's servers has it.
    // Taken as given under every engine — one machine may serve several models
    // on several ports, and which of them this is cannot be inferred from the
    // name it is served under.
    task.agent.baseUrl = engineUrl.value.trim();
    modelBtn.textContent = task.agent.model;
  };

  engineBtn.onclick = function (e) {
    e.stopPropagation();
    // `<none>` last, and always offered: it is what a bare Ollama tag and
    // anything else the runtime routes by name are typed as.
    const choices = workflow.engines.map((name) => ({ value: name, label: name }));
    choices.push({ value: NO_ENGINE, label: NO_ENGINE_LABEL });
    openDropdown(this, choices, (name) => {
      if (name === engine) return;
      engine = name;
      // A model name belongs to the engine serving it, so it does not survive
      // a move to another one: carrying it over would compose `vllm/gpt-5.6-luna`
      // out of two halves that were each right once, and nothing about that id
      // looks wrong until the run fails. Cleared rather than re-prefixed,
      // because which model the other engine serves is the user's to say.
      engineModel.value = "";
      showEngine();
      // The address goes with the name, and for the same reason: it is where
      // the engine being left was listening. What replaces it is this page's
      // usual address rather than that one — two engines on one machine are two
      // servers on two ports, so carrying the old port over would leave exactly
      // the stale value the cleared name would have been.
      engineUrl.value = seedUrl();
      engineModel.focus();
    });
  };
  engineModel.oninput = compose;
  engineUrl.oninput = compose;
  engineModel.onkeydown = (e) => {
    // Enter is the only thing that closes the helper. Anything else — a click
    // on the engine button, a click away — leaves it open on an id that is
    // already the task's, because `compose` has been writing it all along.
    if (e.key !== "Enter") return;
    e.preventDefault();
    compose();
    renderAgentTab(task);
  };

  modelBtn.onclick = function (e) {
    e.stopPropagation();
    const choices = [];
    for (const group of modelGroups()) {
      choices.push({ heading: group.section });
      for (const id of group.ids) {
        // Only what the install noticed can be forgotten. See `modelGroups`.
        choices.push({ value: id, label: id, removable: Boolean(group.removable) });
      }
    }
    // Last, and under no heading of its own: it is not a model but the way to
    // name one no list here has. Ruled off for that reason — sitting flush
    // under the last provider's ids reads as one of them.
    choices.push({ value: OTHER_MODEL, label: "Another id…", divider: true });
    openDropdown(
      this,
      choices,
      (id) => {
        if (id === OTHER_MODEL) {
          // Opened on the id that is already set, split back into the two
          // controls, so editing one of them is editing and not retyping.
          const split = splitModelId(task.agent.model);
          engine = split.engine;
          engineModel.value = split.name;
          showEngine();
          // This task's own address, which for a local id it already has. The
          // page default is only for one that has never been given one.
          engineUrl.value = task.agent.baseUrl || seedUrl();
          custom.hidden = false;
          engineModel.focus();
          engineModel.select();
          return;
        }
        // Only on a real change. Picking the id already set is not a new
        // answer to where it is served, and must not take an address away.
        if (id !== task.agent.model) {
          const previousDefault = modelCapabilityValue(task.agent.model, "default_output_tokens") || DEFAULT_MAX_TOKENS;
          task.agent.model = id;
          syncBaseUrl(task);
          const capabilities = modelCapabilities(id);
          if (capabilities && task.agent.maxTokens === previousDefault) {
            task.agent.maxTokens = modelCapabilityValue(id, "default_output_tokens") || DEFAULT_MAX_TOKENS;
          }
        }
        renderAgentTab(task);
      },
      (id) => forgetModel(id)
    );
  };

  const maxTokens = document.getElementById("maxTokensInput");
  maxTokens.onchange = () => {
    // Held to a whole number above zero here rather than only at the far end:
    // an empty box is not "the provider's default" for this setting, it is a
    // request the supervisor would refuse.
    const asked = parseInt(maxTokens.value, 10);
    const modelLimit = modelCapabilityValue(task.agent.model, "max_output_tokens");
    task.agent.maxTokens = Number.isFinite(asked) && asked > 0
      ? Math.min(asked, modelLimit || asked)
      : DEFAULT_MAX_TOKENS;
    maxTokens.value = task.agent.maxTokens;
  };
  document.getElementById("thinkingSelect").onchange = (e) => {
    task.agent.thinking = e.target.value === "on";
  };
  document.getElementById("acceptUserSelect").onchange = (e) => {
    task.agent.canInteract = e.target.value === "yes";
    // Show or hide the conversation history field based on Accept input selection
    const policyCard = document.getElementById("userPolicyCard");
    if (task.agent.canInteract) {
      policyCard.hidden = false;
    } else {
      policyCard.hidden = true;
    }
  };
  document.getElementById("userPolicySelect").onchange = (e) => {
    task.agent.contextSharing = e.target.value;
  };
  document.getElementById("promptInput").oninput = (e) => {
    task.agent.prompt = e.target.value;
  };

  // More options toggle
  document.getElementById("moreToggle").onclick = () => {
    const section = document.getElementById("moreSection");
    const icon = document.getElementById("moreIcon");
    section.hidden = !section.hidden;
    icon.textContent = section.hidden ? "▶" : "▼";
  };

  document.getElementById("toolList").onclick = (e) => {
    const tag = e.target.closest("[data-tool]");
    if (!tag) return;
    task.agent.tools = task.agent.tools.filter((t) => t !== tag.dataset.tool);
    renderAgentTab(task);
  };
  document.getElementById("depList").onclick = (e) => {
    const tag = e.target.closest("[data-dep]");
    if (!tag) return;
    removeDep(task, tag.dataset.dep);
    renderAgentTab(task);
  };

  document.getElementById("addToolBtn").onclick = function (e) {
    e.stopPropagation();
    const choices = Object.keys(TOOLS)
      .filter((name) => !task.agent.tools.includes(name))
      .map((name) => ({ value: name, label: name, markup: icon(TOOLS[name].icon) }));
    openDropdown(this, choices, (name) => {
      task.agent.tools.push(name);
      renderAgentTab(task);
    });
  };

  document.getElementById("addDepBtn").onclick = function (e) {
    e.stopPropagation();
    const choices = workflow.tasks
      .filter((other) => other.node !== task.node && !task.deps.some((d) => d.node === other.node))
      .map((other) => ({ value: other.node, label: other.name, markup: taskBadge(other, 18) }));
    openDropdown(this, choices, (node) => {
      addDep(task, node);
      renderAgentTab(task);
    });
  };
}

/** A node that is not in the graph, shown as what it is: not this page's.
 *
 * The load brings back every node the graph holds, so this is the other kind:
 * the single agent an interactive session runs, which the supervisor builds
 * rather than reads and which no graph names. There is nothing on disk to draw
 * from and nothing this page may write — saving it would put a node in the
 * graph that the user never authored. Testing it still works, because that only
 * needs the node's name.
 */
function renderExistingNodeTab(task) {
  document.getElementById("tabContent").innerHTML =
    '<div class="test-card"><div class="test-card-hdr">' + icon("file-text") +
    " A node outside this graph</div>" +
    '<div class="panel-note" style="margin-bottom:0">This task stands for ' +
    '<span style="font-family:var(--font-mono)">' + esc(task.node) + "</span>, which the " +
    "graph does not hold — so there is nothing here to edit and saving leaves it alone. " +
    "The Test tab runs it as the supervisor describes it.</div></div>";
}

/* -- Code tab ------------------------------------------------------------ */

/** The files a task produced, once a run has produced any.
 *
 * A task's files are in its workspace, which is the supervisor's to hand out
 * and is not reachable from this page yet. The tab says so rather than
 * standing empty, because an empty file tree and an unwired one look the same.
 */
function renderCodeTab(task) {
  document.getElementById("tabContent").innerHTML =
    '<p class="panel-note">The files ' + esc(task.name) + " writes live in its own workspace on the " +
    "supervisor's host. Reading them back over the client seam is not wired up yet.</p>" +
    '<div class="code-wrap"><div class="code-tree">' +
    '<div class="code-tree-item folder">' + icon("folder") + "workspace</div></div>" +
    '<div class="code-content">(no run has produced files for this task)</div></div>';
}

/* -- Graph tab ----------------------------------------------------------- */

function renderGraphTab(task) {
  document.getElementById("tabContent").innerHTML =
    '<div class="graph-wrap"><svg id="graphSvg"></svg></div>';
  renderGraph(task);
}

/** The dependency graph, drawn top-down, with the open task picked out.
 *
 * A read-only view of the `deps` the Agent tab authors — there is nothing to
 * drag here, and a node clicked is a node selected. Each task sits one level
 * below its deepest dependency, which is what makes the drawing agree with
 * the order a run would schedule them in.
 */
function renderGraph(current) {
  const svg = document.getElementById("graphSvg");
  if (!workflow.tasks.length) return;

  const level = {};
  const seen = new Set();
  const depth = (node) => {
    if (seen.has(node)) return level[node] || 0;
    seen.add(node);
    const task = taskByNode(node);
    let deepest = -1;
    if (task) for (const dep of task.deps) deepest = Math.max(deepest, depth(dep.node));
    level[node] = deepest + 1;
    return level[node];
  };
  for (const task of workflow.tasks) depth(task.node);

  const rows = {};
  for (const task of workflow.tasks) {
    const l = level[task.node] || 0;
    (rows[l] = rows[l] || []).push(task);
  }
  const depths = Object.keys(rows).map(Number);
  const maxLevel = Math.max(...depths);
  const widest = Math.max(...depths.map((l) => rows[l].length));

  const nodeW = 112, nodeH = 64, gapX = 28, gapY = 40;
  const width = widest * nodeW + (widest - 1) * gapX + 60;
  const height = (maxLevel + 1) * (nodeH + gapY) + 30;
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("width", "100%");
  svg.style.maxWidth = width + "px";

  const at = {};
  for (let l = 0; l <= maxLevel; l++) {
    const row = rows[l] || [];
    const rowW = row.length * nodeW + (row.length - 1) * gapX;
    const startX = (width - rowW) / 2;
    row.forEach((task, i) => {
      at[task.node] = { x: startX + i * (nodeW + gapX) + nodeW / 2, y: 15 + l * (nodeH + gapY) + nodeH / 2 };
    });
  }

  // Theme colours reach the drawing through `style`, never through a
  // presentation attribute: a presentation attribute holding `var(...)` is
  // resolved by some engines and dropped by others, and a graph drawn in the
  // browser's default black is not a graph anyone can read.
  const line = "fill:none;stroke:var(--border-strong)";
  // `userSpaceOnUse`, because the default scales a marker by the stroke width
  // of the line carrying it — and these lines are half a unit wide, which
  // leaves an arrowhead too small to see.
  let markup =
    '<defs><marker id="arrow" viewBox="0 0 10 10" refX="6" refY="5" markerWidth="9" markerHeight="9" ' +
    'markerUnits="userSpaceOnUse" orient="auto">' +
    '<path d="M1 1L5 5L1 9" style="' + line + ';stroke-width:1.5;stroke-linecap:round;' +
    'stroke-linejoin:round"/></marker></defs>';

  for (const task of workflow.tasks) {
    for (const dep of task.deps) {
      const from = at[dep.node], to = at[task.node];
      if (!from || !to) continue;
      const y0 = from.y + nodeH / 2, y1 = to.y - nodeH / 2, mid = (y0 + y1) / 2;
      markup +=
        `<path d="M${from.x},${y0} C${from.x},${mid} ${to.x},${mid} ${to.x},${y1}" ` +
        'style="' + line + ';stroke-width:0.5" marker-end="url(#arrow)"/>';
    }
  }

  for (const task of workflow.tasks) {
    const p = at[task.node];
    const here = task.node === current.node;
    markup += '<g class="graph-node" data-node="' + esc(task.node) + '">';
    markup +=
      `<rect x="${p.x - nodeW / 2}" y="${p.y - nodeH / 2}" width="${nodeW}" height="${nodeH}" ` +
      `rx="${here ? 10 : 8}" style="fill:${here ? tint(task.color) : "var(--surface-1)"};` +
      `stroke:${here ? task.color : "var(--border-strong)"};stroke-width:${here ? 1.5 : 0.5}"/>`;
    if (task.agent.canInteract) {
      markup +=
        `<svg class="ic" x="${p.x - nodeW / 2 + 7}" y="${p.y - nodeH / 2 + 7}" width="14" height="14" ` +
        'style="font-size:14px;color:var(--text-success)"><use href="#i-message-chatbot"/></svg>';
    }
    markup +=
      `<svg class="ic" x="${p.x - 9}" y="${p.y - 22}" width="18" height="18" ` +
      `style="font-size:18px;color:${task.color}"><use href="#i-${task.icon}"/></svg>`;
    const label = task.name.length > 15 ? task.name.slice(0, 14) + "…" : task.name;
    markup +=
      `<text x="${p.x}" y="${p.y + 14}" text-anchor="middle" dominant-baseline="central" ` +
      `style="font-size:12px;font-weight:500;font-family:var(--font-sans);` +
      `fill:${here ? task.color : "var(--text-primary)"}">` + esc(label) + "</text>";
    if (task.status === "gate") {
      markup +=
        `<circle cx="${p.x + nodeW / 2 - 5}" cy="${p.y - nodeH / 2 + 5}" r="6.5" ` +
        'style="fill:var(--bg-warning);stroke:var(--text-warning);stroke-width:0.5"/>' +
        `<text x="${p.x + nodeW / 2 - 5}" y="${p.y - nodeH / 2 + 5}" text-anchor="middle" ` +
        'dominant-baseline="central" style="font-size:10px;font-weight:600;fill:var(--text-warning)">!</text>';
    }
    markup += "</g>";
  }

  svg.innerHTML = markup;
  svg.onclick = (e) => {
    const group = e.target.closest("[data-node]");
    if (group) selectTask(group.dataset.node);
  };
}

/* -- workflow panels ----------------------------------------------------- */

function panelHeader(iconName, title) {
  return (
    '<div class="dt-hdr"><span class="sb-icon" style="background:var(--bg-accent);color:var(--text-accent);' +
    'width:28px;height:28px;border-radius:6px;font-size:16px">' + icon(iconName) + "</span>" +
    '<span class="dt-title">' + esc(title) + "</span></div>"
  );
}

/** What the whole workflow runs with, as opposed to what one task is.
 *
 * Every row here is written into the workflow document, so a workflow opened on
 * another install runs with the same answers. What belongs to the machine
 * instead is in the System panel.
 */
function renderSettingsPanel(panel) {
  panel.innerHTML =
    panelHeader("adjustments", "Workflow settings") +
    '<div class="dt-body"><div class="panel-card">' +
    '<div class="settings-row"><span class="settings-key">' + icon("file-text") + " Name</span>" +
    '<span class="settings-val"><input class="settings-input" id="wfName" spellcheck="false" value="' +
    esc(workflow.name) + '"></span></div>' +
    '<div class="settings-row"><span class="settings-key">' + icon("arrow-bar-right") + " Input</span>" +
    '<span class="settings-val"><select class="settings-input" id="wfInput" style="max-width:280px">' +
    '<option value="Prompt"' + (workflow.input === "Prompt" ? " selected" : "") + ">Prompt</option>" +
    "</select></span></div>" +
    '<div class="settings-row"><span class="settings-key">' + icon("hand-stop") + " Permissions</span>" +
    '<span class="settings-val"><select class="settings-input" id="wfPermissions" style="max-width:320px">' +
    '<option value="ask">Ask — users approve each tool call</option>' +
    '<option value="auto">Auto — automatically approve everything</option>' +
    '<option value="plan">Plan — discussion only, no change made</option>' +
    "</select></span></div>" +
    "</div>" +
    renderAllowlistCard() +
    "</div>";

  document.getElementById("wfPermissions").value = workflow.permissions;
  document.getElementById("wfName").oninput = (e) => {
    workflow.name = e.target.value;
  };
  document.getElementById("wfInput").onchange = (e) => {
    workflow.input = e.target.value;
  };
  document.getElementById("wfPermissions").onchange = (e) => {
    workflow.permissions = e.target.value;
    applyPermissions();      // in app.js: a live session takes it now
  };
  wireAllowlistCard();
}

/* -- the egress allowlist ------------------------------------------------- */

/** The hosts this workflow's tasks may reach, as a list that grows.
 *
 * A list of boxes rather than one comma-separated box, so each host is added,
 * edited and removed on its own.
 */
function renderAllowlistCard() {
  const rows = workflow.egressAllowlist.map(
    (host, i) =>
      '<div class="settings-row"><span class="settings-key">' + icon("world-search") +
      " Host</span>" +
      '<span class="settings-val" style="display:flex;gap:6px;align-items:center">' +
      '<input class="settings-input mono" data-allow="' + i + '" spellcheck="false" ' +
      'placeholder="docs.example.com" value="' + esc(host) + '">' +
      '<button class="icon-btn" data-allow-remove="' + i + '" type="button" ' +
      'title="Remove this host">' + icon("trash") + "</button></span></div>"
  ).join("");

  return (
    '<div class="panel-hdr">' + icon("world-search") + " Allowed hosts</div>" +
    '<p class="panel-note">Websites and services this workflow\'s tasks are allowed to connect to, ' +
    'in addition to what the system already relies on. Leave this list empty to allow everything. ' +
    'Use <code>*</code> and <code>?</code> as wildcards — e.g. <code>*.example.com</code> matches ' +
    'all its subdomains. </p>' +
    '<div class="panel-card">' + rows +
    '<div style="padding:8px 0"><button class="link-btn" id="allowAddBtn" type="button">' +
    icon("plus") + " Add host</button></div></div>"
  );
}

function wireAllowlistCard() {
  document.querySelectorAll("[data-allow]").forEach((input) => {
    input.oninput = () => {
      workflow.egressAllowlist[Number(input.dataset.allow)] = input.value;
    };
  });
  document.querySelectorAll("[data-allow-remove]").forEach((button) => {
    button.onclick = () => {
      workflow.egressAllowlist.splice(Number(button.dataset.allowRemove), 1);
      render();
    };
  });
  const add = document.getElementById("allowAddBtn");
  if (add) {
    add.onclick = () => {
      workflow.egressAllowlist.push("");
      render();
    };
  }
}

/* -- system settings ------------------------------------------------------ */

/** What this install runs with, as opposed to what one workflow is.
 *
 * Nothing here travels with a workflow: one opened on another machine gets that
 * machine's answers.
 *
 * Two rows are this browser's rather than the install's — the theme, and the
 * address a local model is offered at. Two tabs on two machines may disagree
 * about those without the supervisor arbitrating, so they stay in
 * `localStorage`. Every other row is the supervisor's, saved as it is changed.
 */
function renderSystemSettingsPanel(panel) {
  const settings = systemSettings();
  panel.innerHTML =
    panelHeader("settings", "System settings") +
    '<div class="dt-body">' +
    '<div class="panel-card">' +
    '<div class="settings-row"><span class="settings-key">' + icon("eye-check") + " Theme</span>" +
    '<span class="settings-val"><select class="settings-input" id="sysTheme" style="max-width:280px">' +
    '<option value="system">System — follow this device</option>' +
    '<option value="light">Light</option>' +
    '<option value="dark">Dark</option>' +
    "</select></span></div>" +
    '<div class="settings-row"><span class="settings-key">' + icon("cpu") + " Local model URL</span>" +
    '<span class="settings-val"><input class="settings-input mono" id="sysLocalUrl" spellcheck="false" ' +
    'style="max-width:280px" placeholder="' + esc(DEFAULT_LOCAL_BASE_URL) + '" value="' +
    esc(localBaseUrl()) + '"></span></div>' +
    '<div class="settings-row"><span class="settings-key">' + icon("folder") + " Workspace</span>" +
    '<span class="settings-val mono" id="sysWorkspace">—</span></div>' +
    '<div class="settings-row"><span class="settings-key">' + icon("history") + " History policy</span>" +
    '<span class="settings-val"><select class="settings-input" id="sysHistoryPolicy" style="max-width:400px">' +
    '<option value="compaction"' + (historyPolicy() === "compaction" ? " selected" : "") + ">Compact — summarize chat history when overflow</option>" +
    '<option value="default"' + (historyPolicy() === "default" ? " selected" : "") + ">None — do nothing when overflow</option>" +
    "</select></span></div>" +
    '<div class="settings-row"><span class="settings-key">' + icon("plug") + " Proxy server URL</span>" +
    '<span class="settings-val"><input class="settings-input mono" id="sysProxyUrl" spellcheck="false" ' +
    'placeholder="none — use built-in proxy server" value="' +
    esc(settings.egress_proxy_url || "") + '"></span></div>' +
    '<div class="settings-row"><span class="settings-key">' + icon("file-text") + " Global prompt</span>" +
    '<span class="settings-val"><textarea class="settings-input" id="sysGlobalPrompt" rows="3" ' +
    'placeholder="Instructions every task is given.">' +
    esc(settings.global_system_prompt || "") + "</textarea></span></div>" +
    "</div>" +

    '<div class="panel-hdr">' + icon("file-text") + " Logging and saving</div>" +
    '<div class="panel-card">' +
    '<div class="settings-row"><span class="settings-key">' + icon("folder") + " Log path</span>" +
    '<span class="settings-val"><input class="settings-input mono" id="sysLogPath" spellcheck="false" ' +
    'placeholder="location of the log file" value="' + esc(settings.log_path || "") + '"></span></div>' +
    '<div class="settings-row"><span class="settings-key">' + icon("file-text") + " Log file name</span>" +
    '<span class="settings-val"><input class="settings-input mono" id="sysLogFile" spellcheck="false" ' +
    'placeholder="log.jsonl" value="' + esc(settings.log_file || "") + '"></span></div>' +
    '<div class="settings-row"><span class="settings-key">' + icon("clock") + " Autosave interval</span>" +
    '<span class="settings-val"><input class="settings-input" id="sysAutoSave" type="number" min="1" ' +
    'step="1" style="max-width:140px" value="' + esc(settings.auto_save_interval_seconds) +
    '"> <span class="panel-note" style="margin:0">seconds</span></span></div>' +
    '<div class="settings-row"><span class="settings-key">' + icon("history") + " Run history limit</span>" +
    '<span class="settings-val"><input class="settings-input" id="sysHistoryLimit" type="number" min="1" ' +
    'step="1" style="max-width:140px" value="' + esc(settings.workflow_run_history_limit) +
    '"> <span class="panel-note" style="margin:0">runs</span></span></div>' +
    "</div>" +

    // Everything that cannot be undone, in one place and named as such. There
    // is one entry so far; the section exists because a control that empties
    // the install must not sit in the same card as the one that renames the
    // workflow.
    '<div class="danger-hdr">' + icon("alert-triangle") + " Danger Zone</div>" +
    '<div class="panel-card danger-card">' +
    '<div class="danger-row"><div class="danger-what">' +
    '<div class="danger-title">Reset workspace</div>' +
    '<div class="danger-note">Deletes everything under <span class="danger-path" id="sysResetHome">' +
    "the install folder</span> — the graph, every task's spec and prompt, what each task " +
    "wrote in its workspace, the log, and this install's settings. There is no going back." +
    "</div></div>" +
    '<button class="danger-btn" id="sysResetBtn" type="button">Reset workspace</button>' +
    "</div></div></div>";

  // The chosen setting, not the theme showing: "system" is a standing
  // instruction rather than a colour, and a select that read back "dark"
  // would have quietly answered a different question from the one asked.
  document.getElementById("sysTheme").value = themeSetting();
  document.getElementById("sysTheme").onchange = (e) => {
    setTheme(e.target.value);
  };
  // The address a local model is *offered* at, and only that. Every task that
  // has one keeps the one it was given, so changing this changes what the next
  // one is seeded with rather than where anything already authored is dialled.
  document.getElementById("sysLocalUrl").onchange = (e) => {
    setLocalBaseUrl(e.target.value);
    e.target.value = localBaseUrl();
  };

  // Saved when the box is left rather than on each keystroke: a half-typed path
  // is not where the log goes, and every save writes the settings file.
  const saveOnChange = (id, key, read) => {
    const field = document.getElementById(id);
    field.onchange = () => saveSystemSettings({ [key]: read(field) });
  };
  saveOnChange("sysGlobalPrompt", "global_system_prompt", (f) => f.value);
  // Every task's `context_management` is written from this as the graph is
  // saved, so a task already on disk keeps the policy it was saved with until
  // the next save.
  saveOnChange("sysHistoryPolicy", "history_policy", (f) => f.value);
  saveOnChange("sysProxyUrl", "egress_proxy_url", (f) => f.value.trim());
  saveOnChange("sysLogPath", "log_path", (f) => f.value.trim());
  saveOnChange("sysLogFile", "log_file", (f) => f.value.trim());
  saveOnChange("sysAutoSave", "auto_save_interval_seconds", (f) => Number(f.value));
  saveOnChange("sysHistoryLimit", "workflow_run_history_limit", (f) => Number(f.value));

  // The one fact only the supervisor holds: where this install keeps its files
  // — the graph, every node's spec and prompt, and the per-node workspaces
  // under it. Reported when this page attached, so it is here whether or not a
  // session has ever started.
  document.getElementById("sysWorkspace").textContent = installHome() || "not connected";
  // Named in the warning as well as in the row above it: the folder a button
  // empties is the one thing the user has to recognise before pressing it.
  const home = installHome();
  if (home) document.getElementById("sysResetHome").textContent = home;
  document.getElementById("sysResetBtn").onclick = resetWorkspace;   // in app.js
}

/** What this page has run, including detailed workflow records. */
function renderHistoryPanel(panel) {
  const runs = testRuns();
  const removable = runs.length > 0;
  const outcomeLabel = (run) => run.ok === false ? "failed" : "success";
  const rows = runs.length
    ? runs.map(
        (run) =>
          '<div class="run-row" data-run-id="' + esc(run.runId || "") + '">' +
          '<span class="run-id">' + esc(run.kind === "workflow" ? (run.prompt || run.node) : run.node) + "</span>" +
          '<span class="pill ' + (run.ok === false ? "bad" : "ok") + '">' +
          outcomeLabel(run) + "</span>" +
          '<span class="run-when">' + esc(run.model || "task session") + " · " + esc(run.when) + "</span></div>"
      ).join("")
    : '<div class="empty" style="padding:10px 0">Nothing has run yet.</div>';

  panel.innerHTML =
    '<div class="dt-hdr"><span class="sb-icon" style="background:var(--bg-accent);color:var(--text-accent);' +
    'width:28px;height:28px;border-radius:6px;font-size:16px">' + icon("history") + '</span>' +
    '<span class="dt-title">Run history</span>' +
    '<button class="btn" id="clearRunHistoryBtn" type="button"' +
    (removable ? "" : " disabled") + '>Clear run history</button></div>' +
    '<div class="dt-body">' +
    '<p class="panel-note">Select a past workflow run to inspect its transcript.</p>' +
    '<div class="panel-card">' + rows + "</div></div>";

  document.getElementById("clearRunHistoryBtn").onclick = clearRunHistory;

  panel.querySelectorAll("[data-run-id]").forEach((row) => {
    if (!row.dataset.runId || !workflowRunById(row.dataset.runId)) return;
    row.onclick = () => {
      session.historyWorkflowRunId = row.dataset.runId;
      view.panel = "history-run";
      render();
    };
  });
}

/* -- wiring -------------------------------------------------------------- */

function render() {
  renderSidebar();
  renderDetail();
  // Last, because what was just drawn decides where the connection's state
  // goes: a chat panel shows it beside the button that ends the session, and
  // anything else leaves it in the sidebar. `paintState` is in `app.js`, which
  // is the half that knows what the state is.
  paintState();
}

document.getElementById("addTaskBtn").onclick = addTask;

// What `theme.js` calls when the theme actually changes — a choice made here,
// or the system changing its mind under a page left open. Everything in the
// stylesheet follows `data-theme` on its own; the tool swatches are javascript
// and have to be drawn again.
window.onThemeChange = () => render();
