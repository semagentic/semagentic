/* Run with node --test tests/test_schedules_ui.js. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function editor() {
  const elements = new Map();
  const runs = [];
  const offsetRequests = [];
  const warnings = [];
  const context = vm.createContext({
    document: {
      addEventListener() {},
      createElement: (tag) => ({ tag, className: "", innerHTML: "" }),
      querySelectorAll: () => [],
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, {
          value: "",
          id,
          hidden: true,
          isConnected: true,
          scrollTop: 0,
          offsetTop: 0,
          get offsetHeight() { return parseFloat(this.style.height) || 30; },
          get clientHeight() { return this.offsetHeight - 2; },
          scrollHeight: 60,
          style: {},
          listeners: {},
          addEventListener(name, callback) { this.listeners[name] = callback; },
          getAttribute(name) { return this[name] ?? null; },
          setAttribute(name, value) { this[name] = value; },
          removeAttribute(name) { delete this[name]; },
          querySelectorAll: () => [],
          querySelector: () => null,
          focus() { this.focused = true; },
          select() {},
          contains: () => true,
          append(child) { (this.children ||= []).push(child); },
        });
        return elements.get(id);
      },
    },
    window: {},
    console: { warn: (message) => warnings.push(message) },
    getComputedStyle: () => ({ paddingBottom: "21px", lineHeight: "21px" }),
    esc: (text) => String(text),
    icon: () => "",
    systemSettings: () => ({}),
    session: { serverActive: true },
    scheduleStatus: () => null,
    previewSchedule: async () => ({ problem: "", next: [] }),
    whenText: () => "",
    runScheduleNow: (name) => runs.push(name),
    requestTimeZoneOffsets: async (timezones) => {
      offsetRequests.push(timezones.slice());
      const standard = { "America/Los_Angeles": -480, "America/New_York": -300, "Europe/Paris": 60, UTC: 0 };
      return { offsets: Object.fromEntries(timezones.map((zone) => [zone, standard[zone] ?? 0])), problems: {} };
    },
    setTimeout: () => 0,
    clearTimeout() {},
    mcpApps: { clear() {} },
    // Defined by app.js, which this harness does not load.
    graphProblems: [],
    buildingIndex: () => false,
  });
  vm.runInContext(fs.readFileSync(
    path.join(__dirname, "../semagentic/web/messages.js"), "utf8"), context);
  vm.runInContext(fs.readFileSync(
    path.join(__dirname, "../semagentic/web/workflow.js"), "utf8"), context);
  // The page as these tests find it: one task, open on its Schedules tab.
  vm.runInContext(`workflow.tasks = [taskFromNode({name: "research", spec: {description: "Research"}, prompt: "r"})];
                   view.panel = "task"; view.taskId = "research"; view.tab = "schedules";`, context);
  const run = (code) => vm.runInContext(code, context);
  return {
    run, element: (id) => context.document.getElementById(id), runs, offsetRequests, warnings,
    settle: () => new Promise((resolve) => setImmediate(resolve)),
  };
}

// A schedule's timing as the editor holds it: every field, whichever its repeat uses.
const DAILY = { repeat: "day", every: 1, on: null, at: "07:00", starting: "" };

function scheduleEditor(when = {}, overrides = {}) {
  const result = editor();
  const schedule = {
    name: "daily", task: "research", ...DAILY, ...when, timezone: "UTC", message: "", enabled: true, ...overrides,
  };
  result.run(`workflow.input = "chat_server";
              workflow.schedules = [${JSON.stringify(schedule)}];
              renderSchedulesTab(taskByNode("research"));`);
  return result;
}

// A chat beside a scheduled chain: `research` has the schedule and sends to
// `summary`. Both publish, by being granted Publish files, and the chat's
// `operator` uses `summary`'s files and listens to `summary:finish_turn`.
const PUBLISHES = { allowed_tools: ["Emit", "PublishFiles"] };
const CHAIN_GRAPH = {
  nodes: [
    { name: "research", spec: { description: "Research", config: PUBLISHES,
      schedules: [{ name: "digest", repeat: "weekday", at: "07:00", timezone: "UTC", message: "", enabled: true }] }, prompt: "r" },
    { name: "summary", spec: { description: "Summary", config: PUBLISHES }, prompt: "s" },
    { name: "operator", spec: { description: "Operator", can_interact: true, uses_files_from: ["summary"],
      listens_to: ["summary:finish_turn"] }, prompt: "o" },
  ],
  edges: [{ name: "notes", from: "research", to: "summary" }],
  input: "discord",
};

test("each schedule is saved under its task and read back naming that task", () => {
  const { run } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)}); workflow.loaded = true;`);
  const graph = JSON.parse(run("JSON.stringify(workflowIntoGraph())"));

  assert.equal(graph.schedules, undefined);
  const specs = Object.fromEntries(graph.nodes.map((node) => [node.name, node.spec]));
  assert.deepEqual(specs.research.schedules,
    [{ name: "digest", repeat: "weekday", at: "07:00", timezone: "UTC", message: "", enabled: true }]);
  assert.deepEqual(specs.summary.schedules, []);
  assert.deepEqual(specs.operator.listens_to, ["summary:finish_turn"]);
  assert.deepEqual(specs.operator.uses_files_from, ["summary"]);
  assert.ok(specs.summary.config.allowed_tools.includes("PublishFiles"));
  assert.equal(specs.summary.publishes, undefined);

  run(`workflow.schedules = []; graphIntoWorkflow(${JSON.stringify(graph)});`);
  assert.deepEqual(JSON.parse(run("JSON.stringify(workflow.schedules)")),
    [{ enabled: true, every: 1, on: null, at: "07:00", starting: "", name: "digest", repeat: "weekday",
      timezone: "UTC", message: "", task: "research" }]);
});

test("a schedule added on a task's Schedules tab starts that task", () => {
  const { run, element } = editor();
  run(`graphIntoWorkflow(${JSON.stringify({
    ...CHAIN_GRAPH,
    nodes: [...CHAIN_GRAPH.nodes, { name: "watch", spec: { description: "Watch" }, prompt: "w" }],
  })});
       renderSchedulesTab(taskByNode("watch"));`);
  element("addSchedule").onclick();

  assert.equal(run("workflow.schedules[1].task"), "watch");
});

test("editing the host allowlist loads the workflow's own policy", () => {
  const { run, element } = editor();
  run(`workflow.egressAllowlist = ["docs.example.com", "*.example.org"];
       view.panel = "allowlist"; drawDetail();`);
  const hosts = [...element("detailPanel").innerHTML.matchAll(/data-allow="\d+"[^>]*value="([^"]*)"/g)].map((m) => m[1]);
  assert.deepEqual(hosts, ["docs.example.com", "*.example.org"]);
});

test("Allowed hosts on an MCP server's page opens the Allowed hosts page", () => {
  const { run, element } = editor();
  run(`globalThis.paintState = () => {};
       mcp.servers = [{name: "docs", host: "mcp.example.com", url: "https://mcp.example.com/mcp", secret: "",
                       header: "", query: "", tools: [], approved: false}];
       view.panel = "mcpServer"; view.mcpServer = "docs"; drawDetail();`);

  element("mcpAllowedHosts").onclick();
  assert.equal(run("view.panel"), "allowlist");
  assert.match(element("detailPanel").innerHTML, /id="allowAddBtn"/);
});

test("adding a schedule to an interactive task makes it non-interactive", () => {
  const { run, element } = editor();
  run(`taskByNode("research").agent.canInteract = true;
       renderDetail = () => {};
       renderSchedulesTab(taskByNode("research"));`);
  element("addSchedule").onclick();

  assert.equal(run(`taskByNode("research").agent.canInteract`), false);
});

test("a scheduled task loaded as interactive is made non-interactive", () => {
  const { run } = editor();
  const graph = { ...CHAIN_GRAPH, nodes: CHAIN_GRAPH.nodes.map((node) =>
    node.name === "research" ? { ...node, spec: { ...node.spec, can_interact: true } } : node) };
  run(`graphIntoWorkflow(${JSON.stringify(graph)});`);

  assert.equal(run(`taskByNode("research").agent.canInteract`), false);
  assert.equal(run(`taskByNode("operator").agent.canInteract`), true);
});

test("Interaction is greyed out while a task has schedules", () => {
  const { run, element } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});
       loadMissingMcpServers = () => {};
       ensureLocalModelInfo = () => {};
       refreshThinkingControls = () => {};
       // Tool tags are coloured by theme.js, which this harness does not load.
       for (const task of workflow.tasks) task.agent.tools = [];`);

  run(`renderAgentTab(taskByNode("research"));`);
  assert.match(element("tabContent").innerHTML, /id="acceptUserSelect" disabled/);
  run(`renderAgentTab(taskByNode("summary"));`);
  assert.doesNotMatch(element("tabContent").innerHTML, /id="acceptUserSelect" disabled/);
});

function agentTabOn(run, name, graph = CHAIN_GRAPH) {
  run(`graphIntoWorkflow(${JSON.stringify(graph)});
       workflow.voiceModelPrefixes = ["voice-"];
       workflow.knownModels = [{ provider: "P", model: "typed-1" }, { provider: "V", model: "voice-1" }];
       loadMissingMcpServers = () => {};
       ensureLocalModelInfo = () => {};
       refreshThinkingControls = () => {};
       // Tool tags are coloured by theme.js, which this harness does not load.
       activeTheme = () => "dark";
       for (const task of workflow.tasks) task.agent.tools = [];
       view.taskId = "${name}"; view.tab = "agent";
       renderAgentTab(taskByNode("${name}"));`);
}

// Stands in for the menu: records what it was offered, and chooses `pick` from it.
function pickModel(run, element, pick) {
  run(`menuOffered = [];
       openDropdown = (anchor, choices, chosen) => {
         menuOffered = choices.filter((choice) => choice.value).map((choice) => choice.value);
         chosen(${JSON.stringify(pick)});
       };`);
  element("modelBtn").onclick({ stopPropagation() {} });
}

const LONG_MODEL = "accounts/fireworks/models/kimi-k3";

function agentTabWithLabels(run, name) {
  agentTabOn(run, name);
  run(`workflow.knownModels = [
         { provider: "Anthropic", model: "claude-opus-5-5", label: "claude-opus-5-5" },
         { provider: "Fireworks", model: "${LONG_MODEL}", label: "kimi-k3" },
       ];
       workflow.recentModels = ["${LONG_MODEL}", "vllm/my-model"];
       workflow.engines = ["vllm", "ollama"];
       renderDetail = () => renderAgentTab(taskByNode("${name}"));
       menuRows = [];
       openDropdown = (anchor, choices, chosen) => { menuRows = choices; menuChosen = chosen; };`);
}

test("the picker lists labels, and picking one saves the id", () => {
  const { run, element } = editor();
  agentTabWithLabels(run, "summary");
  run(`renderDetail();`);
  element("modelBtn").onclick({ stopPropagation() {} });

  const rows = JSON.parse(run("JSON.stringify(menuRows)"));
  const row = rows.find((choice) => choice.value === LONG_MODEL && !choice.removable);
  assert.equal(row.label, "kimi-k3");
  assert.deepEqual(rows.filter((choice) => choice.removable).map((choice) => choice.label), ["kimi-k3", "vllm/my-model"]);
  assert.equal(rows.find((choice) => choice.value === "claude-opus-5-5").label, "claude-opus-5-5");

  run(`menuChosen("${LONG_MODEL}");`);
  assert.equal(run(`taskByNode("summary").agent.model`), LONG_MODEL);
});

test("a label typed under Local model saves the id, and any other name saves as typed", () => {
  const { run, element } = editor();
  agentTabWithLabels(run, "summary");
  run(`renderDetail();`);
  element("modelBtn").onclick({ stopPropagation() {} });
  run(`menuChosen(OTHER_MODEL);`);

  element("engineModel").value = "kimi-k3";
  element("engineModel").oninput();
  assert.equal(run(`taskByNode("summary").agent.model`), LONG_MODEL);

  element("engineModel").value = "my-local-tag";
  element("engineModel").oninput();
  assert.equal(run(`taskByNode("summary").agent.model`), "my-local-tag");
});

test("Local model opens on the label of a listed model", () => {
  const { run, element } = editor();
  agentTabWithLabels(run, "summary");
  run(`taskByNode("summary").agent.model = "${LONG_MODEL}"; renderDetail();`);
  element("modelBtn").onclick({ stopPropagation() {} });
  run(`menuChosen(OTHER_MODEL);`);

  assert.equal(element("engineModel").value, "kimi-k3");
});

test("Interaction on Discord offers No and Yes for both text and voice models", () => {
  const { run, element } = editor();
  agentTabOn(run, "summary");
  const values = () => [...element("tabContent").innerHTML.split('id="acceptUserSelect"')[1]
    .split("</select>")[0].matchAll(/<option value="(\w+)"/g)].map((match) => match[1]);
  assert.deepEqual(values(), ["no", "yes"]);
  pickModel(run, element, "voice-1");
  assert.deepEqual(values(), ["no", "yes"]);
});

test("choosing a voice model holds Interaction at Yes until another model is chosen", () => {
  const { run, element } = editor();
  agentTabOn(run, "summary");
  assert.equal(run(`taskByNode("summary").agent.canInteract`), false);

  pickModel(run, element, "voice-1");
  assert.equal(run(`taskByNode("summary").agent.canInteract`), true);
  assert.match(element("tabContent").innerHTML, /id="acceptUserSelect" disabled/);

  pickModel(run, element, "typed-1");
  assert.equal(run(`taskByNode("summary").agent.canInteract`), true);
  assert.doesNotMatch(element("tabContent").innerHTML, /id="acceptUserSelect" disabled/);
});

test("choosing a voice model removes only that task's schedule", () => {
  const { run, element } = editor();
  agentTabOn(run, "research");
  run(`workflow.schedules.push({ name: "other", task: "summary", repeat: "day", every: 1, on: null, at: "07:00",
                                 starting: "", timezone: "UTC", message: "", enabled: true });`);

  pickModel(run, element, "voice-1");

  assert.ok(run(`menuOffered.includes("voice-1")`));
  assert.equal(run(`JSON.stringify(workflow.schedules.map((schedule) => schedule.task))`), '["summary"]');
  assert.equal(run(`taskByNode("research").agent.canInteract`), true);
});

test("switching back to text does not resurrect a removed schedule", () => {
  const { run, element } = editor();
  agentTabOn(run, "research");
  pickModel(run, element, "voice-1");
  pickModel(run, element, "typed-1");

  assert.equal(run(`isScheduled(taskByNode("research"))`), false);
});

test("a typed voice model removes the schedule when Enter finishes it, not while it is typed", () => {
  const { run, element } = editor();
  agentTabOn(run, "research");
  pickModel(run, element, run("OTHER_MODEL"));
  element("engineModel").value = "voice-1";
  element("engineModel").oninput();
  assert.equal(run(`taskByNode("research").agent.model`), "voice-1");
  assert.equal(run(`isScheduled(taskByNode("research"))`), true);

  element("engineModel").onkeydown({ key: "Enter", preventDefault() {} });
  assert.equal(run(`isScheduled(taskByNode("research"))`), false);
});

test("an imported schedule on a voice task remains removable", () => {
  const { run, element } = editor();
  agentTabOn(run, "research");
  run(`taskByNode("research").agent.model = "voice-1"; view.tab = "schedules";`);
  run("drawDetail()");
  assert.equal(run("view.tab"), "schedules");

  element("schDelete0").onclick();
  assert.equal(run(`isScheduled(taskByNode("research"))`), false);
  assert.notEqual(run("view.tab"), "schedules");
});

test("a task's voice settings survive a change of model", () => {
  const { run, element } = editor();
  const graph = { ...CHAIN_GRAPH, nodes: CHAIN_GRAPH.nodes.map((node) =>
    node.name === "summary" ? { ...node, spec: { ...node.spec, voice: { prompt: "be brief" } } } : node) };
  agentTabOn(run, "summary", graph);
  pickModel(run, element, "voice-1");
  pickModel(run, element, "typed-1");
  assert.equal(run('nodeSpec(taskByNode("summary")).config.model'), "typed-1");
  assert.equal(run(`JSON.stringify(nodeSpec(taskByNode("summary")).voice)`), JSON.stringify({ prompt: "be brief" }));
});

test("a voice task keeps its model and channel when the graph is saved", () => {
  const { run } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});
       workflow.voiceModelPrefixes = ["voice-"];
       workflow.input = "chat_server";`);
  assert.equal(run(`isVoiceModel(taskByNode("operator").agent.model)`), false);
  run(`taskByNode("operator").agent.model = "voice-1";`);
  assert.equal(run(`isVoiceModel(taskByNode("operator").agent.model)`), true);
  assert.equal(run("workflowIntoGraph().input"), "chat_server");
  assert.equal(run('workflowIntoGraph().nodes.find(n => n.name === "operator").spec.config.model'), "voice-1");
});

test("a task's Schedules tab shows only the schedules that start it", () => {
  const { run, element } = editor();
  run(`graphIntoWorkflow(${JSON.stringify({
    ...CHAIN_GRAPH,
    nodes: [...CHAIN_GRAPH.nodes, { name: "watch", spec: { description: "Watch",
      schedules: [{ name: "hourly", repeat: "hour", timezone: "UTC" }] }, prompt: "w" }],
  })});
       renderSchedulesTab(taskByNode("watch"));`);

  const html = element("tabContent").innerHTML;
  assert.match(html, /value="hourly"/);
  assert.doesNotMatch(html, /value="digest"/);
});

test("workflow settings do not prompt for tool permissions, including on schedules", () => {
  const { run, element } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});
       renderSettingsPanel(document.getElementById("detailPanel"));`);
  assert.doesNotMatch(element("detailPanel").innerHTML, /id="wfPermissions"/);
  assert.equal(run('"permissions" in workflow'), false);
});

function agentTabEditor() {
  const editorRun = editor();
  editorRun.run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});
       loadMissingMcpServers = () => {};
       ensureLocalModelInfo = () => {};
       refreshThinkingControls = () => {};
       // Tool tags are coloured by theme.js, which this harness does not load.
       activeTheme = () => "dark";
       for (const task of workflow.tasks) task.agent.tools = [];`);
  return editorRun;
}

test("a task is offered every event raised outside its own chain", () => {
  const { run } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});`);

  assert.deepEqual(JSON.parse(run(`JSON.stringify(eventChoices(taskByNode("operator")).map((c) => c.ref))`)),
    ["research:finish_turn", "summary:finish_turn"]);
  const operator = run(`listensField(taskByNode("operator"))`);
  assert.deepEqual([...operator.matchAll(/data-listen="([^"]+)"/g)].map((m) => m[1]), ["summary:finish_turn"]);
  assert.match(operator, /id="addListenBtn"/);
  // Nothing from its own chain is offered.
  assert.deepEqual(JSON.parse(run(`JSON.stringify(eventChoices(taskByNode("summary")).map((c) => c.ref))`)),
    ["operator:finish_turn"]);
});

test("every task raises finish_turn, whether or not it publishes, and an unknown subscription survives for validation", () => {
  const { run } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});`);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(raisedEvents(taskByNode("summary")))`)), ["finish_turn"]);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(raisedEvents(taskByNode("operator")))`)), ["finish_turn"]);

  run(`taskByNode("operator").agent.listensTo = ["summary:breaking"];`);
  assert.equal(run('eventChoices(taskByNode("operator")).some(c => c.ref === "summary:breaking")'), false);
  const graph = JSON.parse(run("JSON.stringify(workflowIntoGraph())"));
  assert.deepEqual(graph.nodes.find(n => n.name === "operator").spec.listens_to, ["summary:breaking"]);
});

test("a task is offered the files of every task that publishes outside its own chain, but not its own", () => {
  const { run } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});
       taskByNode("operator").agent.tools = ["PublishFiles"];`);

  assert.deepEqual(JSON.parse(run(`JSON.stringify(fileChoices(taskByNode("operator")).map((t) => t.node))`)),
    ["research", "summary"]);
  const operator = run(`filesField(taskByNode("operator"))`);
  assert.deepEqual([...operator.matchAll(/data-files="([^"]+)"/g)].map((m) => m[1]), ["summary"]);
  // `research` is in summary's own chain; `operator` is not.
  assert.deepEqual(JSON.parse(run(`JSON.stringify(fileChoices(taskByNode("summary")).map((t) => t.node))`)),
    ["operator"]);
});

test("+ under Uses files from adds a task's files, and clicking a tag removes them, leaving what it listens to", () => {
  const { run, element } = agentTabEditor();
  run(`openDropdown = (_anchor, choices, chosen) => chosen("research");
       renderAgentTab(taskByNode("operator"));`);

  element("addFilesBtn").onclick({ stopPropagation() {} });
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.usesFilesFrom)`)), ["summary", "research"]);

  element("filesList").onclick({ target: { closest: () => ({ dataset: { files: "summary" } }) } });
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.usesFilesFrom)`)), ["research"]);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.listensTo)`)), ["summary:finish_turn"]);
});

test("a task publishes while Publish files is under its Actions allowed, which is how it is saved", () => {
  const { run, element } = agentTabEditor();
  run(`openDropdown = (_anchor, _choices, chosen) => chosen("PublishFiles");
       renderAgentTab(taskByNode("operator"));`);
  assert.equal(run(`publishes(taskByNode("operator"))`), false);

  element("addToolBtn").onclick({ stopPropagation() {} });
  assert.equal(run(`publishes(taskByNode("operator"))`), true);
  const spec = JSON.parse(run(`JSON.stringify(nodeSpec(taskByNode("operator")))`));
  assert.ok(spec.config.allowed_tools.includes("PublishFiles"));
  assert.equal(spec.publishes, undefined);
});

test("a task loaded without allowed_tools gets the default tools without shell or file mutations", () => {
  const { run } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});`);

  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.tools)`)),
    ["ReadFiles", "ListFiles", "Glob", "Grep", "TodoWrite", "WebSearch", "WebFetch"]);
  assert.equal(run(`publishes(taskByNode("operator"))`), false);
});

test("saving an inherited tool list preserves exclusions and keeps Emit", () => {
  const { run } = editor();
  run(`graphIntoWorkflow({
    defaults: {allowed_tools: ["Emit", "ReadFiles", "Bash"]},
    nodes: [{name: "chat", spec: {config: {disallowed_tools: ["Bash", "CodeTool__blocked"]}}}],
  });`);
  const saved = JSON.parse(run("JSON.stringify(workflowIntoGraph().nodes[0].spec.config)"));
  assert.deepEqual(saved.allowed_tools, ["Emit", "ReadFiles"]);
  assert.deepEqual(saved.disallowed_tools, ["Bash", "CodeTool__blocked"]);
});

test("adding a task under Uses files from grants ReadFiles and ListFiles once, and listening to it grants neither", () => {
  const { run, element } = agentTabEditor();
  run(`openDropdown = (_anchor, _choices, chosen) => chosen("research");
       taskByNode("operator").agent.usesFilesFrom = [];
       taskByNode("operator").agent.listensTo = [];
       taskByNode("research").agent.tools = ["PublishFiles"];
       renderAgentTab(taskByNode("operator"));`);

  element("addFilesBtn").onclick({ stopPropagation() {} });
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.tools)`)), ["ReadFiles", "ListFiles"]);

  run(`taskByNode("operator").agent.usesFilesFrom = [];
       taskByNode("operator").agent.tools = [];
       openDropdown = (_anchor, _choices, chosen) => chosen("research:finish_turn");
       renderAgentTab(taskByNode("operator"));`);
  element("addListenBtn").onclick({ stopPropagation() {} });
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.usesFilesFrom)`)), []);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.tools)`)), []);

  run(`useFilesFrom(taskByNode("operator"), "research");`);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.tools)`)), ["ReadFiles", "ListFiles"]);

  // Using the same files again grants nothing twice.
  run(`useFilesFrom(taskByNode("operator"), "research");`);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.tools)`)), ["ReadFiles", "ListFiles"]);
});

test("Actions allowed holds the built-in tools and MCP tools each server's, each with a + of its own", () => {
  const { run, element } = agentTabEditor();
  run(`mcp.servers = [
         { name: "acme", approved: true, tools: [{ name: "mcp__acme__search", description: "" }] },
         { name: "beta", approved: false, tools: [] },
       ];
       taskByNode("operator").agent.tools = ["Bash", "mcp__acme__search"];
       renderAgentTab(taskByNode("operator"));`);
  const html = element("tabContent").innerHTML;
  const list = (id) => html.match(new RegExp('id="' + id + '">([\\s\\S]*?)</div>'))[1];

  assert.match(list("toolList"), /data-tool="Bash"/);
  assert.doesNotMatch(list("toolList"), /data-mcp-server/);
  assert.match(list("mcpToolList"), /data-mcp-server="acme"/);
  assert.doesNotMatch(list("mcpToolList"), /data-tool=/);

  run(`openDropdown = (_anchor, choices) => { offered = choices.filter((c) => c.value !== undefined).map((c) => c.value); };`);
  const offered = () => JSON.parse(run(`JSON.stringify(offered)`));
  element("addToolBtn").onclick({ stopPropagation() {} });
  assert.deepEqual(offered(), JSON.parse(run(`JSON.stringify(Object.keys(TOOLS).filter((name) => name !== "Bash"))`)));
  element("addMcpToolBtn").onclick({ stopPropagation() {} });
  assert.deepEqual(offered(), ["server:acme", "review:beta"]);

  // The editor's labels are its own: what is saved is the runtime's names.
  assert.deepEqual(JSON.parse(run(`JSON.stringify(nodeSpec(taskByNode("operator")).config.allowed_tools)`)),
    ["Emit", "Bash", "mcp__acme__search"]);
});

test("MCP tools is not shown while there is no MCP server and the task has none of their tools", () => {
  const { run, element } = agentTabEditor();
  run(`mcp.servers = [];
       taskByNode("operator").agent.tools = ["ReadFiles"];
       renderAgentTab(taskByNode("operator"));`);

  assert.doesNotMatch(element("tabContent").innerHTML, /id="mcpToolList"/);
});

test("adding Publish files grants ReadFiles, WriteFiles and ListFiles once, and removing it keeps them", () => {
  const { run, element } = agentTabEditor();
  run(`openDropdown = (_anchor, _choices, chosen) => chosen("PublishFiles");
       taskByNode("operator").agent.tools = ["WriteFiles"];
       renderAgentTab(taskByNode("operator"));`);

  element("addToolBtn").onclick({ stopPropagation() {} });
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.tools)`)),
    ["WriteFiles", "PublishFiles", "ReadFiles", "ListFiles"]);
  element("toolList").onclick({ target: { closest: () => ({ dataset: { tool: "PublishFiles" } }) } });
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.tools)`)), ["WriteFiles", "ReadFiles", "ListFiles"]);
});

test("a task is not offered its own event to listen to", () => {
  const { run } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});`);

  assert.ok(!JSON.parse(run(`JSON.stringify(eventChoices(taskByNode("operator")).map((c) => c.ref))`))
    .includes("operator:finish_turn"));
});

test("+ under Listens to adds an event not yet listened to, and clicking a tag removes it", () => {
  const { run, element } = agentTabEditor();
  run(`globalThis.offered = null;
       openDropdown = (_anchor, choices, chosen) => { offered = choices.map((c) => c.value); chosen("research:finish_turn"); };
       renderAgentTab(taskByNode("operator"));`);

  element("addListenBtn").onclick({ stopPropagation() {} });
  assert.deepEqual(JSON.parse(run("JSON.stringify(offered)")), ["research:finish_turn"]);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.listensTo)`)),
    ["summary:finish_turn", "research:finish_turn"]);

  element("listensList").onclick({ target: { closest: () => ({ dataset: { listen: "summary:finish_turn" } }) } });
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.listensTo)`)), ["research:finish_turn"]);
});

test("renaming a task takes its schedules and its readers along", async () => {
  const { run } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});`);
  await run(`renameTask(taskByNode("summary"), "Brief")`);
  await run(`renameTask(taskByNode("research"), "Scout")`);

  assert.equal(run("workflow.schedules[0].task"), "scout");
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.listensTo)`)), ["brief:finish_turn"]);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.usesFilesFrom)`)), ["brief"]);
});

test("removing a task drops its schedules and its readers stop reading it", () => {
  const { run } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});
       render = () => {};
       removeTask("summary");
       removeTask("research");`);

  assert.equal(run("workflow.schedules.length"), 0);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.listensTo)`)), []);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(taskByNode("operator").agent.usesFilesFrom)`)), []);
});

test("saved schedules that omit enabled use the server's enabled-by-default behavior", () => {
  const { run } = editor();
  run(`graphIntoWorkflow({
    nodes: [{name: "research", spec: {schedules: [{name: "daily", repeat: "day", every: 1, on: null, at: "07:00", starting: "", timezone: "UTC"}]}, prompt: "r"}],
    edges: [], input: "chat_server",
  });`);

  assert.equal(run("workflow.schedules[0].enabled"), true);
  assert.match(run("scheduleCard(workflow.schedules[0], 0)"), /aria-checked="true"[^>]*>(<[^>]+>)*Enabled/);
});

test("a saved schedule that is explicitly paused remains paused when loaded", () => {
  const { run } = editor();
  run(`graphIntoWorkflow({
    nodes: [{name: "research", spec: {schedules: [{name: "daily", repeat: "day", every: 1, on: null, at: "07:00", starting: "", timezone: "UTC", enabled: false}]},
             prompt: "r"}],
    edges: [], input: "chat_server",
  });`);

  assert.equal(run("workflow.schedules[0].enabled"), false);
  assert.match(run("scheduleCard(workflow.schedules[0], 0)"), /aria-checked="false"[^>]*>(<[^>]+>)*Paused/);
});

test("a task that has a schedule is offered no second one", () => {
  const { run, element } = editor();
  run(`graphIntoWorkflow(${JSON.stringify(CHAIN_GRAPH)});
       renderSchedulesTab(taskByNode("research"));`);

  assert.doesNotMatch(element("tabContent").innerHTML, /id="addSchedule"/);
});

test("a schedule added from the panel has a name no other schedule has", () => {
  const { run, element } = editor();
  run(`workflow.input = "chat_server";
       workflow.tasks.push(taskFromNode({name: "watch", spec: {description: "Watch"}, prompt: "w"}));
       workflow.schedules = [{name: "schedule-2", task: "watch", repeat: "day", every: 1, on: null, at: "07:00", starting: "", timezone: "UTC", message: "", enabled: true}];
       renderSchedulesTab(taskByNode("research"));`);
  assert.match(element("tabContent").innerHTML, /id="addSchedule"/);
  element("addSchedule").onclick();

  const names = JSON.parse(run("JSON.stringify(workflow.schedules.map((s) => s.name))"));
  assert.equal(names.length, 2);
  assert.equal(new Set(names).size, 2);
});

test("renaming a schedule to a name another one has keeps the name it had", () => {
  const { run, element } = editor();
  run(`workflow.input = "chat_server";
       workflow.schedules = [
         {name: "daily", task: "research", repeat: "day", every: 1, on: null, at: "07:00", starting: "", timezone: "UTC", message: "", enabled: true},
         {name: "weekly", task: "research", repeat: "week", every: 1, on: "monday", at: "09:00", starting: "", timezone: "UTC", message: "", enabled: true}];
       renderSchedulesTab(taskByNode("research"));`);

  element("schName1").value = "Daily";
  element("schName1").onchange();
  assert.equal(run("workflow.schedules[1].name"), "weekly");

  element("schName1").value = "Every Monday";
  element("schName1").onchange();
  assert.equal(run("workflow.schedules[1].name"), "every-monday");
});

for (const [when, saved] of [
  [{ at: "04:05" }, { repeat: "day", at: "04:05" }],
  [{ repeat: "weekday", at: "18:30" }, { repeat: "weekday", at: "18:30" }],
  [{ repeat: "week", on: "thursday", at: "09:15" }, { repeat: "week", on: "thursday", at: "09:15" }],
  [{ repeat: "month", on: 1, at: "09:00" }, { repeat: "month", on: 1, at: "09:00" }],
  [{ repeat: "hour", at: "" }, { repeat: "hour" }],
  [{ repeat: "quarter-hour", at: "" }, { repeat: "quarter-hour" }],
  [{ repeat: "week", every: 2, on: "monday", at: "07:00", starting: "2026-11-02" },
    { repeat: "week", every: 2, on: "monday", at: "07:00", starting: "2026-11-02" }],
]) {
  test(`a schedule that repeats ${JSON.stringify(when)} is saved with only the fields it uses`, () => {
    const { run } = scheduleEditor(when);
    const { name: _n, timezone: _t, message: _m, enabled: _e, ...timing } =
      JSON.parse(run("JSON.stringify(scheduleForFile(workflow.schedules[0]))"));
    assert.deepEqual(timing, saved);
  });
}

test("changing the repeat keeps the chosen time", () => {
  const { run, element } = scheduleEditor({ at: "04:05" });
  element("schRepeat0").onchange({ target: { value: "weekday" } });

  assert.equal(run("workflow.schedules[0].repeat"), "weekday");
  assert.equal(run("workflow.schedules[0].at"), "04:05");
});

test("changing the time and weekday changes the schedule", () => {
  const { run, element } = scheduleEditor({ repeat: "week", on: "monday", at: "09:00" });
  element("schHour0").value = "04";
  element("schMinute0").value = "45";
  element("schPeriod0").value = "PM";
  element("schPeriod0").onchange();
  assert.equal(run("workflow.schedules[0].at"), "16:45");

  element("schDay0").onchange({ target: { value: "friday" } });
  assert.equal(run("workflow.schedules[0].on"), "friday");
});

test("a monthly schedule is offered the days every month has", () => {
  const { run, element } = scheduleEditor();
  element("schRepeat0").onchange({ target: { value: "month" } });
  run(`renderSchedulesTab(taskByNode("research"));`);

  const days = [...element("tabContent").innerHTML.matchAll(/id="schDate0"[^>]*>([\s\S]*?)<\/select>/g)][0][1];
  assert.equal((days.match(/<option/g) || []).length, 28);
  element("schDate0").onchange({ target: { value: "15" } });
  assert.equal(run("workflow.schedules[0].on"), 15);
});

test("repeating every few days, weeks or months counts from a start date that can be changed", () => {
  const { run, element } = scheduleEditor({ repeat: "week", on: "monday" });
  run(`renderDetail = () => renderSchedulesTab(taskByNode("research"));`);
  element("schEvery0").onchange({ target: { value: "2" } });

  assert.equal(run("workflow.schedules[0].every"), 2);
  assert.equal(run("workflow.schedules[0].starting"), run("todayIso()"));
  assert.match(element("tabContent").innerHTML, /id="schStarting0"/);
  const counts = element("tabContent").innerHTML.match(/id="schEvery0"[^>]*>([\s\S]*?)<\/select>/)[1];
  assert.deepEqual([...counts.matchAll(/value="(\d+)"/g)].map((m) => Number(m[1])), [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
  element("schStarting0").value = "2026-11-09";
  element("schStarting0").onchange();
  assert.equal(run("workflow.schedules[0].starting"), "2026-11-09");

  element("schRepeat0").onchange({ target: { value: "weekday" } });
  assert.equal(run("workflow.schedules[0].every"), 1);
  assert.equal(run("'starting' in scheduleForFile(workflow.schedules[0])"), false);
  assert.doesNotMatch(element("tabContent").innerHTML, /id="schEvery0"|id="schStarting0"/);
});

test("every few hours asks for the first time and the start, and every hour asks for neither", () => {
  const { run, element } = scheduleEditor({ repeat: "hour", at: "" });
  run(`renderDetail = () => renderSchedulesTab(taskByNode("research"));
       renderSchedulesTab(taskByNode("research"));`);
  assert.doesNotMatch(element("tabContent").innerHTML, /id="schTime0"|id="schStarting0"/);
  assert.match(element("tabContent").innerHTML, /id="schEvery0"/);

  element("schEvery0").onchange({ target: { value: "3" } });
  assert.match(element("tabContent").innerHTML, /id="schTime0"[\s\S]*id="schStarting0"/);
  const { name: _n, timezone: _t, message: _m, enabled: _e, ...timing } =
    JSON.parse(run("JSON.stringify(scheduleForFile(workflow.schedules[0]))"));
  assert.deepEqual(timing, { repeat: "hour", every: 3, at: "07:00", starting: run("todayIso()") });
});

test("every weekday has no number to choose", () => {
  const { element } = scheduleEditor({ repeat: "weekday" });
  assert.doesNotMatch(element("tabContent").innerHTML, /id="schEvery0"/);
});

for (const [hour, minute, period, at] of [
  ["12", "00", "AM", "00:00"],
  ["12", "00", "PM", "12:00"],
  ["01", "05", "AM", "01:05"],
  ["11", "59", "PM", "23:59"],
]) {
  test(`the time picker saves ${hour}:${minute} ${period} as the 24-hour time ${at}`, () => {
    const { run, element } = scheduleEditor();
    element("schHour0").value = hour;
    element("schMinute0").value = minute;
    element("schPeriod0").value = period;
    element("schHour0").onchange();

    assert.equal(run("workflow.schedules[0].at"), at);
  });
}

test("changing the repeat retains the latest time chosen in the open picker", () => {
  const { run, element } = scheduleEditor();
  element("schHour0").value = "05";
  element("schMinute0").value = "30";
  element("schPeriod0").value = "PM";
  element("schMinute0").onchange();
  element("schRepeat0").onchange({ target: { value: "weekday" } });

  assert.equal(run("workflow.schedules[0].at"), "17:30");
});

test("Escape closes the time picker and restores focus to its time display", () => {
  const { element } = scheduleEditor();
  const picker = element("schTimePicker0");
  picker.open = true;
  let prevented = false;
  picker.onkeydown({ key: "Escape", preventDefault() { prevented = true; } });

  assert.equal(picker.open, false);
  assert.equal(element("schTime0").focused, true);
  assert.equal(prevented, true);
});

test("moving focus outside the picker closes it", () => {
  const { element } = scheduleEditor();
  const picker = element("schTimePicker0");
  picker.open = true;
  picker.contains = () => false;
  picker.listeners.focusout({ relatedTarget: {} });

  assert.equal(picker.open, false);
});

test("the time zone changes without rewriting the scheduled time", () => {
  const { run, element } = scheduleEditor({ repeat: "weekday", at: "18:30" });
  element("schZone0").value = "Europe/Paris";
  element("schZone0").oninput();
  element("schZone0").onchange();

  assert.equal(run("workflow.schedules[0].timezone"), "Europe/Paris");
  assert.equal(run("workflow.schedules[0].at"), "18:30");
});

function zoneEditor() {
  const result = scheduleEditor({ repeat: "week", on: "monday", at: "08:00" }, { timezone: "America/Los_Angeles" });
  result.run(`timeZoneList = ["America/Los_Angeles", "America/New_York", "Europe/Paris", "UTC"];
              renderDetail = () => { throw new Error("Time zone edits must not replace the form"); };`);
  return result;
}

for (const [minutes, expected] of [
  [-480, "UTC-08:00"], [-210, "UTC-03:30"], [0, "UTC+00:00"], [330, "UTC+05:30"],
  [345, "UTC+05:45"], [630, "UTC+10:30"], [765, "UTC+12:45"],
]) {
  test(`standard UTC offsets format ${minutes} minutes as ${expected}`, () => {
    const { run } = editor();
    assert.equal(run(`formatTimeZoneOffset(${minutes})`), expected);
  });
}

test("only the selected time zone identifier is stored", async () => {
  const ui = zoneEditor();
  await ui.settle();

  ui.element("schZone0").onfocus();
  ui.element("schZone0").onkeydown({ key: "Enter", preventDefault() {} });
  assert.equal(ui.element("schZone0").value, "America/Los_Angeles");
  assert.equal(ui.run("workflow.schedules[0].timezone"), "America/Los_Angeles");
  assert.doesNotMatch(ui.run("JSON.stringify(workflow.schedules[0])"), /UTC-08:00|minutes/);
});

test("reopening the time zone picker reuses the offsets for known zones", async () => {
  const ui = zoneEditor();
  await ui.settle();
  ui.element("schZone0").onfocus();
  await ui.settle();
  ui.element("schZone0").onfocus();
  await ui.settle();
  assert.deepEqual(ui.offsetRequests.flat().sort(), ["America/Los_Angeles", "America/New_York", "Europe/Paris", "UTC"]);
});

test("searching by UTC offset selects the underlying IANA identifier", async () => {
  const ui = zoneEditor();
  ui.element("schZone0").onfocus();
  await ui.settle();
  ui.element("schZone0").value = "UTC+01:00";
  ui.element("schZone0").oninput();
  assert.match(ui.element("schZoneOptions0").innerHTML, /Europe\/Paris/);
  assert.doesNotMatch(ui.element("schZoneOptions0").innerHTML, /America\/New_York/);
  ui.element("schZone0").onkeydown({ key: "Enter", preventDefault() {} });

  assert.equal(ui.run("workflow.schedules[0].timezone"), "Europe/Paris");
  assert.equal(ui.element("schZone0").value, "Europe/Paris");
});

test("a typed IANA alias receives offset metadata without replacing the input", async () => {
  const ui = zoneEditor();
  const input = ui.element("schZone0");
  input.value = "Etc/UTC";
  input.oninput();
  input.onchange();
  await ui.settle();

  assert.equal(ui.element("schZone0"), input);
  assert.equal(ui.run("workflow.schedules[0].timezone"), "Etc/UTC");
  assert.equal(ui.run('timeZoneOffsets.get("Etc/UTC").minutes'), 0);
});

test("metadata updates preserve the time zone highlighted by keyboard navigation", async () => {
  const ui = zoneEditor();
  await ui.settle();
  ui.run(`requestTimeZoneOffsets = (names) => new Promise((resolve) => {
    globalThis.resolveZoneOffsets = () => resolve({
      offsets: Object.fromEntries(names.map((name) => [name, {"America/New_York": -300, "Europe/Paris": 60, UTC: 0}[name]])),
      problems: {}
    });
  });`);
  ui.element("schZone0").onfocus();
  ui.element("schZone0").onkeydown({ key: "ArrowDown", preventDefault() {} });
  ui.run("resolveZoneOffsets()");
  await ui.settle();

  ui.element("schZone0").onkeydown({ key: "Enter", preventDefault() {} });
  assert.equal(ui.run("workflow.schedules[0].timezone"), "America/New_York");
});

test("a failed offset request is visible and never displayed as UTC zero", async () => {
  const ui = zoneEditor();
  await ui.settle();
  ui.run(`timeZoneOffsets.clear();
          requestTimeZoneOffsets = async () => { throw new Error("connection lost"); };`);
  ui.element("schZone0").onfocus();
  await ui.settle();

  assert.match(ui.element("schZoneOptions0").innerHTML, /connection lost/i);
  assert.doesNotMatch(ui.element("schZoneOptions0").innerHTML, /UTC\+00:00/);
  assert.ok(ui.warnings.some((message) => /connection lost/i.test(message)));

  ui.run(`requestTimeZoneOffsets = async (names) => ({
    offsets: Object.fromEntries(names.map((name) => [name, {"America/Los_Angeles": -480, "America/New_York": -300, "Europe/Paris": 60, UTC: 0}[name]])),
    problems: {}
  });`);
  ui.element("schZone0").onfocus();
  await ui.settle();
  assert.equal(ui.run('timeZoneOffsets.get("America/Los_Angeles").minutes'), -480);
  assert.doesNotMatch(ui.element("schZoneOptions0").innerHTML, /connection lost/);
});

test("unknown time zone offsets retain the server's diagnostic", async () => {
  const { run } = editor();
  run(`requestTimeZoneOffsets = async () => ({offsets: {}, problems: {"Mars/Olympus": "Unknown time zone"}});`);
  await run('ensureTimeZoneOffsets(["Mars/Olympus"])');

  assert.doesNotMatch(run('timeZoneLabel("Mars/Olympus")'), /UTC\+00:00/);
  assert.equal(run('timeZoneOffsets.get("Mars/Olympus").problem'), "Unknown time zone");
});

test("missing offset metadata and invalid numeric offsets are rejected explicitly", async () => {
  const { run } = editor();
  for (const response of [
    { offsets: {}, problems: {} },
    { offsets: {}, problems: { UTC: "" } },
    { offsets: { UTC: 1.5 }, problems: {} },
    { offsets: { UTC: "0" }, problems: {} },
  ]) {
    run(`requestTimeZoneOffsets = async () => (${JSON.stringify(response)});`);
    await assert.rejects(run('ensureTimeZoneOffsets(["UTC"])'), { name: "Error" });
    assert.equal(run('timeZoneOffsets.has("UTC")'), false);
  }
  run(`requestTimeZoneOffsets = async () => ({offsets: {UTC: 0}, problems: {}});`);
  await run('ensureTimeZoneOffsets(["UTC"])');
  assert.equal(run('timeZoneOffsets.get("UTC").minutes'), 0);
});

test("the time zone suggestions are owned by the field and show all choices when opened", () => {
  const { element } = zoneEditor();
  element("schZone0").onfocus();

  assert.equal(element("schZoneOptions0").hidden, false);
  assert.match(element("schZoneOptions0").innerHTML, /America\/Los_Angeles/);
  assert.match(element("schZoneOptions0").innerHTML, /America\/New_York/);
  assert.equal(element("schZone0")["aria-expanded"], "true");
  assert.equal(element("schZone0")["aria-activedescendant"], "schZoneOption0-0");
});

test("typing filters time zones without replacing the input or schedule name", () => {
  const { run, element } = zoneEditor();
  const input = element("schZone0");
  const name = element("schName0");
  input.value = "pAr";
  input.oninput();

  assert.match(element("schZoneOptions0").innerHTML, /Europe\/Paris/);
  assert.doesNotMatch(element("schZoneOptions0").innerHTML, /America\/New_York/);
  assert.equal(element("schZone0"), input);
  assert.equal(element("schName0"), name);
  assert.equal(run("workflow.schedules[0].at"), "08:00");
});

test("ArrowDown and Enter select the next time zone without changing the schedule time", () => {
  const { run, element } = zoneEditor();
  const input = element("schZone0");
  input.onfocus();
  input.onkeydown({ key: "ArrowDown", preventDefault() {} });
  input.onkeydown({ key: "Enter", preventDefault() {} });

  assert.equal(run("workflow.schedules[0].timezone"), "America/New_York");
  assert.equal(run("workflow.schedules[0].at"), "08:00");
  assert.equal(input.value, "America/New_York");
  assert.equal(element("schZoneOptions0").hidden, true);
  assert.equal(input["aria-activedescendant"], undefined);
});

test("ArrowUp wraps to the last time zone", () => {
  const { run, element } = zoneEditor();
  const input = element("schZone0");
  input.onfocus();
  input.onkeydown({ key: "ArrowUp", preventDefault() {} });
  input.onkeydown({ key: "Enter", preventDefault() {} });

  assert.equal(run("workflow.schedules[0].timezone"), "UTC");
});

test("clicking a time zone keeps focus in the field and commits the selection", () => {
  const { run, element } = zoneEditor();
  const input = element("schZone0");
  input.onfocus();
  let prevented = false;
  const target = { closest: () => ({ dataset: { zone: "Europe/Paris" } }) };
  element("schZoneOptions0").onpointerdown({ target, preventDefault() { prevented = true; } });
  element("schZoneOptions0").onclick({ target });

  assert.equal(prevented, true);
  assert.equal(input.value, "Europe/Paris");
  assert.equal(run("workflow.schedules[0].timezone"), "Europe/Paris");
  assert.equal(element("schZoneOptions0").hidden, true);
});

for (const key of ["Escape", "Tab"]) {
  test(`${key} dismisses time zone suggestions without changing the saved zone`, () => {
    const { run, element } = zoneEditor();
    const input = element("schZone0");
    input.onfocus();
    input.onkeydown({ key, preventDefault() {} });

    assert.equal(element("schZoneOptions0").hidden, true);
    assert.equal(input["aria-expanded"], "false");
    assert.equal(run("workflow.schedules[0].timezone"), "America/Los_Angeles");
  });
}

test("the time zone toggle opens and closes suggestions without moving to the name field", () => {
  const { element } = zoneEditor();
  const toggle = element("schZoneToggle0");
  toggle.onclick();
  assert.equal(element("schZoneOptions0").hidden, false);
  assert.equal(element("schZone0").focused, true);

  toggle.onclick();
  assert.equal(element("schZoneOptions0").hidden, true);
  assert.equal(element("schName0").focused, undefined);
});

test("a full time zone name can still be entered even when it is absent from suggestions", () => {
  const { run, element } = zoneEditor();
  const input = element("schZone0");
  input.value = " Etc/UTC ";
  input.oninput();
  input.onchange();
  input.onblur();

  assert.equal(run("workflow.schedules[0].timezone"), "Etc/UTC");
  assert.equal(input.value, "Etc/UTC");
  assert.equal(element("schZoneOptions0").hidden, true);
});

test("UTC is available when the browser cannot enumerate time zones", () => {
  const { run } = editor();
  run(`timeZoneList = null;
       Intl = { DateTimeFormat: () => ({resolvedOptions: () => ({timeZone: "Europe/Paris"})}) };`);

  assert.deepEqual(JSON.parse(run("JSON.stringify(timeZoneOptions())")), ["Europe/Paris", "UTC"]);
});

test("interval schedules do not show an irrelevant time control", () => {
  const { run, element } = scheduleEditor();
  element("schRepeat0").onchange({ target: { value: "quarter-hour" } });

  assert.equal(run("workflow.schedules[0].repeat"), "quarter-hour");
  assert.equal(run("'at' in scheduleForFile(workflow.schedules[0])"), false);
  assert.doesNotMatch(element("tabContent").innerHTML, /id="schTime0"|id="schEvery0"/);
});

test("the automatic runs switch pauses and enables only its schedule", () => {
  const { run, element } = scheduleEditor();
  run(`workflow.schedules.push({...workflow.schedules[0], name: "evening", at: "18:00"});
       renderSchedulesTab(taskByNode("research"));`);
  const saved = () => JSON.parse(run("JSON.stringify(workflow.schedules.map(scheduleForFile))"));
  const [daily, evening] = saved();
  element("schOn0").onclick();
  assert.deepEqual(saved(), [{ ...daily, enabled: false }, evening]);
  element("schOn0").onclick();
  assert.deepEqual(saved(), [daily, evening]);
});

test("start now runs the named schedule's task without changing or enabling the schedule", () => {
  const { run, element, runs } = scheduleEditor({}, { enabled: false });
  element("schRun0").onclick();

  assert.deepEqual(runs, ["daily"]);
  assert.equal(run("workflow.schedules[0].at"), "07:00");
  assert.equal(run("workflow.schedules[0].enabled"), false);
});

test("multiple schedules have independent run actions", () => {
  const { run, element, runs } = scheduleEditor();
  run(`workflow.schedules.push({name: "evening", task: "research", repeat: "day", every: 1, on: null, at: "18:00",
         starting: "", timezone: "UTC", message: "", enabled: true});
       renderSchedulesTab(taskByNode("research"));`);
  element("schRun0").onclick();
  element("schRun1").onclick();
  element("schOn1").onclick();

  assert.deepEqual(runs, ["daily", "evening"]);
  assert.equal(run("workflow.schedules[0].enabled"), true);
  assert.equal(run("workflow.schedules[1].enabled"), false);
});

test("a schedule preview uses the server's instant and the authored time zone", () => {
  const { run } = scheduleEditor({}, { timezone: "America/Los_Angeles" });
  run(`schedulePreviews.set(schedulePreviewKey(workflow.schedules[0]), {problem: "", next: [1793079000]});
       scheduleTime = (seconds, zone) => JSON.stringify([seconds, zone]);`);
  assert.match(run("schedulePreviewHtml(workflow.schedules[0])"), /1793079000.*America\/Los_Angeles/);
});

test("an unavailable preview never invents a start time", () => {
  const { run } = scheduleEditor();
  run(`scheduleTime = () => { throw new Error("no instant to format"); };`);
  for (const problem of ["Unknown time zone", ""]) {
    run(`schedulePreviews.set(schedulePreviewKey(workflow.schedules[0]), {problem: ${JSON.stringify(problem)}, next: []});`);
    const html = run("schedulePreviewHtml(workflow.schedules[0])");
    assert.ok(html.trim());
    if (problem) assert.ok(html.includes(problem));
  }
});

test("a stopped server disables manual schedule execution", () => {
  const { run, element } = scheduleEditor();
  run(`session.serverActive = false;
       renderSchedulesTab(taskByNode("research"));`);

  const html = element("tabContent").innerHTML;
  assert.match(html, /id="schRun0"[^>]*\bdisabled\b/);
});

test("run failures remain available when the server is stopped", () => {
  const { run } = scheduleEditor();
  run(`session.serverActive = false;
       scheduleStatus = () => ({outcome: "failed", detail: "model unavailable"});`);

  assert.match(run("scheduleStatusHtml(workflow.schedules[0], 0)"), /model unavailable/);
});

test("editing a scheduled message preserves line breaks in the saved schedule", () => {
  const { run, element } = scheduleEditor();
  const message = element("schMessage0");
  message.value = "A long message\nwith several lines";
  message.oninput({ target: message });
  assert.equal(run("scheduleForFile(workflow.schedules[0]).message"), message.value);

  message.value = "Short";
  message.oninput({ target: message });
  assert.equal(run("workflow.schedules[0].message"), "Short");
});

test("deleting a schedule removes its saved message too", () => {
  const { run, element } = scheduleEditor({}, { message: "Check for updates" });
  assert.match(element("tabContent").innerHTML, /Check for updates/);

  element("schDelete0").onclick();
  assert.equal(run("workflow.schedules.length"), 0);
  assert.doesNotMatch(run("JSON.stringify(workflowIntoGraph())"), /Check for updates/);
});
