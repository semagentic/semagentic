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
 * `~/.semagentic/graph.json` is the supervisor's, and the one piece of it that
 * is wired is in `app.js`: testing a task saves the graph — the unit the
 * supervisor takes — before starting a session on that task, because a test of
 * an agent that is not the authored one is not a test.
 */

"use strict";

/* -- what a task may be made of ------------------------------------------ */

/** Model ids offered by the picker, grouped by where the id routes to.
 *
 * A model id routes to a provider by prefix in the runtime, so this list is a
 * convenience and never a constraint — "Another id…" is how anything else is
 * typed, and the supervisor's answer is what the panel then reports.
 */
const MODEL_GROUPS = [
  { label: "Anthropic", ids: ["claude-opus-5", "claude-sonnet-5", "claude-haiku-4-5-20251001"] },
  { label: "OpenAI-compatible", ids: ["gpt-5.6-luna"] },
  { label: "On this machine", ids: ["vllm/nvidia/Qwen3.6-35B-A3B-NVFP4", "qwen3.5"] },
];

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

/** The tools a task may be held to, as the runtime and the gateway name them.
 *
 * These are `allowed_tools` in `AgentConfig`: an empty list is every tool the
 * runtime has, and naming any is what narrows a task to those. Each colour is a
 * pair — a deep end and a pale end of one hue — written here as the dark theme
 * uses them: pale text on the deep colour. The light theme is the same two
 * values the other way round, which is what `toolSwatch` does.
 */
