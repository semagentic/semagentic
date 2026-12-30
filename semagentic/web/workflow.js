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
 * the project's `workflow.yaml` is the supervisor's authored workflow document, and the one piece of it that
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

// How long a chat waits for its visitor's next message before it is frozen.
// `WorkflowSettings.idle_timeout_minutes`'s own default, repeated here because
// a new workflow has to show a number, with the range it accepts.
const DEFAULT_IDLE_TIMEOUT_MINUTES = 5;
const IDLE_TIMEOUT_MINUTES_RANGE = [1, 60];

// How long a frozen chat waits for its visitor before it is ended.
// `WorkflowSettings.suspended_timeout_minutes`'s own default and range, for the
// same reason.
const DEFAULT_SUSPENDED_TIMEOUT_MINUTES = 90;
const SUSPENDED_TIMEOUT_MINUTES_RANGE = [60, 300];

// How many frozen and ended conversations are kept, and the most that may be.
// `WorkflowSettings.max_saved_conversations`'s own default and ceiling, for the
// same reason.
const DEFAULT_MAX_SAVED_CONVERSATIONS = 64;
const MAX_SAVED_CONVERSATIONS_CEILING = 256;

// The channel root gives a run a schedule started. `conversations.SCHEDULE_CHANNEL`'s own value.
const SCHEDULE_CHANNEL = "schedule";

// How often a schedule comes due: `Schedule.repeat`'s values, and what each is
// called after "Every", for one and for more than one.
const SCHEDULE_REPEATS = [
  ["day", "day", "days"],
  ["weekday", "weekday", "weekday"],
  ["week", "week", "weeks"],
  ["month", "month", "months"],
  ["hour", "hour", "hours"],
  ["quarter-hour", "15 minutes", "15 minutes"],
];
// The repeats that come due at a time of day, and those that may skip: every
// second hour, day, week or month, and so on. `TIMED_REPEATS` and `COUNTED_REPEATS`.
const SCHEDULE_TIMED = ["day", "weekday", "week", "month"];
const SCHEDULE_COUNTED = ["hour", "day", "week", "month"];
const SCHEDULE_MAX_EVERY = 10;
// `WEEKDAYS` and `LAST_MONTH_DAY`: a weekly schedule's days, Monday first, and
// the last day a monthly one may come due on, which every month has.
const SCHEDULE_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const SCHEDULE_LAST_MONTH_DAY = 28;

// What a node saved without a model runs with. The same id `AgentConfig`
// compiles in, so such a node shows the model it runs. A new task starts on
// `workflow.newTaskModel` instead, and on this one before that has loaded.
const DEFAULT_MODEL = "gpt-5.6-luna";

// What one response may be, in tokens. `AgentConfig.max_tokens`'s own default,
// repeated here because a new task has to show a number and a blank box is not
// one — every provider is told this, so it is the admin's cap rather than the
// provider's.
const DEFAULT_MAX_TOKENS = 32768;

// How long a task waits for each piece of a model's reply, the first included,
// in seconds. `AgentConfig.stream_chunk_timeout_secs`'s own default, repeated
// here so the field can show what a task left unset waits.
const DEFAULT_RESPONSE_TIMEOUT_SECS = 120;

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
 * common case is a URL nobody has to type. It is kept for each engine apart,
 * because two engines on one machine are two servers on two ports: the last
 * address typed for that engine, or the engine's own default before any has
 * been. A bare id is kept with Ollama, which is where the runtime routes one.
 * It is in `localStorage` for the reason the theme is: it is what this person
 * usually runs, and two tabs on two machines may honestly disagree without the
 * supervisor arbitrating. The runtime uses the task's saved address or the
 * default for its model id.
 */
const LOCAL_URL_KEY = "semagentic.localBaseUrl.";
// Where each engine listens when it is started without options.
const DEFAULT_LOCAL_BASE_URLS = { vllm: "http://localhost:8000/v1", ollama: "http://localhost:11434" };
const BARE_ID_ENGINE = "ollama";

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

/** The address the boxes start at for a model served by `engine`. */
function localBaseUrl(engine) {
  const key = engine || BARE_ID_ENGINE;
  let stored = null;
  try {
    stored = window.localStorage.getItem(LOCAL_URL_KEY + key);
  } catch (e) {
    stored = null;
  }
  return (stored || "").trim() || DEFAULT_LOCAL_BASE_URLS[key] || "";
}

function setLocalBaseUrl(engine, url) {
  try {
    window.localStorage.setItem(LOCAL_URL_KEY + (engine || BARE_ID_ENGINE), String(url || "").trim());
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
 * These are `allowed_tools` in `AgentConfig`: a task may call exactly the tools
 * named here and nothing else, so naming none holds it to none. `Emit` is not in
 * this table and is not offered by the picker, because a task that can be spoken
 * to is a task that has to answer — but it is not special-cased in the runtime
 * either, so `toConfig` writes it into the saved list and what runs is what the
 * file says. Each colour is a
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
// Written into every saved `allowed_tools` by `toConfig`, and never shown in the
// picker. The runtime treats the list literally, so a task left out of this one
// would run, end its turn and deliver nothing.
const EMIT_TOOL = "Emit";
// The tool a task searches its indexed sources with: `DOCUMENT_SEARCH_TOOL` in
// `graph/spec.py`. Like `Emit` it is not in the picker. A task has it by
// having an index.
const DOCUMENT_SEARCH_TOOL = "DocumentSearch";
const CODE_TOOL = "CodeTool";
// The tool a task publishes files with: `PUBLISH_TOOL` in `graph/spec.py`.
// Granting it under Actions allowed is what makes a task publish.
const PUBLISH_TOOL = "PublishFiles";
// The channel memory works on, and the tools a task remembers its visitors with:
// `MEMORY_TOOLS` in `graph/spec.py`. They are not in the picker and are never
// saved in `allowed_tools`. Root gives them to the interactive task while
// memory is on.
const MEMORY_CHANNEL = "chat_server";
const DEFAULT_MEMORY_INSTRUCTIONS =
  "Remember the visitor's preferences, goals, and commitments that will help in future chats. " +
  "Keep their profile up to date. Save dates for time-sensitive details and remove them when they expire. " +
  "Never store passwords, payment details, or government ID numbers.";
// Saved workflows store the default as plain text, just like custom instructions.
const LEGACY_MEMORY_INSTRUCTIONS = DEFAULT_MEMORY_INSTRUCTIONS.replace("visitor's", "user's");
const MEMORY_TOOLS = {
  MemorySearch:        { label: "Search memory",       icon: "search",     bg: "#1d4a3c", fg: "#ddf4ea" },
  MemorySave:          { label: "Save to memory",      icon: "brain",      bg: "#1d4a3c", fg: "#ddf4ea" },
  MemoryForget:        { label: "Forget from memory",  icon: "trash",      bg: "#1d4a3c", fg: "#ddf4ea" },
  MemoryUpdateProfile: { label: "Update visitor profile", icon: "user-check", bg: "#1d4a3c", fg: "#ddf4ea" },
};
// The name root arms the compaction schedule under: `COMPACTION_SCHEDULE` in `root/scheduler.py`.
const COMPACTION_SCHEDULE = ":compaction";
// The kinds of workflow problem that are about a task's sources:
// `source_problems` in `supervisor/workspace.py`.
const SOURCE_PROBLEM_CODES = ["source_missing", "source_index_not_built"];

// The built-in tools, shown under Actions allowed. A key is the name the runtime
// knows the tool by and the one saved in `allowed_tools`; `label` is what the
// editor shows instead.
const TOOLS = {
  Bash:         { label: "Run shell commands",      icon: "terminal-2",   bg: "#3c3489", fg: "#eeedfe", about: "Allow arbitrary commands in the sandbox without further approval." },
  ReadFiles:    { label: "Read files",              icon: "file-search",  bg: "#633806", fg: "#faeeda", about: "Read a file in the workspace." },
  WriteFiles:   { label: "Write files",             icon: "file-pencil",  bg: "#6b1c0f", fg: "#fbe7e4", about: "Create a file, or replace one entirely." },
  Edit:         { label: "Change files",            icon: "file-pencil",  bg: "#754229", fg: "#f2dcd2", about: "Replace an exact piece of text in a file." },
  ListFiles:    { label: "List files in folder",    icon: "folder",       bg: "#57550a", fg: "#fbfae2", about: "List the contents of a folder." },
  Glob:         { label: "Find files",              icon: "file-search",  bg: "#735d21", fg: "#f9eccb", about: "Find files by name pattern." },
  Grep:         { label: "Search content in files", icon: "search",       bg: "#58692b", fg: "#eef3df", about: "Search the contents of files for a pattern." },
  TodoWrite:    { label: "Keep to-do list",         icon: "align-left",   bg: "#72243e", fg: "#fbeaf0", about: "Keep a checklist for work with several steps." },
  PublishFiles: { label: "Publish files",           icon: "file",         bg: "#6e1f6a", fg: "#f9e3f6", about: "Publish a file for other tasks in this workflow to read." },
  WebSearch:    { label: "Search web",              icon: "world-search", bg: "#0c447c", fg: "#e6f1fb", about: "Search the web for current information." },
  WebFetch:     { label: "Fetch web page content",  icon: "file-text",    bg: "#246b7b", fg: "#d8f0f5", about: "Fetch a web page and return its text." },
};

/** What the editor calls built-in tool `name`. */
function toolLabel(name) {
  return (TOOLS[name] || {}).label || name;
}

// What a new task is given to look like. Cycled rather than chosen, so two
// tasks made in a row are told apart at a glance without anyone picking.
// The longest tooltip a tool in the picker is given, so each one is a single line.
const TOOL_TIP_MAX_CHARS = 80;

/** A description as one plain line: its first sentence, with no markup, cut to length.
 *
 * For an MCP tool, whose description is whatever its server wrote: several
 * paragraphs, a list, or text marked up for a model to read.
 */
function oneLine(text) {
  const plain = String(text || "")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/[`*#>]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  const sentence = plain.match(/^.*?[.!?](?=\s|$)/);
  const line = sentence ? sentence[0] : plain;
  return line.length > TOOL_TIP_MAX_CHARS ? line.slice(0, TOOL_TIP_MAX_CHARS - 1).trimEnd() + "…" : line;
}

/** The tooltip for one built-in tool in the picker: one line saying what it does. */
function toolDescription(name) {
  return (TOOLS[name] || {}).about || "";
}

/** How every MCP server's tag is drawn, and the icon that stands for MCP wherever it appears.
 *
 * One look for all of them, where the built-in tools have one each: the tag
 * already names the server, and what it has to say at a glance is that these
 * tools are not built in. The hue is one no built-in tool uses.
 */
const MCP_ICON = "box";
const MCP_TOOL = { icon: MCP_ICON, bg: "#1f5e36", fg: "#e1f3e6" };

/** One tool's colours, the way round this theme wants them.
 *
 * A tag is a hue's deep end against its pale end either way; which is the
 * background is the whole difference between the themes. Reversed here rather
 * than by keeping two tables, because two tables is two things to keep in step
 * and a tool that gained a colour in one would lose it in the other.
 */
function toolSwatch(name) {
  const tool = isMcpTool(name) ? MCP_TOOL : TOOLS[name] || MEMORY_TOOLS[name];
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
  // Blank until someone names it. Saved blank rather than as the placeholder,
  // so "Untitled workflow" is only ever what the page shows.
  name: "",
  // A channel key from CHANNELS.
  input: MEMORY_CHANNEL,
  // When tasks start on their own, as `{name, task, repeat, every, on, at,
  // starting, timezone, message, enabled}`, every field kept whichever its
  // repeat uses. Each is saved under its task's spec by `scheduleForFile`.
  schedules: [],
  // The hosts this workflow's tasks may reach through the managed egress
  // proxy, on top of the ones semagentic always allows. It is written into the
  // graph file, so a workflow carries its own reach with it.
  egressAllowlist: [],
  tasks: [],
  // How many nodes a run may have going at once. The graph file's, carried
  // through a load and a save rather than authored here yet — dropping it
  // would answer a question this page never asked.
  maxParallel: 4,
  // How many whole minutes a chat waits for its visitor's next
  // message before it is frozen. The visitor's next message carries it on from there.
  idleTimeoutMinutes: DEFAULT_IDLE_TIMEOUT_MINUTES,
  // How many whole minutes a frozen chat waits for its visitor before it is
  // ended. The visitor's next message then starts a new conversation.
  suspendedTimeoutMinutes: DEFAULT_SUSPENDED_TIMEOUT_MINUTES,
  // How many frozen and ended conversations are kept. Past this, the least
  // recently active one is deleted.
  maxSavedConversations: DEFAULT_MAX_SAVED_CONVERSATIONS,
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
  // The model a new task starts on, as the supervisor picked it from the
  // curated list. Empty until a connection answers. See `addTask`.
  newTaskModel: "",
  // What a voice model's name starts with. See `isVoiceModel`.
  voiceModelPrefixes: [],
  // What the server of each model served on this machine says about it, by
  // model id, in the shape of a known model's capabilities. `key` is the
  // address and output tokens it was asked with, since the history budget
  // depends on both. See `ensureLocalModelInfo`.
  localModels: {},
  // The local engine names a model id may be prefixed with, as the supervisor
  // routes them. What a machine serves cannot be listed, so this is the part
  // of a local id that can be offered.
  engines: [],
};

/** What the page is showing: a task, or one of the workflow-level panels. */
const view = {
  panel: "task",     // "task" | "jobs" | "run" | "settings" | "allowlist" | "system" | "channels" | "channel" | "users" | "mcp" | "mcpServer"
  channel: null,     // which channel's settings, when panel is "channel"
  mcpServer: null,   // which MCP server's page, when panel is "mcpServer"
  taskId: null,      // which task, when panel is "task"
  jobId: null,       // which job's chat, when panel is "run"
  tab: "agent",      // "agent" | "graph" | "sources" | "code" | "memory" | "schedules" | "test"
  graphZoom: 1,      // how far the graph tab is zoomed in, 1 being life size
  // Whether the run view is showing only the conversation. A view setting, not
  // a workflow one: it changes what is on screen and nothing about the run.
  cleanChat: false,
};

// What the graph may be zoomed to, and by how much a press or a wheel notch
// moves it. Multiplicative, so a step out undoes a step in exactly.
const ZOOM_MIN = 0.25;
const ZOOM_MAX = 4;
const ZOOM_STEP = 1.15;

let nextTaskNumber = 1;

/** The icon and colour a node is drawn with, from the name that is its identity.
 *
 * Derived rather than stored. A look is not something the admin authors and not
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
 * name is its identity — it names the task's entry in the workflow document and
 * its mount folder — so `renameTask` moves both when the display name changes.
 */
function slugify(text, fallback) {
  const slug = String(text)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 64);
  return /^[a-z0-9]/.test(slug) ? slug : fallback;
}

/** A connection name from what was typed: what `graph.spec.valid_port_name` allows.
 *
 * Letters are lowercased and lose their accents, and every run of anything
 * that is not a letter, digit, `-` or `_` becomes one `-`, so "Plan Budget"
 * becomes `plan-budget` and "Hôtel" becomes `hotel`.
 * While the box is still being typed in, a trailing `-` is kept, because the
 * next word has not been typed yet; `typing` false drops it.
 */
function portName(text, typing) {
  let name = String(text)
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/-{2,}/g, "-")
    .replace(/^[^a-z0-9]+/, "");
  if (!typing) name = name.replace(/[-_]+$/, "");
  return name.slice(0, 64);
}

const pendingTaskRenames = new Set();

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
      model: workflow.newTaskModel || DEFAULT_MODEL,
      // Empty until the model is one served here. See `syncBaseUrl`.
      baseUrl: "",
      maxTokens: DEFAULT_MAX_TOKENS,
      // Characters of history kept before compaction. `null` follows the
      // model: see `historyChars`.
      historyChars: null,
      // Seconds to wait for each piece of the model's reply. `null` is the
      // runtime's default, `DEFAULT_RESPONSE_TIMEOUT_SECS`.
      responseTimeout: null,
      thinking: true,
      thinkingBudget: undefined,
      // A named depth, for a model that lists levels. Unset is its default.
      thinkingLevel: undefined,
      context: DEFAULT_CONTEXT,
      prompt: "",
      tools: [],
      // Whether this task is the workflow's way in and out. The first task in
      // an empty workflow is, because a workflow without one has no interface
      // at all and would be reported as broken the moment it was made; every
      // task after it is a worker until somebody says otherwise.
      canInteract: !workflow.tasks.some((other) => other.authored && other.agent.canInteract),
      // The task's `voice` block, kept whole: how it talks when on a voice model.
      voice: null,
      usesFilesFrom: [],
      listensTo: [],
      sources: [],
      code: null,
      memoryInstructions: "",
    },
    deps: [],
    // Whether anything on disk answers to this node's name yet. Until it does,
    // a rename is this page's alone; after, it is the supervisor that moves the
    // workflow entry and the mount folder named for it.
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
  // rename is where the admin is looking rather than a field to go and find.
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

/** Rename a task, and the node it stands for with it.
 *
 * A node's name is its identity — it names the task's entry in the workflow
 * document, both ends of every edge into and out of it, and the mount folder
 * holding whatever it kept between runs. So the display name and the node name
 * move together, and a task already on disk is renamed by the supervisor, which
 * is the only side that can move the folder.
 *
 * The supervisor goes first, and this page changes nothing until it has
 * answered. A rename it refuses — a name already taken, a mount folder standing
 * where this one is going — would otherwise leave the page holding edges that
 * name a task no longer in it, and the next autosave would write that graph out.
 */
async function renameTask(task, displayName) {
  const next = displayName.trim();
  if (!taskNameIsUnique(task, next)) return false;

  const from = task.node;
  const to = uniqueNodeName(slugify(next, from), from);
  if (to !== from && task.saved && task.authored && session.conn) {
    await session.conn.request("rename_node", { from, to });
  }

  task.name = next;
  if (to === from) return true;

  task.node = to;
  Object.assign(task, lookOf(to));
  // Only the end that names the task moves. An edge's label is the admin's
  // word for what travels on it, not a copy of either task's name — renaming a
  // task that a label happens to match would rename somebody else's port.
  for (const other of workflow.tasks) {
    for (const dep of other.deps) {
      if (dep.node === from) dep.node = to;
    }
    other.agent.usesFilesFrom = other.agent.usesFilesFrom.map((name) => (name === from ? to : name));
    other.agent.listensTo = other.agent.listensTo.map((ref) => {
      const [source, event] = splitEventRef(ref);
      return source === from ? eventRef(to, event) : ref;
    });
  }
  for (const schedule of workflow.schedules) {
    if (schedule.task === from) schedule.task = to;
  }
  if (view.taskId === from) view.taskId = to;

  return true;
}

/** The tasks joined to `node` by connections, followed either way. `GraphSpec._connected`'s rule. */
function connectedTasks(node) {
  const seen = new Set();
  const frontier = [node];
  while (frontier.length) {
    const current = frontier.pop();
    if (seen.has(current) || !taskByNode(current)) continue;
    seen.add(current);
    for (const task of workflow.tasks) {
      for (const dep of task.deps) {
        if (task.node === current) frontier.push(dep.node);
        if (dep.node === current) frontier.push(task.node);
      }
    }
  }
  return seen;
}

/** The tasks in some scheduled task's chain. `GraphSpec.background_tasks`. */
function backgroundTasks() {
  const found = new Set();
  for (const schedule of workflow.schedules) {
    for (const node of connectedTasks(schedule.task)) found.add(node);
  }
  return found;
}

/** The file tools a task needs to publish, granted when Publish files is added.
 *
 * `WriteFiles` to make a file to publish, `ReadFiles` and `ListFiles` because the publishing
 * folder starts holding the last version, and nothing else names the files in it.
 */
const PUBLISH_TOOLS = ["ReadFiles", "WriteFiles", "ListFiles"];

/** The file tools a task needs to read another's published files, granted when it starts using them.
 *
 * `ListFiles` because nothing else tells the reader what the files are called.
 */
const READ_TOOLS = ["ReadFiles", "ListFiles"];

/** Add each of `names` to `task`'s tools that it does not have yet. */
function grantTools(task, names) {
  task.agent.tools = [...task.agent.tools, ...names.filter((name) => !task.agent.tools.includes(name))];
}

/** Have `task` use the files `node` publishes, and grant the tools that reading them takes. */
function useFilesFrom(task, node) {
  if (!task.agent.usesFilesFrom.includes(node)) task.agent.usesFilesFrom = [...task.agent.usesFilesFrom, node];
  grantTools(task, READ_TOOLS);
}

/** Whether `task` publishes files: it may call Publish files. `NodeSpec.publishes`. */
function publishes(task) {
  return task.agent.tools.includes(PUBLISH_TOOL);
}

/** The events there are, each with what Listens to calls it. Every task raises each. `graph.events.EVENTS`. */
const EVENTS = {
  finish_turn: { label: "finish turn" },
};

/** One task's event as a task that listens names it, `<task>:<event>`. */
function eventRef(node, event) {
  return node + ":" + event;
}

/** A `<task>:<event>` split into the task and the event. */
function splitEventRef(ref) {
  const at = ref.indexOf(":");
  return at < 0 ? [ref, ""] : [ref.slice(0, at), ref.slice(at + 1)];
}

/** The events `task` raises: every event there is. */
function raisedEvents(task) {
  return Object.keys(EVENTS);
}

/** The tasks whose published files `task` may use: every publisher but itself and those in its own scheduled group. */
function fileChoices(task) {
  const ownChain = backgroundTasks().has(task.node) ? connectedTasks(task.node) : new Set([task.node]);
  return workflow.tasks.filter((other) => publishes(other) && !ownChain.has(other.node));
}

/** The Uses files from field: a tag per task whose published files `task` reads, and `+` to add one.
 *
 * Drawn like Depends on and Actions allowed. Empty when there is nothing to choose
 * and nothing chosen. A name kept from the file that no longer publishes is
 * still drawn, dimmed, so the admin can see it and remove it.
 */
function filesField(task) {
  const offered = fileChoices(task);
  const used = task.agent.usesFilesFrom;
  if (!offered.length && !used.length) return "";
  const tags = used.map((name) => {
    const ok = offered.some((other) => other.node === name);
    return '<span class="tool-tag tag-dep' + (ok ? "" : " tool-unapproved") + '" data-removable ' +
      'data-files="' + esc(name) + '" title="' + (ok ? "Click to remove" : "Publishes nothing. Click to remove") +
      '">' + esc((taskByNode(name) || { name }).name) + "</span>";
  }).join("");
  const more = offered.some((other) => !used.includes(other.node));
  return '<div class="field"><div class="field-label">' + icon("folder") + " Uses files published from</div>" +
    '<div class="tool-list" id="filesList">' + tags +
    (used.length ? "" : '<span class="empty">none — no external files needed</span>') +
    (more ? '<button class="add-dep-btn" id="addFilesBtn" title="Read the files another task publishes">+</button>' : "") +
    "</div></div>";
}

/** The events `task` may listen to: every one another task raises, but none from its own scheduled group. */
function eventChoices(task) {
  const ownChain = backgroundTasks().has(task.node) ? connectedTasks(task.node) : new Set([task.node]);
  return workflow.tasks
    .filter((other) => !ownChain.has(other.node))
    .flatMap((other) => raisedEvents(other).map((event) => ({ task: other, event, ref: eventRef(other.node, event) })));
}

/** A `<task>:<event>` as Listens to shows it: the task's name, and the event's label. */
function eventLabel(ref) {
  const [node, event] = splitEventRef(ref);
  return (taskByNode(node) || { name: node }).name + ": " + (EVENTS[event]?.label || event);
}

/** The Listens to field: a tag per event `task` listens to, and `+` to add one.
 *
 * Drawn like Depends on and Actions allowed. Empty when there is nothing to choose
 * and nothing chosen. An event kept from the file that is no longer raised is
 * still drawn, dimmed, so the admin can see it and remove it.
 */
function listensField(task) {
  const offered = eventChoices(task);
  const listened = task.agent.listensTo;
  if (!offered.length && !listened.length) return "";
  const tags = listened.map((ref) => {
    const raised = offered.some((choice) => choice.ref === ref);
    return '<span class="tool-tag tag-dep' + (raised ? "" : " tool-unapproved") + '" data-removable ' +
      'data-listen="' + esc(ref) + '" title="' + (raised ? "Click to remove" : "Not raised. Click to remove") +
      '">' + esc(eventLabel(ref)) + "</span>";
  }).join("");
  const more = offered.some((choice) => !listened.includes(choice.ref));
  return '<div class="field"><div class="field-label">' + icon("bolt") + " Listens to</div>" +
    '<div class="tool-list" id="listensList">' + tags +
    (listened.length ? "" : '<span class="empty">none</span>') +
    (more ? '<button class="add-dep-btn" id="addListenBtn" title="Listen to an event another task raises">+</button>' : "") +
    "</div></div>";
}

/** Whether `task` has a schedule, enabled or not. A task that has one is never interactive. */
function isScheduled(task) {
  return workflow.schedules.some((schedule) => schedule.task === task.node);
}

function taskByNode(node) {
  return workflow.tasks.find((t) => t.node === node) || null;
}

function currentTask() {
  return view.panel === "task" ? taskByNode(view.taskId) : null;
}

function removeTask(node) {
  workflow.tasks = workflow.tasks.filter((t) => t.node !== node);
  if (!workflow.tasks.length) nextTaskNumber = 1;
  // Its schedules were saved under it, and nothing else publishes what it did.
  workflow.schedules = workflow.schedules.filter((schedule) => schedule.task !== node);
  for (const task of workflow.tasks) {
    task.agent.usesFilesFrom = task.agent.usesFilesFrom.filter((name) => name !== node);
    task.agent.listensTo = task.agent.listensTo.filter((ref) => splitEventRef(ref)[0] !== node);
  }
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

/* -- dependencies, which are the ports ----------------------------------- */

// The two communication ports an interactive task has by being one. They are
// where the workflow meets whatever is outside it, and the names are
// channel-neutral on purpose: a prompt typed here and a chat message arrive on
// the same port. The supervisor adds them from the same flag; they are here so
// the editor can draw them.
const COMM_IN = "input";
const COMM_OUT = "output";

/** The input ports of `task`: one per distinct label arriving at it.
 *
 * Derived on every read rather than stored. A port is the label of the edges
 * that carry it, so keeping a second copy on the task would be a copy to keep
 * in step with the wiring it was already written in.
 */
function inputsOf(task) {
  const ports = [];
  const seen = new Set();
  for (const dep of task.deps) {
    if (seen.has(dep.label)) continue;
    seen.add(dep.label);
    ports.push({ name: dep.label, desc: "from " + (taskByNode(dep.node) || {}).name });
  }
  for (const port of openInputsOf(task)) {
    if (seen.has(port.name)) continue;
    seen.add(port.name);
    ports.push(port);
  }
  return ports;
}

/** The output ports of `task`: one per distinct label leaving it. */
function outputsOf(task) {
  const ports = [];
  const seen = new Set();
  for (const other of workflow.tasks) {
    for (const dep of other.deps) {
      if (dep.node !== task.node || seen.has(dep.label)) continue;
      seen.add(dep.label);
      ports.push({ name: dep.label, desc: "to " + other.name });
    }
  }
  for (const port of openOutputsOf(task)) {
    if (seen.has(port.name)) continue;
    seen.add(port.name);
    ports.push(port);
  }
  return ports;
}

/** The open ports of `task`, which only an interactive task has.
 *
 * **A workflow's interface is its interactive tasks and nothing else.** Every
 * other port is an edge, so it has a supplier inside the workflow and a consumer
 * inside it. That is what makes "what reaches the outside" a question with one
 * answer rather than a rule about which dangling port counts, and it is why
 * there is nothing to declare here: a task opens onto the outside because
 * somebody said it may be spoken to.
 */
function openInputsOf(task) {
  return task.agent.canInteract
    ? [{ name: COMM_IN, desc: "what arrives from outside this workflow" }]
    : [];
}

function openOutputsOf(task) {
  return task.agent.canInteract
    ? [{ name: COMM_OUT, desc: "what leaves this workflow" }]
    : [];
}

// The dependency being named, if one is. A dependency is two answers — which
// task, then what the connection is called — and this holds the first while the
// admin gives the second. Named here rather than on the task because it is not
// part of the workflow until both are in.
let pendingDep = null;

/** The port a typed message reaches a non-interactive task on.
 *
 * Its first input, which is the one its upstream feeds. A task with none has no
 * way to be given anything, which is what the test panel says rather than
 * offering a box that goes nowhere.
 */
function firstInputPort(task) {
  const ports = inputsOf(task);
  return ports.length ? ports[0].name : "";
}

/** A label for a new edge from `node` into `task`, unused at that end.
 *
 * The destination's name, `task.node`, with a number after it when `task`
 * already has an input by that name. Unused at that end, because a label `task`
 * already has would join the new edge to that port rather than give it its own.
 * It is only a default — the admin renames it in the picker, and the wiring
 * does not care which they choose, only that two edges meaning one port end up
 * spelled the same.
 */
function defaultEdgeLabel(task, node) {
  const taken = new Set(inputsOf(task).map((p) => p.name));
  const base = task.node;
  if (!taken.has(base)) return base;
  for (let n = 2; ; n += 1) {
    if (!taken.has(base + "-" + n)) return base + "-" + n;
  }
}

/** Make `task` depend on `node` under `label`, which is the port at both ends.
 *
 * Two dependencies given the same label are one port, and that is the whole of
 * how the admin says so: a join is two labels arriving, a shared queue is one
 * label arriving twice, and a fan-out is one label leaving twice.
 */
function addDep(task, node, label) {
  if (task.node === node) return;
  const up = taskByNode(node);
  if (!up) return;
  const name = portName(label || "", false) || defaultEdgeLabel(task, node);
  if (task.deps.some((d) => d.node === node && d.label === name)) return;
  task.deps.push({ node: node, label: name });
}

/** Drop a dependency. The port goes with it, if it was the last edge wearing it.
 *
 * Nothing has to be taken away by hand: the ports are read off the wiring, so
 * removing the wiring removes them.
 */
function removeDep(task, node, label) {
  task.deps = task.deps.filter(
    (d) => !(d.node === node && (label === undefined || d.label === label))
  );
}

function selectTask(node, tab = "agent") {
  // A dependency half-named on one task is not one the next task is adding.
  pendingDep = null;
  view.panel = "task";
  view.taskId = node;
  view.tab = tab;
  render();
}

function selectPanel(panel) {
  view.panel = panel;
  if (panel === "users") loadMemoryUsers(true);
  render();
  if (panel === "settings" || panel === "channels" || panel === "channel") reloadChannelSettings();
  if (panel === "mcp" || panel === "mcpServer") loadMcpServers();
}

function selectChannel(channel) {
  view.channel = channel;
  selectPanel("channel");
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
  // Only a budget the admin chose. Left out, the supervisor sizes it from the
  // model's context window, so the default keeps following the model.
  if (task.agent.historyChars > 0) config.max_history_chars = task.agent.historyChars;
  // Only a timeout the admin chose. Left out, the runtime waits its default.
  if (task.agent.responseTimeout > 0) config.stream_chunk_timeout_secs = task.agent.responseTimeout;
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
  // A level is how deeply to think, so it is saved only while thinking is on.
  if (task.agent.thinking && task.agent.thinkingLevel) config.thinking_level = task.agent.thinkingLevel;
  // Always write the list. An empty picker still lets the task answer with Emit.
  config.allowed_tools = [
    EMIT_TOOL, ...(task.agent.sources.some((source) => source.indexed) ? [DOCUMENT_SEARCH_TOOL] : []),
    ...(task.agent.code?.entrypoint ? [CODE_TOOL] : []),
    ...task.agent.tools,
  ];
  // Keep file-authored exclusions, including individual registered functions.
  const excluded = (task.agent.disallowedTools || []).filter(name => !task.agent.tools.includes(name));
  if (excluded.length) config.disallowed_tools = excluded;

  return {
    kind: "agent",
    description: task.name,
    config: config,
    can_interact: task.agent.canInteract === true,
    schedules: workflow.schedules
      .filter((schedule) => schedule.task === task.node)
      .map(scheduleForFile),
    uses_files_from: task.agent.usesFilesFrom.slice(),
    listens_to: task.agent.listensTo.slice(),
    ...(task.agent.sources.length ? { sources: task.agent.sources.map(sourceForFile) } : {}),
    ...(task.agent.code ? { code: task.agent.code } : {}),
    ...(task.agent.voice ? { voice: task.agent.voice } : {}),
    ...(task.agent.memoryInstructions?.trim() ? { memory_instructions: task.agent.memoryInstructions } : {}),
  };
}

/** One source as the task's file holds it: `SourceSpec.to_dict`. */
function sourceForFile(source) {
  return {
    name: source.name,
    ...(source.indexed ? { index: source.embedding ? { embedding: source.embedding } : {} } : {}),
  };
}

/** The problems root found with the sources `task` needs: files that are not there, an index not built. */
function sourceProblems(task) {
  return graphProblems.filter((problem) => problem && SOURCE_PROBLEM_CODES.includes(problem.code) &&
    problem.params && problem.params.task === task.node);
}

/** What a task's sources are marked with, or null for nothing to mark.
 *
 * A missing folder gets a steady mark. An unbuilt or building index pulses.
 */
function sourcesMark(task) {
  const building = buildingIndex(task);
  if (building) return { pulse: true, title: "Building an index" };
  const problems = sourceProblems(task);
  const missing = new Set(problems.filter((problem) => problem.code === "source_missing").map((problem) => problem.params.source));
  const unbuilt = typeof unbuiltSourceIndexes === "function" ? unbuiltSourceIndexes(task) : [];
  const waiting = new Set([...unbuilt, ...problems.filter((problem) => problem.code === "source_index_not_built")
    .map((problem) => problem.params.source)].filter((source) => !missing.has(source)));
  if (waiting.size) return { pulse: true, title: waiting.size === 1 ? "1 source needs an index" : waiting.size + " sources need an index" };
  if (missing.size) return { pulse: false, title: missing.size === 1 ? "1 source needs files" : missing.size + " sources need files" };
  return null;
}

/** The mark on a task's sidebar row, or "". The Documents tab colours its own icon instead. */
function sourcesFlag(task) {
  const mark = sourcesMark(task);
  if (!mark) return "";
  return '<span class="sb-flag' + (mark.pulse ? " pulsing" : "") + '" data-task-tab="sources" title="' +
    mark.title + '">' + icon(mark.pulse ? "database" : "file-text") + "</span>";
}

/** The workflow owns the task's role. Only the project's Chat server can grant memory. */
function interactionMode(task) {
  if (!task.authored || !task.agent.canInteract) return "no";
  const memory = workflow.input === MEMORY_CHANNEL && channelInfo(MEMORY_CHANNEL).settings?.memory;
  return memory?.enabled === true ? "memory" : "yes";
}

function memoryOn(task) {
  return interactionMode(task) === "memory";
}

/** The mark on the Memory tab of an interactive task with no instructions while memory is on, or null. */
function memoryMark(task) {
  if (!memoryOn(task) || task.agent.memoryInstructions?.trim()) return null;
  return { pulse: true, title: "Enter memory instructions" };
}

/** The mark on a task's sidebar row for its Memory tab, or "". */
function memoryFlag(task) {
  const mark = memoryMark(task);
  if (!mark) return "";
  return '<span class="sb-flag pulsing" data-task-tab="memory" title="' + mark.title + '">' + icon("brain") + "</span>";
}

/** Whether `model` is a voice model. A task on one works only during a call. */
function isVoiceModel(model) {
  return workflow.voiceModelPrefixes.some((prefix) => String(model || "").startsWith(prefix));
}

/** The mark beside a voice model's name, wherever the name is shown. */
function voiceModelMark(model) {
  return isVoiceModel(model) ? '<span class="model-voice" title="Voice model">' + icon("microphone") + "</span>" : "";
}

const COST_BAND_NAMES = ["cheap", "moderate", "expensive"];

/** A price with at least two decimals, and more only where it has them: 0.30, 1.00, 0.006. */
function priceText(price) {
  const cents = price.toFixed(2);
  return Number(cents) === price ? cents : String(price);
}

/** $, $$ or $$$ for a listed model. A mark means the same for every provider. */
function modelCostMark(model) {
  return costMark(knownModel(model));
}

/** $, $$ or $$$ for a model's entry in the project's list, a task's model or an embedding model.
 *
 * Its tooltip gives the price: cached input for a model a task runs on, input
 * for an embedding model. A model billed some other way says how in its note.
 */
function costMark(known) {
  const band = known?.cost_band;
  if (!band) return "";
  const title = known.cached_input_price
    ? "$" + priceText(known.cached_input_price) + " per million cached input tokens"
    : known.input_price
      ? "$" + priceText(known.input_price) + " per million input tokens"
      : known.cost_note || "Cost: " + COST_BAND_NAMES[band - 1];
  return '<span class="model-cost" title="' + esc(title) + '">' + icon("currency-dollar").repeat(band) + "</span>";
}

/** A task on a voice model is interactive. A schedule rules that out, so a scheduled
 * one is left for the workflow's problems to report. */
function holdVoiceInteractive(task) {
  if (isVoiceModel(task.agent.model) && !isScheduled(task)) task.agent.canInteract = true;
}

/** Remove `task`'s schedules if it is on a voice model, which works only during a call. */
function dropVoiceSchedules(task) {
  if (!isVoiceModel(task.agent.model)) return;
  workflow.schedules = workflow.schedules.filter((schedule) => schedule.task !== task.node);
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
      edges.push({ name: dep.label, from: dep.node, to: task.node });
    }
  }
  return {
    nodes: authored.map((task) => ({
      name: task.node,
      spec: nodeSpec(task),
      prompt: task.agent.prompt,
    })),
    edges: edges,
    name: workflow.name.trim(),
    max_parallel: workflow.maxParallel,
    input: workflow.input,
    idle_timeout_minutes: workflow.idleTimeoutMinutes,
    suspended_timeout_minutes: workflow.suspendedTimeoutMinutes,
    max_saved_conversations: workflow.maxSavedConversations,
    egress_allowlist: workflow.egressAllowlist.filter((host) => host.trim()),
  };
}

