/* Run with node --test tests/test_memory_ui.js. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const web = (name) => fs.readFileSync(path.join(__dirname, "../semagentic/web", name), "utf8");
// An object made inside the page's context, as one of this file's own to compare.
const plain = (value) => JSON.parse(JSON.stringify(value));

const SCHEMA = { profile_sections: ["Timezone", "Availability"], fact_categories: ["Meeting"], capture_rules: "Date meetings." };

/** The task model, its tabs and its sidebar row, with the Chat server's memory switch as `memory` says. */
function memoryEditor({ memory = true, input = "chat_server", schema = null } = {}) {
  const elements = new Map();
  const context = vm.createContext({
    document: {
      addEventListener() {},
      createElement: (tag) => ({ tag, className: "", innerHTML: "", setAttribute() {} }),
      querySelectorAll: () => [],
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, {
          id, value: "", style: {},
          addEventListener() {}, setAttribute() {}, removeAttribute() {},
          querySelectorAll: () => [], querySelector: () => null, focus() {}, select() {},
          append(child) { (this.children ||= []).push(child); },
        });
        return elements.get(id);
      },
    },
    window: { addEventListener() {} },
    console,
    getComputedStyle: () => ({ paddingBottom: "21px", lineHeight: "21px" }),
    esc: (text) => String(text),
    systemSettings: () => ({}),
    scheduleStatus: () => null,
    session: {},
    setTimeout: () => 0,
    clearTimeout() {},
    mcpApps: { clear() {} },
    graphProblems: [],
    // Defined by app.js and theme.js, which this harness does not load.
    renderSourcesTab() {},
    renderCodeTab() {},
    renderTestTab() {},
    buildingIndex: () => false,
    activeTheme: () => "dark",
  });
  vm.runInContext(web("icons.js"), context);
  vm.runInContext(web("messages.js"), context);
  vm.runInContext(web("workflow.js"), context);
  const run = (code) => vm.runInContext(code, context);
  run(`workflow.input = ${JSON.stringify(input)};
       channelInfo("chat_server").settings = {allow_from: [], memory: {enabled: ${memory}, dream: {enabled: false}}};
       workflow.tasks = [
         taskFromNode({name: "assistant", spec: {can_interact: true, ${schema ? "memory_schema: " + JSON.stringify(schema) : ""}}, prompt: "p"}),
         taskFromNode({name: "worker", spec: {}, prompt: "p"}),
       ];
       loadMissingMcpServers = () => {};
       ensureLocalModelInfo = () => {};
       refreshThinkingControls = () => {};`);
  const show = (task, tab) => {
    elements.delete("tabBar");
    elements.delete("sbList");
    run(`view.panel = "task"; view.taskId = "${task}"; view.tab = "${tab}"; renderSidebar(); drawDetail();`);
  };
  const tabs = () => (elements.get("tabBar").children || []).map((tab) => tab.innerHTML.split("</svg>").pop());
  const tab = (label) => elements.get("tabBar").children.find((button) => button.innerHTML.endsWith(label));
  const rows = () => elements.get("sbList").children.map((row) => row.innerHTML);
  return { run, show, tabs, tab, rows, element: (id) => context.document.getElementById(id) };
}

test("Chat server keeps the common Channel settings page even with memory enabled", () => {
  const { run, element } = memoryEditor();
  run('renderChannelPanel(document.getElementById("detailPanel"), "chat_server")');
  const html = element("detailPanel").innerHTML;
  assert.match(html, /Set up this channel[\s\S]*>Channel settings<\/div><div class="panel-card channel-settings"/);
  assert.doesNotMatch(html, /Chat settings|channelPageTab-|memoryEnabled|dreamModel|on the Channel tab/);
});

test("Interactive controls the switch, memory tools and task tab only for Chat server", () => {
  const { run, element, show, tabs } = memoryEditor();
  const html = () => element("tabContent").innerHTML;
  run(`render = () => { document.getElementById("tabBar").children = []; drawDetail(); };`);
  show("worker", "agent");
  assert.doesNotMatch(html(), /memoryEnabled|data-memory-tool/);
  element("acceptUserSelect").onchange({target: {value: "yes"}});
  assert.match(html(), /id="acceptUserSelect"[\s\S]*id="memoryEnabled" type="checkbox" checked/);
  assert.match(html(), /data-memory-tool/);
  assert.ok(tabs().includes("Memory"));
  element("acceptUserSelect").onchange({target: {value: "no"}});
  assert.doesNotMatch(html(), /memoryEnabled|data-memory-tool/);
  assert.ok(!tabs().includes("Memory"));
  for (const input of ["local", "telegram", "discord", "slack"]) {
    run(`workflow.input = "${input}";`);
    show("assistant", "agent");
    assert.doesNotMatch(html(), /memoryEnabled|data-memory-tool/);
    assert.ok(!tabs().includes("Memory"));
  }
});