const TOOLS = {
  Bash:      { icon: "terminal-2",    bg: "#3c3489", fg: "#eeedfe" },
  Read:      { icon: "file-search",   bg: "#633806", fg: "#faeeda" },
  Write:     { icon: "file-pencil",   bg: "#633806", fg: "#faeeda" },
  Edit:      { icon: "file-pencil",   bg: "#633806", fg: "#faeeda" },
  Ls:        { icon: "folder",        bg: "#633806", fg: "#faeeda" },
  Glob:      { icon: "file-search",   bg: "#633806", fg: "#faeeda" },
  Grep:      { icon: "search",        bg: "#633806", fg: "#faeeda" },
  TodoWrite: { icon: "align-left",    bg: "#72243e", fg: "#fbeaf0" },
  Emit:      { icon: "plug",          bg: "#085041", fg: "#e1f5ee" },
  WebSearch: { icon: "world-search",  bg: "#0c447c", fg: "#e6f1fb" },
  WebFetch:  { icon: "plug",          bg: "#0c447c", fg: "#e6f1fb" },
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
const TASK_ICONS = ["subtask", "puzzle", "wand", "analyze", "bolt", "brain", "chart-dots"];

// The two things a task can be waiting on. `gate` is a task a human has to
// approve before the graph goes past it.
const STATUS = {
  ready: { label: "ready", bg: "var(--bg-success)", fg: "var(--text-success)" },
  gate: { label: "human gate", bg: "var(--bg-warning)", fg: "var(--text-warning)" },
};

/* -- the workflow -------------------------------------------------------- */

const workflow = {
  name: "untitled workflow",
  // Applied to every task's session. A permission mode is a property of the
  // run rather than of one node's prompt, which is why it is here and not on
  // the Agent tab.
  permissions: "ask",
  variables: [
    { key: "ENV", value: "local" },
  ],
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
  // Offered in the picker beside the ids this page was built knowing, because
  // the ones that matter on a machine running its own server are exactly the
  // ones it could not have been built knowing.
  recentModels: [],
};

/** What the page is showing: a task, or one of the workflow-level panels. */
const view = {
  panel: "task",     // "task" | "settings" | "variables" | "history"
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
      maxTokens: DEFAULT_MAX_TOKENS,
      thinking: true,
      thinkingBudget: undefined,
      context: DEFAULT_CONTEXT,
      prompt: "",
      tools: [],
    },
    inputs: [],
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

/** Rename a task, and its node with it while nothing on disk answers to that name.
 *
 * A node's name is its identity — it names `nodes/<name>.json`, the prompt
 * beside it, the workspace folder and both ends of every edge — so it is fixed
 * from the moment those exist. Before then it is fixed to nothing, and a task
 * called "Chat" whose files would be `task-1.json` is a rename the user cannot
 * see the effect of.
 *
 * So the node name follows the display name until the first save, and stops
 * following it after. Renaming later would leave the files it was named for
 * behind, and this page has no verb to delete them.
 */
function renameTask(task, displayName) {
  task.name = displayName;
  if (task.saved || !task.authored) return;

  const from = task.node;
  const to = uniqueNodeName(slugify(displayName, from), from);
  if (to === from) return;

  task.node = to;
  Object.assign(task, lookOf(to));
  for (const other of workflow.tasks) {
    for (const dep of other.deps) {
      if (dep.node !== from) continue;
      dep.node = to;
      // The input port a dependency makes is named after the node it comes
      // from, so it is renamed with it — otherwise the edge would arrive on a
      // port still called by the old name.
      const port = other.inputs.find((p) => p.name === dep.to);
      if (port && dep.to === from) {
        port.name = to;
        dep.to = to;
      }
    }
  }
  if (view.taskId === from) view.taskId = to;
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
 * The prompt is not in it. It travels beside the spec, because that is the
 * split `nodes/` and `prompts/` are — prose in a JSON string is a single
 * escaped line nobody can read or diff.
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
    context_management: task.agent.context,
  };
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

  const port = (p) => ({ name: p.name, required: p.required !== false, description: p.desc || "" });
  return {
    kind: "agent",
    description: task.name,
    inputs: task.inputs.map(port),
    outputs: task.outputs.map(port),
    config: config,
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
  for (const edge of graph.edges || []) {
    const from = splitEndpoint(edge.from);
    const to = splitEndpoint(edge.to);
    const task = taskByNode(to.node);
    if (!task || !taskByNode(from.node)) continue;
    if (task.deps.some((d) => d.node === from.node && d.to === to.port)) continue;
    task.deps.push({ node: from.node, from: from.port, to: to.port });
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
  for (const choice of choices) {
    const row = document.createElement("div");
    row.className = "dropdown-row";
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
  { panel: "variables", label: "Variables", icon: "variable" },
  { panel: "history", label: "Run history", icon: "history" },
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
        ? '<span style="color:var(--text-warning);font-size:12px">' + icon("hand-stop") + "</span>"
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
  for (const entry of WORKFLOW_PANELS) {
    const row = document.createElement("div");
    row.className = "sb-settings" + (view.panel === entry.panel ? " active" : "");
    row.innerHTML = icon(entry.icon) + esc(entry.label);
    row.onclick = () => selectPanel(entry.panel);
    panels.append(row);
  }
}

/* -- the detail panel ---------------------------------------------------- */

function renderDetail() {
  const panel = document.getElementById("detailPanel");
  if (view.panel === "settings") return renderSettingsPanel(panel);
  if (view.panel === "variables") return renderVariablesPanel(panel);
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
  nameInput.oninput = () => {
    task.name = nameInput.value;
    renderSidebar();
  };
  // The node name is settled when the typing stops, not per keystroke: a name
  // half-typed is not what the task is called, and every task depending on this
  // one is renamed along with it.
  nameInput.onchange = () => {
    renameTask(task, nameInput.value);
    render();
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
    'width:28px;height:28px;border-radius:6px;font-size:15px">' + icon("subtask") + "</span>" +
    '<span class="dt-title">No task selected</span></div>' +
    '<div class="dt-body"><p class="panel-note">A workflow is a graph of tasks, and one task is one agent: ' +
    "its own prompt, its own model, its own workspace. Add one to begin.</p>" +
    '<div><button class="chat-btn" id="firstTaskBtn">' + icon("plus") + " Add task</button></div></div>";
  document.getElementById("firstTaskBtn").onclick = addTask;
}

/* -- Agent tab ----------------------------------------------------------- */

/** The groups the model picker offers, this page's own and the install's.
 *
 * A model id is typed, not picked: this page is built knowing a handful, and on
 * a machine running its own server the ids that matter are exactly the ones it
 * could not have been built knowing. The supervisor remembers what it has been
 * asked to run and hands that list over on connect, so an id typed once is
 * offered from then on — in any tab, because it is the machine's list and not
 * this page's.
 */
function modelGroups() {
  const built = new Set(MODEL_GROUPS.flatMap((group) => group.ids));
  const used = workflow.recentModels.filter((id) => !built.has(id));
  return used.length ? [{ label: "Used before", ids: used }, ...MODEL_GROUPS] : MODEL_GROUPS;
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
    '<input class="prop-input mono" id="modelCustom" spellcheck="false" style="margin-top:6px" hidden ' +
    'value="' + esc(task.agent.model) + '" placeholder="a model id"></div>' +
    '<div class="prop-card"><div class="prop-card-label">' + icon("align-left") + " Max output tokens</div>" +
    '<input class="prop-input" id="maxTokensInput" type="number" min="1" step="256" ' +
    'value="' + esc(task.agent.maxTokens) + '"></div>' +
    '<div class="prop-card"><div class="prop-card-label">' + icon("brain") + " Thinking</div>" +
    '<select class="prop-input" id="thinkingSelect">' +
    '<option value="on"' + (task.agent.thinking ? " selected" : "") + ">on</option>" +
    '<option value="off"' + (task.agent.thinking ? "" : " selected") + ">off</option>" +
    "</select></div>" +
    '<div class="prop-card"><div class="prop-card-label">' + icon("history") + " Context</div>" +
    '<select class="prop-input" id="contextSelect">' +
    CONTEXT_MODES.map(
      (mode) =>
        '<option value="' + esc(mode.value) + '"' +
        (mode.value === task.agent.context ? " selected" : "") + ">" + esc(mode.label) + "</option>"
    ).join("") +
    "</select></div>" +
    "</div>" +

    '<div class="field"><div class="field-label">' + icon("message-chatbot") + " System prompt</div>" +
    '<textarea class="field-textarea" id="promptInput" style="min-height:110px" spellcheck="false" ' +
    'placeholder="What this task is for. It is the whole of the agent\'s system prompt, ' +
    'and a task cannot run without one.">' + esc(task.agent.prompt) + "</textarea></div>" +

    '<div class="field"><div class="field-label">' + icon("tool") + " Tools</div>" +
    '<div class="tool-list" id="toolList">' + toolTags +
    (task.agent.tools.length ? "" : '<span class="empty">every tool the runtime has</span>') +
    '<button class="add-dep-btn" id="addToolBtn" title="Hold this task to named tools">+</button></div></div>' +

    '<div class="field"><div class="field-label">' + icon("arrow-left") + " Depends on</div>" +
    '<div class="tool-list" id="depList">' + depTags +
    (task.deps.length ? "" : '<span class="empty">nothing — this is an entry point</span>') +
    '<button class="add-dep-btn" id="addDepBtn" title="Add a dependency">+</button></div></div>' +

    '<div class="sect-hdr">' + icon("arrow-bar-to-right") + " Inputs</div>" +
    "<div>" + ioRows(task.inputs, "No inputs — this task starts the graph") + "</div>" +

    '<div class="sect-hdr">' + icon("arrow-bar-right") + " Outputs</div>" +
    "<div>" + ioRows(task.outputs, "No outputs — nothing downstream reads this task") + "</div>";

  const customField = document.getElementById("modelCustom");
  document.getElementById("modelBtn").onclick = function (e) {
    e.stopPropagation();
    // The ids the install has run are the removable ones: they are there
    // because something ran them, and this page did not choose to offer them.
    const remembered = new Set(workflow.recentModels);
    const choices = [];
    for (const group of modelGroups()) {
      for (const id of group.ids) {
        choices.push({
          value: id,
          label: id,
          markup: '<span class="dropdown-group">' + esc(group.label) + "</span>",
          removable: remembered.has(id),
        });
      }
    }
    choices.push({ value: OTHER_MODEL, label: "Another id…" });
    openDropdown(
      this,
      choices,
      (id) => {
        if (id === OTHER_MODEL) {
          customField.hidden = false;
          customField.focus();
          customField.select();
          return;
        }
        task.agent.model = id;
        renderAgentTab(task);
      },
      (id) => forgetModel(id)
    );
  };
  customField.onchange = () => {
    const typed = customField.value.trim();
    if (typed) task.agent.model = typed;
    renderAgentTab(task);
  };

  const maxTokens = document.getElementById("maxTokensInput");
  maxTokens.onchange = () => {
    // Held to a whole number above zero here rather than only at the far end:
    // an empty box is not "the provider's default" for this setting, it is a
    // request the supervisor would refuse.
    const asked = parseInt(maxTokens.value, 10);
    task.agent.maxTokens = Number.isFinite(asked) && asked > 0 ? asked : DEFAULT_MAX_TOKENS;
    maxTokens.value = task.agent.maxTokens;
  };
  document.getElementById("thinkingSelect").onchange = (e) => {
    task.agent.thinking = e.target.value === "on";
  };
  document.getElementById("contextSelect").onchange = (e) => {
    task.agent.context = e.target.value;
  };
  document.getElementById("promptInput").oninput = (e) => {
    task.agent.prompt = e.target.value;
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
    markup +=
      `<svg class="ic" x="${p.x - 9}" y="${p.y - 22}" width="18" height="18" ` +
      `style="font-size:18px;color:${task.color}"><use href="#i-${task.icon}"/></svg>`;
    const label = task.name.length > 15 ? task.name.slice(0, 14) + "…" : task.name;
    markup +=
      `<text x="${p.x}" y="${p.y + 14}" text-anchor="middle" dominant-baseline="central" ` +
      `style="font-size:11px;font-weight:500;font-family:var(--font-sans);` +
      `fill:${here ? task.color : "var(--text-primary)"}">` + esc(label) + "</text>";
    if (task.status === "gate") {
      markup +=
        `<circle cx="${p.x + nodeW / 2 - 5}" cy="${p.y - nodeH / 2 + 5}" r="6.5" ` +
        'style="fill:var(--bg-warning);stroke:var(--text-warning);stroke-width:0.5"/>' +
        `<text x="${p.x + nodeW / 2 - 5}" y="${p.y - nodeH / 2 + 5}" text-anchor="middle" ` +
        'dominant-baseline="central" style="font-size:9px;font-weight:600;fill:var(--text-warning)">!</text>';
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
    'width:28px;height:28px;border-radius:6px;font-size:15px">' + icon(iconName) + "</span>" +
    '<span class="dt-title">' + esc(title) + "</span></div>"
  );
}

/** What the whole workflow runs with, as opposed to what one task is.
 *
 * Every row here is a real knob: the permission mode goes into the config a
 * session starts with, and the two below it are facts about the install this
 * page is a client of. Nothing is shown that does nothing.
 */
function renderSettingsPanel(panel) {
  panel.innerHTML =
    panelHeader("adjustments", "Workflow settings") +
    '<div class="dt-body"><div class="panel-card">' +
    '<div class="settings-row"><span class="settings-key">' + icon("file-text") + " Name</span>" +
    '<span class="settings-val"><input class="settings-input" id="wfName" spellcheck="false" value="' +
    esc(workflow.name) + '"></span></div>' +
    '<div class="settings-row"><span class="settings-key">' + icon("hand-stop") + " Permissions</span>" +
    '<span class="settings-val"><select class="settings-input" id="wfPermissions" style="max-width:280px">' +
    '<option value="ask">ask — approve each mutating tool call</option>' +
    '<option value="auto">auto — approve everything</option>' +
    '<option value="plan">plan — read-only, refuse mutations</option>' +
    "</select></span></div>" +
    '<div class="settings-row"><span class="settings-key">' + icon("eye-check") + " Theme</span>" +
    '<span class="settings-val"><select class="settings-input" id="wfTheme" style="max-width:280px">' +
    '<option value="system">System — follow this device</option>' +
    '<option value="light">Light</option>' +
    '<option value="dark">Dark</option>' +
    "</select></span></div>" +
    '<div class="settings-row"><span class="settings-key">' + icon("folder") + " Workspace</span>" +
    '<span class="settings-val mono" id="wfWorkspace">—</span></div>' +
    "</div></div>";

  document.getElementById("wfPermissions").value = workflow.permissions;
  // The chosen setting, not the theme showing: "system" is a standing
  // instruction rather than a colour, and a select that read back "dark"
  // would have quietly answered a different question from the one asked.
  document.getElementById("wfTheme").value = themeSetting();
  document.getElementById("wfTheme").onchange = (e) => {
    setTheme(e.target.value);
  };
  document.getElementById("wfName").oninput = (e) => {
    workflow.name = e.target.value;
  };
  document.getElementById("wfPermissions").onchange = (e) => {
    workflow.permissions = e.target.value;
    applyPermissions();      // in app.js: a live session takes it now
  };
  // The one fact only the supervisor holds: where this install keeps its files
  // — the graph, every node's spec and prompt, and the per-node workspaces
  // under it. Reported when this page attached, so it is here whether or not a
  // session has ever started.
  document.getElementById("wfWorkspace").textContent = installHome() || "not connected";
}

function renderVariablesPanel(panel) {
  const rows = workflow.variables.map(
    (v, i) =>
      '<div class="settings-row"><span class="settings-key mono" style="font-family:var(--font-mono)">' +
      esc(v.key) + "</span>" +
      '<span class="settings-val"><input class="settings-input" data-var="' + i + '" spellcheck="false" ' +
      'style="font-family:var(--font-mono);font-size:12px" value="' + esc(v.value) + '"></span></div>'
  ).join("");

  panel.innerHTML =
    panelHeader("variable", "Variables") +
    '<div class="dt-body">' +
    '<p class="panel-note">Values every task in this workflow can read. They are held in this page ' +
    "for now — nothing forwards them into a task's environment yet.</p>" +
    '<div class="panel-card">' + rows + "</div></div>";

  panel.querySelectorAll("[data-var]").forEach((input) => {
    input.oninput = () => {
      workflow.variables[Number(input.dataset.var)].value = input.value;
    };
  });
}

/** What this page has run, in this page's lifetime.
 *
 * A test session is the only kind of run there is so far, so that is what is
 * listed. Whole-graph runs go here too once `run_graph` is wired up.
 */
function renderHistoryPanel(panel) {
  const runs = testRuns();
  const rows = runs.length
    ? runs.map(
        (run) =>
          '<div class="run-row"><span class="run-id">' + esc(run.node) + "</span>" +
          '<span class="pill ' + (run.ok ? "ok" : "bad") + '">' + (run.ok ? "completed" : "failed") + "</span>" +
          '<span class="run-when">' + esc(run.model) + " · " + esc(run.when) + "</span></div>"
      ).join("")
    : '<div class="empty" style="padding:10px 0">Nothing has run yet.</div>';

  panel.innerHTML =
    panelHeader("history", "Run history") +
    '<div class="dt-body">' +
    '<p class="panel-note">Test sessions started from this page. A run is the supervisor\'s and outlives ' +
    "the page, so this list starts empty on a reload.</p>" +
    '<div class="panel-card">' + rows + "</div></div>";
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