/** One authored node as a task this page can draw and edit. */
function taskFromNode(node, defaults = {}) {
  const spec = node.spec || {};
  const config = spec.config || {};
  // Match Session._cfg_for when a task inherits or omits its tool list.
  const allowed = config.allowed_tools ?? defaults.allowed_tools ??
    ["ReadFiles", "ListFiles", "Glob", "Grep", "TodoWrite", "WebSearch", "WebFetch"];
  const excluded = config.disallowed_tools ?? defaults.disallowed_tools ?? [];
  return {
    node: node.name,
    name: spec.description || node.name,
    ...lookOf(node.name),
    status: "ready",
    agent: {
      model: config.model || defaults.model || DEFAULT_MODEL,
      // Taken as written rather than filled in from this page's default: a
      // node authored against one port must not be moved to another by being
      // opened in a tab that usually runs a different one.
      baseUrl: (config.base_url ?? defaults.base_url) || "",
      maxTokens: config.max_tokens || DEFAULT_MAX_TOKENS,
      historyChars: config.max_history_chars > 0 ? config.max_history_chars : null,
      responseTimeout: config.stream_chunk_timeout_secs > 0 ? config.stream_chunk_timeout_secs : null,
      // Off is only ever an explicit zero. Absent means the model's own
      // default, which is thinking — so a node written before anyone thought
      // about this thinks, as it did then.
      thinking: config.thinking_budget !== 0,
      // Held so it can be written back. A budget is not authored here, and a
      // node that has one must not lose it to a switch being flipped twice.
      thinkingBudget: config.thinking_budget,
      thinkingLevel: config.thinking_level || undefined,
      context: contextMode(config.context_management),
      prompt: node.prompt || "",
      // An MCP tool's name is kept whether or not its server is approved
      // here: the grant is the admin's, and dropping the name on load would
      // delete it from the file on the next save.
      tools: allowed.filter(name => (name in TOOLS || isMcpTool(name)) && !excluded.includes(name)),
      disallowedTools: excluded,
      // Whether a counterpart may be bound to this task.
      canInteract: spec.can_interact === true,
      // The task's `voice` block, kept whole: how it talks when on a voice model.
      voice: spec.voice || null,
      // The tasks whose published files this task reads.
      usesFilesFrom: (spec.uses_files_from || []).slice(),
      // The events of other tasks this task listens to, each `<task>:<event>`.
      listensTo: (spec.listens_to || []).slice(),
      // The source folders the task needs, and for each whether it is indexed and with which embedding model.
      sources: (spec.sources || []).map((source) => ({
        name: source.name, indexed: Boolean(source.index), embedding: (source.index && source.index.embedding) || "",
      })),
      code: spec.code || null,
      memoryInstructions: spec.memory_instructions || "",
    },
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
  workflow.tasks = (graph.nodes || []).map((node) => taskFromNode(node, graph.defaults));
  workflow.name = graph.name || "";
  workflow.maxParallel = graph.max_parallel || workflow.maxParallel;
  workflow.input = graph.input || MEMORY_CHANNEL;
  workflow.idleTimeoutMinutes = graph.idle_timeout_minutes || workflow.idleTimeoutMinutes;
  workflow.suspendedTimeoutMinutes = graph.suspended_timeout_minutes || workflow.suspendedTimeoutMinutes;
  workflow.maxSavedConversations = graph.max_saved_conversations || workflow.maxSavedConversations;
  workflow.egressAllowlist = (graph.egress_allowlist || []).slice();
  workflow.schedules = (graph.nodes || []).flatMap((node) =>
    ((node.spec || {}).schedules || []).map((schedule) => ({
      enabled: true, every: 1, on: null, at: "", starting: "", ...schedule, task: node.name,
    }))
  );
  // A file edited by hand may have a scheduled task that is interactive. The
  // Agent tab holds a scheduled task non-interactive, so this one is brought into line.
  for (const task of workflow.tasks) {
    if (isScheduled(task)) task.agent.canInteract = false;
  }
  for (const edge of graph.edges || []) {
    const task = taskByNode(edge.to);
    if (!task || !taskByNode(edge.from)) continue;
    if (task.deps.some((d) => d.node === edge.from && d.label === edge.name)) continue;
    task.deps.push({ node: edge.from, label: edge.name });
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
 * as neither would show the admin a mode their node is not in.
 */
function contextMode(value) {
  const text = String(value || "").trim().toLowerCase();
  if (text === "auto") return "compaction";
  if (text === "off") return "default";
  return CONTEXT_MODES.some((mode) => mode.value === text) ? text : DEFAULT_CONTEXT;
}

/* -- drawing helpers ----------------------------------------------------- */

/** Text on its way into a block of markup.
 *
 * Panels here are built as HTML strings, and a task's name, prompt and model
 * id are all typed by the admin. Escaping at every interpolation is what keeps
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
  // The portal is in the page shell rather than in any panel, so a panel that
  // has been redrawn still finds it. Guarded because `openDropdown` calls this
  // first: without the guard a missing portal throws there, and a button whose
  // handler threw is one that did nothing for no stated reason.
  const portal = document.getElementById("dropdownPortal");
  if (portal) portal.innerHTML = "";
}

// Open above the button if there is too little room below to browse the menu.
const MENU_MIN_HEIGHT = 160;

/** A menu beside `anchor`, one row per choice.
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
 *
 * A choice with `checked`, a function answering whether it is ticked, is a box
 * to tick rather than a thing to pick. Choosing it leaves the menu open and
 * redraws every tick, so several can be set in one visit and one row can
 * change what another shows.
 *
 * `wide` gives the menu a larger least width, for one whose rows are long
 * names that should each stay on a line. `alignEnd` aligns the menu's right
 * edge with a control on the right side of the panel.
 */
function openDropdown(anchor, choices, chosen, remove, wide, alignEnd = false) {
  closeDropdown();
  if (!choices.length) return;
  const box = anchor.getBoundingClientRect();
  const menu = document.createElement("div");
  menu.className = "dropdown" + (wide ? " wide" : "");
  if (alignEnd) menu.style.right = Math.max(0, window.innerWidth - box.right) + "px";
  else menu.style.left = box.left + "px";
  const below = window.innerHeight - box.bottom - 16;
  const above = box.top - 16;
  const flip = below < MENU_MIN_HEIGHT && above > below;
  if (flip) menu.style.bottom = window.innerHeight - box.top + 4 + "px";
  else menu.style.top = box.bottom + 4 + "px";
  menu.style.maxHeight = Math.max(0, flip ? above : below) + "px";
  // The heading the rows being added belong to, and how many are still under
  // it. Removable rows are what makes this worth tracking: a heading whose
  // last row has been dropped names a group of nothing.
  let section = null;
  const ticks = [];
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
    const draw = () => {
      // An unticked row keeps the tick's width, so the labels stay in a line.
      const mark = choice.checked ? icon("check", choice.checked() ? "" : "unticked") : choice.markup || "";
      item.innerHTML = mark + esc(choice.label) + (choice.after || "");
    };
    draw();
    if (choice.checked) ticks.push(draw);
    if (choice.title) item.title = choice.title;
    if (choice.disabled) item.disabled = true;
    item.onclick = (e) => {
      e.stopPropagation();
      if (!choice.checked) closeDropdown();
      chosen(choice.value);
      if (choice.checked) ticks.forEach((redraw) => redraw());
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
  const portal = document.getElementById("dropdownPortal");
  if (!portal) return;
  portal.append(menu);
  setTimeout(() => document.addEventListener("click", closeDropdown, { once: true }), 0);
}

/* -- the sidebar --------------------------------------------------------- */

// The icon of the workflow's allowed hosts: on its sidebar row, its page and each host.
const ALLOWLIST_ICON = "world-search";

const WORKFLOW_PANELS = [
  { panel: "settings", label: "Settings", icon: "adjustments" },
  { panel: "channels", subpanel: "channel", label: "Channels", icon: "message-chatbot" },
  { panel: "mcp", subpanel: "mcpServer", label: "MCP servers", icon: MCP_ICON },
  { panel: "allowlist", label: "Allowed hosts", icon: ALLOWLIST_ICON },
];

const SYSTEM_PANELS = [
  { panel: "system", label: "Settings", icon: "adjustments" },
  { panel: "users", label: "Visitors", icon: "user-check" },
  { panel: "jobs", subpanel: "run", label: "History", icon: "history" },
];

function renderSidebarPanels(id, entries) {
  const section = document.getElementById(id);
  section.innerHTML = "";
  for (const entry of entries) {
    if (entry.panel === "users" && !memoryPage.hasMemory) continue;
    const row = document.createElement("div");
    const active = view.panel === entry.panel || view.panel === entry.subpanel;
    row.className = "sb-settings" + (active ? " active" : "");
    row.innerHTML = icon(entry.icon) + esc(entry.label) + (entry.panel === "mcp" ? mcpReviewFlag() : "");
    row.onclick = () => selectPanel(entry.panel);
    section.append(row);
  }
  return section;
}

function renderSidebar() {
  const list = document.getElementById("sbList");
  list.innerHTML = "";
  for (const task of workflow.tasks) {
    const row = document.createElement("div");
    const active = view.panel === "task" && task.node === view.taskId;
    const registrationMark = task.authored && typeof codeRegistrationMark === "function" ? codeRegistrationMark(task) : "";
    row.className = "sb-item" + (active ? " active" : "");
    row.innerHTML =
      taskBadge(task) +
      '<span class="label">' + esc(task.name) + "</span>" +
      (task.authored ? sourcesFlag(task) + memoryFlag(task) : "") +
      (registrationMark ? '<button class="icon-btn sb-flag" type="button" data-task-tab="code" title="' +
        esc(registrationMark) + '" aria-label="Open tool registration for ' + esc(task.name) + '">' + icon("tool") + "</button>" : "") +
      (task.status === "gate"
        ? '<span style="color:var(--text-warning);font-size:13px">' + icon("hand-stop") + "</span>"
        : "");
    row.onclick = (event) => {
      // The mark leads to the tab where what it marks is put right.
      const tab = event?.target?.closest?.(".sb-flag")?.dataset.taskTab;
      if (tab === "code") codeDraft(task).tab = "registration";
      selectTask(task.node, tab);
      if (tab === "code") document.getElementById("codeTab-registration")?.focus();
    };
    list.append(row);
  }
  if (!workflow.tasks.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.style.padding = "6px 14px";
    empty.textContent = "No tasks yet.";
    list.append(empty);
  }

  const panels = renderSidebarPanels("sbWorkflow", WORKFLOW_PANELS);
  renderSidebarPanels("sbSystem", SYSTEM_PANELS);

  const errorCount = typeof workflowErrors === "function" ? workflowErrors().length : graphProblems.length;
  if (errorCount) {
    const errorsRow = document.createElement("div");
    errorsRow.className = "sb-settings" + (view.panel === "problems" ? " active" : "");
    errorsRow.innerHTML = icon("alert-triangle") + "Errors" +
      '<span class="sb-count" title="' + errorCount + (errorCount === 1 ? " error" : " errors") +
      '">' + errorCount + "</span>";
    errorsRow.onclick = () => openWorkflowErrors();
    panels.append(errorsRow);
  }

  if (session.serverActive && workflow.input === MEMORY_CHANNEL) ensureChannelSettings(MEMORY_CHANNEL);
  renderServerButtons();
}

function renderServerButtons() {
  const running = session.serverActive;
  const info = channelInfo(MEMORY_CHANNEL);
  const launch = document.getElementById("chatLaunch");
  const open = document.getElementById("chatOpen");
  const options = document.getElementById("chatOptions");
  launch.hidden = !running || workflow.input !== MEMORY_CHANNEL || !info.settings?.builtin;
  if (launch.hidden) closeChatOptions();
  if (!info.settings?.builtin) delete info.chatOptions;
  open.disabled = options.disabled = Boolean(session.serverTransition || !session.conn || info.chatOptions?.busy);
  open.onclick = openVisitorChat;
  options.onclick = openChatOptions;

  const runBtn = document.getElementById("runBtn");
  // Stopping suspends the conversations and remains available even with no tasks.
  runBtn.disabled = Boolean(session.serverTransition || (!running && (!workflow.tasks.length || !session.conn)));
  runBtn.innerHTML = running
    ? icon("player-stop") + " Stop server"
    : icon("player-play") + " Start server";
  runBtn.onclick = () => {
    if (!runBtn.disabled) return session.serverActive ? stopServer() : startServer();
  };
}

/* -- the detail panel ---------------------------------------------------- */

// The elements whose focus a redraw hands back. A button that loses the focus
// loses nothing the admin can see, and putting it back on `deleteTaskBtn` would
// leave a destructive control armed for the next Return.
const FOCUS_HELD = new Set(["INPUT", "TEXTAREA", "SELECT"]);

/** The field the admin is in, and where in it, or null.
 *
 * Identified by id because the element itself does not survive the redraw:
 * the panel is written as markup, so every control in it is replaced by a new
 * one answering to the same id.
 */
function heldFocus() {
  const node = document.activeElement;
  if (!node || !node.id || !FOCUS_HELD.has(node.tagName)) return null;
  const held = { id: node.id };
  // Only a control with a text selection has one to put back. A checkbox and
  // a `<select>` answer `undefined` here and are focused without it.
  if (typeof node.selectionStart === "number") {
    held.start = node.selectionStart;
    held.end = node.selectionEnd;
  }
  return held;
}

/** Put the admin back in the field `heldFocus` found them in. */
function restoreFocus(held) {
  if (!held) return;
  // Something just drawn may have claimed the focus on purpose — the chat box
  // does — and that is the later answer to where the admin is.
  if (document.activeElement && document.activeElement !== document.body) return;
  const node = document.getElementById(held.id);
  if (!node || !FOCUS_HELD.has(node.tagName)) return;
  node.focus();
  if (held.start !== undefined && typeof node.selectionStart === "number") {
    node.setSelectionRange(held.start, held.end);
  }
}

/** Draw the panel for whatever the sidebar has selected, and keep the caret.
 *
 * The panel is written as markup, so a redraw replaces every control in it and
 * the focus goes with them. That is invisible while the redraw is the click's
 * own doing. It is not when a field commits as it is left: the click that
 * leaves the field is the same click that focuses the next control, and the
 * save's redraw lands a round trip later — by which time the caret is in an
 * element the redraw is about to replace. So the focused box is taken before
 * the panel goes and put back once the new one is there.
 */
function renderDetail() {
  mcpApps.clear();
  const held = heldFocus();
  if (typeof preserveCodeEditor === "function") preserveCodeEditor(drawDetail);
  else drawDetail();
  restoreFocus(held);
}

/** The panel itself, one function per thing the sidebar can select. */
function drawDetail() {
  const panel = document.getElementById("detailPanel");
  if (view.panel === "jobs") return renderJobQueue(panel);
  if (view.panel === "run") return renderWorkflowRun(panel, view.jobId);
  if (view.panel === "settings") return renderSettingsPanel(panel);
  if (view.panel === "allowlist") return renderAllowlistPanel(panel);
  if (view.panel === "problems") return renderProblemsPanel(panel);   // in app.js
  if (view.panel === "system") return renderSystemSettingsPanel(panel);
  if (view.panel === "channels") return renderChannelsPanel(panel);
  if (view.panel === "channel") return renderChannelPanel(panel, view.channel);
  if (view.panel === "users") return renderUsersPanel(panel);
  if (view.panel === "mcp") return renderMcpPanel(panel);
  if (view.panel === "mcpServer") return renderMcpServerPanel(panel, view.mcpServer);

  const task = currentTask();
  if (!task) return renderNoTaskPanel(panel);

  // A save redraws the whole task. Keep the current section in view.
  const memoryScroll = view.tab === "memory" && panel.querySelector("#memoryInstructions")?.closest(".dt-body").scrollTop;
  const status = STATUS[task.status] || STATUS.ready;
  const codeLocked = Boolean(task.agent.code && (session.serverActive || session.serverTransition));
  panel.innerHTML =
    '<div class="dt-hdr">' +
    taskBadge(task, 28) +
    '<input class="dt-title" id="taskName" aria-label="Task name" spellcheck="false" value="' + esc(task.name) + '"' +
    (codeLocked ? ' readonly title="Stop the server to rename a task with code"' : "") + ">" +
    '<span class="dt-node" title="' + esc(task.saved
      ? "The node this task is. Its spec, its prompt and its workspace are found by this name, " +
        "so it stays as it is now that those exist."
      : "The node this task will be. It follows the task's name until the first save, after " +
        "which the files answer to it and it stops changing.") + '">' +
    esc(task.node) + "</span>" +
    '<button class="dt-badge" id="statusBtn" title="Switch between a task that runs and one a human has to approve" ' +
    'style="border:none;cursor:pointer;font-family:var(--font-sans);background:' + status.bg + ";color:" + status.fg + '">' +
    esc(status.label) + "</button>" +
    '<button class="icon-btn" id="deleteTaskBtn"' + (codeLocked ? " disabled" : "") + ' title="' + esc(codeLocked
      ? "Stop the server to delete a task with code" : task.saved
      ? "Delete this task and its source files"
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
    const rename = renameTask(task, nameInput.value);
    pendingTaskRenames.add(rename);
    try {
      await rename;
      setEditorFailure("rename task");
      render();
    } catch (e) {
      nameInput.value = task.name;
      setEditorFailure("rename task", [errorText(e)]);
    } finally {
      pendingTaskRenames.delete(rename);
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

  const tabs = [
    { key: "agent", icon: "robot", label: "Agent" },
    { key: "graph", icon: "git-merge", label: "Graph" },
  ];
  if (task.authored) {
    tabs.push({ key: "sources", icon: "file-text", label: "Documents" },
      { key: "code", icon: "code", label: "Code" });
  }
  if (task.authored && workflow.input === MEMORY_CHANNEL) ensureChannelSettings(MEMORY_CHANNEL);
  // Saved instructions must stay accessible so they can be cleared after an input or role change.
  if (memoryOn(task) || (task.authored && task.agent.memoryInstructions?.trim())) {
    tabs.push({ key: "memory", icon: "brain", label: "Memory" });
  }
  // A schedule is saved under the task it starts, so only a task authored here can
  // have one. A task on a voice model cannot, unless its file was edited by hand, and
  // then the tab stays so the schedule can be deleted.
  if (task.authored && (isScheduled(task) || !isVoiceModel(task.agent.model))) {
    tabs.push({ key: "schedules", icon: "clock", label: "Schedule" });
  }
  tabs.push({ key: "test", icon: "flask", label: "Test" });
  if (!tabs.some((t) => t.key === view.tab)) view.tab = "agent";

  const bar = document.getElementById("tabBar");
  for (const tab of tabs) {
    const button = document.createElement("button");
    button.className = "tab" + (view.tab === tab.key ? " active" : "");
    if (tab.key === "code") {
      button.id = "codeTabBtn";
      if (typeof codeBusy === "function" && codeBusy(task)) button.setAttribute("aria-busy", "true");
      if (typeof codeRegistrationMark === "function") setCodeRegistrationMark(button, codeRegistrationMark(task));
    }
    if (tab.key === "memory") button.id = "memoryTabBtn";
    const mark = tab.key === "sources" ? sourcesMark(task) : tab.key === "memory" ? memoryMark(task) : null;
    button.innerHTML = icon(tab.icon, mark ? "tab-mark" + (mark.pulse ? " pulsing" : "") : "") + esc(tab.label);
    if (mark) button.title = mark.title;
    button.onclick = () => {
      view.tab = tab.key;
      renderDetail();
    };
    bar.append(button);
  }

  if (view.tab === "agent") renderAgentTab(task);
  else if (view.tab === "code") renderCodeTab(task);         // in app.js: it saves code
  else if (view.tab === "graph") renderGraphTab(task);
  else if (view.tab === "sources") renderSourcesTab(task);   // in app.js: it talks to the server
  else if (view.tab === "schedules") renderSchedulesTab(task);
  else if (view.tab === "memory") {
    renderMemoryTab(task);
    if (memoryScroll) panel.querySelector(".dt-body").scrollTop = memoryScroll;
  }
  else renderTestTab(task);   // in app.js: the one tab with a session behind it
}

function renderNoTaskPanel(panel) {
  panel.innerHTML =
    panelHeader("subtask", "No task selected") +
    '<div class="dt-body"><p class="panel-note">Build a workflow by connecting tasks. Each task is an agent with ' +
    "its own instructions, model, and workspace. Add a task to get started.</p>" +
    '<div><button class="chat-btn next-step" id="firstTaskBtn" type="button">' + icon("plus") + " Add task</button></div></div>";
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

/** The task and Compaction menus offer the same models and the same local name editor. */
function modelPickerHtml(id, model, baseUrl = null) {
  const address = baseUrl !== null;
  const showsUrl = address && (splitModelId(model).engine !== NO_ENGINE || baseUrl);
  return '<button class="prop-input prop-picker" id="' + id + '" type="button" title="' + esc(model) + '">' +
    esc(modelLabel(model)) + voiceModelMark(model) + "</button>" +
    (showsUrl
      ? '<input class="prop-input mono model-url" id="modelUrl" spellcheck="false" ' +
        'title="Where this model is served" placeholder="' + esc(URL_ASK_ENGINE) + '" value="' + esc(baseUrl) + '">'
      : "") +
    '<div class="model-custom" id="modelCustom" hidden>' +
    '<div class="model-custom-row">' +
    '<button class="prop-picker prop-input" id="engineBtn" type="button" ' +
    'title="The local engine serving it, which becomes the id\'s prefix"></button>' +
    '<input class="prop-input mono" id="engineModel" spellcheck="false" placeholder="a model name"></div>' +
    (address ? '<input class="prop-input mono model-custom-url" id="engineUrl" spellcheck="false" ' +
      'title="Where this model is served, if it is served on this machine">' : "") +
    "</div>";
}

/** Read the model list on each open so a new run or a removal updates Recent. */
function modelChoices() {
  const choices = [];
  for (const group of modelGroups()) {
    if (!group.ids.length) continue;
    choices.push({ heading: group.section });
    for (const id of group.ids) {
      choices.push({ value: id, label: modelLabel(id), after: voiceModelMark(id) + modelCostMark(id),
        removable: Boolean(group.removable) });
    }
  }
  choices.push({ value: OTHER_MODEL, label: "Local model…", divider: true });
  return choices;
}

/** The local name and engine compose one id. The caller decides when to save it. */
function wireModelPicker(button, current, choose, showAddress) {
  const custom = document.getElementById("modelCustom");
  const engineBtn = document.getElementById("engineBtn");
  const input = document.getElementById("engineModel");
  let engine = NO_ENGINE;
  const setEngine = (name, opening) => {
    engine = name;
    engineBtn.textContent = engine || NO_ENGINE_LABEL;
    if (showAddress) showAddress(engine, opening);
  };
  button.onclick = (event) => {
    event.stopPropagation();
    openDropdown(button, modelChoices(), (id) => {
      if (id !== OTHER_MODEL) return choose(id);
      const split = splitModelId(current());
      setEngine(split.engine, true);
      input.value = modelLabel(split.name);
      custom.hidden = false;
      input.focus();
      input.select();
    }, (id) => forgetModel(id));
  };
  engineBtn.onclick = (event) => {
    event.stopPropagation();
    const engines = workflow.engines.map((name) => ({ value: name, label: name }));
    engines.push({ value: NO_ENGINE, label: NO_ENGINE_LABEL });
    openDropdown(engineBtn, engines, (name) => {
      if (name === engine) return;
      // A name belongs to the engine serving it. A new engine needs a new name.
      input.value = "";
      setEngine(name, false);
      input.focus();
    });
  };
  return {
    input,
    get engine() { return engine; },
    modelId() {
      const name = input.value.trim();
      if (!name) return "";
      return engine ? engine + "/" + name : modelIdFor(name);
    },
  };
}

/** The curated entry `name` means, by its id or by the label shown for it. An id wins. */
function knownModel(name) {
  const models = workflow.knownModels;
  return models.find((entry) => entry === name || entry.model === name) ||
    models.find((entry) => entry.label === name) || null;
}

/** What the page shows for a model. A name outside the list shows as itself. */
function modelLabel(name) {
  return knownModel(name)?.label || name;
}

/** The id a typed name stands for. A name outside the list is its own id. */
function modelIdFor(name) {
  return knownModel(name)?.model || name;
}

function modelCapabilities(model) {
  const known = knownModel(model);
  if (known && typeof known === "object") return known;
  return workflow.localModels[model]?.capabilities || null;
}

/** Ask the server of a task's local model for its limits, once per address and output tokens.
 *
 * A hosted model's limits are in the table this page is given. A local one's
 * are what its server reports, so they are asked for when its task is shown,
 * and the task is drawn again when they arrive. Unanswered, the boxes stay
 * Unknown, as they are when the server is not running.
 */
function ensureLocalModelInfo(task) {
  const model = task.agent.model;
  if (splitModelId(model).engine === NO_ENGINE || !session.conn) return;
  const key = task.agent.baseUrl + "|" + task.agent.maxTokens;
  const held = workflow.localModels[model];
  if (held && held.key === key) return;
  workflow.localModels[model] = { key, capabilities: held?.capabilities || null };
  session.conn.request("local_model_info", {
    model, base_url: task.agent.baseUrl, max_tokens: task.agent.maxTokens,
  }).then((info) => {
    const entry = workflow.localModels[model];
    if (!entry || entry.key !== key) return;
    // The window and the output limit are the server's, so they are shown and
    // not edited. The history budget is a starting point, as a known model's is.
    entry.capabilities = {
      context_window: { value: info.context_window, editable: false },
      max_output_tokens: { value: info.max_output_tokens, editable: false },
      history_chars: { value: info.history_chars, editable: true },
      // Ollama says which thinking control the model takes; other servers do not.
      ...(info.thinking ? { thinking: info.thinking } : {}),
    };
    if (view.panel === "task" && view.tab === "agent" && taskByNode(view.taskId) === task) renderAgentTab(task);
  }, () => {
    // Left as asked, so the same question is not sent again until the address
    // or the output tokens change.
  });
}

function modelCapabilityValue(model, field) {
  const capability = modelCapabilities(model)?.[field];
  return capability && typeof capability === "object" ? capability.value : capability;
}

function modelCapabilityEditable(model, field) {
  const capability = modelCapabilities(model)?.[field];
  return capability && typeof capability === "object" ? capability.editable === true : false;
}

function thinkingSettingsIssue(task) {
  if (task.agent.thinking && task.agent.thinkingBudget > 0 && task.agent.thinkingLevel) {
    return "The saved thinking budget and level cannot be used together.";
  }
  const capability = modelCapabilities(task.agent.model)?.thinking;
  if (!capability) return "";
  if (!task.agent.thinking && !capability.can_disable) {
    return "This model requires adaptive thinking, always on. The saved off setting is incompatible.";
  }
  if (task.agent.thinking && task.agent.thinkingBudget > 0 && !capability.supports_budget) {
    return "This model uses adaptive thinking. The saved numeric thinking budget is incompatible.";
  }
  if (task.agent.thinking && task.agent.thinkingLevel && !(capability.levels || []).includes(task.agent.thinkingLevel)) {
    return "This model has no thinking level \"" + task.agent.thinkingLevel + "\". The saved level is incompatible.";
  }
  return "";
}

function useThinkingDefaults(task) {
  task.agent.thinking = true;
  task.agent.thinkingBudget = undefined;
  task.agent.thinkingLevel = undefined;
}

const THINKING_LEVEL_NAMES = { minimal: "Minimal", low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max" };

function thinkingLevelName(level) {
  return THINKING_LEVEL_NAMES[level] || level;
}

/** The Thinking level menu. Always drawn, and disabled while thinking is off or the model lists no levels. */
function thinkingLevelControl(task) {
  const capability = modelCapabilities(task.agent.model)?.thinking;
  const levels = capability?.levels || [];
  const chosen = task.agent.thinkingLevel || "";
  const disabled = !levels.length || !task.agent.thinking;
  return '<select class="prop-input" id="thinkingLevelSelect"' + (disabled ? " disabled" : "") +
    ' title="' + (levels.length ? "How deeply the model thinks" : "This model has no thinking levels") + '">' +
    '<option value=""' + (chosen ? "" : " selected") + ">Default" +
    (capability?.default_level ? " (" + esc(thinkingLevelName(capability.default_level)) + ")" : "") + "</option>" +
    levels.map((level) => '<option value="' + esc(level) + '"' + (chosen === level ? " selected" : "") + ">" +
      esc(thinkingLevelName(level)) + "</option>").join("") +
    "</select>";
}

function thinkingControls(task) {
  const capability = modelCapabilities(task.agent.model)?.thinking;
  const alwaysOn = capability && !capability.can_disable;
  const issue = thinkingSettingsIssue(task);
  return '<select class="prop-input" id="thinkingSelect"' + (alwaysOn ? " disabled" : "") + ">" +
    (alwaysOn
      ? '<option value="on">Adaptive — always on</option>'
      : '<option value="on"' + (task.agent.thinking ? " selected" : "") + ">" +
        (capability?.mode === "adaptive" ? "Adaptive — on" : "on") + "</option>" +
        '<option value="off"' + (task.agent.thinking ? "" : " selected") + ">" +
        (capability?.off_mode === "between_tools" ? "Between tools only" : "off") + "</option>") +
    "</select>" +
    (issue
      ? '<p class="thinking-warning" role="alert">' + esc(issue) +
        ' Choose model defaults before running.</p>' +
        '<button class="prop-input" id="thinkingDefaultsBtn" type="button">Use model defaults</button>'
      : "");
}

function refreshThinkingControls(task) {
  document.getElementById("thinkingControls").innerHTML = thinkingControls(task);
  document.getElementById("thinkingLevelControls").innerHTML = thinkingLevelControl(task);
  document.getElementById("thinkingSelect").onchange = (e) => {
    task.agent.thinking = e.target.value === "on";
    refreshThinkingControls(task);
  };
  document.getElementById("thinkingLevelSelect").onchange = (e) => {
    task.agent.thinkingLevel = e.target.value || undefined;
    if (task.agent.thinkingLevel) task.agent.thinkingBudget = undefined;
    refreshThinkingControls(task);
  };
  const defaults = document.getElementById("thinkingDefaultsBtn");
  if (defaults) defaults.onclick = () => {
    useThinkingDefaults(task);
    refreshThinkingControls(task);
  };
}

/** The history budget a task runs with, in characters, or `null` if unknown.
 *
 * The task's own when the admin set one; otherwise what the known models
 * list gives its model, which is also what the supervisor fills in. A model
 * the list does not name is sized by the runtime from what its provider
 * reports, so there is no number to show for it here.
 */
function historyChars(task) {
  if (task.agent.historyChars > 0) return task.agent.historyChars;
  return modelCapabilityValue(task.agent.model, "history_chars") || null;
}

/** A whole number with the reader's digit grouping, as every count on this page is shown. Blank for none. */
function formatCount(value) {
  return Number.isInteger(value) ? value.toLocaleString() : "";
}

/** What a count box holds, as a number. Digit grouping is ignored; anything else is `NaN`. */
function parseCount(text) {
  const digits = String(text ?? "").replace(/[\s,.'\u00a0\u202f]/g, "");
  return /^\d+$/.test(digits) ? parseInt(digits, 10) : NaN;
}

function formatTokenLimit(value) {
  return Number.isInteger(value) && value > 0 ? formatCount(value) : "Unknown";
}

/** Split a model id into the local engine that serves it and the bare name.
 *
 * The inverse of what the "Local model…" helper composes, so opening it on an id
 * that already has a prefix puts the two halves back in the two controls rather
 * than making the admin retype one. Only a prefix the supervisor routes counts:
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
 * the task already had when `previous` was under the same engine, and otherwise
 * takes the one this page offers for that engine; an id under none came
 * from a provider section and is reached at that provider's own address, so it
 * carries none.
 *
 * The "Local model…" helper takes its address from its own input, so a bare
 * local tag can specify a custom port there.
 */
function syncBaseUrl(task, previous) {
  const engine = splitModelId(task.agent.model).engine;
  if (engine === NO_ENGINE) {
    task.agent.baseUrl = "";
    return;
  }
  const sameEngine = splitModelId(previous || "").engine === engine;
  task.agent.baseUrl = (sameEngine && task.agent.baseUrl) || localBaseUrl(engine);
}

function resizeFieldTextarea(input) {
  // The box is sized border-box. scrollHeight leaves out the border, and
  // whether it counts the bottom padding differs between browsers, so the
  // text is measured with that padding off and both are added back.
  input.style.height = "auto";
  input.style.paddingBottom = "0";
  const text = input.scrollHeight;
  input.style.paddingBottom = "";
  const padding = parseFloat(getComputedStyle(input).paddingBottom) || 0;
  const border = input.offsetHeight - input.clientHeight;
  input.style.height = text + padding + border + "px";
  // A scrollbar appearing on the container can narrow the text and add wraps.
  const overflow = input.scrollHeight - input.clientHeight;
  if (overflow > 0) input.style.height = input.offsetHeight + overflow + "px";
}

function resizePrompt(input) {
  const scrollTop = input.scrollTop;
  input.style.overflowY = "hidden";
  // Measure the resting height, including the stretch from the settings column.
  input.style.minHeight = "";
  const baseHeight = input.offsetHeight;
  const maxHeight = baseHeight * 2;
  const step = 2 * parseFloat(getComputedStyle(input).lineHeight);
  let height = baseHeight;
  // Growing the prompt can introduce a panel scrollbar and wrap more text.
  for (let pass = 0; pass < 2 && height < maxHeight; pass++) {
    const overflow = input.scrollHeight - input.clientHeight;
    if (overflow <= 0) break;
    height = Math.min(maxHeight, height + Math.ceil(overflow / step) * step);
    input.style.minHeight = height + "px";
  }
  input.style.overflowY = "";
  input.scrollTop = scrollTop;
}

/** Chat server routes messages to exactly one open input. Its memory permission is shared. */
function otherInteractiveTask(task) {
  return workflow.tasks.find((other) => other !== task && other.authored && other.agent.canInteract);
}

/** Why the whole Interaction menu or a particular choice is unavailable. */
function interactionLock(task, choice = "") {
  if (isScheduled(task)) return "A schedule starts this task with nobody there to reply";
  if (isVoiceModel(task.agent.model) && (choice === "no" || workflow.input !== MEMORY_CHANNEL ||
      !channelInfo(MEMORY_CHANNEL).settings?.builtin)) return "A voice model takes calls from people";
  if (workflow.input !== MEMORY_CHANNEL) return "";
  const other = otherInteractiveTask(task);
  if (other && (!task.agent.canInteract || (choice && choice !== "no"))) {
    return "Set Interaction to No on " + other.name + " first";
  }
  const info = channelInfo(MEMORY_CHANNEL);
  if (!info.settings?.memory) return info.error || "Loading memory settings";
  if (memoryPage.savingInteraction) return "Saving memory settings";
  if ((info.settings.memory.enabled || choice === "memory") && (session.serverActive || session.serverTransition)) {
    return "Stop the server to turn memory on or off";
  }
  return "";
}

function interactionControl(task) {
  const mode = interactionMode(task);
  const lock = interactionLock(task);
  const chatServer = workflow.input === MEMORY_CHANNEL;
  const option = (value, label) => {
    const disabled = !lock && mode !== value && interactionLock(task, value);
    return '<option value="' + value + '"' + (mode === value ? " selected" : "") +
      (disabled ? ' disabled title="' + esc(disabled) + '"' : "") + ">" + label + "</option>";
  };
  return '<div class="prop-card"><label class="prop-card-label" for="acceptUserSelect">' +
    icon("message-chatbot") + " Interaction</label>" +
    '<select class="prop-input" id="acceptUserSelect"' + (lock ? ' disabled title="' + esc(lock) + '"' : "") + ">" +
    option("no", "No — agent does not chat") +
    option("yes", "Yes — agent chats with visitors") +
    (chatServer ? option("memory", "Yes — agent chats and remembers visitors") : "") +
    "</select>" + (chatServer ? memoryErrorHtml() : "") + "</div>";
}

async function changeInteraction(task, mode) {
  if (interactionLock(task, mode)) return;
  const memory = workflow.input === MEMORY_CHANNEL && channelInfo(MEMORY_CHANNEL).settings.memory;
  const enabled = mode === "memory";
  const memoryChanged = memory && memory.enabled !== enabled && !otherInteractiveTask(task);
  if (memoryChanged) {
    // Commit the new role only after the project accepts the matching memory setting.
    memoryPage.savingInteraction = true;
    document.getElementById("acceptUserSelect").disabled = true;
    const change = { enabled };
    if (enabled && !memory.compaction.schedule) change.compaction = { ...memory.compaction, schedule: newCompactionSchedule() };
    const saved = await writeMemorySettings(change);
    memoryPage.savingInteraction = false;
    if (!saved) return render();
    const info = channelInfo(MEMORY_CHANNEL);
    Object.assign(info.settings.memory, change);
    if (info.settings.sharing?.public_url) {
      delete info.chatOptions;
      await loadChannelSettings(MEMORY_CHANNEL);
    }
  }
  task.agent.canInteract = mode !== "no";
  const useDefault = enabled && !task.agent.memoryInstructions.trim();
  if (useDefault) task.agent.memoryInstructions = DEFAULT_MEMORY_INSTRUCTIONS;
  if (!enabled && [DEFAULT_MEMORY_INSTRUCTIONS, LEGACY_MEMORY_INSTRUCTIONS].includes(task.agent.memoryInstructions)) {
    task.agent.memoryInstructions = "";
  }
  // The role affects the task's ports, Memory tab and sidebar mark.
  render();
  // Both chat modes save the same can_interact value, so autosave may have nothing to check.
  if (useDefault) await autoSave();
  else if (memoryChanged) await checkGraphProblems(session.conn);
}

function renderAgentTab(task) {
  if (!task.authored) return renderExistingNodeTab(task);

  holdVoiceInteractive(task);
  loadMissingMcpServers();
  ensureLocalModelInfo(task);
  // A built-in tool is one tag, under Actions allowed. A server's tools are one
  // tag between them, under MCP tools.
  const builtIn = task.agent.tools.filter((name) => !isMcpTool(name));
  const servers = [...new Set(task.agent.tools.filter(isMcpTool).map(mcpToolServer))];
  const toolTags = builtIn.map((name) => {
    const tool = toolSwatch(name);
    return (
      '<span class="tool-tag" data-removable data-tool="' + esc(name) + '" title="Click to remove" ' +
      'style="background:' + tool.bg + ";color:" + tool.fg + '">' + icon(tool.icon) + esc(toolLabel(name)) + "</span>"
    );
  }).join("");
  const mcpTags = servers.map((server) => mcpServerTag(task, server)).join("");
  const memoryTags = memoryOn(task) ? memoryToolTags() : "";
  // The MCP servers the `+` under MCP tools offers: an approved one opens a
  // menu of its tools, and one that is not approved opens its page.
  const mcpOffered = (mcp.servers || []).filter((server) => server.approved && server.tools.length);
  const mcpUnapproved = (mcp.servers || []).filter((server) => !server.approved);
  const mcpField = servers.length || mcpOffered.length || mcpUnapproved.length
    ? '<div class="field"><div class="field-label">' + icon(MCP_ICON) + " MCP tools</div>" +
      '<div class="tool-list" id="mcpToolList">' + mcpTags +
      (servers.length ? "" : '<span class="empty">none</span>') +
      (mcpOffered.length || mcpUnapproved.length
        ? '<button class="add-dep-btn" id="addMcpToolBtn" ' +
          (session.serverActive || session.serverTransition
            ? 'disabled title="Stop the server before granting MCP tools"'
            : 'title="Add tools from an MCP server"') + '>+</button>'
        : "") +
      "</div></div>"
    : "";

  // A dependency is drawn as the task it names and the label the edge carries,
  // because the label is the port at both ends and two dependencies sharing one
  // are a single queue rather than two.
  const depTags = task.deps.map((dep) => {
    const up = taskByNode(dep.node);
    return up
      ? '<span class="tool-tag tag-dep" data-removable data-dep="' + esc(dep.node) +
        '" data-label="' + esc(dep.label) + '" title="Click to remove">' +
        esc(up.name) + '<span class="dep-label">' + esc(dep.label) + "</span></span>"
      : "";
  }).join("");

  // The dependency being named, drawn where its tag will be once it has one.
  const pending = pendingDep && pendingDep.taskNode === task.node ? pendingDep : null;
  const pendingFrom = pending ? (taskByNode(pending.node) || {}).name || pending.node : "";
  const pendingRow = pending
    ? '<span class="tool-tag tag-dep">' + esc(pendingFrom) +
      '<input class="dep-label-input" id="depLabelInput" spellcheck="false" value="' +
      esc(pending.label) + '"></span>'
    : "";

  // A port is a name and where it is fed from. Which of those two it is is the
  // whole of what changes how it behaves: a wired port waits for the graph, an
  // open one takes its turn from whatever is outside.
  const ioRows = (ports, open, emptyText) => {
    const isOpen = new Set(open.map((p) => p.name));
    return ports.length
      ? ports.map(
          (port) =>
            '<div class="io-row"><span class="io-name">' + esc(port.name) + "</span>" +
            '<span class="io-type">' + (isOpen.has(port.name) ? "open" : "wired") + "</span>" +
            '<span class="io-desc">' + esc(port.desc || "") + "</span></div>"
        ).join("")
      : '<span class="empty">' + esc(emptyText) + "</span>";
  };

  document.getElementById("tabContent").innerHTML =
    '<div class="agent-tab"><div class="agent-layout">' +
    '<div class="prop-grid agent-primary">' +
    '<div class="prop-card"><label class="prop-card-label" for="modelBtn">' + icon("cpu") + " Model</label>" +
    modelPickerHtml("modelBtn", task.agent.model, task.agent.baseUrl || "") + "</div>" +
    '<div class="prop-card"><label class="prop-card-label" for="thinkingSelect">' + icon("brain") + " Thinking</label>" +
    '<div id="thinkingControls">' + thinkingControls(task) + "</div></div>" +
    interactionControl(task) +
    '<div class="prop-card"><label class="prop-card-label" for="thinkingLevelSelect">' + icon("dashboard") + " Thinking level</label>" +
    '<div id="thinkingLevelControls">' + thinkingLevelControl(task) + "</div></div>" +
    "</div>" +

    '<aside class="agent-more" aria-label="More options">' +
    '<button class="sect-hdr agent-more-toggle" type="button" id="moreToggle" ' +
    'aria-expanded="false" aria-controls="moreSection" aria-label="More options">' +
    '<span aria-hidden="true">▶</span><span class="agent-more-label">More options</span></button>' +
    '<div class="prop-grid agent-more-options" id="moreSection">' +
    '<div class="prop-card"><label class="prop-card-label" for="maxTokensInput">' + icon("align-left") + " Default output tokens</label>" +
    '<input class="prop-input" id="maxTokensInput" type="text" inputmode="numeric" ' +
    'value="' + esc(formatCount(task.agent.maxTokens)) + '"></div>' +
    '<div class="prop-card"' + (workflow.localModels[task.agent.model]?.capabilities
      ? ' title="Reported by the model server. A reply may use what the prompt leaves of the context window."'
      : "") + '><label class="prop-card-label" for="modelMaxTokens">' + icon("align-left") + " Max output tokens</label>" +
    '<input id="modelMaxTokens" class="prop-input' + (modelCapabilityEditable(task.agent.model, "max_output_tokens") ? "" : " readonly") + '" type="text" ' +
    (modelCapabilityEditable(task.agent.model, "max_output_tokens") ? "" : "readonly ") + 'value="' +
    esc(formatTokenLimit(modelCapabilityValue(task.agent.model, "max_output_tokens"))) + '"></div>' +
    '<div class="prop-card"><label class="prop-card-label" for="modelWindow">' + icon("history") + " Context window (tokens)</label>" +
    '<input id="modelWindow" class="prop-input' + (modelCapabilityEditable(task.agent.model, "context_window") ? "" : " readonly") + '" type="text" ' +
    (modelCapabilityEditable(task.agent.model, "context_window") ? "" : "readonly ") + 'value="' +
    esc(formatTokenLimit(modelCapabilityValue(task.agent.model, "context_window"))) + '"></div>' +
    '<div class="prop-card"><label class="prop-card-label" for="historyCharsInput">' + icon("history") + " History budget (characters)</label>" +
    '<input class="prop-input" id="historyCharsInput" type="text" inputmode="numeric" ' +
    'placeholder="automatic" value="' + esc(formatCount(historyChars(task))) + '"></div>' +
    '<div class="prop-card" title="How long to wait for each part of the model\'s reply, the first included. ' +
    'A model served on this machine can take minutes to read a long prompt before it answers.">' +
    '<label class="prop-card-label" for="responseTimeoutInput">' + icon("clock") + " Response timeout (seconds)</label>" +
    '<input class="prop-input" id="responseTimeoutInput" type="text" inputmode="numeric" ' +
    'placeholder="' + formatCount(DEFAULT_RESPONSE_TIMEOUT_SECS) + '" value="' +
    esc(formatCount(task.agent.responseTimeout)) + '"></div>' +
    "</div></aside>" +

    '<div class="agent-prompt"><label class="field-label" for="promptInput">' + icon("file-text") + " System prompt</label>" +
    '<textarea class="field-textarea auto-textarea" id="promptInput" spellcheck="false" ' +
    'placeholder="Describe what the task is and what role the agent plays. This is the agent\'s system prompt, ' +
    'and a task cannot run without one.">' + esc(task.agent.prompt) + "</textarea></div>" +

    '<div class="agent-fields">' +
    '<div class="field"><div class="field-label">' + icon("arrow-left") + " Depends on</div>" +
    '<div class="tool-list" id="depList">' + depTags + pendingRow +
    (task.deps.length || pending ? "" : '<span class="empty">nothing — this is a workflow entry point</span>') +
    (pending ? "" : '<button class="add-dep-btn" id="addDepBtn" title="Add a dependency">+</button>') +
    "</div>" +
    (pending
      ? '<div class="field-note">Name the connection from task <b>' + esc(pendingFrom) +
        "</b> to task <b>" + esc(task.name) + "</b>. The connection name clarifies its purpose " +
        "and helps distinguish between two different messages from the source to the target task. " +
        "Enter to add, Escape to cancel.</div>"
      : "") +
    "</div>" +

    '<div class="field"><div class="field-label">' + icon("hand-click") + " Actions allowed</div>" +
    '<div class="tool-list" id="toolList">' + toolTags + memoryTags +
    (builtIn.length || memoryTags ? "" : '<span class="empty">' +
      (task.agent.tools.length ? "none" : "none — this task can only answer") + "</span>") +
    (builtIn.length < Object.keys(TOOLS).length
      ? '<button class="add-dep-btn" id="addToolBtn" title="Add an action this task may take">+</button>'
      : "") +
    "</div>" +
    (builtIn.includes("Bash")
      ? '<p class="shell-warning" role="alert">' + icon("alert-triangle") +
        " This task can run arbitrary shell commands without asking. Commands can change workspace files, " +
        "read mounted data and contact allowed hosts.</p>"
      : "") +
    "</div>" +
    mcpField +

    filesField(task) +
    listensField(task) + "</div></div></div>";

  const modelBtn = document.getElementById("modelBtn");
  const engineUrl = document.getElementById("engineUrl");
  const modelUrl = document.getElementById("modelUrl");
  const choose = (id) => {
    // Only on a real change. Picking the id already set is not a new
    // answer to where it is served, and must not take an address away.
    if (id !== task.agent.model) {
      const previousDefault = modelCapabilityValue(task.agent.model, "default_output_tokens") || DEFAULT_MAX_TOKENS;
      // A budget chosen for one model's window is not an answer for
      // another's, so a new model starts from its own.
      task.agent.historyChars = null;
      const previous = task.agent.model;
      task.agent.model = id;
      dropVoiceSchedules(task);
      syncBaseUrl(task, previous);
      const capabilities = modelCapabilities(id);
      if (capabilities && task.agent.maxTokens === previousDefault) {
        task.agent.maxTokens = modelCapabilityValue(id, "default_output_tokens") || DEFAULT_MAX_TOKENS;
      }
    }
    renderDetail();
  };
  const local = wireModelPicker(modelBtn, () => task.agent.model, choose, (engine, opening) => {
    // Keep the task's address on opening. Changing engines needs the new engine's own address.
    engineUrl.placeholder = engine === NO_ENGINE ? URL_ASK_NONE : URL_ASK_ENGINE;
    engineUrl.value = (opening && task.agent.baseUrl) || localBaseUrl(engine);
    if (modelUrl) modelUrl.hidden = true;
  });

  // Update the task as the name is typed, without redrawing the controls mid-edit.
  const compose = () => {
    const id = local.modelId();
    if (!id) return;
    task.agent.model = id;
    task.agent.baseUrl = engineUrl.value.trim();
    modelBtn.innerHTML = esc(modelLabel(task.agent.model)) + voiceModelMark(task.agent.model);
    modelBtn.title = task.agent.model;
    holdVoiceInteractive(task);
    const interaction = document.getElementById("acceptUserSelect");
    interaction.value = interactionMode(task);
    interaction.title = interactionLock(task);
    interaction.disabled = Boolean(interaction.title);
    refreshThinkingControls(task);
  };
  local.input.oninput = compose;
  engineUrl.oninput = compose;
  // An address typed for one task is what the next local model on the same
  // engine is offered. Only a non-empty one: clearing the box answers for this
  // task alone.
  const rememberUrl = (on, url) => {
    if (url) setLocalBaseUrl(on, url);
  };
  engineUrl.onchange = () => rememberUrl(local.engine, engineUrl.value.trim());
  if (modelUrl) {
    modelUrl.onchange = () => {
      task.agent.baseUrl = modelUrl.value.trim();
      rememberUrl(splitModelId(task.agent.model).engine, task.agent.baseUrl);
    };
  }
  local.input.onkeydown = (e) => {
    // Enter is the only thing that closes the helper. Anything else — a click
    // on the engine button, a click away — leaves it open on an id that is
    // already the task's, because `compose` has been writing it all along.
    if (e.key !== "Enter") return;
    e.preventDefault();
    compose();
    // Here and not in `compose`, where a half-typed id could match a voice model.
    dropVoiceSchedules(task);
    renderDetail();
  };

  const maxTokens = document.getElementById("maxTokensInput");
  maxTokens.onchange = () => {
    // Held to a whole number above zero here rather than only at the far end:
    // an empty box is not "the provider's default" for this setting, it is a
    // request the supervisor would refuse.
    const asked = parseCount(maxTokens.value);
    const modelLimit = modelCapabilityValue(task.agent.model, "max_output_tokens");
    task.agent.maxTokens = Number.isFinite(asked) && asked > 0
      ? Math.min(asked, modelLimit || asked)
      : DEFAULT_MAX_TOKENS;
    maxTokens.value = formatCount(task.agent.maxTokens);
    // A local model's history budget is worked out from the output tokens, so
    // it is asked for again.
    ensureLocalModelInfo(task);
  };
  const historyInput = document.getElementById("historyCharsInput");
  historyInput.onchange = () => {
    // Blank, or the model's own figure, follows the model. Anything else is the
    // admin's, held to the floor compaction works with.
    const asked = parseCount(historyInput.value);
    const known = modelCapabilityValue(task.agent.model, "history_chars");
    task.agent.historyChars = Number.isFinite(asked) && asked > 0 && asked !== known
      ? Math.max(asked, 4000)
      : null;
    historyInput.value = formatCount(historyChars(task));
  };
  const timeoutInput = document.getElementById("responseTimeoutInput");
  timeoutInput.onchange = () => {
    // Blank, or the default itself, leaves the task on the runtime's default.
    const asked = parseCount(timeoutInput.value);
    task.agent.responseTimeout = Number.isFinite(asked) && asked > 0 && asked !== DEFAULT_RESPONSE_TIMEOUT_SECS
      ? asked
      : null;
    timeoutInput.value = formatCount(task.agent.responseTimeout);
  };
  refreshThinkingControls(task);
  document.getElementById("acceptUserSelect").onchange = (e) => changeInteraction(task, e.target.value);
  const filesList = document.getElementById("filesList");
  if (filesList) {
    filesList.onclick = (e) => {
      const tag = e.target.closest("[data-files]");
      if (!tag) return;
      task.agent.usesFilesFrom = task.agent.usesFilesFrom.filter((name) => name !== tag.dataset.files);
      renderAgentTab(task);
    };
  }
  const addFilesBtn = document.getElementById("addFilesBtn");
  if (addFilesBtn) {
    addFilesBtn.onclick = function (e) {
      e.stopPropagation();
      const choices = fileChoices(task)
        .filter((other) => !task.agent.usesFilesFrom.includes(other.node))
        .map((other) => ({ value: other.node, label: other.name, markup: taskBadge(other, 18) }));
      openDropdown(this, choices, (node) => {
        useFilesFrom(task, node);
        renderAgentTab(task);
      });
    };
  }
  const listensList = document.getElementById("listensList");
  if (listensList) {
    listensList.onclick = (e) => {
      const tag = e.target.closest("[data-listen]");
      if (!tag) return;
      task.agent.listensTo = task.agent.listensTo.filter((ref) => ref !== tag.dataset.listen);
      renderAgentTab(task);
    };
  }
  const addListenBtn = document.getElementById("addListenBtn");
  if (addListenBtn) {
    addListenBtn.onclick = function (e) {
      e.stopPropagation();
      const choices = eventChoices(task)
        .filter((choice) => !task.agent.listensTo.includes(choice.ref))
        .map((choice) => ({ value: choice.ref, label: eventLabel(choice.ref), markup: taskBadge(choice.task, 18) }));
      openDropdown(this, choices, (ref) => {
        task.agent.listensTo = [...task.agent.listensTo, ref];
        renderAgentTab(task);
      });
    };
  }
  const promptInput = document.getElementById("promptInput");
  promptInput.oninput = (e) => {
    task.agent.prompt = e.target.value;
    resizePrompt(promptInput);
  };
  resizePrompt(promptInput);

  const moreToggle = document.getElementById("moreToggle");
  moreToggle.onclick = () => {
    moreToggle.setAttribute("aria-expanded", String(moreToggle.getAttribute("aria-expanded") !== "true"));
    resizePrompt(promptInput);
  };

  const removeTool = (e) => {
    const tag = e.target.closest("[data-tool], [data-mcp-server]");
    if (!tag) return;
    const server = tag.dataset.mcpServer;
    if (tag.dataset.tool === "Bash") confirmedBash.delete(task);
    task.agent.tools = task.agent.tools.filter((t) =>
      server ? !(isMcpTool(t) && mcpToolServer(t) === server) : t !== tag.dataset.tool);
    renderAgentTab(task);
  };
  document.getElementById("toolList").onclick = removeTool;
  const mcpToolList = document.getElementById("mcpToolList");
  if (mcpToolList) mcpToolList.onclick = removeTool;
  document.getElementById("depList").onclick = (e) => {
    const tag = e.target.closest("[data-dep]");
    if (!tag) return;
    removeDep(task, tag.dataset.dep, tag.dataset.label);
    renderAgentTab(task);
  };

  const addToolBtn = document.getElementById("addToolBtn");
  if (addToolBtn) {
    addToolBtn.onclick = function (e) {
      e.stopPropagation();
      const choices = Object.keys(TOOLS)
        .filter((name) => !task.agent.tools.includes(name))
        .map((name) => {
          const disabled = name === "Bash" && (session.serverActive || session.serverTransition);
          return { value: name, label: toolLabel(name), markup: icon(TOOLS[name].icon), disabled,
            title: disabled ? "Stop the server before granting Bash" : toolDescription(name) };
        });
      openDropdown(this, choices, async (name) => {
        if (name === "Bash") {
          if (!await confirmBash([task]) || session.serverActive || session.serverTransition) return;
        }
        task.agent.tools.push(name);
        // A task publishes a file it made, so adding Publish files also grants
        // the file tools that takes. Removing it later leaves them, since the
        // task may use them for other work.
        if (name === PUBLISH_TOOL) grantTools(task, PUBLISH_TOOLS);
        renderAgentTab(task);
      }, null, true);
    };
  }
  const addMcpToolBtn = document.getElementById("addMcpToolBtn");
  if (addMcpToolBtn) {
    addMcpToolBtn.onclick = function (e) {
      e.stopPropagation();
      // Every configured server is one row of the menu. An approved one opens
      // a second menu of its tools, to tick the ones this task may call. One
      // that is not approved is the way to its page: its tools are not known
      // until it has been reviewed.
      const choices = [];
      mcpOffered.forEach((server) => choices.push({
        value: MCP_SERVER_CHOICE + server.name,
        label: server.name + " (" + mcpGrantCount(task, server) + ")",
        markup: icon(MCP_ICON),
        title: "Choose which of this server's tools the task may call.",
      }));
      mcpUnapproved.forEach((server) => choices.push({
        value: MCP_REVIEW_CHOICE + server.name,
        label: server.name + " — review to use its tools",
        markup: icon(MCP_ICON),
        title: "Review this server to see its tools.",
      }));
      openDropdown(this, choices, (name) => {
        if (name.startsWith(MCP_REVIEW_CHOICE)) {
          selectMcpServer(name.slice(MCP_REVIEW_CHOICE.length));
          return;
        }
        if (name.startsWith(MCP_SERVER_CHOICE)) {
          openMcpToolMenu(this, task, mcpServer(name.slice(MCP_SERVER_CHOICE.length)));
        }
      }, null, true);
    };
  }

  // Naming the task is the first half of adding a dependency; naming the
  // connection is the second. The name is the port at both ends, so it is asked
  // for rather than derived silently: two dependencies given one name are one
  // queue, and that is a thing the admin means rather than a thing that
  // happens to them. A suggestion is filled in so the common case is one click
  // and Enter.
  //
  // A task may be named more than once, under different names — that is how a
  // task sends two different things to the same place — so nothing is filtered
  // out but the task itself.
  const addDepBtn = document.getElementById("addDepBtn");
  if (addDepBtn) {
    addDepBtn.onclick = function (e) {
      e.stopPropagation();
      const choices = workflow.tasks
        .filter((other) => other.node !== task.node)
        .map((other) => ({ value: other.node, label: other.name, markup: taskBadge(other, 18) }));
      // A menu with nothing in it opens as nothing at all, so the one case that
      // has nothing to offer says why instead of ignoring the click.
      if (!choices.length) {
        depProblem("There is no other task to depend on yet. Add one first.");
        return;
      }
      openDropdown(this, choices, (node) => {
        pendingDep = { taskNode: task.node, node: node, label: defaultEdgeLabel(task, node) };
        renderAgentTab(task);
      });
    };
  }

  // The name is typed where the tag will be, rather than in a browser dialog:
  // the rest of this page is edited in place, and a modal prompt is blocked
  // outright in some of the contexts this page is opened in.
  const labelInput = document.getElementById("depLabelInput");
  if (labelInput) {
    labelInput.focus();
    labelInput.select();
    labelInput.onkeydown = (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        const chosen = pendingDep;
        pendingDep = null;
        addDep(task, chosen.node, labelInput.value);
        renderAgentTab(task);
      } else if (e.key === "Escape") {
        e.preventDefault();
        pendingDep = null;
        renderAgentTab(task);
      }
    };
    // Corrected as it is typed, so what the box shows is the name the
    // connection gets. The caret stays after the same character it followed.
    labelInput.oninput = () => {
      const typed = labelInput.value;
      const corrected = portName(typed, true);
      if (corrected !== typed) {
        const caret = portName(typed.slice(0, labelInput.selectionStart), true).length;
        labelInput.value = corrected;
        labelInput.setSelectionRange(caret, caret);
      }
      if (pendingDep) pendingDep.label = corrected;
    };
  }
}

/** Say why a dependency could not be added, under the list it would join. */
function depProblem(text) {
  const list = document.getElementById("depList");
  if (!list || list.parentElement.querySelector(".dep-problem")) return;
  const line = document.createElement("div");
  line.className = "panel-note dep-problem";
  line.textContent = text;
  list.parentElement.append(line);
}

/** A node that is not in the graph, shown as what it is: not this page's.
 *
 * The load brings back every node the graph holds, so this is the other kind:
 * the single agent an interactive session runs, which the supervisor builds
 * rather than reads and which no graph names. There is nothing on disk to draw
 * from and nothing this page may write — saving it would put a node in the
 * graph that the admin never authored. Testing it still works, because that only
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

/* -- Memory tab ---------------------------------------------------------- */

/** The interactive task gets all four tools when it remembers visitors. */
function memoryToolTags() {
  return Object.keys(MEMORY_TOOLS).map((name) => {
    const tool = toolSwatch(name);
    return '<span class="tool-tag" data-memory-tool="' + name + '" title="Memory is on" ' +
      'style="background:' + tool.bg + ";color:" + tool.fg + '">' + icon(tool.icon) + esc(MEMORY_TOOLS[name].label) + "</span>";
  }).join("");
}

/** Show the workflow notice separately from the instructions sent to a model. */
function consentFieldHtml() {
  const settings = channelInfo(MEMORY_CHANNEL).settings;
  const text = settings.memory.consent_message || settings.default_consent_message;
  const locked = session.serverActive || session.serverTransition;
  return '<div class="field"><div class="field-label">' + icon("user-check") +
    '<label for="memoryConsent">Memory consent message</label>' +
    '<button type="button" class="link-btn" id="consentDefault"' +
    (locked || text === settings.default_consent_message ? " hidden" : "") + '>Use default</button></div>' +
    '<textarea class="field-textarea auto-textarea" id="memoryConsent" maxlength="2000" ' +
    'aria-describedby="consentHint"' + (locked ? " disabled" : "") + '>' + esc(text || "") + '</textarea>' +
    '<div class="panel-note" id="consentHint">' +
    (locked ? "Stop the server to edit this message." :
      "Signed-in visitors see this before their first chat. Changing it asks everyone again.") + '</div></div>';
}

function renderMemoryTab(task) {
  const active = memoryOn(task);
  const off = !task.agent.canInteract ? "Only an interactive task can use memory. Set Interaction to Yes or clear the instructions."
    : workflow.input !== MEMORY_CHANNEL ? "Memory works with Chat server input."
    : "Memory is off. On the Agent tab, set Interaction to Yes — agent chats and remembers visitors.";
  const instructions = task.agent.memoryInstructions;
  document.getElementById("tabContent").innerHTML =
    (active ? "" : '<div class="panel-note">' + icon("alert-triangle") + " " + off + "</div>") +
    '<div class="memory-tab">' + (active ? consentFieldHtml() : "") +
    '<div class="field"><div class="field-label">' + icon("brain") +
    '<label for="memoryInstructions">Memory instructions</label>' +
    '<button type="button" id="memoryDefault" class="link-btn"' +
    (instructions.trim() ? " hidden" : "") + '>Use default</button></div>' +
    '<textarea class="field-textarea auto-textarea" id="memoryInstructions" spellcheck="false"' +
    (active ? " required" : "") + ' placeholder="' + esc(DEFAULT_MEMORY_INSTRUCTIONS) + '">' +
    esc(instructions) + "</textarea></div>" + (active ? memoryErrorHtml() + memorySettingsHtml(task) : "") + "</div>";
  const prompt = document.getElementById("memoryInstructions");
  const useDefault = document.getElementById("memoryDefault");
  resizeFieldTextarea(prompt);
  prompt.oninput = () => {
    task.agent.memoryInstructions = prompt.value;
    useDefault.hidden = Boolean(prompt.value.trim());
    resizeFieldTextarea(prompt);
    paintMemoryMarks(task);
  };
  useDefault.onclick = () => {
    prompt.value = DEFAULT_MEMORY_INSTRUCTIONS;
    prompt.oninput();
    prompt.focus();
  };
  if (active) wireMemorySettings(task);
}

/** Update the tab and sidebar without redrawing the text being edited. */
function paintMemoryMarks(task) {
  renderSidebar();
  const button = document.getElementById("memoryTabBtn");
  if (!button) return;
  const mark = memoryMark(task);
  button.innerHTML = icon("brain", mark ? "tab-mark pulsing" : "") + "Memory";
  button.title = mark ? mark.title : "";
}

/* -- Graph tab ----------------------------------------------------------- */

function renderGraphTab(task) {
  document.getElementById("tabContent").innerHTML =
    '<div class="graph-wrap" id="graphWrap">' +
    '<div class="graph-zoom">' +
    '<button class="graph-zoom-btn" id="zoomOutBtn" type="button" title="Zoom out">' +
    icon("minus") + "</button>" +
    '<span class="graph-zoom-pct" id="zoomPct" title="Reset to 100%"></span>' +
    '<button class="graph-zoom-btn" id="zoomInBtn" type="button" title="Zoom in">' +
    icon("plus") + "</button></div>" +
    '<div class="graph-scroll"><svg id="graphSvg"></svg></div></div>';
  renderGraph(task);

  const step = (factor) => {
    setGraphZoom(view.graphZoom * factor);
    renderGraph(task);
  };
  document.getElementById("zoomInBtn").onclick = () => step(ZOOM_STEP);
  document.getElementById("zoomOutBtn").onclick = () => step(1 / ZOOM_STEP);
  document.getElementById("zoomPct").onclick = () => {
    setGraphZoom(1);
    renderGraph(task);
  };

  // Ctrl and the wheel, which is what every drawing surface does. The default
  // has to be refused explicitly, and only a non-passive listener may — a
  // browser assumes a wheel listener is passive and ignores the call otherwise,
  // which would zoom the whole page instead of the graph.
  document.getElementById("graphWrap").addEventListener(
    "wheel",
    (e) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      step(e.deltaY < 0 ? ZOOM_STEP : 1 / ZOOM_STEP);
    },
    { passive: false }
  );
}

/** Hold the graph's zoom inside what can be drawn and read. */
function setGraphZoom(zoom) {
  view.graphZoom = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, zoom));
}

/** The dependency graph, drawn top-down, with the open task picked out.
 *
 * A read-only view of the `deps` the Agent tab authors — there is nothing to
 * drag here, and a node clicked is a node selected. Tasks are laid out in the
 * order the work reaches them, so the drawing reads the way a pass runs.
 */
// How tall a connection's label plate is, and how many characters fit on one
// before it is cut short. The full name is on the plate's tooltip either way.
const EDGE_LABEL_H = 12;
const EDGE_LABEL_MAX = 14;

// How far apart two connections between the same pair of tasks are bowed, so
// each is a curve of its own rather than the two lying on one line. Wide enough
// that their names clear each other side by side: the bow moves a name three
// quarters of this, and a short name is about forty across.
const EDGE_BOW = 76;

// How far apart two feedback edges meet one task on the same side.
const EDGE_FAN = 11;

// How far to the side of the tasks the first feedback edge runs, how much
// further out each one after it goes, and the room its name needs beyond that.
const EDGE_BACK_OUT = 40;
const EDGE_BACK_LANE = 22;
const EDGE_BACK_LABEL = 60;

// The round plate an event's bolt sits on, and the space between it and the
// names of the events beside it.
const EVENT_PLATE = 16;
const EVENT_NAME_GAP = 4;

/** How wide the names of `events` are drawn beside a bolt, estimated from the character count as a port name's plate is. */
function eventNamesWidth(events) {
  return events.join(", ").length * 5.2;
}

// The clear space a name keeps from another name. A plate's own height would let
// two touch exactly, which reads as crowded even where nothing overlaps.
const EDGE_LABEL_GAP = 7;

/** Where a connection's name can sit: on its line, clear of everything drawn.
 *
 * Two things get in the way. A connection spanning several rows has its midpoint
 * inside one of the rows it passes, which is where the tasks are; and two
 * connections whose midpoints fall at the same height put their names in the
 * same place. Both are answered the same way — step away from the wanted spot,
 * alternating above and below it, and take the first place that is clear.
 *
 * `taken` is every plate already placed, and grows as each is settled.
 */
function placeLabel(lx, ly, w, taken, at, nodeW, nodeH, width) {
  const clearOf = (x, y) => {
    for (const node of Object.keys(at)) {
      const q = at[node];
      if (Math.abs(y - q.y) < nodeH / 2 + EDGE_LABEL_H / 2 &&
          Math.abs(x - q.x) < nodeW / 2 + w / 2) return false;
    }
    for (const other of taken) {
      if (Math.abs(y - other.y) < EDGE_LABEL_H + EDGE_LABEL_GAP &&
          Math.abs(x - other.x) < (w + other.w) / 2 + EDGE_LABEL_GAP) return false;
    }
    return true;
  };
  const inside = (x) => Math.min(width - w / 2 - 2, Math.max(w / 2 + 2, x));

  // Along the line before away from it. Moving up or down keeps the name beside
  // the connection it belongs to; moving sideways can only end against the edge
  // of the drawing, so it is what is left when nothing on the line is free.
  for (const dx of [0, -1, 1]) {
    const x = inside(lx + dx * (nodeW / 2 + w / 2 + 6));
    for (let step = 0; step <= 6; step++) {
      for (const dy of step === 0 ? [0] : [-step, step]) {
        const y = ly + dy * (EDGE_LABEL_H + EDGE_LABEL_GAP);
        if (clearOf(x, y)) return { x: x, y: y, w: w };
      }
    }
  }
  return { x: inside(lx), y: ly, w: w };
}

function edgeLabelMarkup(spot, text, full) {
  return (
    '<g class="graph-edge-label"><title>' + esc(full) + "</title>" +
    `<rect x="${(spot.x - spot.w / 2).toFixed(1)}" y="${(spot.y - EDGE_LABEL_H / 2).toFixed(1)}" ` +
    `width="${spot.w.toFixed(1)}" height="${EDGE_LABEL_H}" rx="3" ` +
    'style="fill:var(--surface-1);stroke:var(--border-strong);stroke-width:0.5"/>' +
    `<text x="${spot.x.toFixed(1)}" y="${(spot.y + 3).toFixed(1)}" text-anchor="middle" ` +
    'style="font-size:9px;font-family:var(--font-mono);fill:var(--text-secondary)">' +
    esc(text) + "</text></g>"
  );
}

function renderGraph(current) {
  const svg = document.getElementById("graphSvg");
  if (!workflow.tasks.length) return;

  // Which connections leave each task. The drawing is laid out forwards, along
  // these, rather than backwards along `deps`.
  const leaving = {};
  for (const task of workflow.tasks) {
    for (const dep of task.deps) (leaving[dep.node] = leaving[dep.node] || []).push(task.node);
  }

  // How far down a task sits: how far the work travels to reach it, starting
  // from the interactive task. A pass begins at the front door, so that is the
  // top of the drawing and everything else is as many connections away as it
  // takes to get there.
  //
  // Walked forwards rather than back along the dependencies, because in a loop
  // every task depends on another and there is no deepest end to measure from —
  // asking "what does this wait for" has no answer, while "how does the work get
  // here" always does. A connection reaching a task already placed is a feedback
  // edge and leaves it where it is.
  const level = {};
  const front = workflow.tasks.filter((t) => t.agent.canInteract).map((t) => t.node);
  const queue = front.length ? front.slice() : [workflow.tasks[0].node];
  for (const node of queue) level[node] = 0;
  while (queue.length) {
    const node = queue.shift();
    for (const next of leaving[node] || []) {
      if (next in level) continue;
      level[next] = level[node] + 1;
      queue.push(next);
    }
  }
  // Anything no connection leads to is put below everything the walk reached.
  // It is not part of the flow, and guessing where it belongs would be a guess.
  let last = Math.max(-1, ...Object.values(level));
  for (const task of workflow.tasks) if (!(task.node in level)) level[task.node] = ++last;

  const rows = {};
  for (const task of workflow.tasks) {
    const l = level[task.node] || 0;
    (rows[l] = rows[l] || []).push(task);
  }
  const depths = Object.keys(rows).map(Number);
  const maxLevel = Math.max(...depths);
  const widest = Math.max(...depths.map((l) => rows[l].length));

  // The gap between rows carries the connection labels, so it is deeper than
  // the drawing alone would need.
  const nodeW = 112, nodeH = 64, gapX = 28, gapY = 52;
  // Which way each connection runs, and how many share a direction between one
  // pair. A connection to a task lower down is drawn straight between them; one
  // to a task at the same height or above is a feedback edge and goes round the
  // side, so the two are never measured against each other.
  const goesBack = (source, target) => level[source] >= level[target];
  const between = {};
  let backCount = 0;
  for (const task of workflow.tasks) {
    for (const dep of task.deps) {
      const pair = dep.node + "\u0000" + task.node;
      between[pair] = (between[pair] || 0) + 1;
      if (goesBack(dep.node, task.node)) backCount += 1;
    }
  }
  const maxBow = Math.ceil(Math.max(0, ...Object.values(between)) / 2 - 0.5) * EDGE_BOW;

  // Each task that raises an event, and each task that listens to it, once per
  // pair. The two are in different parts of the graph and may sit in any order,
  // so the dashed line between them takes a lane round the side like a feedback
  // edge, and never runs through the tasks between them.
  // Each pair carries the names of the events listened to between them.
  const listening = [];
  for (const task of workflow.tasks) {
    const sources = new Map();
    for (const ref of task.agent.listensTo) {
      const [node, event] = splitEventRef(ref);
      const source = taskByNode(node);
      if (!source || node === task.node || !raisedEvents(source).includes(event)) continue;
      if (!sources.has(node)) sources.set(node, []);
      if (!sources.get(node).includes(event)) sources.get(node).push(event);
    }
    for (const [node, events] of sources) listening.push([node, task.node, events]);
  }
  backCount += listening.length;

  // Every feedback edge gets a lane of its own, taken alternately down the right
  // of the tasks and down the left. One side only would put every lane in the
  // same column and stack them however many there are; sharing the two halves
  // the depth and keeps a long one from having to reach round everything.
  const rightLanes = Math.ceil(backCount / 2);
  const leftLanes = Math.floor(backCount / 2);
  // How far out from the tasks the nth lane runs, and on which side. Even ones
  // go right, odd ones left, each pair one lane further out than the last.
  const laneAt = (n) => ({ out: EDGE_BACK_OUT + Math.floor(n / 2) * EDGE_BACK_LANE, side: n % 2 === 0 ? 1 : -1 });
  // How far out from the tasks the names of events reach on each side. An
  // event's names run outward from its bolt, so a long one reaches past the
  // room a lane's own name needs. Events take their lanes after every feedback
  // edge, in the order they are drawn below.
  const eventReach = { 1: 0, [-1]: 0 };
  listening.forEach(([, , events], k) => {
    const lane = laneAt(backCount - listening.length + k);
    const reach = lane.out + EVENT_PLATE / 2 + EVENT_NAME_GAP + eventNamesWidth(events) + EDGE_LABEL_GAP;
    eventReach[lane.side] = Math.max(eventReach[lane.side], reach);
  });
  const room = (lanes, side) => Math.max(
    lanes ? EDGE_BACK_OUT + (lanes - 1) * EDGE_BACK_LANE + EDGE_BACK_LABEL : 0, eventReach[side]);

  // The tasks are centred in what they need; the lanes are extra width beside
  // them, and the drawing is shifted right by whatever the left ones want.
  const rowWidest = widest * nodeW + (widest - 1) * gapX;
  const core = rowWidest + 60 + maxBow * 2;
  const pad = Math.max(0, room(leftLanes, -1) - (core - rowWidest) / 2);
  // The outer edges of the widest row. A lane has to clear every task, not
  // merely the one it leaves, or it would run through whatever stands between
  // its two ends.
  const leftEdge = pad + (core - rowWidest) / 2;
  const rightEdge = pad + (core + rowWidest) / 2;
  const width = Math.max(pad + core, rightEdge + room(rightLanes, 1));
  const height = (maxLevel + 1) * (nodeH + gapY) + 30;

  // Where the nth feedback edge runs, and which way round it goes.
  const laneOf = (n) => {
    const { out, side } = laneAt(n);
    return { x: side > 0 ? rightEdge + out : leftEdge - out, side };
  };
  // The viewBox is the drawing's own coordinates and does not change with the
  // zoom; the element's size does, so zooming in makes the drawing bigger than
  // its pane and the pane scrolls to the rest of it.
  const zoom = view.graphZoom || 1;
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("width", Math.round(width * zoom));
  svg.setAttribute("height", Math.round(height * zoom));
  svg.style.maxWidth = "none";
  const pct = document.getElementById("zoomPct");
  if (pct) pct.textContent = Math.round(zoom * 100) + "%";

  const at = {};
  for (let l = 0; l <= maxLevel; l++) {
    const row = rows[l] || [];
    const rowW = row.length * nodeW + (row.length - 1) * gapX;
    const startX = pad + (core - rowW) / 2;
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

  // How many connections have already been drawn between one pair of tasks in
  // one direction. Only those share a route and need parting; the two ways round
  // a loop already take different routes.
  const drawnBetween = {};
  let backLane = 0;
  const wanted = [];

  // How many feedback edges have already met a task on one of its sides, and
  // how far along that side the next one is stepped: none, then above, then
  // below, and so on outward. Kept inside the task's own height, so a step never
  // walks the line off the box it is joining.
  const met = {};
  const touched = (node, side) => {
    const key = node + (side > 0 ? ">" : "<");
    const n = met[key] || 0;
    met[key] = n + 1;
    return n;
  };
  const fanned = (n) =>
    Math.min(nodeH / 2 - 6, Math.ceil(n / 2) * EDGE_FAN) * (n % 2 === 0 ? -1 : 1);

  // A line from `source` to `target` along the next lane: out of the source's
  // side, along the lane, and into the same side of the target. Squared off
  // rather than curved, because the lane is the one part that has to be
  // somewhere exact: it runs clear of every task, and a curve would bow back in
  // towards whatever it is passing. Where it leaves and where it arrives are
  // stepped along each task's side, so two lines meeting one task do not run
  // their last stretch along the same line under one another's arrowhead.
  const laneRoute = (source, target) => {
    const from = at[source], to = at[target];
    const lane = laneOf(backLane);
    backLane += 1;
    const exit = fanned(touched(source, lane.side));
    const entry = fanned(touched(target, lane.side));
    const y0 = from.y + exit, y1 = to.y + entry;
    const x0 = from.x + lane.side * (nodeW / 2);
    const x1 = to.x + lane.side * (nodeW / 2);
    const r = Math.min(8, Math.abs(y0 - y1) / 2);
    const up = y1 < y0 ? -1 : 1;
    const d =
      `M${x0},${y0} L${(lane.x - lane.side * r).toFixed(1)},${y0} ` +
      `Q${lane.x.toFixed(1)},${y0} ${lane.x.toFixed(1)},${(y0 + up * r).toFixed(1)} ` +
      `L${lane.x.toFixed(1)},${(y1 - up * r).toFixed(1)} ` +
      `Q${lane.x.toFixed(1)},${y1} ${(lane.x - lane.side * r).toFixed(1)},${y1} ` +
      `L${x1},${y1}`;
    return { d, lx: lane.x, ly: (y0 + y1) / 2, side: lane.side };
  };
  for (const task of workflow.tasks) {
    for (const dep of task.deps) {
      const from = at[dep.node], to = at[task.node];
      if (!from || !to) continue;

      const pair = dep.node + "\u0000" + task.node;
      const nth = drawnBetween[pair] = (drawnBetween[pair] || 0) + 1;
      // The first runs straight; each one after bows further out, alternating
      // sides so a pair joined twice is one curve either way of the line.
      const bow = Math.ceil(nth / 2 - 0.5) * EDGE_BOW * (nth % 2 === 0 ? -1 : 1);

      let lx, ly;
      if (goesBack(dep.node, task.node)) {
        // Out of the source's side, along a lane of its own, and back into the
        // same side of the target. A feedback edge drawn straight would arrive
        // at the top of its target, where the work coming down the graph
        // arrives, and the two would read as one kind of thing.
        //
        // Squared off rather than curved, because the lane is the one part that
        // has to be somewhere exact: it runs clear of every task, and a curve
        // would bow back in towards whatever it is passing.
        const route = laneRoute(dep.node, task.node);
        markup += '<path d="' + route.d + '" style="' + line + ';stroke-width:0.5" marker-end="url(#arrow)"/>';
        // Halfway along the lane, which is clear of every task by construction.
        lx = route.lx;
        ly = route.ly;
      } else {
        const y0 = from.y + nodeH / 2, y1 = to.y - nodeH / 2, mid = (y0 + y1) / 2;
        markup +=
          `<path d="M${from.x},${y0} C${(from.x + bow).toFixed(1)},${mid} ` +
          `${(to.x + bow).toFixed(1)},${mid} ${to.x},${y1}" ` +
          'style="' + line + ';stroke-width:0.5" marker-end="url(#arrow)"/>';
        lx = (from.x + to.x) / 2 + bow * 0.75;
        ly = mid;
      }

      const text = dep.label.length > EDGE_LABEL_MAX
        ? dep.label.slice(0, EDGE_LABEL_MAX - 1) + "\u2026"
        : dep.label;
      wanted.push({
        lx: lx,
        ly: ly,
        // Estimated from the character count: SVG cannot measure text before it
        // is laid out, and a plate too narrow is worse than one a little wide.
        w: Math.max(20, text.length * 5.2 + 10),
        text: text,
        full: dep.label,
      });
    }
  }

  // A dashed line from each task that raises an event to each task that listens
  // to it. It is not a connection: nothing is sent along it, so it has no port
  // name. A bolt sits halfway along the lane instead, on a plate that breaks the
  // line under it, with the names of the events beside it on the side away from
  // the tasks, where the room beyond the lanes is. Its place is taken before the
  // port names are placed, so none is put on top of it.
  const taken = [];
  for (const [source, target, events] of listening) {
    if (!at[source] || !at[target]) continue;
    const route = laneRoute(source, target);
    markup += '<path class="graph-event-line" d="' + route.d + '" ' +
      'style="' + line + ';stroke-width:0.75;stroke-dasharray:4 3" marker-end="url(#arrow)"/>';
    const size = EVENT_PLATE;
    markup +=
      '<g class="graph-event">' +
      `<rect x="${(route.lx - size / 2).toFixed(1)}" y="${(route.ly - size / 2).toFixed(1)}" ` +
      `width="${size}" height="${size}" rx="${size / 2}" ` +
      'style="fill:var(--surface-1);stroke:var(--border-strong);stroke-width:0.5"/>' +
      `<svg class="ic" x="${(route.lx - 5).toFixed(1)}" y="${(route.ly - 5).toFixed(1)}" width="10" height="10" ` +
      'style="font-size:10px;color:var(--text-warning)"><use href="#i-bolt"/></svg>' +
      `<text x="${(route.lx + route.side * (size / 2 + EVENT_NAME_GAP)).toFixed(1)}" y="${(route.ly + 3).toFixed(1)}" ` +
      `text-anchor="${route.side > 0 ? "start" : "end"}" ` +
      'style="font-size:9px;font-family:var(--font-mono);fill:var(--text-secondary)">' +
      esc(events.join(", ")) + "</text></g>";
    taken.push({ x: route.lx, y: route.ly, w: size });
    const nameW = eventNamesWidth(events);
    taken.push({ x: route.lx + route.side * (size / 2 + EVENT_NAME_GAP + nameW / 2), y: route.ly, w: nameW });
  }

  // Placed after every line is drawn, because where one name can go depends on
  // where the others went.
  for (const label of wanted) {
    const spot = placeLabel(label.lx, label.ly, label.w, taken, at, nodeW, nodeH, width);
    taken.push(spot);
    markup += edgeLabelMarkup(spot, label.text, label.full);
  }

  for (const task of workflow.tasks) {
    const p = at[task.node];
    const here = task.node === current.node;
    markup += '<g class="graph-node" data-node="' + esc(task.node) + '">';
    markup +=
      `<rect x="${p.x - nodeW / 2}" y="${p.y - nodeH / 2}" width="${nodeW}" height="${nodeH}" ` +
      `rx="${here ? 10 : 8}" style="fill:${here ? tint(task.color) : "var(--surface-1)"};` +
      `stroke:${here ? task.color : "var(--border-strong)"};stroke-width:${here ? 1.5 : 0.5}"/>`;
    // The top-left corner says how the task is started: by a message from
    // outside, by a voice call, or by a schedule. A task that is interactive and
    // scheduled is a graph problem, and both are drawn, side by side, so neither
    // hides the other.
    let corner = p.x - nodeW / 2 + 7;
    if (task.agent.canInteract) {
      markup +=
        `<svg class="ic" x="${corner}" y="${p.y - nodeH / 2 + 7}" width="14" height="14" ` +
        'style="font-size:14px;color:var(--text-success)"><use href="#i-' +
        (isVoiceModel(task.agent.model) ? "microphone" : "message-chatbot") + '"/></svg>';
      corner += 18;
    }
    if (isScheduled(task)) {
      markup +=
        `<svg class="ic" x="${corner}" y="${p.y - nodeH / 2 + 7}" width="14" height="14" ` +
        'style="font-size:14px;color:var(--text-accent)"><use href="#i-clock"/></svg>';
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

function panelHeader(iconName, title, actions = "") {
  return '<div class="dt-hdr"><span class="sb-icon">' + icon(iconName) + "</span>" +
    '<span class="dt-title">' + esc(title) + "</span>" +
    (actions ? '<span class="dt-hdr-end">' + actions + "</span>" : "") + "</div>";
}

/** Edit the workflow settings and open the selected channel's configuration. */
function renderSettingsPanel(panel) {
  panel.innerHTML =
    panelHeader("adjustments", "Workflow settings") +
    '<div class="dt-body"><div class="panel-card">' +
    '<div class="settings-row"><label class="settings-key" for="wfName">' + icon("file-text") + " Name</label>" +
    '<span class="settings-val"><input class="settings-input" id="wfName" spellcheck="false" ' +
    'placeholder="Untitled workflow" value="' +
    esc(workflow.name) + '"></span></div>' +
    '<div class="settings-row"><span class="settings-key">' + icon("arrow-bar-right") + " Channel</span>" +
    '<span class="settings-val input-channel-controls"><details class="input-channel-picker" id="wfInput">' +
    '<summary class="settings-input">' + esc(inputLabel(workflow.input)) +
    icon("arrow-bar-right") + '</summary><div class="input-channel-options">' +
    Object.keys(CHANNELS).map(inputChannelOption).join("") +
    '</div></details><button class="btn" type="button" id="wfChannelConfigure" aria-label="Configure channel">' +
    "Configure</button></span></div>" +
    '<div class="settings-row"><label class="settings-key" for="wfMaxSaved">' + icon("archive") + " Max conversations</label>" +
    '<span class="settings-val"><input class="settings-input" id="wfMaxSaved" type="number" ' +
    'min="1" max="' + MAX_SAVED_CONVERSATIONS_CEILING + '" step="1" style="max-width:60px" value="' +
    esc(workflow.maxSavedConversations) + '"></span></div>' +
    // One row for both, because the second picks up where the first leaves
    // off: idle suspends a chat, and suspended for long enough ends it.
    '<div class="settings-row"><span class="settings-key">' + icon("clock") + " Timeouts</span>" +
    '<span class="settings-val timeout-pair">' +
    '<label class="timeout-field" for="wfIdleTimeout">Conversation suspended in ' +
    '<input class="settings-input" id="wfIdleTimeout" type="number" min="' + IDLE_TIMEOUT_MINUTES_RANGE[0] +
    '" max="' + IDLE_TIMEOUT_MINUTES_RANGE[1] + '" step="1" value="' +
    esc(workflow.idleTimeoutMinutes) + '"> <span class="panel-note">minutes,</span></label>' +
    '<label class="timeout-field" for="wfSuspendedTimeout">ended in ' +
    '<input class="settings-input" id="wfSuspendedTimeout" type="number" min="' +
    SUSPENDED_TIMEOUT_MINUTES_RANGE[0] + '" max="' + SUSPENDED_TIMEOUT_MINUTES_RANGE[1] + '" step="1" value="' +
    esc(workflow.suspendedTimeoutMinutes) + '"> <span class="panel-note">minutes</span></label>' +
    "</span></div>" +
    "</div></div>";

  document.getElementById("wfName").oninput = (e) => {
    workflow.name = e.target.value;
  };
  document.querySelectorAll("[data-workflow-input]").forEach((button) => {
    button.onclick = () => {
      workflow.input = button.dataset.workflowInput;
      render();
    };
  });
  document.querySelectorAll("[data-channel-setup]").forEach((button) => {
    button.onclick = () => selectChannel(button.dataset.channelSetup);
  });
  document.getElementById("wfChannelConfigure").onclick = () => {
    if (CHANNELS[workflow.input]) selectChannel(workflow.input);
    else selectPanel("channels");
  };
  const inputPicker = document.getElementById("wfInput");
  inputPicker.onkeydown = (event) => {
    if (event.key === "Escape") inputPicker.open = false;
  };
  const idleTimeout = document.getElementById("wfIdleTimeout");
  idleTimeout.onchange = () => {
    // Whole minutes within the range, which is all the supervisor accepts. A
    // fraction, a blank box or anything outside the range puts back the value
    // that was there, rather than rounding to a number nobody typed.
    const asked = Number(idleTimeout.value);
    if (idleTimeout.value.trim() !== "" && Number.isInteger(asked) &&
        asked >= IDLE_TIMEOUT_MINUTES_RANGE[0] && asked <= IDLE_TIMEOUT_MINUTES_RANGE[1]) {
      workflow.idleTimeoutMinutes = asked;
    }
    idleTimeout.value = workflow.idleTimeoutMinutes;
  };
  const suspendedTimeout = document.getElementById("wfSuspendedTimeout");
  suspendedTimeout.onchange = () => {
    // The same rule as the idle timeout, over its own range.
    const asked = Number(suspendedTimeout.value);
    if (suspendedTimeout.value.trim() !== "" && Number.isInteger(asked) &&
        asked >= SUSPENDED_TIMEOUT_MINUTES_RANGE[0] && asked <= SUSPENDED_TIMEOUT_MINUTES_RANGE[1]) {
      workflow.suspendedTimeoutMinutes = asked;
    }
    suspendedTimeout.value = workflow.suspendedTimeoutMinutes;
  };
  const maxSaved = document.getElementById("wfMaxSaved");
  maxSaved.onchange = () => {
    // A whole number from one to the ceiling, which is all the supervisor
    // accepts. Anything else puts back the value that was there.
    const asked = Number(maxSaved.value);
    if (maxSaved.value.trim() !== "" && Number.isInteger(asked) && asked > 0 &&
        asked <= MAX_SAVED_CONVERSATIONS_CEILING) {
      workflow.maxSavedConversations = asked;
    }
    maxSaved.value = workflow.maxSavedConversations;
  };
  loadMissingChannelSettings();
}

document.addEventListener("click", (event) => {
  const inputPicker = document.getElementById("wfInput");
  if (inputPicker && !inputPicker.contains(event.target)) inputPicker.open = false;
  document.querySelectorAll(".schedule-time-picker[open]").forEach((picker) => {
    if (!picker.contains(event.target)) picker.open = false;
  });
});

/** What a workflow's input is called on screen. */
function inputLabel(input) {
  return CHANNELS[input]?.label || "Choose a channel";
}

/* -- schedules ----------------------------------------------------------- */

// What each kind of outcome root records is called on screen.
const SCHEDULE_OUTCOMES = {
  running: "Running now",
  published: "Last run published",
  unchanged: "Last run published nothing new",
  failed: "Last run failed",
  timed_out: "Last run ran out of time",
  stopped: "Last run was stopped",
  skipped: "Last run skipped",
  missed: "Last run missed",
};

// What root said about each timing being edited, by `schedulePreviewKey`:
// `{problem, next}`, or `null` while it is being asked.
const schedulePreviews = new Map();
let schedulePreviewTimer = null;
let timeZoneList = null;
const timeZoneOffsets = new Map();
let timeZoneOffsetsRequest = null;

/** The browser's own time zone, which a new schedule starts in. */
function browserTimeZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch (_e) {
    return "UTC";
  }
}

/** Every time zone the browser knows, offered while one is typed. */
function timeZoneOptions() {
  if (timeZoneList === null) {
    const supported = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
    timeZoneList = [...new Set(["UTC", browserTimeZone(), ...supported])].sort();
  }
  return timeZoneList;
}

function formatTimeZoneOffset(minutes) {
  if (!Number.isInteger(minutes)) throw new Error("A UTC offset must be an integer number of minutes");
  const absolute = Math.abs(minutes);
  return "UTC" + (minutes < 0 ? "-" : "+") + String(Math.floor(absolute / 60)).padStart(2, "0") +
    ":" + String(absolute % 60).padStart(2, "0");
}

function timeZoneOffsetText(zone, problem = "") {
  const info = timeZoneOffsets.get(zone);
  if (info?.problem || (!info && problem)) return "(unavailable)";
  return info ? "(" + formatTimeZoneOffset(info.minutes) + ")" : "(loading...)";
}

function timeZoneLabel(zone, problem = "") {
  return timeZoneOffsetText(zone, problem) + " " + zone;
}

async function ensureTimeZoneOffsets(names) {
  while (timeZoneOffsetsRequest) await timeZoneOffsetsRequest;
  const missing = [...new Set(names)].filter((name) => !timeZoneOffsets.has(name));
  if (!missing.length) return;
  const request = (async () => {
    const result = await requestTimeZoneOffsets(missing);   // in app.js
    if (!result.offsets || !result.problems) throw new Error("The server did not return time-zone UTC offsets");
    for (const name of missing) {
      if (Object.prototype.hasOwnProperty.call(result.problems, name)) {
        const problem = result.problems[name];
        if (typeof problem !== "string" || !problem) throw new Error("The server returned an invalid time-zone error for " + name);
        timeZoneOffsets.set(name, { problem });
      } else if (Number.isInteger(result.offsets[name])) {
        timeZoneOffsets.set(name, { minutes: result.offsets[name] });
      } else {
        throw new Error("The server did not return a UTC offset for " + name);
      }
    }
  })();
  timeZoneOffsetsRequest = request;
  try {
    await request;
  } finally {
    if (timeZoneOffsetsRequest === request) timeZoneOffsetsRequest = null;
  }
}

/** A time root sent, in seconds, as the schedule's own wall-clock time. */
function scheduleTime(seconds, timeZone) {
  const options = { weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" };
  try {
    return new Date(seconds * 1000).toLocaleString(undefined, { ...options, timeZone });
  } catch (_e) {
    return new Date(seconds * 1000).toLocaleString(undefined, options);
  }
}

function newScheduleName() {
  for (let n = workflow.schedules.length + 1; ; n++) {
    const name = "schedule-" + n;
    if (!workflow.schedules.some((schedule) => schedule.name === name)) return name;
  }
}

/** Whether the Schedules tab of a task is the one on screen, which is where every schedule card is drawn. */
function schedulesShown() {
  return view.panel === "task" && view.tab === "schedules";
}

/** The Schedules tab: the schedules that start `task`.
 *
 * Each card keeps its schedule's position in `workflow.schedules` as its index,
 * so the ids it is drawn with and the list its controls change agree with the
 * cards of every other task's tab.
 */
function renderSchedulesTab(task) {
  const own = workflow.schedules
    .map((schedule, index) => ({ schedule, index }))
    .filter(({ schedule }) => schedule.task === task.node);
  document.getElementById("tabContent").innerHTML =
    '<div class="panel-note">' +
    "An enabled schedule starts this task at the set time. Use \"Start now\" to trigger it immediately.</div>" +
    own.map(({ schedule, index }) => scheduleCard(schedule, index)).join("") +
    // A task has one schedule. A file edited by hand may give it more, and
    // all are drawn so the extra ones can be deleted.
    (own.length ? "" : '<div class="empty" style="padding:6px 0">No schedules yet.</div>' +
      '<button class="btn success" id="addSchedule" type="button">' + icon("plus") + " Add schedule</button>");

  const add = document.getElementById("addSchedule");
  if (add) {
    add.onclick = () => {
      workflow.schedules.push({
        name: newScheduleName(), task: task.node, repeat: "day", every: 1, on: null, at: "07:00", starting: "",
        timezone: browserTimeZone(), message: "", enabled: true,
      });
      // A schedule starts the task with nobody on the other end.
      task.agent.canInteract = false;
      renderDetail();
    };
  }
  own.forEach(({ schedule, index }) => wireScheduleCard(schedule, index));
}

/** `schedule` as its file holds it: only the fields its repeat uses. `Schedule.to_dict`.
 *
 * The editor keeps every field while one is being changed, so switching from
 * every week to every day and back finds the weekday as it was.
 */
function scheduleForFile(schedule) {
  const data = { name: schedule.name, repeat: schedule.repeat };
  const counted = SCHEDULE_COUNTED.includes(schedule.repeat);
  if (counted && schedule.every > 1) data.every = schedule.every;
  if (schedule.repeat === "week" || schedule.repeat === "month") data.on = schedule.on;
  if (scheduleUsesTime(schedule)) data.at = schedule.at;
  if (counted && schedule.every > 1) data.starting = schedule.starting;
  data.timezone = schedule.timezone;
  data.message = schedule.message;
  data.enabled = schedule.enabled;
  return data;
}

/** Today's date in the browser, as `starting` holds it: the first day a newly counted schedule may run. */
function todayIso() {
  const now = new Date();
  return now.getFullYear() + "-" + String(now.getMonth() + 1).padStart(2, "0") + "-" +
    String(now.getDate()).padStart(2, "0");
}

/** Whether `schedule` asks for a time: a timed repeat's, or the first run of one every few hours. */
function scheduleUsesTime(schedule) {
  return SCHEDULE_TIMED.includes(schedule.repeat) || (schedule.repeat === "hour" && schedule.every > 1);
}

/** Give `schedule` what `repeat` needs that it does not have yet, keeping what it has. */
function setScheduleRepeat(schedule, repeat) {
  schedule.repeat = repeat;
  if (!SCHEDULE_COUNTED.includes(repeat)) schedule.every = 1;
  if (scheduleUsesTime(schedule) && !schedule.at) schedule.at = "07:00";
  if (repeat === "week" && !SCHEDULE_WEEKDAYS.includes(schedule.on)) schedule.on = "monday";
  if (repeat === "month" && !Number.isInteger(schedule.on)) schedule.on = 1;
  if (schedule.every > 1 && !schedule.starting) schedule.starting = todayIso();
}

/** A weekday as the page shows it. */
function weekdayLabel(day) {
  return day.charAt(0).toUpperCase() + day.slice(1);
}

function scheduleClock(time) {
  const [hours, minute] = time.split(":");
  const hour = String(Number(hours) % 12 || 12).padStart(2, "0");
  const period = Number(hours) < 12 ? "AM" : "PM";
  return { hour, minute, period, label: hour + ":" + minute + " " + period };
}

function scheduleTimePicker(time, index) {
  const clock = scheduleClock(time);
  const options = (values, selected) => values.map((value) =>
    '<option value="' + value + '"' + (value === selected ? " selected" : "") + ">" + value + "</option>"
  ).join("");
  return '<details class="schedule-time-picker" id="schTimePicker' + index + '">' +
    '<summary class="settings-input" id="schTime' + index + '" aria-label="Start time: ' + clock.label + '">' +
    '<span id="schTimeLabel' + index + '">' + clock.label + "</span>" + icon("clock") + "</summary>" +
    '<div class="schedule-time-popup">' +
    '<label class="schedule-time-field">Hour<select class="settings-input" id="schHour' + index + '">' +
    options(Array.from({ length: 12 }, (_, hour) => String(hour + 1).padStart(2, "0")), clock.hour) + "</select></label>" +
    '<label class="schedule-time-field">Minute<select class="settings-input" id="schMinute' + index + '">' +
    options(Array.from({ length: 60 }, (_, minute) => String(minute).padStart(2, "0")), clock.minute) + "</select></label>" +
    '<label class="schedule-time-field">AM/PM<select class="settings-input" id="schPeriod' + index + '">' +
    options(["AM", "PM"], clock.period) + "</select></label></div></details>";
}

// The name of the schedule whose switch was just pressed. Its switch shows the
// new state rather than the next action until the pointer leaves it, because
// the pointer is still over the switch the press re-rendered.
let heldScheduleToggle = null;

function scheduleCard(schedule, index) {
  const timed = scheduleUsesTime(schedule);
  const counted = SCHEDULE_COUNTED.includes(schedule.repeat);
  const options = (values, selected, label) => values.map((value) =>
    '<option value="' + esc(value) + '"' + (value === selected ? " selected" : "") + ">" + esc(label(value)) + "</option>"
  ).join("");
  return '<div class="panel-card schedule-card">' +
    '<div class="schedule-header"><div class="schedule-header-main">' +
    '<input class="settings-input schedule-name" id="schName' + index + '" aria-label="Schedule name" ' +
    'spellcheck="false" value="' + esc(schedule.name) + '">' +
    '<div class="schedule-actions">' +
    '<button class="btn schedule-toggle' + (heldScheduleToggle === schedule.name ? " schedule-toggle-held" : "") +
    '" type="button" role="switch" id="schOn' + index + '" ' +
    'aria-label="Scheduled runs for ' + esc(schedule.name) + '" aria-checked="' + schedule.enabled + '" ' +
    'title="' + (schedule.enabled ? "Pause this schedule" : "Enable this schedule") + '">' +
    // While hovered, the switch shows the action a press takes, as a word, instead of the state.
    '<span class="schedule-toggle-labels">' +
    '<span class="schedule-toggle-state">' + (schedule.enabled ? "Enabled" : icon("player-pause") + "Paused") +
    "</span>" +
    '<span class="schedule-toggle-action">' + (schedule.enabled ? "Pause" : "Enable") +
    "</span></span></button>" +
    '<button class="btn" type="button" id="schRun' + index + '"' +
    (session.serverActive ? ' title="Run this schedule\'s task now without changing scheduled times"' :
      ' disabled title="Start the server to run this schedule"') + ">" +
    icon("player-play") + " Start now</button></div></div>" +
    '<button class="icon-btn" type="button" id="schDelete' + index + '" ' +
    'aria-label="Delete schedule ' + esc(schedule.name) + '" title="Delete this schedule">' +
    icon("trash") + "</button></div>" +
    '<label class="schedule-label" for="schRepeat' + index + '">Repeat</label>' +
    '<div class="schedule-timing"><span class="schedule-every">Every</span>' +
    (counted
      ? '<select class="settings-input" id="schEvery' + index + '" aria-label="How many">' +
        options(Array.from({ length: SCHEDULE_MAX_EVERY }, (_, n) => n + 1), schedule.every, String) + "</select>"
      : "") +
    '<select class="settings-input" id="schRepeat' + index + '">' +
    SCHEDULE_REPEATS.map(([value, one, many]) =>
      '<option value="' + value + '"' + (value === schedule.repeat ? " selected" : "") + ">" +
      esc(counted && schedule.every > 1 ? many : one) + "</option>"
    ).join("") + "</select>" +
    (schedule.repeat === "week"
      ? '<span class="schedule-on">on</span><select class="settings-input" id="schDay' + index + '" aria-label="Day of the week">' +
        options(SCHEDULE_WEEKDAYS, schedule.on, weekdayLabel) + "</select>"
      : "") +
    (schedule.repeat === "month"
      ? '<span class="schedule-on">on day</span><select class="settings-input" id="schDate' + index + '" aria-label="Day of the month">' +
        options(Array.from({ length: SCHEDULE_LAST_MONTH_DAY }, (_, day) => day + 1), schedule.on, String) + "</select>"
      : "") +
    '<div class="schedule-time">' +
    (timed ? "at " + scheduleTimePicker(schedule.at, index) : "") +
    (counted && schedule.every > 1
      ? '<span class="schedule-starting">starting <input class="settings-input" type="date" id="schStarting' + index +
        '" aria-label="First day it may run" value="' + esc(schedule.starting) + '"></span>'
      : "") +
    '<span class="schedule-zone">in <span class="schedule-zone-picker">' +
    '<span class="schedule-zone-offset" id="schZoneOffset' + index + '">' + esc(timeZoneOffsetText(schedule.timezone)) + "</span>" +
    '<input class="settings-input" id="schZone' + index + '" role="combobox" aria-label="Time zone" ' +
    'aria-autocomplete="list" aria-expanded="false" aria-controls="schZoneOptions' + index + '" ' +
    'aria-describedby="schZoneOffset' + index + '" ' +
    'autocomplete="off" spellcheck="false" value="' + esc(schedule.timezone) + '">' +
    '<button class="combobox-toggle" id="schZoneToggle' + index + '" type="button" tabindex="-1" ' +
    'aria-label="Choose time zone" aria-expanded="false" aria-controls="schZoneOptions' + index + '"></button>' +
    '<span class="combobox-options" id="schZoneOptions' + index + '" role="listbox" aria-label="Time zones" hidden></span>' +
    "</span></span></div></div>" +
    '<details class="schedule-message" id="schMessageSection' + index + '"' + (schedule.message ? " open" : "") + '>' +
    '<summary>Message (optional)</summary>' +
    '<textarea class="field-textarea auto-textarea" id="schMessage' + index + '" aria-label="Schedule message" spellcheck="false" ' +
    'placeholder="Instructions to send the task when this schedule runs.">' +
    esc(schedule.message || "") + "</textarea></details>" +
    '<div class="schedule-summary">' +
    '<div class="panel-note" id="schPreview' + index + '">' + schedulePreviewHtml(schedule) + "</div>" +
    '<div class="panel-note" id="schStatus' + index + '">' + scheduleStatusHtml(schedule, index) + "</div></div></div>";
}

function wireScheduleCard(schedule, index) {
  const name = document.getElementById("schName" + index);
  name.onchange = () => {
    const asked = portName(name.value, false);
    if (asked && !workflow.schedules.some((other) => other !== schedule && other.name === asked)) {
      schedule.name = asked;
    }
    renderDetail();
  };
  const toggle = document.getElementById("schOn" + index);
  toggle.onclick = () => {
    schedule.enabled = !schedule.enabled;
    heldScheduleToggle = schedule.name;
    renderDetail();
  };
  toggle.onmouseleave = () => {
    if (heldScheduleToggle === schedule.name) heldScheduleToggle = null;
    toggle.classList.remove("schedule-toggle-held");
  };
  document.getElementById("schRun" + index).onclick = () => runScheduleNow(schedule.name);   // in app.js
  document.getElementById("schDelete" + index).onclick = () => {
    workflow.schedules.splice(index, 1);
    renderDetail();
  };
  document.getElementById("schRepeat" + index).onchange = (e) => {
    setScheduleRepeat(schedule, e.target.value);
    renderDetail();
  };
  if (SCHEDULE_COUNTED.includes(schedule.repeat)) {
    document.getElementById("schEvery" + index).onchange = (e) => {
      schedule.every = Number(e.target.value);
      setScheduleRepeat(schedule, schedule.repeat);
      renderDetail();
    };
  }
  if (scheduleUsesTime(schedule)) {
    const picker = document.getElementById("schTimePicker" + index);
    const summary = document.getElementById("schTime" + index);
    const hour = document.getElementById("schHour" + index);
    const minute = document.getElementById("schMinute" + index);
    const period = document.getElementById("schPeriod" + index);
    const updateTime = () => {
      const hours = Number(hour.value) % 12 + (period.value === "PM" ? 12 : 0);
      const time = String(hours).padStart(2, "0") + ":" + minute.value;
      schedule.at = time;
      const label = scheduleClock(time).label;
      document.getElementById("schTimeLabel" + index).textContent = label;
      summary.setAttribute("aria-label", "Start time: " + label);
      previewSchedulesSoon();
    };
    hour.onchange = minute.onchange = period.onchange = updateTime;
    picker.onkeydown = (event) => {
      if (event.key !== "Escape" || !picker.open) return;
      picker.open = false;
      summary.focus();
      event.preventDefault();
    };
    picker.addEventListener("focusout", (event) => {
      if (event.relatedTarget && !picker.contains(event.relatedTarget)) picker.open = false;
    });
  }
  if (schedule.repeat === "week") {
    document.getElementById("schDay" + index).onchange = (e) => {
      schedule.on = e.target.value;
      renderDetail();
    };
  }
  if (schedule.repeat === "month") {
    document.getElementById("schDate" + index).onchange = (e) => {
      schedule.on = Number(e.target.value);
      renderDetail();
    };
  }
  const starting = document.getElementById("schStarting" + index);
  if (starting && SCHEDULE_COUNTED.includes(schedule.repeat) && schedule.every > 1) {
    starting.onchange = () => {
      // A date input that was cleared keeps the date it had: counting needs one.
      if (starting.value) schedule.starting = starting.value;
      renderDetail();
    };
  }
  wireScheduleZone(schedule, index);
  const message = document.getElementById("schMessage" + index);
  const messageSection = document.getElementById("schMessageSection" + index);
  message.oninput = (e) => {
    schedule.message = e.target.value;
    resizeFieldTextarea(message);
  };
  messageSection.addEventListener("toggle", () => {
    if (messageSection.open) resizeFieldTextarea(message);
  });
  if (messageSection.open) resizeFieldTextarea(message);
  wireScheduleStatus(schedule, index);
}

function wireScheduleZone(schedule, index) {
  const input = document.getElementById("schZone" + index);
  const toggle = document.getElementById("schZoneToggle" + index);
  const list = document.getElementById("schZoneOptions" + index);
  const offset = document.getElementById("schZoneOffset" + index);
  let matches = [];
  let active = -1;
  let query = "";
  let offsetProblem = "";
  const paintOffset = () => {
    offset.textContent = timeZoneOffsetText(schedule.timezone, offsetProblem);
    input.title = timeZoneOffsets.get(schedule.timezone)?.problem || offsetProblem ||
      "Standard UTC offset. Daylight saving is applied when scheduling.";
  };
  const close = () => {
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    toggle.setAttribute("aria-expanded", "false");
  };
  const highlight = () => {
    list.querySelectorAll("[data-zone]").forEach((option, position) => {
      option.toggleAttribute("data-active", position === active);
    });
    if (active < 0) {
      input.removeAttribute("aria-activedescendant");
      return;
    }
    const id = "schZoneOption" + index + "-" + active;
    input.setAttribute("aria-activedescendant", id);
    const option = document.getElementById(id);
    if (option.offsetTop < list.scrollTop) list.scrollTop = option.offsetTop;
    else if (option.offsetTop + option.offsetHeight > list.scrollTop + list.clientHeight) {
      list.scrollTop = option.offsetTop + option.offsetHeight - list.clientHeight;
    }
  };
  const paintOptions = (preserveActive = false) => {
    const previous = matches;
    const highlighted = preserveActive ? matches[active] : schedule.timezone;
    matches = timeZoneOptions().filter((zone) => timeZoneLabel(zone, offsetProblem).toLowerCase().includes(query.toLowerCase()));
    active = Math.max(0, matches.indexOf(highlighted));
    if (!matches.length) active = -1;
    const options = list.querySelectorAll("[data-zone]");
    if (preserveActive && !offsetProblem && !list.querySelector(".secrets-error") && matches.length &&
        options.length === matches.length && matches.every((zone, position) => zone === previous[position])) {
      options.forEach((option) => {
        option.textContent = timeZoneLabel(option.dataset.zone);
        option.title = timeZoneOffsets.get(option.dataset.zone)?.problem || "Standard UTC offset";
      });
      highlight();
      return;
    }
    list.innerHTML = (offsetProblem ? '<span class="schedule-zone-empty secrets-error" role="status">' + esc(offsetProblem) + "</span>" : "") +
      (matches.map((zone, position) =>
      '<button class="combobox-option" id="schZoneOption' + index + "-" + position + '" ' +
      'type="button" role="option" tabindex="-1" data-zone="' + esc(zone) + '" ' +
      'title="' + esc(timeZoneOffsets.get(zone)?.problem || "Standard UTC offset") + '" ' +
      'aria-selected="' + (zone === schedule.timezone) + '">' + esc(timeZoneLabel(zone, offsetProblem)) + "</button>"
    ).join("") || '<span class="schedule-zone-empty" role="status">No matching time zones. You can enter a full IANA name.</span>');
    highlight();
  };
  const refreshOffsets = (names) => {
    ensureTimeZoneOffsets(names).then(() => {
      if (!input.isConnected) return;
      offsetProblem = "";
      paintOffset();
      if (!list.hidden) paintOptions(true);
    }).catch((error) => {
      if (!input.isConnected) return;
      offsetProblem = "Could not read time-zone UTC offsets: " + errorText(error);
      console.warn(offsetProblem);
      paintOffset();
      if (!list.hidden) paintOptions(true);
    });
  };
  const open = (search = "") => {
    query = search;
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    toggle.setAttribute("aria-expanded", "true");
    paintOptions();
    refreshOffsets(timeZoneOptions());
  };
  const select = (zone) => {
    input.value = schedule.timezone = zone;
    close();
    paintOffset();
    refreshOffsets([zone]);
    previewSchedulesSoon();
    paintScheduleStatus();
  };
  input.onfocus = () => open();
  input.onclick = () => {
    if (list.hidden) open();
  };
  input.oninput = () => {
    schedule.timezone = input.value.trim();
    paintOffset();
    open(input.value.trim());
    previewSchedulesSoon();
  };
  input.onchange = () => {
    input.value = schedule.timezone = input.value.trim();
    paintOffset();
    refreshOffsets([schedule.timezone]);
    previewSchedulesSoon();
    paintScheduleStatus();
  };
  input.onblur = close;
  input.onkeydown = (event) => {
    if (event.key === "Escape" || event.key === "Tab") {
      if (!list.hidden && event.key === "Escape") event.preventDefault();
      close();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (list.hidden) open();
      else if (matches.length) {
        active = (active + (event.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length;
        highlight();
      }
      event.preventDefault();
    } else if (event.key === "Enter" && !list.hidden && active >= 0) {
      select(matches[active]);
      event.preventDefault();
    }
  };
  toggle.onpointerdown = (event) => event.preventDefault();
  toggle.onclick = () => {
    const wasOpen = !list.hidden;
    input.focus();
    if (wasOpen) close();
    else open();
  };
  list.onpointerdown = (event) => {
    if (event.target.closest("[data-zone]")) event.preventDefault();
  };
  list.onclick = (event) => {
    const option = event.target.closest("[data-zone]");
    if (option) select(option.dataset.zone);
  };
  paintOffset();
  refreshOffsets([schedule.timezone]);
}

/** The next start time and repeat pattern, or why the schedule cannot run. */
/** What a preview of `schedule` depends on, as the key it is cached under. */
function schedulePreviewKey(schedule) {
  const { name: _name, message: _message, enabled: _enabled, ...when } = scheduleForFile(schedule);
  return JSON.stringify(when);
}

/** How often `schedule` repeats, in words, for its preview. */
function scheduleRepeatText(schedule) {
  const [, one, many] = SCHEDULE_REPEATS.find(([value]) => value === schedule.repeat) || [];
  const counted = SCHEDULE_COUNTED.includes(schedule.repeat) && schedule.every > 1;
  let text = "every " + (counted ? schedule.every + " " + many : one);
  if (schedule.repeat === "week") text += " on " + weekdayLabel(String(schedule.on));
  if (schedule.repeat === "month") text += " on day " + schedule.on;
  return text;
}

function schedulePreviewHtml(schedule) {
  const key = schedulePreviewKey(schedule);
  if (!schedulePreviews.has(key)) {
    askSchedulePreview(schedule);
    return "Checking…";
  }
  const preview = schedulePreviews.get(key);
  if (preview === null) return "Checking…";
  const problem = preview.problem || (preview.next.length ? "" : "No upcoming scheduled time was returned.");
  if (problem) {
    return '<span style="color:var(--text-warning)">' + icon("alert-triangle") + " " + esc(friendlyError(problem)) + "</span>";
  }
  return "Scheduled times start on: " + esc(scheduleTime(preview.next[0], schedule.timezone)) +
    ". Repeat " + esc(scheduleRepeatText(schedule)) + ".";
}

async function askSchedulePreview(schedule) {
  const key = schedulePreviewKey(schedule);
  schedulePreviews.set(key, null);
  try {
    schedulePreviews.set(key, await previewSchedule(scheduleForFile(schedule)));   // in app.js
  } catch (e) {
    schedulePreviews.delete(key);
    return;
  }
  paintSchedulePreviews();
}

/** Redraw each card's preview in place, so a box being typed in keeps its caret. */
function paintSchedulePreviews() {
  if (!schedulesShown()) return;
  workflow.schedules.forEach((schedule, index) => {
    const line = document.getElementById("schPreview" + index);
    if (line) line.innerHTML = schedulePreviewHtml(schedule);
  });
}

function previewSchedulesSoon() {
  clearTimeout(schedulePreviewTimer);
  schedulePreviewTimer = setTimeout(paintSchedulePreviews, 300);
}

/** What root last recorded of a schedule: when it next comes due, and what became of its last run. */
function scheduleStatusHtml(schedule, index) {
  const row = scheduleStatus(schedule.name);   // in app.js
  if (!schedule.enabled) return "Off.";
  const parts = [];
  if (row && row.disabled) {
    parts.push('<span style="color:var(--text-warning)">' + icon("alert-triangle") + " " +
      esc(row.disabled.charAt(0).toUpperCase() + row.disabled.slice(1)) + ".</span> " +
      '<button class="btn" type="button" id="schResume' + index + '">' + icon("refresh") + " Resume</button>");
  } else if (row && row.next) {
    parts.push("Next run " + esc(scheduleTime(row.next, schedule.timezone)) + ".");
  }
  if (row && row.outcome) {
    parts.push(esc(SCHEDULE_OUTCOMES[row.outcome] || row.outcome) +
      (row.detail ? ": " + esc(row.detail) : "") + (row.at ? " · " + esc(whenText(row.at)) : "") + ".");
  }
  return parts.join(" ");
}

function wireScheduleStatus(schedule, index) {
  const resume = document.getElementById("schResume" + index);
  if (resume) resume.onclick = () => resumeSchedule(schedule.name);   // in app.js
}

/** Redraw each card's status in place, for an update root pushed. */
function paintScheduleStatus() {
  if (!schedulesShown()) return;
  workflow.schedules.forEach((schedule, index) => {
    const line = document.getElementById("schStatus" + index);
    if (!line) return;
    line.innerHTML = scheduleStatusHtml(schedule, index);
    wireScheduleStatus(schedule, index);
  });
}

/** The chat services a workflow's input can be bound to, keyed by the name
 * `workflow.input` stores. `create` is the first setup step, which is the only
 * one that differs between services, and `secrets` the keychain entries it
 * needs. `start`, where present, is said about sending an invite.
 *
 * The rest are where a chat server differs from a chat bot: `account` is what the
 * visitors talk to and `token` what its credential is called, a bot and
 * its bot token unless said otherwise. `inviteCommand` is what an invite code
 * is sent with, `/start` otherwise; `invite` replaces the step that says how,
 * and `inviteShare` the line beside a new code. `serviceAddress` asks for the
 * address of the chat server, and `staticOnly` leaves out the rendering choice for
 * a chat server that shows text and images but no interactive visuals. */
const CHANNELS = {
  chat_server: {
    label: "Chat server",
    icon: "message-circle",
    secrets: ["CHAT_SERVER_TOKEN"],
    account: "chat server",
    token: "token",
    inviteCommand: "/invite",
    serviceAddress: true,
    staticOnly: true,
    create: "Run the Semagentic chat server on your website, " +
      "make a token and enter its URL address below.",
    invite: "Create an invite for each visitor and have them type <code>/invite</code> and the invite code " +
      "into the chat bubble. Any page of your site also takes it as <code>?chat_invite=CODE</code>.",
    inviteShare: "The visitor types it into the chat bubble.",
  },
  telegram: {
    label: "Telegram",
    icon: "telegram",
    secrets: ["TELEGRAM_BOT_TOKEN"],
    create: "In Telegram, create a bot with <strong>BotFather</strong> and copy its token.",
  },
  discord: {
    label: "Discord",
    icon: "discord",
    secrets: ["DISCORD_BOT_TOKEN"],
    create: "In the <strong>Discord Developer Portal</strong>, create an application, add a bot to it and " +
      "copy the bot's token. Add the bot to a server your visitors belong to. Visitors can message it directly " +
      "or @mention it in a server channel.",
  },
  slack: {
    label: "Slack",
    icon: "slack",
    secrets: ["SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"],
    create: "At <strong>api.slack.com/apps</strong>, create an app. Turn on <strong>Socket Mode</strong> and " +
      "copy the app-level token it makes, which starts with <code>xapp-</code>. Subscribe the bot to the " +
      "<code>message.im</code> and <code>app_mention</code> events, and in <strong>App Home</strong> let workspace members " +
      "send messages from the Messages tab. Give the bot the <code>chat:write</code>, <code>files:write</code>, " +
      "<code>im:history</code>, <code>app_mentions:read</code>, <code>users:read</code> and " +
      "<code>channels:read</code> scopes, install the app to your workspace and copy its bot token, which " +
      "starts with <code>xoxb-</code>. Visitors can message the app directly, or mention it in a channel " +
      "it has been added to.",
    start: "Slack takes a message that starts with <code>/</code> for a command, so they type a space before it.",
  },
};

/** What a channel's visitors talk to, and what its credential is called. */
function channelAccount(channel) {
  return CHANNELS[channel].account || "bot";
}

function channelToken(channel) {
  return CHANNELS[channel].token || "bot token";
}

/** Whether root has said a channel has everything it needs before the server can use it. */
function channelReady(channel) {
  const settings = channelInfo(channel).settings;
  return Boolean(settings?.builtin || (settings?.token_present && (!CHANNELS[channel].serviceAddress || settings.service_url)));
}

/** What root last said about each channel: its settings, or why they did not load. */
const channelSettings = {};
let channelInvite = null;   // {channel, code}, shown until the channel's panel is left

function channelInfo(channel) {
  if (!channelSettings[channel]) channelSettings[channel] = { settings: null, error: "", loading: false };
  return channelSettings[channel];
}

function forgetChannelSettings() {
  closeChatOptions();
  clearTimeout(channelSettings[MEMORY_CHANNEL]?.sharingTimer);
  for (const channel of Object.keys(channelSettings)) delete channelSettings[channel];
  Object.assign(memoryPage, newMemoryPage());
}

/** One channel in the workflow's input picker: selectable once its bot token is stored.
 *
 * Its icon opens settings for that channel.
 */
function inputChannelOption(channel) {
  const about = CHANNELS[channel];
  if (channelReady(channel)) {
    const hint = "Configure " + about.label + " in Workflow > Channels > " + about.label;
    return '<div class="input-channel-ready">' +
      '<button type="button" data-workflow-input="' + channel + '">' + about.label + "</button>" +
      '<button type="button" data-channel-setup="' + channel + '" title="' + hint + '" ' +
      'aria-label="Configure ' + about.label + ' in Workflow Channels">' + icon(about.icon) + "</button></div>";
  }
  const hint = "Set the " + about.label + (about.secrets.length > 1 ? " tokens" : " " + channelToken(channel)) +
    (about.serviceAddress ? " and address" : "") + " in Workflow > Channels > " + about.label;
  return '<div class="input-channel-unavailable" title="' + hint + '">' +
    '<span aria-disabled="true">' + about.label + '</span><button type="button" ' +
    'data-channel-setup="' + channel + '" title="' + hint + '" ' +
    'aria-label="Set up ' + about.label + ' in Workflow Channels">' + icon(about.icon) + "</button></div>";
}

/** Update the live label without replacing fields the admin may be editing.
 * A get_channel response already in flight can contain an older snapshot. */
function updateChannelState({ channel, state, detail }) {
  if (!Object.hasOwn(CHANNELS, channel)) return;
  channelInfo(channel).liveState = { state, detail };
  const label = document.getElementById("channelState-" + channel);
  if (label) label.textContent = channelStatus(channel);
}

function channelStatus(channel) {
  const { settings, error, liveState } = channelInfo(channel);
  if (!settings) return error || "Loading…";
  if (!settings.builtin && !settings.token_present) {
    if (CHANNELS[channel].secrets.length > 1) return "Tokens missing";
    const token = channelToken(channel);
    return token.charAt(0).toUpperCase() + token.slice(1) + " missing";
  }
  if (!settings.builtin && CHANNELS[channel].serviceAddress && !settings.service_url) return "Address missing";
  if (!settings.running) return "Not running";
  const { state, detail } = liveState || settings;
  if (state === "failed" || state === "degraded") return detail || state;
  return state === "connected" ? "Running" : "Connecting…";
}

function renderChannelsPanel(panel) {
  panel.innerHTML = panelHeader("message-chatbot", "Channels") +
    '<div class="dt-body">' +
    '<p class="panel-note">The server of a running workflow receives messages and sends replies through its channel. ' +
    "Choose Chat server for the built-in Chat viewer, or configure a service below.</p>" +
    Object.keys(CHANNELS).map((channel) =>
      '<button class="channel-row" data-open-channel="' + channel + '" type="button">' +
      icon(CHANNELS[channel].icon) + "<span>" + CHANNELS[channel].label + "</span>" +
      '<span class="channel-state" id="channelState-' + channel + '">' +
      esc(channelStatus(channel)) + "</span>" + icon("arrow-bar-right") + "</button>").join("") +
    "</div>";
  panel.querySelectorAll("[data-open-channel]").forEach((row) => {
    row.onclick = () => selectChannel(row.dataset.openChannel);
  });
  loadMissingChannelSettings();
}

function renderChannelPanel(panel, channel) {
  const about = CHANNELS[channel];
  panel.innerHTML = panelHeader(about.icon, about.label) +
    '<div class="dt-body"><button class="link-btn" id="backToChannels" type="button">' +
    icon("arrow-left") + ' Channels</button>' +
    channelGuideHtml(channel) +
    '<div class="panel-hdr">Channel settings</div>' +
    '<div class="panel-card channel-settings">' + renderChannelSettings(channel) + "</div></div>";
  document.getElementById("backToChannels").onclick = () => selectPanel("channels");
  wireChannelSettings(channel);
  const sharing = panel.querySelector("#channelSharing");
  if (sharing) wireChannelSharing(sharing);
}

/** The setup steps above the channel's settings. */
function channelGuideHtml(channel) {
  const about = CHANNELS[channel];
  const settings = channelInfo(channel).settings;
  if (settings?.builtin || (about.serviceAddress && !settings)) return "";
  return '<div class="channel-guide"><div class="channel-guide-title">Set up this channel</div>' +
    "<ol><li>" + about.create + "</li>" +
    '<li>Use <strong>Manage secrets</strong> to store the ' +
      (about.secrets.length > 1 ? "tokens" : channelToken(channel)) + " as " +
      about.secrets.map((name) => "<code>" + name + "</code>").join(" and ") + ".</li>" +
    '<li>Select <strong>' + about.label + '</strong> in Workflow &gt; Settings as the workflow\'s channel.</li>' +
    (settings && settings.admission === "anyone"
      ? '<li>Anyone who can message your ' + channelAccount(channel) + ' can use the server while it is running. ' +
        'To limit it to people you invite, change <strong>Who can use this bot</strong> below.</li>'
      : "<li>" + (about.invite || "Create an invite for each visitor and have them send the <code>/start</code> " +
        "command with the invite code to your bot." + (about.start ? " " + about.start : "")) + "</li>") + "</ol>" +
    '<p>Press <strong>Start server</strong> to connect the selected channel. The OS keychain stores the credentials.</p></div>';
}

function hostingHtml(settings) {
  const builtin = settings?.builtin;
  return '<label class="settings-row"><span class="settings-key">Hosting</span>' +
    '<span class="settings-val"><select class="settings-input" id="chatHosting"' +
    (!settings || settings.running ? ' disabled' : '') + '>' +
    '<option value="builtin"' + (builtin ? ' selected' : '') + '>Built-in</option>' +
    '<option value="external"' + (!builtin ? ' selected' : '') + '>External</option></select>' +
    (settings?.running ? '<span class="panel-note">Stop the server to change hosting.</span>' : '') +
    '</span></label>';
}

function stopSharingHtml(prefix) {
  return `<span class="chat-stop"><button type="button" class="btn" id="${prefix}StopSharing">Stop sharing</button></span>`;
}

// The dialog and the channel page can be mounted at the same time.
function chatLinkHtml(prefix, publicUrl = "") {
  const input = publicUrl ? "PublicUrl" : "SigninLink";
  const label = publicUrl ? "Shared chat URL" : "Private sign-in link";
  const open = publicUrl ? "OpenLink" : "OpenSignin";
  return `<span class="chat-link" id="${prefix}Link"${publicUrl ? "" : " hidden"}>` +
    `<input type="url" class="settings-input mono" readonly id="${prefix}${input}" aria-label="${label}" value="${esc(publicUrl)}">` +
    '<span class="chat-link-actions">' +
    (prefix === "launch" ? `<button type="button" class="btn success" id="launch${open}">Open chat</button>` : "") +
    `<button type="button" class="btn" id="${prefix}CopyLink" aria-label="Copy link">Copy link</button></span></span>`;
}

function remoteMode(settings, draft) {
  return draft?.mode ?? (settings.sharing?.hostname ? "permanent" : "temporary");
}

function visitorTunnelHtml(settings, prefix) {
  const sharing = settings.sharing;
  const url = sharedChatUrl(settings);
  const personal = settings.memory?.enabled;
  const provider = esc(sharing?.provider || "public");
  const client = sharing?.client ? ` Requires ${esc(sharing.client)}.` : "";
  if (url) {
    const active = sharing.temporary === false ? esc(sharing.hostname) : `Temporary ${provider} tunnel active`;
    return (personal ? `<span class="chat-host">${active}</span>` : chatLinkHtml(prefix, url)) +
      stopSharingHtml(prefix) + chatAvailabilityHtml(settings);
  }
  const draft = channelInfo(MEMORY_CHANNEL).chatOptions;
  const disabled = sharing ? "" : " disabled";
  const button = (id, label) => `<button type="button" class="btn" id="${prefix}${id}"${disabled}>${label}</button>`;
  const note = text => `<span class="panel-note">${text}</span>`;
  const permanent = remoteMode(settings, draft) === "permanent";
  if (draft?.setup && !sharing?.hostname) {
    const setup = draft.setup;
    return note(`Authorize the domain for <b>${esc(setup.hostname)}</b> in ${provider}, then return here within five minutes.`) +
      `<a class="btn" id="${prefix}Authorize" href="${esc(setup.url)}" target="_blank" rel="noopener noreferrer">Open ${provider}</a>` +
      button("FinishSetup", "Finish setup") + button("CancelSetup", "Cancel setup");
  }
  const mode = sharing?.provider
    ? `<label class="chat-address">Address<select class="settings-input" id="${prefix}AddressMode">` +
      '<option value="temporary">Temporary</option>' +
      `<option value="permanent"${permanent ? " selected" : ""}>Permanent</option></select></label>` : "";
  if (!permanent) {
    return mode + (personal
      ? note(`Creating a remote link starts a temporary ${provider} tunnel.${client}`)
      : linkLifetimeHtml(prefix, disabled) + button("Publish", "Start sharing") +
        note(`Temporary ${provider} tunnel for public testing.${client}`));
  }
  if (!sharing?.hostname) {
    return mode + `<label class="chat-host" for="${prefix}Hostname">Hostname</label>` +
      `<input class="settings-input mono" id="${prefix}Hostname" autocomplete="off" spellcheck="false" ` +
      `placeholder="chat.example.com" value="${esc(draft?.hostname || "")}">` + button("Configure", `Connect ${provider}`) +
      note(`Choose an unused hostname in your ${provider} account. You cover domain fees and any paid services.${client} ` +
        "Setup creates a tunnel and DNS record. Sharing stays off until you start it.");
  }
  return mode + `<span class="chat-host">${esc(sharing.hostname)}</span>` +
    button("Publish", "Start sharing") + button("Disconnect", "Disconnect") +
    note(personal ? "The address stays the same. Private sign-in links still expire."
      : "Anyone with the address can open chat while sharing is on. No automatic expiry.");
}

function chatAvailabilityHtml(settings) {
  const notes = [];
  if (settings.sharing?.expires_at) {
    const expiry = new Date(settings.sharing.expires_at * 1000);
    notes.push("Expires " + expiry.toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"}) + ".");
  }
  if (!settings.running) notes.push("Visitors can chat once you start the server.");
  return notes.length ? '<span class="panel-note">' + esc(notes.join(" ")) + '</span>' : "";
}

function sharedChatUrl(settings) {
  const sharing = settings?.sharing;
  if (sharing?.expires_at && sharing.expires_at * 1000 <= Date.now()) return "";
  return sharing?.public_url || "";
}

function linkLifetimeHtml(prefix, disabled) {
  return `<label class="chat-lifetime">Link lifetime<select class="settings-input" id="${prefix}LinkHours"${disabled}>` +
    [24, 48, 72].map(hours => `<option value="${hours}">${hours} hours</option>`).join("") + '</select></label>';
}

function remoteAccessHtml(settings, prefix) {
  const url = sharedChatUrl(settings);
  const control = visitorTunnelHtml(settings, prefix);
  return `<div class="settings-row${url ? "" : " chat-choice"}" role="group" aria-labelledby="${prefix}RemoteLabel">` +
    `<span class="settings-key" id="${prefix}RemoteLabel">Remote access</span>` +
    `<span class="settings-val chat-sharing" id="${prefix}Tunnel">${control}</span></div>`;
}

function channelSharingHtml(settings) {
  return '<div class="secrets-error" role="alert"></div>' + remoteAccessHtml(settings, "share") +
    (settings.memory?.enabled ? visitorSigninHtml(settings, "share") : "");
}

function wireChannelSharing(section) {
  const info = channelInfo(MEMORY_CHANNEL);
  wireChatOptions(section, info, "share");
  if (info.settings.memory?.enabled && memoryPage.users === null && !memoryPage.loading) {
    loadMemoryUsers().then(() => {
      if (!section.isConnected || !memoryPage.users?.length || section.contains(document.activeElement)) return;
      refreshChannelSharing();
    });
  }
}

function chatOptionsHtml(settings) {
  const invite = settings.admission === "invited"
    ? '<p class="panel-note">Invited visitors only. In Channels → Chat server, click <strong>Create invite</strong>. ' +
      'Have the visitor send <code>/invite CODE</code> in this chat' +
      (settings.memory?.enabled ? ' after signing in.' : '.') + '</p>'
    : "";
  if (settings.memory?.enabled) {
    return invite + '<div class="chat-connections" role="radiogroup" aria-label="Connection">' +
      '<div class="settings-row chat-choice">' +
      '<label class="settings-key"><input type="radio" name="launchConnection" value="local" aria-describedby="launchLocalHint">Local only</label>' +
      '<span class="settings-val chat-sharing"><span class="panel-note" id="launchLocalHint">Uses this editor’s address. No tunnel required.</span></span></div>' +
      '<div class="settings-row chat-choice">' +
      '<label class="settings-key"><input type="radio" name="launchConnection" value="remote" aria-describedby="launchTunnel">Remote access</label>' +
      '<span class="settings-val chat-sharing" id="launchTunnel">' + visitorTunnelHtml(settings, "launch") + '</span></div></div>' +
      visitorSigninHtml(settings);
  }
  const sharing = settings.running && settings.sharing;
  const disabled = sharing ? "" : ' disabled title="Start the built-in chat server first"';
  return invite + '<div class="settings-row chat-choice" role="group" aria-labelledby="launchLocalLabel">' +
    '<span class="settings-key" id="launchLocalLabel">Local only</span>' +
    `<span class="settings-val chat-sharing"><button type="button" class="btn success" id="launchLocal"${disabled}>Open chat</button></span></div>` +
    remoteAccessHtml(settings, "launch");
}

function visitorSigninHtml(settings, prefix = "launch") {
  const sharing = settings.sharing;
  const disabled = sharing ? "" : ' disabled';
  const accounts = (memoryPage.users || []).filter(user => user.account_label);
  const picker = sharing && accounts.length > 0;
  return `<div class="settings-row"><label class="settings-key" for="${prefix}Account">Visitor sign-in</label>` +
    '<span class="settings-val chat-sharing">' +
    (picker ? '<span class="account-picker">' : "") +
    `<input class="settings-input chat-account" id="${prefix}Account" aria-label="Stable account ID" maxlength="120" autocomplete="off" ` +
    'placeholder="Stable account ID" spellcheck="false"' + disabled +
    (picker ? ` role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="${prefix}Accounts">` +
      `<button class="combobox-toggle" id="${prefix}AccountToggle" type="button" tabindex="-1" ` +
      `aria-label="Choose visitor account" aria-expanded="false" aria-controls="${prefix}Accounts"></button>` +
      `<span class="combobox-options" id="${prefix}Accounts" role="listbox" aria-label="Visitor accounts" hidden>` +
      accounts.map((user, i) => `<button type="button" class="combobox-option" id="${prefix}AccountOption${i}"` +
        ' role="option" tabindex="-1">' + esc(user.account_label) + "</button>").join("") + "</span></span>" : ">") +
    linkLifetimeHtml(prefix, disabled) +
    '<span class="chat-signin-actions">' +
    `<button type="button" class="btn" id="${prefix}Signin"${disabled}>Create sign-in link</button>` +
    `<button type="button" class="btn" id="${prefix}RevokeSignin"${disabled}>Revoke sign-in</button></span>` +
    '<span class="panel-note">' + (sharing
      ? 'Anyone with this link can access the account and its memory. A new link replaces the old one.'
      : 'Visitor sign-in is unavailable.') + '</span>' +
    `<span id="${prefix}SigninStatus" role="status"></span>` +
    chatLinkHtml(prefix) + '</span></div>';
}

function currentSignin(info, selected = info.chatOptions?.connection) {
  const link = info.chatOptions?.signin;
  if (!link) return null;
  if (link.expiresAt <= Date.now() || (link.publicUrl && link.publicUrl !== info.settings?.sharing?.public_url)) {
    delete info.chatOptions.signin;
    return null;
  }
  // Choosing a different connection doesn't replace the visitor's code.
  const connection = link.publicUrl ? "remote" : "local";
  return selected === connection && link.account === info.chatOptions.account?.trim() ? link : null;
}

function openVisitorChat() {
  const info = channelInfo(MEMORY_CHANNEL);
  if (info.settings?.memory?.enabled) {
    const link = currentSignin(info);
    if (link) return openChatPage(link);
    if (chatOptionsDialog) return refreshChatSharing(info);
    return openChatOptions();
  }
  const url = sharedChatUrl(info.settings);
  if (!url && chatOptionsDialog) return refreshChatSharing(info);
  return openChatPage(url);
}

// No target means the explicit local preview. A remote URL or sign-in link
// has already been created, so opening it must never issue another code.
async function openChatPage(target) {
  const info = channelInfo(MEMORY_CHANNEL);
  const conn = session.conn;
  const tab = window.open("about:blank", "_blank");
  if (tab) tab.opener = null;
  try {
    if (!tab) throw new Error("Allow pop-ups to open the Chat viewer.");
    if (target) {
      // Check the tunnel before sending a visitor code to a shared address.
      const settings = await conn.request("get_channel", { channel: MEMORY_CHANNEL });
      if (conn !== session.conn || !session.serverActive) return tab.close();
      info.settings = settings;
      const personal = settings.memory?.enabled;
      const current = personal ? currentSignin(info) : sharedChatUrl(settings);
      if (!settings.builtin || !settings.running || current !== target) {
        tab.close();
        refreshChatSharing(info);
        return openChatOptions();
      }
      tab.location.replace(personal ? target.url : target);
      return;
    }
    const result = await conn.request("open_chat", { channel: MEMORY_CHANNEL });
    tab.location.replace(new URL(result.url, window.location.origin).href);
  } catch (error) {
    tab?.close();
    setState("error", errorText(error));
  }
}

let chatOptionsDialog = null;

function chatOptionsKey(event) {
  if (event.key === "Escape" && !event.defaultPrevented) closeChatOptions();
}

function closeChatOptions() {
  if (!chatOptionsDialog) return;
  document.removeEventListener("keydown", chatOptionsKey);
  chatOptionsDialog.remove();
  chatOptionsDialog = null;
  document.getElementById("app").inert = false;
  refreshChannelSharing();
  document.getElementById("chatOptions").focus();
}

async function openChatOptions() {
  const conn = session.conn;
  const info = channelInfo(MEMORY_CHANNEL);
  if (chatOptionsDialog || !conn || !session.serverActive || workflow.input !== MEMORY_CHANNEL || !info.settings?.builtin) return;
  const dialog = document.createElement("div");
  dialog.className = "confirm";
  dialog.innerHTML =
    '<div class="confirm-card chat-options" role="dialog" aria-modal="true" aria-labelledby="chatOptionsTitle">' +
    '<div class="confirm-title" id="chatOptionsTitle">Open chat' +
    '<button type="button" class="icon-btn" aria-label="Close chat options" title="Close">' + icon("x") + '</button></div>' +
    '<div class="channel-settings"><p class="panel-note" role="status">Loading chat options…</p></div>' +
    '<div class="secrets-error" role="alert"></div></div>';
  chatOptionsDialog = dialog;
  dialog.onclick = event => { if (event.target === dialog) closeChatOptions(); };
  document.addEventListener("keydown", chatOptionsKey);
  document.getElementById("app").inert = true;
  document.body.append(dialog);
  const close = dialog.querySelector("button");
  close.onclick = closeChatOptions;
  close.focus();
  try {
    const settings = await conn.request("get_channel", { channel: MEMORY_CHANNEL });
    if (chatOptionsDialog !== dialog || session.conn !== conn) return;
    info.settings = settings;
    if (!settings.builtin) {
      closeChatOptions();
      renderServerButtons();
      return;
    }
    if (settings.memory?.enabled) {
      await loadMemoryUsers();
      if (chatOptionsDialog !== dialog || session.conn !== conn) return;
    }
    renderChatOptions(dialog, info);
  } catch (error) {
    dialog.querySelector(".channel-settings").replaceChildren();
    dialog.querySelector('[role="alert"]').textContent = errorText(error);
  }
}

function renderChatOptions(dialog, info) {
  const form = dialog.querySelector(".channel-settings");
  const personal = info.settings.memory?.enabled;
  const links = personal ? "remote sign-in links" : "shared links";
  form.innerHTML = '<p class="panel-note" id="chatOptionsNote">New ' + links +
    ' may take a few minutes to work the first time.</p>' + chatOptionsHtml(info.settings);
  showChatOptionsNote(dialog, personal ? info.chatOptions?.connection === "remote" : Boolean(sharedChatUrl(info.settings)));
  wireChatOptions(dialog, info);
}

function showChatOptionsNote(dialog, visible) {
  dialog.querySelector("#chatOptionsNote").hidden = !visible;
  const card = dialog.querySelector('[role="dialog"]');
  if (visible) card.setAttribute("aria-describedby", "chatOptionsNote");
  else card.removeAttribute("aria-describedby");
}

function renderChannelSettings(channel) {
  const about = CHANNELS[channel];
  const { settings, error } = channelInfo(channel);
  const invite = channelInvite && channelInvite.channel === channel ? channelInvite : null;
  const open = settings ? settings.admission === "anyone" : channel === MEMORY_CHANNEL;
  const html = Boolean(settings) && settings.rendering === "html";
  const command = about.inviteCommand || "/start";
  const token = channelToken(channel);
  const senders = settings && settings.allow_from.length
    ? settings.allow_from.join(", ") : "No visitors yet";
  return (about.serviceAddress ? hostingHtml(settings) : "") +
    '<div class="settings-row channel-status"><span class="settings-key">' + icon(about.icon) +
    ' Status</span><span class="settings-val"><span id="channelState-' + channel + '" aria-live="polite">' +
    esc(channelStatus(channel)) + "</span>" +
    ' <button class="icon-btn" id="channelRefresh" type="button" aria-label="Refresh channel and allowed visitors" title="Refresh channel and allowed visitors">' +
    icon("refresh") + "</button></span></div>" +
    (settings?.builtin ? "" : about.secrets.map((role) =>
      '<label class="settings-row"><span class="settings-key">' +
      (role === "SLACK_APP_TOKEN" ? "App token name" : token.charAt(0).toUpperCase() + token.slice(1) + " name") +
      '</span><span class="settings-val">' +
      '<input class="settings-input mono" data-channel-credential="' + role + '" value="' +
      esc(settings?.credentials?.[role] || role) + '" maxlength="48" spellcheck="false"' +
      (!settings || settings.running ? " disabled" : "") + '></span></label>'
    ).join("") +
    (about.serviceAddress ?
    '<label class="settings-row"><span class="settings-key">Chat server address</span><span class="settings-val">' +
      '<input class="settings-input mono" id="channelServiceUrl" value="' + esc(settings?.service_url || "") +
      '" placeholder="HTTPS address of its API" maxlength="2048" spellcheck="false"' +
      (!settings || settings.running ? " disabled" : "") + "></span></label>" : "") +
    '<div class="settings-row"><span class="settings-key">Shared keychain</span>' +
    '<span class="settings-val"><button class="btn" id="channelSecrets" type="button" ' +
    'title="Set ' + about.secrets.join(" and ") + '. Starting the server checks the connection for the selected channel.">' +
    'Manage secrets</button></span></div>') +
    '<div class="settings-row"><label class="settings-key" for="channelAdmission">Who can use this bot</label>' +
    '<span class="settings-val"><select class="settings-input" id="channelAdmission"' +
    (settings ? "" : " disabled") + ">" +
    '<option value="invited"' + (open ? "" : " selected") + ">Invited visitors only</option>" +
    '<option value="anyone"' + (open ? " selected" : "") + ">Anyone who can message it</option></select>" +
    (open ? '<span class="panel-note">The server accepts messages from anyone who can reach this ' +
      channelAccount(channel) + ".</span>" : "") +
    "</span></div>" +
    '<label class="settings-row"><span class="settings-key">Max concurrent chats</span><span class="settings-val">' +
      '<input class="settings-input" id="channelMaxOpen" type="number" min="1" max="1000" required style="max-width:90px" ' +
      'value="' + esc(String(settings?.max_open_chats ?? "")) + '"' + (settings ? "" : " disabled") + "></span></label>" +
    (open ? "" :
    '<div class="settings-row"><span class="settings-key">Allowed visitors</span>' +
    '<span class="settings-val mono">' + esc(senders) + "</span></div>" +
    '<div class="settings-row channel-participants"><label class="settings-key" for="channelLabel">Invite a visitor</label>' +
    '<span class="settings-val"><input class="settings-input" id="channelLabel" ' +
    'placeholder="Name or unit (optional)" maxlength="120" spellcheck="false"> ' +
    '<button class="btn" id="channelCreateInvite" type="button">Create invite</button>' +
    '<span class="panel-note">One use, expires in 7 days.</span>' +
    (invite ? '<div class="channel-invite"><code>' + command + " " +
      esc(invite.code) + '</code> <button class="icon-btn" id="channelCopy" type="button" ' +
      'title="Copy invite command">' + icon("clipboard-text") + '</button><span class="panel-note">' +
      (sharedChatUrl(settings) ? "Copy includes the chat link. " : "") + "Share this once. " + (about.inviteShare || "The recipient sends it to your bot in " + about.label + ".") +
      "</span></div>" : "") +
    "</span></div>") +
    (about.staticOnly && !settings?.builtin ? "" :
    '<div class="settings-row"><label class="settings-key" for="channelRendering">Rendering mode</label>' +
    '<span class="settings-val"><select class="settings-input" id="channelRendering"' +
    (!settings || (settings.builtin && settings.running) ? " disabled" : "") + ">" +
    '<option value="static"' + (html ? "" : " selected") + ">Static</option>" +
    '<option value="html"' + (html ? " selected" : "") + ">Interactive</option></select>" +
    (settings?.builtin ? '<span class="panel-note">Interactive maps use your Mapbox account for routes and tiles. The gateway keeps the key private. Stop the server to change this setting.</span>' : "") +
    "</span></div>") +
    (channel === MEMORY_CHANNEL && settings?.builtin && settings.sharing
      ? '<div id="channelSharing">' + channelSharingHtml(settings) + '</div>' : "") +
    (error ? '<p class="secrets-error">' + esc(error) + "</p>" : "");
}

async function loadChannelSettings(channel) {
  const info = channelInfo(channel);
  if (info.loading || !session.conn) return;
  info.loading = true;
  try {
    const wasRunning = info.settings?.running;
    info.settings = await session.conn.request("get_channel", { channel });
    if (wasRunning && !info.settings.running) delete info.chatOptions;
    if (!info.settings.running) info.liveState = null;
    info.error = "";
  } catch (error) {
    info.error = errorText(error);
  } finally {
    info.loading = false;
    // A task's Interaction menu and Memory tab depend on the Chat server's settings.
    if (["channel", "channels", "settings", "task"].includes(view.panel)) render();
    else if (channel === MEMORY_CHANNEL) renderServerButtons();
  }
}

/** Ask about `channel` if root has not answered about it, and leave a failed one alone. */
function ensureChannelSettings(channel) {
  const info = channelInfo(channel);
  if (!info.settings && !info.error) loadChannelSettings(channel);
}

function loadMissingChannelSettings() {
  for (const channel of Object.keys(CHANNELS)) ensureChannelSettings(channel);
}

/** Ask again about each channel root has already answered about. */
function reloadChannelSettings() {
  for (const channel of Object.keys(CHANNELS)) {
    if (channelInfo(channel).settings) loadChannelSettings(channel);
  }
}

/** Let the admin pick a saved account or enter a new ID verbatim. */
function wireAccountPicker(input, toggle, list, changed) {
  const options = Array.from(list.children);
  let matches = [];
  let active = -1;
  function highlight(index) {
    active = index;
    const selected = matches[index];
    for (const option of options) option.setAttribute("aria-selected", String(option === selected));
    if (selected) {
      input.setAttribute("aria-activedescendant", selected.id);
      selected.scrollIntoView({ block: "nearest" });
    } else input.removeAttribute("aria-activedescendant");
  }
  function show(query = "") {
    matches = options.filter(option => {
      option.hidden = !option.textContent.toLowerCase().includes(query);
      return !option.hidden;
    });
    list.hidden = !matches.length;
    input.setAttribute("aria-expanded", String(!list.hidden));
    toggle.setAttribute("aria-expanded", String(!list.hidden));
    highlight(-1);
  }
  function close() {
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }
  function choose(option) {
    input.value = option.textContent;
    changed();
    close();
  }
  input.onclick = () => { if (list.hidden) show(); };
  input.oninput = () => { changed(); show(input.value.trim().toLowerCase()); };
  input.onblur = close;
  input.onkeydown = event => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (list.hidden) show();
      const step = event.key === "ArrowDown" ? 1 : -1;
      highlight(active < 0 ? (step > 0 ? 0 : matches.length - 1) : (active + step + matches.length) % matches.length);
    } else if (event.key === "Enter" && !list.hidden && active >= 0) {
      event.preventDefault();
      choose(matches[active]);
    } else if (event.key === "Escape" && !list.hidden) {
      event.preventDefault();
      close();
    }
  };
  toggle.onpointerdown = event => event.preventDefault();
  toggle.onclick = () => {
    input.focus();
    if (list.hidden) show();
    else close();
  };
  list.onpointerdown = event => event.preventDefault();
  list.onclick = event => {
    const option = event.target.closest('[role="option"]');
    if (option) choose(option);
  };
}

function refreshChannelSharing() {
  if (view.panel !== "channel" || view.channel !== MEMORY_CHANNEL) return;
  const section = document.getElementById("channelSharing");
  const info = channelInfo(MEMORY_CHANNEL);
  if (!section || !info.settings?.builtin || !info.settings.sharing) return;
  section.innerHTML = channelSharingHtml(info.settings);
  wireChatOptions(section, info, "share");
}

function refreshChatSharing(info) {
  refreshChannelSharing();
  if (chatOptionsDialog) renderChatOptions(chatOptionsDialog, info);
}

function wireVisitorSignin(root, info, controls) {
  const { node, prefix, setBusy, startSharing } = controls;
  const onPage = prefix === "share";
  const account = node("Account");
  const lifetime = node("LinkHours");
  const create = node("Signin");
  const revoke = node("RevokeSignin");
  const field = node("SigninLink");
  const status = node("SigninStatus");
  // The server keeps only a hash. This tab keeps the latest link for
  // the selected account and connection, including links prepared before startup.
  const draft = info.chatOptions;
  draft.connection ??= "local";
  const connection = () => onPage ? "remote" : draft.connection;
  function showLink() {
    const link = currentSignin(info, connection());
    field.value = link?.url || "";
    node("Link").hidden = !link;
    create.classList.toggle("success", !link);
    if (link && link.hours !== draft.linkHours && !status.textContent) {
      status.className = "panel-note";
      status.textContent = `The current link expires ${link.hours} hours after creation. Create a new link for ${draft.linkHours} hours.`;
    }
  }
  lifetime.addEventListener("change", () => {
    status.textContent = "";
    showLink();
  });
  for (const choice of root.querySelectorAll('input[name="launchConnection"]')) {
    choice.checked = choice.value === draft.connection;
    choice.onchange = () => {
      draft.connection = choice.value;
      status.textContent = "";
      showChatOptionsNote(root, choice.value === "remote");
      showLink();
    };
  }
  account.value = draft.account ?? "";
  showLink();
  function changed() {
    status.textContent = "";
    draft.account = account.value;
    if (onPage) draft.connection = "remote";
    showLink();
  }
  async function change(revoking) {
    const id = account.value.trim();
    if (!id) return account.focus();
    if (revoking) {
      root.inert = true;
      const confirmed = await confirmByTyping({
        title: "Revoke sign-in",
        body: "Disable the sign-in link for <b>" + esc(id) + "</b> and sign them out on all devices. Their saved memory stays intact.",
        word: "revoke", action: "Revoke sign-in",
      });
      root.inert = false;
      if (!root.isConnected) return;
      if (!confirmed) return revoke.focus();
    }
    const params = { channel: MEMORY_CHANNEL, account: id };
    if (!revoking) {
      params.connection = connection();
      params.link_hours = draft.linkHours;
    }
    const share = params.connection === "remote" && !info.settings.sharing.public_url;
    status.textContent = share ? "Starting remote access…" : "";
    status.className = "panel-note";
    const conn = session.conn;
    setBusy(true);
    try {
      if (share && !await startSharing()) {
        status.textContent = "";
        return;
      }
      if (conn !== session.conn || draft !== info.chatOptions) return;
      const result = await conn.request(revoking ? "revoke_chat_signin" : "chat_signin", params, true);
      if (conn !== session.conn || draft !== info.chatOptions) return;
      draft.account = id;
      if (revoking) {
        if (draft.signin?.account === id) delete draft.signin;
        status.textContent = "Sign-in revoked for " + id + ".";
      } else {
        const url = new URL(result.url, window.location.origin).href;
        const publicUrl = params.connection === "remote" ? url.split("#", 1)[0] : "";
        draft.connection = params.connection;
        const hours = params.link_hours;
        draft.signin = { account: id, url, publicUrl, hours, expiresAt: Date.now() + hours * 3600 * 1000 };
        status.textContent = "";
      }
      showLink();
    } catch (error) {
      status.className = "secrets-error";
      status.textContent = errorText(error);
    } finally {
      setBusy(false);
      if (!onPage) refreshChannelSharing();
      if (account.isConnected) (field.value ? node("OpenSignin") || node("CopyLink") : account).focus();
    }
  }
  const options = node("Accounts");
  if (options?.childElementCount) wireAccountPicker(account, node("AccountToggle"), options, changed);
  else account.oninput = changed;
  create.onclick = () => change(false);
  revoke.onclick = () => change(true);
}

async function installChatClient(sharing, conn, current) {
  const dialog = document.createElement("dialog");
  dialog.className = "confirm-card";
  dialog.setAttribute("aria-labelledby", "chatClientTitle");
  dialog.setAttribute("aria-describedby", "chatClientDetails");
  const client = esc(sharing.client);
  const provider = esc(sharing.provider);
  dialog.innerHTML =
    `<div class="confirm-title" id="chatClientTitle">Download ${client}?</div>` +
    `<p class="confirm-body" id="chatClientDetails">Remote chat sends visitor traffic through ${provider}. ` +
    `Semagentic will download ${client} ${esc(sharing.install_version)} from ${provider}’s official release, ` +
    "verify it and run it from <b>~/.semagentic/bin/</b> on the host under your account. " +
    "Local chat works without it.</p>" +
    '<div class="confirm-actions"><button class="btn" type="button" autofocus>Cancel</button>' +
    '<button class="btn primary" type="button">Download and continue</button></div>';
  const [cancel, download] = dialog.querySelectorAll("button");
  // Escape should dismiss only this question when opened over Chat options.
  dialog.onkeydown = event => event.stopPropagation();
  document.body.append(dialog);
  try {
    const approved = await new Promise(resolve => {
      dialog.oncancel = event => { event.preventDefault(); resolve(false); };
      cancel.onclick = () => resolve(false);
      download.onclick = () => resolve(true);
      dialog.showModal();
    });
    if (!approved || !current()) return false;
    cancel.disabled = download.disabled = true;
    download.textContent = "Downloading…";
    await conn.request("install_chat_client", {
      channel: MEMORY_CHANNEL, client: sharing.client, version: sharing.install_version, confirmed: true,
    });
    sharing.install_version = "";
    return current();
  } finally {
    dialog.close();
    dialog.remove();
  }
}

function wireChatOptions(root, info, prefix = "launch") {
  if (!info.settings.sharing) return;
  const onPage = prefix === "share";
  const node = name => root.querySelector("#" + prefix + name);
  const form = onPage ? root : root.querySelector(".channel-settings");
  const draft = info.chatOptions ??= {};
  const personal = info.settings.memory?.enabled;
  const lifetime = node("LinkHours");
  if (lifetime) {
    draft.linkHours ??= Number(lifetime.value);
    lifetime.value = String(draft.linkHours);
    lifetime.onchange = () => { draft.linkHours = Number(lifetime.value); };
  }
  const field = node(personal ? "SigninLink" : "PublicUrl");
  clearTimeout(info.sharingTimer);
  const expires = info.settings.sharing.expires_at;
  if (!personal && field && expires) {
    info.sharingTimer = setTimeout(() => {
      if (info.settings?.sharing?.expires_at !== expires) return;
      refreshChatSharing(info);
      if (channelInvite?.channel === MEMORY_CHANNEL && view.panel === "channel") renderDetail();
    }, Math.ceil(expires * 1000 - Date.now()));
  }
  if (field) {
    field.onclick = () => field.select();
    const open = node(personal ? "OpenSignin" : "OpenLink");
    if (open) open.onclick = openVisitorChat;
    const copy = node("CopyLink");
    copy.onclick = () => {
      const url = personal ? currentSignin(info, onPage ? "remote" : draft.connection)?.url : sharedChatUrl(info.settings);
      if (!url || url !== field.value) return refreshChatSharing(info);
      copyText(url, copy);
    };
  }
  function setBusy(busy) {
    draft.busy = busy;
    for (const control of form.querySelectorAll("input, select, button")) control.disabled = busy;
    renderServerButtons();
    if (!busy && !form.isConnected) refreshChannelSharing();
  }
  async function update(method) {
    const conn = session.conn;
    const params = { channel: MEMORY_CHANNEL };
    if (method === "publish_chat") {
      params.mode = remoteMode(info.settings, draft);
      if (params.mode === "permanent") {
        params.hostname = info.settings.sharing.hostname;
        if (!params.hostname) throw new Error("Finish connecting the permanent address before sharing.");
      } else if (!personal) params.link_hours = draft.linkHours;
    }
    if (method === "configure_chat") params.hostname = draft.hostname;
    if (method === "disconnect_chat") params.hostname = info.settings.sharing.hostname;
    if (method === "finish_chat_setup" || method === "cancel_chat_setup") params.setup_id = draft.setup.setup_id;
    const sharing = info.settings.sharing;
    if (sharing.install_version && (method === "configure_chat" || method === "publish_chat")) {
      const current = () => form.isConnected && conn === session.conn &&
        draft === info.chatOptions && sharing === info.settings?.sharing;
      if (!await installChatClient(sharing, conn, current)) return false;
    }
    const result = await conn.request(method, params, Boolean(params.setup_id) || method === "configure_chat");
    if (conn !== session.conn || draft !== info.chatOptions) return false;
    if (method === "configure_chat") {
      draft.setup = result;
      return true;
    }
    delete draft.setup;
    info.settings = result;
    currentSignin(info);
    info.error = "";
    if (channelInvite?.channel === MEMORY_CHANNEL) {
      channelInvite = null;
      if (view.panel === "channel" && view.channel === MEMORY_CHANNEL) renderDetail();
    }
    return true;
  }
  function wireStop() {
    node("StopSharing").onclick = () => change("unpublish_chat");
  }
  async function startSharing() {
    if (!await update("publish_chat")) return false;
    if (!info.settings.sharing?.public_url) throw new Error("Sharing stopped before the sign-in link was ready. Try again.");
    node("Tunnel").innerHTML = visitorTunnelHtml(info.settings, prefix);
    wireStop();
    node("StopSharing").disabled = true;
    return true;
  }
  async function change(method) {
    const trigger = document.activeElement;
    const errorBox = root.querySelector('[role="alert"]');
    errorBox.textContent = "";
    setBusy(true);
    try {
      if (!await update(method)) return;
    } catch (error) {
      errorBox.textContent = errorText(error);
      return;
    } finally {
      setBusy(false);
      if (form.contains(trigger)) trigger.focus();
    }
    if (draft !== info.chatOptions) return;
    refreshChatSharing(info);
    if (root.isConnected) (node("Authorize") || node("Hostname") || node("Publish") ||
      (personal ? node("Account") : node("OpenLink") || node("CopyLink")))?.focus();
  }
  const mode = node("AddressMode");
  if (mode) mode.onchange = () => {
    draft.mode = mode.value;
    draft.connection = "remote";
    refreshChatSharing(info);
    (node("Hostname") || node("AddressMode")).focus();
  };
  const hostname = node("Hostname");
  if (hostname) {
    hostname.oninput = () => { draft.hostname = hostname.value; };
    node("Configure").onclick = () => {
      if (!hostname.value.trim()) return hostname.focus();
      draft.hostname = hostname.value.trim();
      draft.connection = "remote";
      change("configure_chat");
    };
  }
  if (node("FinishSetup")) {
    node("FinishSetup").onclick = () => change("finish_chat_setup");
    node("CancelSetup").onclick = () => change("cancel_chat_setup");
  }
  if (node("Disconnect")) node("Disconnect").onclick = async () => {
    const sharing = info.settings.sharing;
    root.inert = true;
    const confirmed = await confirmByTyping({
      title: "Disconnect permanent address",
      body: `Remove this machine’s tunnel credential for <b>${esc(sharing.hostname)}</b>. ` +
        `Delete the DNS record and tunnel separately in ${esc(sharing.provider)} before reconnecting.`,
      word: "disconnect", action: "Disconnect",
    });
    root.inert = false;
    if (!root.isConnected || sharing !== info.settings.sharing) return;
    if (!confirmed) return node("Disconnect").focus();
    change("disconnect_chat");
  };
  if (node("Publish")) node("Publish").onclick = () => {
    if (personal) draft.connection = "remote";
    change("publish_chat");
  };
  if (node("StopSharing")) wireStop();
  if (personal) {
    wireVisitorSignin(root, info, { node, prefix, setBusy, startSharing });
  } else {
    if (!onPage) node("Local").onclick = () => openChatPage();
  }
  if (draft.busy) setBusy(true);
}

function wireChannelSettings(channel) {
  const info = channelInfo(channel);
  ensureChannelSettings(channel);
  document.getElementById("channelRefresh").onclick = () => loadChannelSettings(channel);
  if (channel === MEMORY_CHANNEL) {
    const hosting = document.getElementById("chatHosting");
    hosting.onchange = async () => {
      hosting.disabled = true;
      try {
        info.settings = await session.conn.request("set_chat_hosting", { channel, builtin: hosting.value === "builtin" });
        info.error = "";
        channelInvite = null;
        await checkGraphProblems(session.conn);
      } catch (error) {
        info.error = errorText(error);
      }
      render();
    };
  }
  const secrets = document.getElementById("channelSecrets");
  if (secrets) secrets.onclick = async () => {
    await manageSecrets();
    await loadChannelSettings(channel);
  };
  document.querySelectorAll("[data-channel-credential]").forEach((input) => {
    input.onchange = async () => {
      try {
        info.settings = await session.conn.request("set_channel_credential", {
          channel, role: input.dataset.channelCredential, name: input.value,
        });
        info.error = "";
      } catch (error) {
        info.error = errorText(error);
      }
      render();
    };
  });
  document.getElementById("channelAdmission").onchange = async (event) => {
    try {
      info.settings = await session.conn.request("set_channel_admission", { channel, admission: event.target.value });
      info.error = "";
    } catch (error) {
      info.error = errorText(error);
    }
    render();
  };
  const rendering = document.getElementById("channelRendering");
  if (rendering) rendering.onchange = async (event) => {
    try {
      info.settings = await session.conn.request("set_channel_rendering", { channel, rendering: event.target.value });
      info.error = "";
    } catch (error) {
      info.error = errorText(error);
    }
    render();
  };
  const address = document.getElementById("channelServiceUrl");
  if (address && CHANNELS[channel].serviceAddress) address.onchange = async () => {
    try {
      info.settings = await session.conn.request("set_channel_service_url", { channel, service_url: address.value });
      info.error = "";
    } catch (error) {
      info.error = errorText(error);
    }
    render();
  };
  document.getElementById("channelMaxOpen").onchange = async (event) => {
    if (!event.target.reportValidity()) return;
    try {
      info.settings = await session.conn.request("set_channel_max_open_chats", {
        channel, max_open_chats: event.target.valueAsNumber,
      });
      info.error = "";
    } catch (error) {
      info.error = errorText(error);
    }
    render();
  };
  const createInvite = document.getElementById("channelCreateInvite");
  if (createInvite) createInvite.onclick = async () => {
    const label = document.getElementById("channelLabel").value.trim();
    try {
      const invite = await session.conn.request("create_channel_invite", { channel, label });
      channelInvite = { channel, code: invite.code };
      info.error = "";
    } catch (error) {
      info.error = errorText(error);
    }
    render();
  };
  const copy = document.getElementById("channelCopy");
  if (copy) copy.onclick = async () => {
    try {
      const url = sharedChatUrl(info.settings);
      await navigator.clipboard.writeText(url ? url + "?chat_invite=" + encodeURIComponent(channelInvite.code) :
        (CHANNELS[channel].inviteCommand || "/start") + " " + channelInvite.code);
    } catch (error) {
      info.error = "Could not copy the invite command. Select the text to copy it.";
      render();
    }
  };
}

/* -- per-visitor memory on the Chat server channel --------------------------- */

// What each outcome root records of a compaction pass is called on screen.
const COMPACTION_OUTCOMES = {
  running: "Running now",
  done: "Last pass finished",
  failed: "Last pass failed",
  stopped: "Last pass was stopped",
  skipped: "Last pass skipped",
  missed: "Last pass missed",
};

/** Task settings and the Visitors panel have independent errors. */
function newMemoryPage() {
  return { users: null, hasMemory: false, loading: false, ...memorySelection(), error: "",
    savingInteraction: false, settingsError: "" };
}
function memorySelection(open = "") {
  return { open, detail: null, profile: null, filter: "", factId: "", preview: true };
}
const memoryPage = newMemoryPage();

/** The schedule compaction starts with when it has none: every day at 3 AM in the browser's time zone. */
function newCompactionSchedule() {
  return { repeat: "day", at: "03:00", timezone: browserTimeZone() };
}

/** The compaction schedule as root holds it, or the one it starts with. */
function compactionSchedule() {
  return channelInfo(MEMORY_CHANNEL).settings.memory.compaction.schedule || newCompactionSchedule();
}

/** Follow the Agent tab unless the admin has selected a separate Compaction model. */
function compactionModelId(task) {
  return channelInfo(MEMORY_CHANNEL).settings.memory.compaction.model || task.agent.model || DEFAULT_MODEL;
}

/** A compaction schedule as the channel's file holds it: only the timing fields its repeat uses. */
function compactionScheduleForFile(schedule) {
  const { name: _name, message: _message, enabled: _enabled, ...timing } =
    scheduleForFile({ every: 1, starting: "", ...schedule, name: "", message: "", enabled: true });
  return timing;
}

function memoryErrorHtml() {
  const error = memoryPage.settingsError || channelInfo(MEMORY_CHANNEL).error;
  return error ? '<p class="secrets-error" id="memoryError" role="alert">' + esc(error) + "</p>" : "";
}

/** The live settings below the task's memory instructions. */
function memorySettingsHtml(task) {
  const settings = channelInfo(MEMORY_CHANNEL).settings;
  const memory = settings.memory;
  const compaction = memory.compaction;
  const option = (value, selected, label) =>
    '<option value="' + esc(value) + '"' + (String(value) === String(selected) ? " selected" : "") + ">" + esc(label) + "</option>";
  return '<div class="prop-grid memory-settings">' +
    '<div class="prop-card"><label class="prop-card-label" for="memoryEmbedding">' + icon("database") + " Embedding model</label>" +
    '<select class="prop-input" id="memoryEmbedding">' + option("", memory.embedding || "", "None (keyword search only)") +
    (settings.embedding_models || []).map((model) =>
      option(model.id, memory.embedding, model.label + (model.secret_present ? "" : " (needs " + model.secret + ")"))).join("") +
    "</select></div>" +
    '<div class="prop-card"><label class="prop-card-label" for="memoryMaxProfile">' + icon("align-left") + " Profile size (characters)</label>" +
    '<input class="prop-input" id="memoryMaxProfile" type="text" inputmode="numeric" value="' +
    esc(formatCount(memory.max_profile_chars)) + '"></div>' +
    '<div class="prop-card"><label class="prop-card-label" for="memoryMaxFacts">' + icon("history") + " Facts per visitor</label>" +
    '<input class="prop-input" id="memoryMaxFacts" type="text" inputmode="numeric" value="' +
    esc(formatCount(memory.max_facts)) + '"></div>' +
    '<div class="prop-card"><div class="prop-card-label">' + icon("cpu") + '<label for="compactionModel">Compaction model</label>' +
    (compaction.model ? '<button type="button" class="link-btn" id="compactionUseAgent">Use agent model</button>' : "") + "</div>" +
    modelPickerHtml("compactionModel", compactionModelId(task)) + "</div>" +
    '<div class="prop-card memory-schedule"><div class="prop-card-label">' + icon("clock") + " Compaction schedule</div>" +
    '<div class="compaction-timing">' + compactionScheduleHtml(compactionSchedule(), option) +
    '<button class="btn" id="compactionRun" type="button"' +
    (session.serverActive ? "" : ' disabled title="Start the server to run memory compaction"') + ">" +
    icon("player-play") + ' Run now</button></div><div class="panel-note" id="compactionStatus">' + compactionStatusHtml() + "</div></div></div>" +
    '<div class="field"><label class="field-label" for="compactionInstructions">' + icon("file-text") + " Compaction instructions (optional)</label>" +
    '<textarea class="field-textarea auto-textarea" id="compactionInstructions" spellcheck="false" ' +
    'placeholder="Describe which facts to merge, keep or remove.">' + esc(compaction.instructions || "") + "</textarea></div>";
}

function compactionScheduleHtml(schedule, option) {
  return '<select class="prop-input" id="compactionRepeat" aria-label="Repeat">' +
    SCHEDULE_REPEATS.map(([value, one]) => option(value, schedule.repeat, "Every " + one)).join("") + "</select>" +
    (schedule.repeat === "week"
      ? ' on <select class="prop-input" id="compactionDay" aria-label="Day of the week">' +
        SCHEDULE_WEEKDAYS.map((day) => option(day, schedule.on, weekdayLabel(day))).join("") + "</select>"
      : "") +
    (schedule.repeat === "month"
      ? ' on day <select class="prop-input" id="compactionDate" aria-label="Day of the month">' +
        Array.from({ length: SCHEDULE_LAST_MONTH_DAY }, (_, day) => option(day + 1, schedule.on, String(day + 1))).join("") + "</select>"
      : "") +
    (scheduleUsesTime(schedule)
      ? ' at <input class="prop-input" id="compactionAt" type="time" aria-label="Time" value="' + esc(schedule.at || "") + '">'
      : "") +
    '<span class="compaction-zone">in <input class="prop-input" id="compactionZone" list="compactionZones" aria-label="Time zone" spellcheck="false" ' +
    'value="' + esc(schedule.timezone) + '"></span>' +
    '<datalist id="compactionZones">' + timeZoneOptions().map((zone) => '<option value="' + esc(zone) + '">').join("") + "</datalist>";
}

/** What root last recorded of the compaction schedule: when it next comes due, and how the last pass went. */
function compactionStatusHtml() {
  const row = scheduleStatus(COMPACTION_SCHEDULE);   // in app.js
  if (!row) return "";
  const zone = compactionSchedule().timezone;
  const parts = [];
  if (row.disabled) {
    parts.push('<span style="color:var(--text-warning)">' + icon("alert-triangle") + " " +
      esc(row.disabled.charAt(0).toUpperCase() + row.disabled.slice(1)) + ".</span> " +
      '<button class="btn" type="button" id="compactionResume">' + icon("refresh") + " Resume</button>");
  } else if (row.next) {
    parts.push("Next pass " + esc(scheduleTime(row.next, zone)) + ".");
  }
  if (row.outcome) {
    parts.push(esc(COMPACTION_OUTCOMES[row.outcome] || row.outcome) +
      (row.detail ? ": " + esc(row.detail) : "") + (row.at ? " · " + esc(whenText(row.at)) : "") + ".");
  }
  return parts.join(" ");
}

function wireCompactionStatus() {
  const resume = document.getElementById("compactionResume");
  if (resume) resume.onclick = () => resumeSchedule(COMPACTION_SCHEDULE);   // in app.js
}

/** Refresh the compaction status in place when root sends an update. */
function paintCompactionStatus() {
  const line = document.getElementById("compactionStatus");
  if (!line || !line.isConnected) return;
  line.innerHTML = compactionStatusHtml();
  wireCompactionStatus();
}

function renderUsersPanel(panel) {
  if (memoryPage.users === null && !memoryPage.error) loadMemoryUsers();
  const scroll = panel.querySelector("#usersBody")?.scrollTop;
  const treeScroll = panel.querySelector("#memoryFiles")?.scrollTop;
  const documentScroll = panel.querySelector("#memoryDocumentBody, #memoryProfile")?.scrollTop;
  const refresh = '<button class="icon-btn" id="memoryUsersRefresh" type="button" title="Refresh visitors" aria-label="Refresh visitors"' +
    (memoryPage.loading ? " disabled" : "") + ">" + icon("refresh") + "</button>";
  const count = memoryPage.users ? " (" + memoryPage.users.length + ")" : "";
  panel.innerHTML = panelHeader("user-check", "Visitors", refresh) +
    '<div class="dt-body" id="usersBody">' +
    '<div class="panel-hdr">Visitor memory' + count + "</div>" +
    (memoryPage.error ? '<p class="secrets-error" role="alert">' + esc(memoryPage.error) + "</p>" : "") +
    '<div class="panel-card">' + memoryUsersHtml() + "</div></div>";
  wireMemoryUsers();
  if (scroll) panel.querySelector("#usersBody").scrollTop = scroll;
  if (treeScroll && memoryPage.detail) panel.querySelector("#memoryFiles").scrollTop = treeScroll;
  if (documentScroll && memoryPage.detail) panel.querySelector("#memoryDocumentBody, #memoryProfile").scrollTop = documentScroll;
}

function memoryUsersHtml() {
  if (memoryPage.users === null) return memoryPage.error ? "" : '<div class="empty">Loading…</div>';
  if (!memoryPage.users.length) return '<div class="empty">No saved visitor memory.</div>';
  return memoryPage.users.map((user) => {
    const open = memoryPage.open === user.user_id;
    const forget = open && memoryPage.detail
      ? '<button class="icon-btn" id="memoryForget" type="button" title="Forget visitor" aria-label="Forget visitor">' +
        icon("trash") + "</button>"
      : "";
    return '<div class="memory-user"><div class="memory-user-header">' +
      '<button class="memory-user-row" type="button" data-memory-user="' + esc(user.user_id) +
      '" aria-expanded="' + open + '">' + icon(open ? "minus" : "plus") +
      '<span class="memory-user-email">' + esc(user.account_label || user.email || user.user_id) + "</span>" +
      '<span class="panel-note">' + user.facts + (user.facts === 1 ? " fact" : " facts") + "</span></button>" +
      forget + "</div>" + (open ? memoryUserHtml() : "") + "</div>";
  }).join("");
}

/** Keep the profile pinned above the searchable list of facts. */
function memoryUserHtml() {
  const detail = memoryPage.detail;
  if (!detail) return memoryPage.error ? "" : '<div class="memory-user-detail empty">Loading…</div>';
  const profileHint = "When the visitor allows memory, the agent reads this summary at the start of each chat and can update it. " +
    "Memory compaction can rebuild it from saved facts.";
  return '<div class="memory-user-detail">' +
    '<div class="code-wrap memory-browser" id="memoryBrowser">' +
    '<div class="code-tree" id="memoryTree"><div class="memory-filter">' +
    '<input class="prop-input" type="search" id="memoryFilter" aria-label="Filter facts" placeholder="Filter facts" spellcheck="false" value="' +
    esc(memoryPage.filter) + '"></div>' +
    '<button class="code-tree-item" type="button" data-memory-doc="" title="' + profileHint + '">' +
    icon("user-check") + '<span class="code-tree-name">Profile</span>' +
    (detail.profile.trim() ? "" : '<span class="memory-profile-empty">Empty</span>') + "</button>" +
    '<div id="memoryFiles"><details open><summary class="code-tree-item folder">' +
    icon("folder") + fileTreeName("Facts (" + detail.facts.length + ")") + "</summary>" +
    '<div class="code-tree-branch" id="memoryFacts">' + memoryFactsHtml() + "</div></details></div></div>" +
    fileTreeDivider("memory") + '<div class="code-editor" id="memoryDocument"></div></div>' +
    '<div class="panel-note" id="memoryFileStatus" role="status"></div>' +
    (detail.unreadable.length
      ? '<div class="panel-note" role="alert">' + icon("alert-triangle") + " Could not read " + esc(detail.unreadable.join(", ")) + "</div>"
      : "") + "</div>";
}

function memoryFactMatches(fact) {
  const query = memoryPage.filter.trim().toLowerCase();
  return !query || [fact.text, fact.category, ...fact.tags].join(" ").toLowerCase().includes(query);
}

function memoryFactsHtml() {
  const facts = memoryPage.detail.facts;
  const matches = facts.filter(memoryFactMatches);
  if (!matches.length) return '<div class="empty">' + (facts.length ? "No matching facts." : "No facts yet.") + "</div>";
  return matches.map(fact => {
    const summary = fact.text.replace(/^#+\s+/, "").replace(/\*\*(.+?)\*\*/g, "$1").replace(/\s+/g, " ").trim();
    return '<button class="code-tree-item" type="button" data-memory-doc="' + esc(fact.id) +
      '" title="' + esc(memoryFactNote(fact)) + '">' +
      icon("file-text") + '<span class="memory-fact-label">' +
      (fact.category ? '<span class="code-tree-name">' + esc(fact.category) + "</span>" : "") +
      '<span class="code-tree-name">' + esc(summary.slice(0, 140)) + "</span></span></button>";
  }).join("");
}

function memoryFactNote(fact) {
  const dates = [fact.occurred_at && "on " + fact.occurred_at, fact.valid_until && "until " + fact.valid_until]
    .filter(Boolean).join(", ");
  return [fact.category, fact.tags.join(", "), dates].filter(Boolean).join(" · ");
}

/** Send `method` to root, and keep what went wrong to show. Null when it failed. */
async function memoryRequest(method, params, errorField = "error") {
  try {
    const result = await session.conn.request(method, params);
    memoryPage[errorField] = "";
    return result;
  } catch (error) {
    memoryPage[errorField] = errorText(error);
    return null;
  }
}

/** Write the changed fields together with the rest of the project's memory settings. */
async function writeMemorySettings(change) {
  const memory = channelInfo(MEMORY_CHANNEL).settings.memory;
  return Boolean(await memoryRequest("set_channel_memory", { memory: { ...memory, ...change } }, "settingsError"));
}

async function saveMemorySettings(change) {
  if (await writeMemorySettings(change)) await loadChannelSettings(MEMORY_CHANNEL);
  render();
}

function saveCompactionSettings(change) {
  return saveMemorySettings({ compaction: { ...channelInfo(MEMORY_CHANNEL).settings.memory.compaction, ...change } });
}

function saveCompactionSchedule(change) {
  const schedule = { ...compactionSchedule(), ...change };
  if (change.repeat) setScheduleRepeat(schedule, change.repeat);
  return saveCompactionSettings({ schedule: compactionScheduleForFile(schedule) });
}

/** Fetch account details only when the admin is looking at Visitors. */
async function refreshVisitorMemory() {
  const conn = session.conn;
  if (!conn) return;
  if (view.panel === "users") return loadMemoryUsers(true);
  try {
    const { has_memory } = await conn.request("has_visitor_memory", {}, true);
    if (session.conn !== conn || memoryPage.hasMemory === has_memory) return;
    memoryPage.hasMemory = has_memory;
    renderSidebarPanels("sbSystem", SYSTEM_PANELS);
  } catch (error) {
    if (session.conn === conn) console.warn("Could not check visitor memory", errorText(error));
  }
}

function setMemoryUsers(users) {
  memoryPage.users = users;
  memoryPage.hasMemory = users.some(user => user.facts > 0 || user.profile_chars > 0);
}

async function loadMemoryUsers(refreshOpen = false) {
  if (memoryPage.loading || !session.conn) return;
  const conn = session.conn;
  memoryPage.loading = true;
  const listing = await memoryRequest("list_memory_users", {});
  if (conn !== session.conn) return;
  if (listing) {
    setMemoryUsers(listing.users);
    const userId = memoryPage.open;
    if (!listing.users.some(user => user.user_id === userId)) {
      Object.assign(memoryPage, memorySelection());
    } else if (refreshOpen) {
      const opened = memoryPage.detail;
      const detail = await memoryRequest("get_user_memory", { user_id: userId });
      if (detail && memoryPage.open === userId && memoryPage.detail === opened) {
        // A draft must still be saved against the revision it was based on.
        if (opened && memoryPage.profile !== null) {
          opened.facts = detail.facts;
          opened.unreadable = detail.unreadable;
        } else {
          memoryPage.detail = detail;
        }
      }
    }
  }
  memoryPage.loading = false;
  if (view.panel === "users") render();
}

async function openMemoryUser(userId) {
  const closing = memoryPage.open === userId;
  Object.assign(memoryPage, memorySelection(closing ? "" : userId));
  render();
  if (closing) return;
  const detail = await memoryRequest("get_user_memory", { user_id: userId });
  if (memoryPage.open === userId) memoryPage.detail = detail;
  render();
}

/** Save against the profile that was opened. Keep the draft visible if another writer got there first. */
async function saveMemoryProfile(userId, profile) {
  const opened = memoryPage.detail;
  try {
    // Keep the profile out of the request log.
    const detail = await session.conn.request("set_user_memory_profile", {
      user_id: userId, profile, profile_revision: opened.profile_revision,
    }, true);
    if (memoryPage.detail !== opened) return;
    memoryPage.error = "";
    memoryPage.detail = detail;
    if (memoryPage.profile === profile) memoryPage.profile = null;
  } catch (error) {
    if (memoryPage.detail !== opened) return;
    if (error.code === "memory.files.profile_changed") {
      const current = await memoryRequest("get_user_memory", { user_id: userId });
      if (!current || memoryPage.detail !== opened) return render();
      memoryPage.detail = { ...current, profileChanged: true };
      memoryPage.profile ??= profile;
    }
    memoryPage.error = errorText(error);
    return render();
  }
  if (view.panel === "users") render();
  loadMemoryUsers();
}

function wireMemorySettings(task) {
  const byId = (id) => document.getElementById(id);
  const consent = byId("memoryConsent");
  const restore = byId("consentDefault");
  const defaultMessage = channelInfo(MEMORY_CHANNEL).settings.default_consent_message;
  resizeFieldTextarea(consent);
  consent.oninput = () => {
    restore.hidden = consent.value.trim() === defaultMessage;
    resizeFieldTextarea(consent);
  };
  consent.onblur = (event) => {
    if (event.relatedTarget === restore) return;
    const text = consent.value.trim() || defaultMessage;
    const current = channelInfo(MEMORY_CHANNEL).settings.memory.consent_message || defaultMessage;
    if (text !== current) return saveMemorySettings({ consent_message: text });
    consent.value = text;
    consent.oninput();
  };
  restore.onclick = () => saveMemorySettings({ consent_message: "" });
  byId("memoryEmbedding").onchange = (event) => saveMemorySettings({ embedding: event.target.value });
  byId("memoryMaxProfile").onchange = (event) => saveMemorySettings({ max_profile_chars: parseCount(event.target.value) });
  byId("memoryMaxFacts").onchange = (event) => saveMemorySettings({ max_facts: parseCount(event.target.value) });
  const instructions = byId("compactionInstructions");
  resizeFieldTextarea(instructions);
  instructions.oninput = () => resizeFieldTextarea(instructions);
  instructions.onchange = () => saveCompactionSettings({ instructions: instructions.value });
  wireCompactionSchedule(task);
  byId("compactionRun").onclick = async () => {
    // The pass reads the saved memory prompt and the Agent model from the workflow.
    try {
      await saveWorkflow(session.conn);
    } catch (error) {
      memoryPage.settingsError = errorText(error);
      return render();
    }
    const result = await memoryRequest("run_schedule_now", { name: COMPACTION_SCHEDULE }, "settingsError");
    if (result) setState("idle", result.started ? "Memory compaction started" : "Memory compaction is already running");   // in app.js
    render();
  };
  wireCompactionStatus();
}

function wireCompactionSchedule(task) {
  const byId = (id) => document.getElementById(id);
  byId("compactionRepeat").onchange = (event) => saveCompactionSchedule({ repeat: event.target.value });
  const day = byId("compactionDay");
  if (compactionSchedule().repeat === "week") day.onchange = (event) => saveCompactionSchedule({ on: event.target.value });
  const date = byId("compactionDate");
  if (compactionSchedule().repeat === "month") date.onchange = (event) => saveCompactionSchedule({ on: Number(event.target.value) });
  const at = byId("compactionAt");
  if (scheduleUsesTime(compactionSchedule())) at.onchange = (event) => {
    if (event.target.value) saveCompactionSchedule({ at: event.target.value });
  };
  byId("compactionZone").onchange = (event) => saveCompactionSchedule({ timezone: event.target.value.trim() });
  const choose = (model) => saveCompactionSettings({ model: model === task.agent.model ? "" : model });
  const useAgent = byId("compactionUseAgent");
  if (useAgent) useAgent.onclick = () => choose("");
  const local = wireModelPicker(byId("compactionModel"), () => compactionModelId(task), choose);
  local.input.onblur = (event) => {
    if (event.relatedTarget === byId("engineBtn") || event.relatedTarget === byId("compactionModel")) return;
    const id = local.modelId();
    byId("modelCustom").hidden = true;
    if (id && id !== compactionModelId(task)) return choose(id);
  };
  local.input.onkeydown = (event) => {
    if (event.key !== "Enter" && event.key !== "Escape") return;
    event.preventDefault();
    if (event.key === "Escape") local.input.value = "";
    local.input.blur();
  };
}

function markMemorySelection() {
  document.querySelectorAll("[data-memory-doc]").forEach(button => {
    const active = button.dataset.memoryDoc === memoryPage.factId;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
  });
}

function editMemoryProfile(pane) {
  const { detail, open } = memoryPage;
  pane.innerHTML = '<div class="code-filename document-filename"><label for="memoryProfile">profile.md</label>' +
    '<button class="btn" type="button" id="memoryCancelProfile">Cancel</button>' +
    '<button class="btn primary" type="button" id="memorySaveProfile">Save profile</button></div>' +
    (detail.profileChanged ? '<div class="memory-conflict"><div class="field-label">Current saved profile</div>' +
      esc(detail.profile || "(Empty)") + "</div>" : "") +
    '<textarea id="memoryProfile" class="field-textarea" spellcheck="false"></textarea>';
  const field = el("memoryProfile");
  field.value = memoryPage.profile;
  field.oninput = () => { memoryPage.profile = field.value; };
  el("memorySaveProfile").onclick = () => saveMemoryProfile(open, field.value);
  el("memoryCancelProfile").onclick = () => {
    memoryPage.profile = null;
    detail.profileChanged = false;
    memoryPage.error = "";
    render();
    el("memoryEditProfile").focus();
  };
}

/** Fetch the original YAML and Markdown only for the selected raw fact. */
async function paintMemoryFile(fact) {
  const path = fact ? "facts/" + fact.id + ".md" : "profile.md";
  const preview = memoryPage.preview;
  const status = el("memoryFileStatus");
  status.textContent = "";
  if (preview || !fact || fact.markdown !== undefined) {
    const text = !fact ? memoryPage.detail.profile : preview ? fact.text : fact.markdown;
    paintDocument("memory", path, { text, preview });
    return;
  }
  const body = el("memoryDocumentBody");
  const toggle = el("memoryMarkdown");
  paintDocument("memory", path, { text: "" });
  toggle.disabled = true;
  status.textContent = "Loading document…";
  try {
    const result = await session.conn.request("read_user_memory_fact", { user_id: memoryPage.open, fact_id: fact.id }, true);
    if (!body.isConnected) return;
    // A refresh replaces the fact objects, including any cached raw text.
    fact.markdown = result.text;
    status.textContent = "";
    paintDocument("memory", path, { text: result.text });
  } catch (error) {
    if (body.isConnected) status.textContent = errorText(error);
  } finally {
    toggle.disabled = false;
  }
}

function showMemoryDocument() {
  const pane = el("memoryDocument");
  const fact = memoryPage.detail.facts.find(item => item.id === memoryPage.factId && memoryFactMatches(item));
  if (!fact && memoryPage.factId) {
    memoryPage.factId = "";
    memoryPage.preview = true;
  }
  markMemorySelection();
  if (!fact && memoryPage.profile !== null) {
    el("memoryFileStatus").textContent = "";
    return editMemoryProfile(pane);
  }
  const action = fact ? "" :
    '<button class="icon-btn" type="button" id="memoryEditProfile" title="Edit profile" aria-label="Edit profile">' + icon("file-pencil") + "</button>";
  pane.innerHTML = documentPane("memory", action);
  if (!fact) {
    el("memoryEditProfile").onclick = () => {
      memoryPage.profile = memoryPage.detail.profile;
      memoryPage.preview = true;
      showMemoryDocument();
      el("memoryProfile").focus();
    };
  }
  el("memoryMarkdown").onclick = () => {
    memoryPage.preview = !memoryPage.preview;
    paintMemoryFile(fact);
  };
  paintMemoryFile(fact);
}

function wireMemoryUsers() {
  const byId = (id) => document.getElementById(id);
  byId("memoryUsersRefresh").onclick = () => loadMemoryUsers(true);
  document.querySelectorAll("[data-memory-user]").forEach((row) => {
    row.onclick = () => openMemoryUser(row.dataset.memoryUser);
  });
  if (!memoryPage.detail) return;
  const userId = memoryPage.open;
  wireFileTreeDivider("memory");
  showMemoryDocument();
  byId("memoryTree").onclick = (event) => {
    const item = event.target.closest("[data-memory-doc]");
    if (!item || item.dataset.memoryDoc === memoryPage.factId) return;
    memoryPage.factId = item.dataset.memoryDoc;
    memoryPage.preview = true;
    showMemoryDocument();
  };
  const filter = byId("memoryFilter");
  filter.oninput = () => {
    memoryPage.filter = filter.value;
    byId("memoryFacts").innerHTML = memoryFactsHtml();
    byId("memoryFiles").querySelector("details").open = true;
    if (memoryPage.factId) showMemoryDocument();
  };
  byId("memoryForget").onclick = async () => {
    const sure = await confirmByTyping({   // in app.js
      title: "Forget visitor",
      body: "Ends this visitor's open chats and permanently deletes their profile and facts." +
        (memoryPage.detail.user?.account_label ? " Use Revoke sign-in in Chat server settings to disable their link." : ""),
      word: "forget",
      action: "Forget visitor",
    });
    if (!sure) return;
    const listing = await memoryRequest("forget_user_memory", { user_id: userId });
    if (listing) {
      setMemoryUsers(listing.users);
      Object.assign(memoryPage, memorySelection());
    }
    render();
  };
}

/* -- the egress allowlist ------------------------------------------------- */

/** The hosts this workflow's tasks may reach, as a list that grows.
 *
 * A list of boxes rather than one comma-separated box, so each host is added,
 * edited and removed on its own.
 */
/* -- MCP servers ---------------------------------------------------------- */

// What every MCP tool's name starts with, as `semagentic/mcp/spec.py` writes it.
const MCP_TOOL_PREFIX = "mcp__";

// The two rows a server can be in a task's tool menu: one that opens the menu
// of the server's tools, and one that opens the server's page instead. No
// tool's name can start with either: a tool's name has no colon.
const MCP_SERVER_CHOICE = "server:";
const MCP_REVIEW_CHOICE = "review:";

/** What root last said about the MCP servers, or why it did not load.
 *
 * Each server's page keeps its own state, by server name, for as long as this
 * tab is attached to the project. Leaving the page and coming back shows it as
 * it was left.
 *
 * `reviews` holds each server's last review: the tools it offers now, shown so
 * the admin can approve them. `drafts` holds each server page's fields as typed
 * and not yet saved, and the page is drawn from them rather than from what is
 * stored. Saving a server drops both of its own, because the review was of the
 * settings it had before.
 */
const mcp = { servers: null, error: "", loading: false, problem: "", busy: "", reviews: {}, drafts: {} };

function forgetMcpServers() {
  Object.assign(mcp, { servers: null, error: "", loading: false, problem: "", busy: "", reviews: {}, drafts: {} });
}

function mcpServer(name) {
  return (mcp.servers || []).find((server) => server.name === name) || null;
}

function isMcpTool(name) {
  return String(name).startsWith(MCP_TOOL_PREFIX);
}

/** The server in an MCP tool's name: `acme` in `mcp__acme__search`. */
function mcpToolServer(name) {
  return String(name).slice(MCP_TOOL_PREFIX.length).split("__")[0];
}

/** The server's own name for an MCP tool: `search` in `mcp__acme__search`. */
function mcpRemoteName(name) {
  return String(name).slice(MCP_TOOL_PREFIX.length + mcpToolServer(name).length + 2);
}

function toolCount(count) {
  return count + " tool" + (count === 1 ? "" : "s");
}

/** How many of `server`'s approved tools `task` has, as a row or a tag says it.
 *
 * "10 tools" when it has none of them, "3 of 10 tools", or "all 10 tools".
 */
function mcpGrantCount(task, server) {
  const total = server.tools.length;
  const granted = server.tools.filter((tool) => task.agent.tools.includes(tool.name)).length;
  if (!granted) return toolCount(total);
  return (granted < total ? granted + " of " : "all ") + toolCount(total);
}

/** The one tag a task's tools from the server `name` are drawn as. Clicking it removes them all.
 *
 * One tag however many of the server's tools the task has, with the number in
 * it and their names in its tooltip. Which ones is set in the server's menu,
 * under the task's `+`.
 */
function mcpServerTag(task, name) {
  const server = mcpServer(name);
  const usable = server && server.approved && server.tools.some((tool) => task.agent.tools.includes(tool.name));
  // Said only once the servers have loaded, so a tag is not marked while the
  // answer is still on its way.
  const unusable = mcp.servers && !usable;
  const swatch = toolSwatch(MCP_TOOL_PREFIX);
  // The tooltip names the tools the task has, one to a line, by the server's
  // own names for them: the tag shows only how many.
  const granted = usable
    ? server.tools.filter((tool) => task.agent.tools.includes(tool.name)).map((tool) => mcpRemoteName(tool.name))
    : [];
  const title = unusable
    ? "No approved MCP server offers these tools, so the task cannot call them. Click to remove"
    : granted.join("\n") + (granted.length ? "\n\n" : "") + "Click to remove";
  return (
    '<span class="tool-tag' + (unusable ? " tool-unapproved" : "") + '" data-removable data-mcp-server="' + esc(name) +
    '" title="' + esc(title) + '" ' +
    'style="background:' + swatch.bg + ";color:" + swatch.fg + '">' + icon(swatch.icon) +
    esc(name + (usable ? " (" + mcpGrantCount(task, server) + ")" : "")) + "</span>"
  );
}

/** The second menu of a task's tool picker: `server`'s approved tools, each a box to tick.
 *
 * A task is given the tools ticked here and no others, so its `allowed_tools`
 * names only what it needs. The first row ticks or unticks all of them.
 */
function openMcpToolMenu(anchor, task, server) {
  const names = server.tools.map((tool) => tool.name);
  const has = (name) => task.agent.tools.includes(name);
  // The first row's value. No tool has it: every tool's name starts with the prefix.
  const everyTool = "";
  const choices = [
    { heading: server.name },
    { value: everyTool, label: "All " + toolCount(names.length), checked: () => names.every(has) },
    ...server.tools.map((tool, i) => ({
      value: tool.name,
      label: mcpRemoteName(tool.name),
      title: oneLine(tool.description),
      checked: () => has(tool.name),
      divider: i === 0,
    })),
  ];
  openDropdown(anchor, choices, (value) => {
    const rows = value === everyTool ? names : [value];
    if (rows.every(has)) {
      task.agent.tools = task.agent.tools.filter((name) => !rows.includes(name));
    } else {
      task.agent.tools.push(...rows.filter((name) => !has(name)));
    }
    renderAgentTab(task);
  }, null, true);
}

async function loadMcpServers() {
  if (mcp.loading || !session.conn) return;
  mcp.loading = true;
  try {
    mcp.servers = (await session.conn.request("list_mcp_servers", {})).servers || [];
    mcp.error = "";
  } catch (error) {
    mcp.error = errorText(error);
  } finally {
    mcp.loading = false;
    // The sidebar marks a server waiting for review, so it is redrawn whatever
    // page is open.
    if (view.panel === "mcp" || view.panel === "mcpServer" || view.panel === "task") render();
    else renderSidebar();
  }
}

/** Ask once. A list that failed to load is left alone until the page is opened again. */
function loadMissingMcpServers() {
  if (!mcp.servers && !mcp.error) loadMcpServers();
}

function selectMcpServer(name) {
  if (view.mcpServer !== name) mcp.problem = "";
  view.mcpServer = name;
  selectPanel("mcpServer");
}

/** Send one MCP request, and show its refusal on the page it was made from. */
async function mcpRequest(method, params, label) {
  if (!session.conn || mcp.busy) return null;
  mcp.busy = label;
  mcp.problem = "";
  render();
  try {
    return await session.conn.request(method, params);
  } catch (error) {
    mcp.problem = errorText(error);
    return null;
  } finally {
    mcp.busy = "";
    render();
  }
}

/** The mark on the sidebar's MCP servers row while a server waits to be reviewed, or "". */
function mcpReviewFlag() {
  const waiting = (mcp.servers || []).filter((server) => !server.approved).length;
  if (!waiting) return "";
  const title = waiting === 1 ? "1 MCP server needs review" : waiting + " MCP servers need review";
  return '<span class="sb-flag" title="' + title + '">' + icon("eye") + "</span>";
}

function mcpStatus(server) {
  return server.approved ? "Approved · " + toolCount(server.tools.length) : "Needs review";
}

/** A name to suggest for the server at `url`: `skiplagged` for mcp.skiplagged.com. Blank when the host suggests none. */
function mcpNameFromUrl(url) {
  let host = "";
  try {
    host = new URL(url).hostname;
  } catch (error) {
    return "";
  }
  // An IP address has no label that names the server.
  if (!host || host.includes(":") || /^[\d.]+$/.test(host)) return "";
  const labels = host.split(".").filter(Boolean);
  const label = labels[Math.max(labels.length - 2, 0)] || "";
  return label.toLowerCase().replace(/[^a-z0-9-]/g, "-").replace(/^-+/, "").slice(0, 24);
}

function renderMcpPanel(panel) {
  const servers = mcp.servers || [];
  panel.innerHTML = panelHeader(MCP_ICON, "MCP servers") +
    '<div class="dt-body">' +
    '<p class="panel-note">An MCP server hosts external tools that can be used by an agent to complete a task. ' +
    "Tools exposed by the server must be reviewed and approved before use.</p>" +
    (mcp.error ? '<p class="secrets-error">' + esc(mcp.error) + "</p>" : "") +
    (servers.length
      ? servers.map((server) =>
          '<button class="channel-row" data-open-mcp="' + esc(server.name) + '" type="button">' +
          icon(MCP_ICON) + "<span>" + esc(server.name) + '</span><span class="panel-note mono" style="margin:0">' +
          esc(server.host) + '</span><span class="channel-state' + (server.approved ? "" : " btn success") + '">' +
          esc(mcpStatus(server)) + "</span>" +
          (server.approved ? icon("check", "approved") : icon("arrow-bar-right")) + "</button>").join("")
      : '<div class="empty" style="padding:8px">' + (mcp.servers ? "No servers yet." : "Loading…") + "</div>") +
    '<div class="panel-card">' +
    '<div class="settings-row"><label class="settings-key" for="mcpNewUrl">' + icon("plug") + ' Server URL</label><span class="settings-val">' +
    '<input class="settings-input mono" id="mcpNewUrl" spellcheck="false" ' +
    'placeholder="the server\'s HTTPS address"></span></div>' +
    '<div class="settings-row"><label class="settings-key" for="mcpNewName">' + icon("file-text") + ' Name</label><span class="settings-val">' +
    '<input class="settings-input mono" id="mcpNewName" spellcheck="false" maxlength="24" ' +
    'placeholder="acme" style="max-width:240px">' +
    '<span class="panel-note" style="margin:0 0 0 8px">Letters, digits and -. Saved in lowercase.</span></span></div>' +
    '<div class="settings-row"><span class="settings-key"></span><span class="settings-val">' +
    '<button class="btn success" id="mcpAdd" type="button"' +
    (mcp.busy || session.serverActive || session.serverTransition ? " disabled" : "") + ">" +
    icon("plus") + " Add MCP server</button>" +
    (session.serverActive || session.serverTransition
      ? '<span class="panel-note">Stop the server before adding an MCP server.</span>' : "") +
    "</span></div>" +
    (mcp.problem ? '<p class="secrets-error">' + esc(friendlyError(mcp.problem)) + "</p>" : "") +
    "</div></div>";

  panel.querySelectorAll("[data-open-mcp]").forEach((row) => {
    row.onclick = () => selectMcpServer(row.dataset.openMcp);
  });
  // The name follows the URL until the admin types one of their own, and again
  // once they clear it.
  const newName = document.getElementById("mcpNewName");
  let suggestName = true;
  newName.oninput = () => {
    suggestName = newName.value === "";
  };
  document.getElementById("mcpNewUrl").oninput = (e) => {
    if (suggestName) newName.value = mcpNameFromUrl(e.target.value.trim());
  };
  document.getElementById("mcpAdd").onclick = async () => {
    const name = newName.value.trim();
    const url = document.getElementById("mcpNewUrl").value.trim();
    const saved = await mcpRequest("save_mcp_server", { name, url }, "saving");
    if (!saved) return;
    await loadMcpServers();
    selectMcpServer(saved.name);
  };
  loadMissingMcpServers();
}

/** The names of a tool's arguments, as its schema lists them. */
function mcpArguments(schema) {
  const properties = schema && typeof schema.properties === "object" && schema.properties ? schema.properties : {};
  const required = new Set(Array.isArray(schema && schema.required) ? schema.required : []);
  return Object.keys(properties).map((name) => name + (required.has(name) ? "" : "?")).join(", ");
}

/** Tools as a server's page lists them: each one's name, its arguments, and the text a model reads.
 *
 * The text is left empty here and filled by `fillMcpToolTexts` once the rows
 * are in the page, because it is drawn as DOM nodes rather than as markup.
 */
function mcpToolRows(tools) {
  return tools.map((tool, i) =>
    '<div class="mcp-tool"><button class="icon-btn mcp-tool-copy" data-copy-tool="' + i + '" type="button" ' +
    'title="Copy this tool\'s name, arguments and description">' + icon("clipboard-text") + "</button>" +
    '<div class="mcp-tool-name">' + esc(tool.name) +
    (mcpArguments(tool.input_schema) ? '<span class="mcp-tool-args">(' + esc(mcpArguments(tool.input_schema)) + ")</span>" : "") +
    '</div><div class="mcp-tool-text markdown" data-tool-text="' + i + '"></div></div>').join("");
}

/** The tools a server's page lists: the review on screen, or else the approved ones. */
function mcpShownTools(server) {
  if (mcp.reviews[server.name]) return mcp.reviews[server.name].tools;
  return server.approved ? server.tools : [];
}

/** Draw each listed tool's description into its row.
 *
 * A server writes its descriptions for a model, often in markdown. They are
 * drawn by `renderMarkdown`, which builds DOM nodes and never markup from the
 * text, so a description cannot put HTML or script into the page.
 */
function fillMcpToolTexts(panel, tools) {
  panel.querySelectorAll("[data-tool-text]").forEach((box) => {
    const tool = tools[Number(box.dataset.toolText)];
    box.append(tool && tool.description ? renderMarkdown(tool.description) : document.createTextNode("No description."));
    if (tool && tool._meta && tool._meta.ui) {
      const note = document.createElement("p");
      note.textContent = "Interactive UI: " + tool._meta.ui.resourceUri +
        (tool._meta.ui.resourceUri === "ui://mapbox/map-app/index.html"
          ? " (read-only Mapbox app; browser connects to api.mapbox.com and events.mapbox.com)"
          : " (not supported by this viewer)");
      box.append(note);
    }
  });
  // What is copied is the description as the server wrote it, under the
  // tool's name and arguments, so it pastes as the text a model is given.
  panel.querySelectorAll("[data-copy-tool]").forEach((button) => {
    const tool = tools[Number(button.dataset.copyTool)];
    if (!tool) return;
    const args = mcpArguments(tool.input_schema);
    button.onclick = () =>
      copyText(tool.name + (args ? "(" + args + ")" : "") + "\n\n" + (tool.description || ""), button);   // in app.js
  });
}

/** The approved tools of `server`, shown whenever its page is open and no review is. */
function renderMcpApproved(server) {
  if (!server.approved) return "";
  return '<div class="panel-hdr">Approved tools</div>' +
    '<p class="panel-note">What a model is told about each tool, as you approved it. ' +
    "<strong>Review tools</strong> shows what the server offers now.</p>" +
    '<div class="panel-card">' + (mcpToolRows(server.tools) || '<div class="empty">This server offers no tools.</div>') +
    "</div>";
}

function renderMcpReview(server) {
  const review = mcp.reviews[server.name];
  if (!review) return renderMcpApproved(server);
  const tools = mcpToolRows(review.tools);
  const skipped = (review.skipped || []).map((item) =>
    '<div class="mcp-tool"><div class="mcp-tool-name">' + esc(item.name) + "</div>" +
    '<div class="mcp-tool-text">Left out: ' + esc(item.reason) + "</div></div>").join("");
  return '<div class="panel-hdr">Tools this server offers now</div>' +
    '<p class="panel-note">A model reads each description as part of its instructions. Approve them only if ' +
    "every one says what you expect of this server.</p>" +
    '<div class="panel-card">' + (tools || '<div class="empty">This server offers no tools.</div>') + skipped + "</div>" +
    (review.approved
      ? '<p class="panel-note" style="margin-top:8px">These are the tools you approved.</p>'
      : '<button class="btn success" id="mcpApprove" type="button"' +
        (mcp.busy || session.serverActive || session.serverTransition ? " disabled" : "") + ">" +
        "Approve these " + review.tools.length + " tool" + (review.tools.length === 1 ? "" : "s") + "</button>");
}

function renderMcpServerPanel(panel, name) {
  const server = mcpServer(name);
  if (!server) {
    panel.innerHTML = panelHeader(MCP_ICON, name || "MCP server") +
      '<div class="dt-body"><button class="link-btn" id="backToMcp" type="button">' + icon("arrow-left") +
      " MCP servers</button>" +
      '<div class="empty" style="padding:8px">' + esc(mcp.error || (mcp.servers ? "There is no such server." : "Loading…")) +
      "</div></div>";
    document.getElementById("backToMcp").onclick = () => selectPanel("mcp");
    loadMissingMcpServers();
    return;
  }
  const local = server.host === "localhost" || server.host === "127.0.0.1" || server.host === "::1";
  const shown = mcp.drafts[server.name] || server;
  const reviewLocked = session.serverActive || session.serverTransition;
  const secretState = !server.secret ? ""
    : server.secret_present ? "Stored in the keychain." : "Not stored yet. Add it under Custom in Manage secrets.";
  panel.innerHTML = panelHeader(MCP_ICON, server.name) +
    '<div class="dt-body"><button class="link-btn" id="backToMcp" type="button">' + icon("arrow-left") +
    " MCP servers</button>" +
    '<div class="channel-guide"><div class="channel-guide-title">Set up this server</div><ol>' +
    "<li>If the server needs an API key, store it under <strong>Custom</strong> in <strong>Manage secrets</strong> " +
    "and enter its name below.</li>" +
    (local ? "" :
      "<li>Add <code>" + esc(server.host) + "</code> under Workflow &gt; Allowed hosts. " +
      "It is not added for you.</li>") +
    "<li><strong>Review tools</strong>, read what the server offers, and approve it.</li>" +
    "<li>Under a task's <strong>Tools</strong>, pick this server and tick the tools the task needs.</li></ol>" +
    "<p>Every argument a task passes to one of these tools is sent to " + esc(server.host) + ".</p></div>" +
    '<div class="panel-hdr">Server settings</div>' +
    '<div class="panel-card">' +
    '<div class="settings-row"><span class="settings-key">' + icon("check") + ' Status</span><span class="settings-val">' +
    esc(mcpStatus(server)) + "</span></div>" +
    '<div class="settings-row"><label class="settings-key" for="mcpUrl">' + icon("plug") + ' Server URL</label>' +
    '<span class="settings-val settings-controls">' +
    '<input class="settings-input mono" id="mcpUrl" spellcheck="false" value="' + esc(shown.url) + '">' +
    '<button class="btn" id="mcpAllowedHosts" type="button" style="flex:none;white-space:nowrap" ' +
    'title="Open the workflow\'s allowed hosts">Allowed hosts</button></span></div>' +
    '<div class="settings-row"><label class="settings-key" for="mcpSecret">' + icon("lock") + ' Secret</label><span class="settings-val">' +
    '<input class="settings-input mono" id="mcpSecret" spellcheck="false" maxlength="48" ' +
    'placeholder="none — the name of a custom secret" style="max-width:320px" value="' + esc(shown.secret) + '"> ' +
    '<button class="btn" id="mcpSecrets" type="button">Manage secrets</button>' +
    (secretState ? '<span class="panel-note" style="display:block;margin:5px 0 0">' + esc(secretState) + "</span>" : "") +
    "</span></div>" +
    '<div class="settings-row"><label class="settings-key" for="mcpHeader">' + icon("arrow-bar-to-right") + ' Header</label><span class="settings-val">' +
    '<input class="settings-input mono" id="mcpHeader" spellcheck="false" maxlength="64" ' +
    'placeholder="Authorization: Bearer — or name another header" style="max-width:420px" value="' +
    esc(shown.header) + '"></span></div>' +
    '<div class="settings-row"><label class="settings-key" for="mcpQuery">' + icon("code") + ' Query parameter</label><span class="settings-val">' +
    '<input class="settings-input mono" id="mcpQuery" spellcheck="false" maxlength="64" ' +
    'placeholder="none — or a URL query parameter, such as apiKey" style="max-width:420px" value="' +
    esc(shown.query || "") + '">' +
    '<span class="panel-note" style="display:block;margin:5px 0 0">For a server that takes its API key in the URL, ' +
    "the key is added as a URL query parameter.</span></span></div>" +
    '<div class="settings-row"><span class="settings-key"></span><span class="settings-val">' +
    '<button class="btn" id="mcpSave" type="button"' + (mcp.busy || reviewLocked ? " disabled" : "") + ">Save</button> " +
    '<button class="btn success" id="mcpReview" type="button"' + (mcp.busy || reviewLocked ? " disabled" : "") + ">" +
    (mcp.busy === "reviewing" ? "Reviewing…" : "Review tools") + "</button> " +
    '<button class="btn danger" id="mcpRemove" type="button"' + (mcp.busy ? " disabled" : "") + ">Remove server</button>" +
    '<span class="panel-note" style="display:block;margin:5px 0 0">' +
    (reviewLocked ? "Stop the server before changing settings, reviewing or approving tools."
      : "Changing the URL or the secret withdraws the approval, and the server has to be reviewed again.") + "</span>" +
    "</span></div>" +
    (mcp.problem ? '<p class="secrets-error">' + esc(friendlyError(mcp.problem)) + "</p>" : "") +
    "</div>" +
    renderMcpReview(server) +
    "</div>";

  fillMcpToolTexts(panel, mcpShownTools(server));
  document.getElementById("backToMcp").onclick = () => selectPanel("mcp");
  document.getElementById("mcpAllowedHosts").onclick = () => selectPanel("allowlist");
  document.getElementById("mcpSecrets").onclick = async () => {
    await manageSecrets();   // in app.js
    loadMcpServers();
  };
  const fields = () => ({
    name: server.name,
    url: document.getElementById("mcpUrl").value.trim(),
    secret: document.getElementById("mcpSecret").value.trim(),
    header: document.getElementById("mcpHeader").value.trim(),
    query: document.getElementById("mcpQuery").value.trim(),
  });
  ["mcpUrl", "mcpSecret", "mcpHeader", "mcpQuery"].forEach((id) => {
    document.getElementById(id).oninput = () => {
      mcp.drafts[server.name] = fields();
    };
  });
  const save = async () => {
    mcp.drafts[server.name] = fields();
    const saved = await mcpRequest("save_mcp_server", mcp.drafts[server.name], "saving");
    if (!saved) return false;
    delete mcp.drafts[server.name];
    delete mcp.reviews[server.name];
    await loadMcpServers();
    return true;
  };
  document.getElementById("mcpSave").onclick = save;
  document.getElementById("mcpReview").onclick = async () => {
    // A review is of the saved settings, so settings changed on screen are
    // saved first, and a refused save is shown instead of a review.
    const typed = fields();
    const changed = ["url", "secret", "header", "query"].some((key) => typed[key] !== (server[key] || ""));
    if (changed && !(await save())) return;
    const review = await mcpRequest("review_mcp_server", { name: server.name }, "reviewing");
    if (!review) return;
    mcp.reviews[server.name] = review;
    render();
  };
  document.getElementById("mcpRemove").onclick = async () => {
    const removed = await mcpRequest("remove_mcp_server", { name: server.name }, "removing");
    if (!removed) return;
    // Root has taken the server's tools out of every task on disk. Taken out
    // here too, so saving this page does not write them back.
    for (const task of workflow.tasks) {
      task.agent.tools = task.agent.tools.filter((name) => !isMcpTool(name) || mcpToolServer(name) !== server.name);
    }
    delete mcp.drafts[server.name];
    delete mcp.reviews[server.name];
    await loadMcpServers();
    selectPanel("mcp");
  };
  const approve = document.getElementById("mcpApprove");
  if (approve) {
    approve.onclick = async () => {
      const approved = await mcpRequest(
        "approve_mcp_server", { name: server.name, hash: mcp.reviews[server.name].hash }, "approving"
      );
      if (!approved) return;
      mcp.reviews[server.name] = { ...mcp.reviews[server.name], approved: true };
      loadMcpServers();
    };
  }
}

/** What is wrong with an allowlist entry as typed, as a sentence, or "" when nothing is. */
function allowlistNote(entry) {
  const host = allowlistHost(entry);
  const problem = host ? allowlistProblem(host) : "";
  return problem ? "Not a host name: it " + problem + ". Enter a host such as mcp.example.com." : "";
}

/** The Allowed hosts page, opened from the sidebar and from an MCP server's page. */
function renderAllowlistPanel(panel) {
  panel.innerHTML = panelHeader(ALLOWLIST_ICON, "Allowed hosts") +
    '<div class="dt-body">' + renderAllowlistCard() + "</div>";
  wireAllowlistCard();
}

function renderAllowlistCard() {
  const rows = workflow.egressAllowlist.map((host, i) => {
    const note = allowlistNote(host);
    return (
      '<div class="settings-row"><span class="settings-key">' + icon(ALLOWLIST_ICON) +
      " Host</span>" +
      '<span class="settings-val"><span class="settings-controls">' +
      '<input class="settings-input mono" aria-label="Allowed host" data-allow="' + i + '" spellcheck="false" ' +
      'placeholder="docs.example.com" value="' + esc(host) + '"' + (note ? ' aria-invalid="true"' : "") + ">" +
      '<button class="icon-btn" data-allow-remove="' + i + '" type="button" ' +
      'title="Remove this host">' + icon("trash") + "</button></span>" +
      '<span class="secrets-error" data-allow-note="' + i + '" style="display:block;margin:5px 0 0"' +
      (note ? "" : " hidden") + ">" + esc(note) + "</span></span></div>"
    );
  }).join("");

  return (
    '<p class="panel-note">Websites and services this workflow\'s tasks are allowed to connect to, ' +
    'in addition to what the system already relies on. Tasks cannot reach a host that is not listed. ' +
    'Use <code>*</code> and <code>?</code> as wildcards — e.g. <code>*.example.com</code> matches ' +
    'all its subdomains, and <code>*</code> alone allows every host. </p>' +
    '<div class="panel-card">' + rows +
    '<div style="padding:8px 0"><button class="btn success" id="allowAddBtn" type="button">' +
    icon("plus") + " Add host</button></div></div>"
  );
}

/** The host an allowlist entry names, as `normalized_allowlist` in `graph/workflow_settings.py` saves it. */
function allowlistHost(entry) {
  let text = String(entry).trim().toLowerCase();
  // '?' is a wildcard in a host pattern, so it starts a query only in a URL.
  let ends = /[/#]/;
  if (text.includes("://")) {
    text = text.split("://").slice(1).join("://");
    ends = /[/?#]/;
  }
  return text.split(ends)[0].replace(/:\d*$/, "");
}

/** Why `host` is not an allowlist entry, or "" when it is one.
 *
 * The rule `host_pattern_problem` in `graph/workflow_settings.py` holds a
 * saved workflow to, said here as an entry is typed.
 */
function allowlistProblem(host) {
  if (host.length > 253) return "is longer than 253 characters";
  const labels = host.split(".");
  if (labels.some((label) => !label)) return "has an empty part between dots";
  const bad = [...new Set([...host].filter((ch) => !/^[a-z0-9.*?-]$/.test(ch)))].sort();
  if (bad.length) return "contains " + bad.map((ch) => "'" + ch + "'").join(" ");
  if (!labels.every((label) => /^[a-z0-9*?](?:[a-z0-9*?-]{0,61}[a-z0-9*?])?$/.test(label))) {
    return "has a part that starts or ends with '-', or is longer than 63 characters";
  }
  return "";
}

function wireAllowlistCard() {
  document.querySelectorAll("[data-allow]").forEach((input) => {
    input.oninput = () => {
      workflow.egressAllowlist[Number(input.dataset.allow)] = input.value;
    };
    // Shown as the host it will be saved as once the box is left: a URL or a
    // path typed here is cut back to its host, which is all the proxy matches.
    // A problem is said under the entry as soon as it is left, rather than
    // when the workflow is saved and root refuses the whole of it.
    input.onchange = () => {
      const i = Number(input.dataset.allow);
      const note = allowlistNote(input.value);
      if (!note) input.value = workflow.egressAllowlist[i] = allowlistHost(input.value);
      input.toggleAttribute("aria-invalid", Boolean(note));
      const shown = document.querySelector('[data-allow-note="' + i + '"]');
      if (shown) {
        shown.textContent = note;
        shown.hidden = !note;
      }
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
 * The theme row is this browser's rather than the install's. Two tabs on two
 * machines may disagree about it without the supervisor arbitrating, so it
 * stays in `localStorage`. The supervisor saves the other editable settings.
 */
function renderSystemSettingsPanel(panel) {
  const settings = systemSettings();
  panel.innerHTML =
    panelHeader("settings", "System settings") +
    '<div class="dt-body">' +
    '<div class="panel-card">' +
    '<div class="settings-row"><span class="settings-key">' + icon("folder") + " Project</span>" +
    '<span class="settings-val mono" id="sysWorkspace">—</span></div>' +
    '<div class="settings-row"><span class="settings-key">' + icon("box") + " Semagentic version</span>" +
    '<span class="settings-val mono">' + esc(session.semagenticVersion || "Unavailable") + "</span></div>" +
    '<div class="settings-row"><label class="settings-key" for="sysTheme">' + icon("eye-check") + " Theme</label>" +
    '<span class="settings-val"><select class="settings-input" id="sysTheme">' +
    '<option value="system">System — follow this device</option>' +
    '<option value="light">Light</option>' +
    '<option value="dark">Dark</option>' +
    "</select></span></div>" +
    '<div class="settings-row"><label class="settings-key" for="sysHistoryPolicy">' + icon("history") + " History policy</label>" +
    '<span class="settings-val"><select class="settings-input" id="sysHistoryPolicy">' +
    '<option value="compaction"' + (historyPolicy() === "compaction" ? " selected" : "") + ">Compact — summarize chat history when overflow</option>" +
    '<option value="default"' + (historyPolicy() === "default" ? " selected" : "") + ">None — do nothing when overflow</option>" +
    "</select></span></div>" +
    '<div class="settings-row"><label class="settings-key" for="sysProxyUrl">' + icon("plug") + " Proxy server URL</label>" +
    '<span class="settings-val"><input class="settings-input mono" id="sysProxyUrl" spellcheck="false" ' +
    'placeholder="none — use built-in proxy server" value="' +
    esc(settings.egress_proxy_url || "") + '"></span></div>' +
    "</div>" +

    '<div class="panel-hdr">' + icon("file-text") + " Logging and saving</div>" +
    '<div class="panel-card">' +
    '<div class="settings-row"><label class="settings-key" for="sysLogPath">' + icon("folder") + " Log path</label>" +
    '<span class="settings-val"><input class="settings-input mono" id="sysLogPath" spellcheck="false" ' +
    'placeholder="logs/" value="' + esc(settings.log_path || "") + '"></span></div>' +
    '<div class="settings-row"><label class="settings-key" for="sysAutoSave">' + icon("clock") + " Autosave interval</label>" +
    '<span class="settings-val"><input class="settings-input" id="sysAutoSave" type="number" min="1" ' +
    'step="1" style="max-width:140px" value="' + esc(settings.auto_save_interval_seconds) +
    '"> <span class="panel-note" style="margin:0">seconds</span></span></div>' +
    '<div class="settings-row"><label class="settings-key" for="sysRetainRuns">' + icon("archive") + " Audit mode</label>" +
    '<span class="settings-val"><input id="sysRetainRuns" type="checkbox"' +
    (settings.audit_mode ? " checked" : "") + "></span></div>" +
    "</div>" +

    // Everything that cannot be undone, in one place and named as such.
    '<div class="danger-hdr">' + icon("alert-triangle") + " Danger zone</div>" +
    '<div class="panel-card danger-card">' +
    '<div class="danger-row"><div class="danger-what">' +
    '<div class="danger-title">Manage secrets</div>' +
    '<div class="danger-note">Store secrets such as API keys and tokens in the OS keychain. ' +
    "Secrets are never stored in the server and a passphrase is required to access and update them securely." +
    "</div></div>" +
    '<button class="danger-btn" id="sysSecretsBtn" type="button">Manage secrets</button>' +
    "</div>" +
    '<div class="danger-row"><div class="danger-what">' +
    '<div class="danger-title">Project reset</div>' +
    '<div class="danger-note">Deletes everything semagentic keeps under ' +
    '<span class="danger-path" id="sysResetProject">the project folder</span> — workflow.yaml, ' +
    "docs/, system/, and everything in .semagentic/: what each task wrote in its workspace, " +
    "the conversations, the logs and channel state. " +
    "The egress proxy restarts with a fresh configuration and empty logs. " +
    "There is no going back." +
    "</div></div>" +
    '<button class="danger-btn" id="sysResetBtn" type="button">Project reset</button>' +
    "</div></div></div>";

  // The chosen setting, not the theme showing: "system" is a standing
  // instruction rather than a colour, and a select that read back "dark"
  // would have quietly answered a different question from the one asked.
  document.getElementById("sysTheme").value = themeSetting();
  document.getElementById("sysTheme").onchange = (e) => {
    setTheme(e.target.value);
  };
  // Saved when the box is left rather than on each keystroke: a half-typed path
  // is not where the log goes, and every save writes the settings file.
  const saveOnChange = (id, key, read) => {
    const field = document.getElementById(id);
    field.onchange = () => saveSystemSettings({ [key]: read(field) });
  };
  // Every task's `context_management` is written from this as the graph is
  // saved, so a task already on disk keeps the policy it was saved with until
  // the next save.
  saveOnChange("sysHistoryPolicy", "history_policy", (f) => f.value);
  saveOnChange("sysProxyUrl", "egress_proxy_url", (f) => f.value.trim());
  saveOnChange("sysLogPath", "log_path", (f) => f.value.trim());
  saveOnChange("sysAutoSave", "auto_save_interval_seconds", (f) => Number(f.value));
  saveOnChange("sysRetainRuns", "audit_mode", (f) => f.checked);

  // The project folder and server version are available as soon as the editor attaches.
  document.getElementById("sysWorkspace").textContent = projectFolder() || "not connected";
  // Named in the warning as well as in the row above it: the folder a button
  // empties is the one thing the admin has to recognise before pressing it.
  if (projectFolder()) document.getElementById("sysResetProject").textContent = projectFolder();
  document.getElementById("sysResetBtn").onclick = resetProject;     // in app.js
  document.getElementById("sysSecretsBtn").onclick = manageSecrets;  // in app.js
}

/* -- wiring -------------------------------------------------------------- */

function render() {
  if (view.panel !== "channel" || (channelInvite && channelInvite.channel !== view.channel)) channelInvite = null;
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