test("the Agent switch enables the task's Memory tab and respects failed saves and a running server", async () => {
  const { run, element, show, tabs } = memoryEditor({ memory: false });
  run(`const settings = channelInfo("chat_server").settings;
       session.conn = {async request(method, params) {
         if (method === "set_channel_memory") {
           settings.memory = params.memory;
           return {users: []};
         }
         if (method === "get_channel") return settings;
       }};
       render = () => { document.getElementById("tabBar").children = []; drawDetail(); };`);
  const html = () => element("tabContent").innerHTML;
  const toggle = (checked) => element("memoryEnabled").onchange({target: {checked}});
  show("assistant", "agent");
  assert.match(html(), /id="memoryEnabled" type="checkbox"> Enable memory/);
  assert.ok(!tabs().includes("Memory"));
  await toggle(true);
  assert.ok(tabs().includes("Memory"));
  assert.match(html(), /id="memoryEnabled" type="checkbox" checked/);
  show("assistant", "memory");
  assert.match(html(), /Profile sections[\s\S]*Fact categories[\s\S]*Memory settings[\s\S]*Dreaming[\s\S]*Users/);
  assert.doesNotMatch(html(), /id="memoryEnabled"/);
  show("assistant", "agent");
  await toggle(false);
  assert.ok(!tabs().includes("Memory"));
  run(`session.conn.request = async () => { throw new Error("Could not save memory settings"); };`);
  await toggle(true);
  assert.ok(!tabs().includes("Memory"));
  assert.match(html(), /id="memoryEnabled"[\s\S]*role="alert"[^>]*>Could not save memory settings/);
  run("session.serverActive = true; render()");
  assert.match(html(), /id="memoryEnabled" type="checkbox" disabled/);
});

test("a saved schema alone never opens visitor data, settings or Dreaming", () => {
  for (const options of [{memory: false}, {input: "telegram"}, {interactive: false}]) {
    const { run, show, element } = memoryEditor({...options, schema: SCHEMA});
    if (options.interactive === false) run('taskByNode("assistant").agent.canInteract = false;');
    run("const requests = []; session.conn = {request(method) { requests.push(method); }};");
    show("assistant", "memory");
    assert.match(element("tabContent").innerHTML, /Profile sections/);
    assert.doesNotMatch(element("tabContent").innerHTML, /memoryEmbedding|dreamModel|memoryUsersRefresh/);
    assert.deepEqual(plain(run("requests")), []);
  }
});

test("Dreaming offers the task's model menu and saves its own model by id", async () => {
  const { run, show, element } = memoryEditor();
  run(`const assistant = taskByNode("assistant");
       assistant.agent.model = "provider/one";
       workflow.knownModels = [
         {provider: "Hosted", model: "provider/one", label: "One", cost_band: 2},
         {provider: "Other", model: "provider/two", label: "Two", cost_band: 1},
         {provider: "Other", model: "voice-live"},
       ];
       workflow.voiceModelPrefixes = ["voice-"];
       workflow.recentModels = ["provider/two", "ollama/local"];
       workflow.engines = ["vllm", "ollama"];
       let menu;
       openDropdown = (button, rows, pick, remove) => { menu = {rows, pick, remove}; };
       globalThis.forgetModel = (id) => { workflow.recentModels = workflow.recentModels.filter(model => model !== id); };
       const memory = channelInfo("chat_server").settings.memory;
       memory.dream = {enabled: false, instructions: "Keep it brief."};
       memoryPage.users = [];
       render = () => {};
       session.conn = {async request(method, params) {
         if (method === "set_channel_memory") { memory.dream = params.memory.dream; return {users: []}; }
         if (method === "get_channel") return {memory};
       }};`);
  const open = (id) => element(id).onclick({ stopPropagation() {} });
  show("assistant", "agent");
  open("modelBtn");
  const taskRows = plain(run("menu.rows"));

  show("assistant", "memory");
  assert.match(element("tabContent").innerHTML, /id="dreamModel"[^>]*title="provider\/one">One<\/button>/);
  assert.doesNotMatch(element("tabContent").innerHTML, /dreamModels/);
  open("dreamModel");
  assert.deepEqual(plain(run("menu.rows")), taskRows);
  run('menu.remove("ollama/local")');
  open("dreamModel");
  assert.equal(run('menu.rows.some(row => row.value === "ollama/local")'), false);
  await run('menu.pick("provider/two")');
  assert.deepEqual(plain(run("memory.dream")), {enabled: false, instructions: "Keep it brief.", model: "provider/two"});
  show("assistant", "memory");
  assert.match(element("tabContent").innerHTML, /title="provider\/two">Two<\/button>/);

  open("dreamModel");
  run("menu.pick(OTHER_MODEL)");
  assert.equal(element("engineModel").value, "Two");
  open("engineBtn");
  run('menu.pick("ollama")');
  assert.equal(element("engineModel").value, "");
  element("engineModel").value = "my-model";
  await element("engineModel").onblur({relatedTarget: null});
  assert.equal(run("memory.dream.model"), "ollama/my-model");
  assert.equal(run("assistant.agent.model"), "provider/one");
});

