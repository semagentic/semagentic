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
       channelInfo("chat_server").settings = {memory: {enabled: ${memory}}};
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