test("a conflicting profile save shows the latest profile and keeps the draft for merging", async () => {
  const { run } = memoryEditor();
  run(`render = () => {};
       loadMemoryUsers = () => {};
       const saves = [];
       const current = {profile: "Berlin", profile_revision: "second", facts: [], unreadable: []};
       Object.assign(memoryPage, { open: "ana", profile: "Mornings",
         detail: {...current, profile: "Paris", profile_revision: "first"} });
       session.conn = {async request(method, params, unlogged) {
         if (method === "get_user_memory") return current;
         saves.push({method, params, unlogged});
         if (saves.length === 1) throw {fromServer: true, code: "memory.files.profile_changed"};
         return {...current, profile: params.profile, profile_revision: "third"};
       }};`);
  await run('saveMemoryProfile("ana", memoryPage.profile)');

  assert.deepEqual(plain(run("saves[0]")), {method: "set_user_memory_profile",
    params: {user_id: "ana", profile: "Mornings", profile_revision: "first"}, unlogged: true});
  assert.match(run("memoryPage.error"), /profile changed/i);
  assert.match(run("memoryUserHtml()"), /Berlin[\s\S]*Mornings/);

  await run('saveMemoryProfile("ana", memoryPage.profile = "Berlin, mornings")');
  assert.equal(run("saves[1].params.profile_revision"), "second");
  assert.equal(run("memoryPage.profile"), null);
  assert.equal(run("memoryPage.detail.profile"), "Berlin, mornings");
  assert.equal(run("memoryPage.error"), "");
});

test("a memory schema is saved as it was loaded, and an empty one is not saved", () => {
  const { run } = memoryEditor({ schema: SCHEMA });

  assert.deepEqual(plain(run(`nodeSpec(taskByNode("assistant")).memory_schema`)), SCHEMA);
  assert.equal(run(`"memory_schema" in nodeSpec(taskByNode("worker"))`), false);
});

test("the schema's lists are saved trimmed, without blank lines or repeats", () => {
  const { run } = memoryEditor();
  run(`Object.assign(taskByNode("assistant").agent.memorySchema,
         {profileSections: " Timezone \\n\\nTimezone\\nContacts", factCategories: "Meeting\\n", exclusions: "  "});`);

  assert.deepEqual(plain(run(`nodeSpec(taskByNode("assistant")).memory_schema`)),
    { profile_sections: ["Timezone", "Contacts"], fact_categories: ["Meeting"] });
});

test("the interactive task has a Memory tab after Code while memory is on, and other tasks do not", () => {
  const { show, tabs } = memoryEditor();

  show("assistant", "agent");
  const names = tabs();
  assert.equal(names[names.indexOf("Code") + 1], "Memory");
  show("worker", "agent");
  assert.equal(tabs().includes("Memory"), false);
});

test("with memory off, only a task whose file has a schema keeps its Memory tab", () => {
  for (const options of [{ memory: false }, { input: "telegram" }, { memory: false, schema: SCHEMA }]) {
    const editor = memoryEditor(options);
    editor.show("assistant", "agent");
    assert.equal(editor.tabs().includes("Memory"), Boolean(options.schema), JSON.stringify(options));
  }
});

test("an interactive task with no schema is marked until it has profile sections and fact categories", () => {
  const { run, show, tab, rows } = memoryEditor();

  show("assistant", "agent");
  assert.match(tab("Memory").innerHTML, /class="ic tab-mark pulsing"/);
  assert.match(rows()[0], /class="sb-flag pulsing" data-task-tab="memory"/);
  assert.doesNotMatch(rows()[1], /data-task-tab="memory"/);

  run(`taskByNode("assistant").agent.memorySchema.profileSections = "Timezone";`);
  show("assistant", "agent");
  assert.match(tab("Memory").innerHTML, /tab-mark pulsing/);

  run(`taskByNode("assistant").agent.memorySchema.factCategories = "Meeting";`);
  show("assistant", "agent");
  assert.doesNotMatch(tab("Memory").innerHTML, /tab-mark/);
  assert.doesNotMatch(rows()[0], /data-task-tab="memory"/);
});

test("the memory tools show on the interactive task's Agent tab, are never saved, and gray out while memory is off", () => {
  const on = memoryEditor({ schema: SCHEMA });
  on.show("assistant", "agent");
  const pills = [...on.element("tabContent").innerHTML.matchAll(/<span class="tool-tag([^"]*)" data-memory-tool="(\w+)"/g)];
  assert.deepEqual(pills.map(([, , name]) => name), ["MemorySearch", "MemorySave", "MemoryForget", "MemoryUpdateProfile"]);
  assert.ok(pills.every(([, cls]) => cls === ""));
  assert.equal(plain(on.run(`nodeSpec(taskByNode("assistant")).config.allowed_tools`)).some((name) => name.startsWith("Memory")), false);

  on.show("worker", "agent");
  assert.doesNotMatch(on.element("tabContent").innerHTML, /data-memory-tool/);

  const off = memoryEditor({ memory: false });
  off.show("assistant", "agent");
  const grayed = [...off.element("tabContent").innerHTML.matchAll(/<span class="tool-tag([^"]*)" data-memory-tool/g)];
  assert.equal(grayed.length, 4);
  assert.ok(grayed.every(([, cls]) => cls === " tool-off"));
});
