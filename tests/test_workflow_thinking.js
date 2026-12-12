/* Run with node --test tests/test_workflow_thinking.js. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function editor() {
  const elements = new Map();
  const context = vm.createContext({
    document: {
      addEventListener() {},
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, {});
        return elements.get(id);
      },
    },
    window: {},
    esc: (text) => String(text),
    systemSettings: () => ({ history_policy: "compaction" }),
  });
  vm.runInContext(fs.readFileSync(
    path.join(__dirname, "../semagentic/web/workflow.js"), "utf8"), context);
  vm.runInContext(`
    workflow.knownModels = [
      {model: "always-on", thinking: {mode: "adaptive", can_disable: false, supports_budget: false}},
      {model: "adaptive", thinking: {mode: "adaptive", can_disable: true, supports_budget: false}},
      {model: "between-tools", thinking: {mode: "adaptive", can_disable: true, supports_budget: false,
        off_mode: "between_tools"}},
      {model: "manual", thinking: {mode: "manual", can_disable: true, supports_budget: true}},
      {model: "leveled", thinking: {mode: "adaptive", can_disable: false, supports_budget: false,
        levels: ["low", "medium", "high", "xhigh"], default_level: "high"}}
    ];
  `, context);
  return (code) => vm.runInContext(code, context);
}

test("always-on control is disabled without changing saved settings", () => {
  const run = editor();
  run('var task = {agent: {model: "always-on", thinking: false, thinkingBudget: 0}};');
  assert.match(run("thinkingControls(task)"), /disabled/);
  assert.match(run("thinkingControls(task)"), /Adaptive — always on/);
  assert.match(run("thinkingControls(task)"), /saved off setting is incompatible/);
  assert.equal(run("task.agent.thinking"), false);
  run("refreshThinkingControls(task); document.getElementById('thinkingDefaultsBtn').onclick();");
  assert.equal(run("task.agent.thinking"), true);
  assert.equal(run("task.agent.thinkingBudget"), undefined);
  assert.equal(run("thinkingSettingsIssue(task)"), "");
});

test("model switches preserve budgets and explain incompatibility", () => {
  const run = editor();
  run('var task = {agent: {model: "manual", thinking: true, thinkingBudget: 2048}};');
  assert.equal(run("thinkingSettingsIssue(task)"), "");
  run('task.agent.model = "always-on"; refreshThinkingControls(task);');
  assert.match(run("thinkingControls(task)"), /numeric thinking budget is incompatible/);
  assert.equal(run("task.agent.thinkingBudget"), 2048);
  run('task.agent.model = "manual";');
  assert.equal(run("thinkingSettingsIssue(task)"), "");
});

test("adaptive optional thinking allows off but rejects a saved manual budget", () => {
  const run = editor();
  run('var task = {agent: {model: "adaptive", thinking: true, thinkingBudget: 2048}};');
  assert.match(run("thinkingControls(task)"), /numeric thinking budget is incompatible/);
  assert.doesNotMatch(run("thinkingControls(task)"), /disabled/);
  run("task.agent.thinking = false;");
  assert.equal(run("thinkingSettingsIssue(task)"), "");
});

test("unknown models retain the on/off control and saved budgets", () => {
  const run = editor();
  run('var task = {agent: {model: "local/unknown", thinking: true, thinkingBudget: 2048}};');
  assert.equal(run("thinkingSettingsIssue(task)"), "");
  assert.doesNotMatch(run("thinkingControls(task)"), /disabled|thinkingDefaultsBtn/);
  assert.equal(run("task.agent.thinkingBudget"), 2048);
});

test("between-tools mode is labeled without promising no reasoning", () => {
  const run = editor();
  run('var task = {agent: {model: "between-tools", thinking: false, thinkingBudget: 0}};');
  assert.match(run("thinkingControls(task)"), /Between tools only/);
  assert.equal(run("thinkingSettingsIssue(task)"), "");
});

test("a model with levels offers each one beside its default", () => {
  const run = editor();
  run('var task = {agent: {model: "leveled", thinking: true}};');
  const values = [...run("thinkingLevelControl(task)").matchAll(/<option value="([^"]*)"/g)].map((m) => m[1]);
  assert.deepEqual(values, ["", "low", "medium", "high", "xhigh"]);
  assert.doesNotMatch(run("thinkingLevelControl(task)"), /disabled/);
  run("refreshThinkingControls(task); document.getElementById('thinkingLevelSelect').onchange({target: {value: 'xhigh'}});");
  assert.equal(run("task.agent.thinkingLevel"), "xhigh");
  assert.match(run("thinkingLevelControl(task)"), /<option value="xhigh" selected>/);
  run("document.getElementById('thinkingLevelSelect').onchange({target: {value: ''}});");
  assert.equal(run("task.agent.thinkingLevel"), undefined);
});

test("models without levels show the level menu disabled", () => {
  const run = editor();
  for (const model of ["always-on", "manual", "local/unknown"]) {
    run(`var task = {agent: {model: "${model}", thinking: true}};`);
    assert.match(run("thinkingLevelControl(task)"), /id="thinkingLevelSelect" disabled/);
  }
});

test("the level menu is disabled while thinking is off, and keeps the chosen level", () => {
  const run = editor();
  run('var task = {agent: {model: "manual", thinking: false, thinkingLevel: undefined}};');
  run('workflow.knownModels.push({model: "leveled-off", thinking: {mode: "adaptive", can_disable: true, ' +
    'supports_budget: false, levels: ["low", "high"], default_level: "low"}});');
  run('task.agent.model = "leveled-off"; task.agent.thinkingLevel = "high";');
  assert.match(run("thinkingLevelControl(task)"), /id="thinkingLevelSelect" disabled/);
  assert.match(run("thinkingLevelControl(task)"), /<option value="high" selected>/);
  run("refreshThinkingControls(task); document.getElementById('thinkingSelect').onchange({target: {value: 'on'}});");
  assert.doesNotMatch(run("thinkingLevelControl(task)"), /disabled/);
});

test("choosing a level replaces the saved numeric budget", () => {
  const run = editor();
  run('var task = {agent: {model: "leveled", thinking: true, thinkingBudget: 2048}};');
  run("refreshThinkingControls(task); document.getElementById('thinkingLevelSelect').onchange({target: {value: 'xhigh'}});");
  assert.equal(run("task.agent.thinkingBudget"), undefined);
  assert.equal(run("task.agent.thinkingLevel"), "xhigh");
  assert.equal(run("thinkingSettingsIssue(task)"), "");
});

test("a saved level the model lacks is kept and flagged until defaults are chosen", () => {
  const run = editor();
  run('var task = {agent: {model: "leveled", thinking: true, thinkingLevel: "xhigh"}};');
  assert.equal(run("thinkingSettingsIssue(task)"), "");
  run('task.agent.model = "always-on";');
  assert.notEqual(run("thinkingSettingsIssue(task)"), "");
  assert.equal(run("task.agent.thinkingLevel"), "xhigh");
  run("useThinkingDefaults(task);");
  assert.equal(run("task.agent.thinkingLevel"), undefined);
  assert.equal(run("thinkingSettingsIssue(task)"), "");
});

test("a level is saved while thinking is on and read back", () => {
  const run = editor();
  run(`var task = {name: "Task", agent: {
    model: "leveled", thinking: true, thinkingLevel: "xhigh", tools: [], maxTokens: 8192, usesFilesFrom: [], listensTo: [], sources: [],
    memorySchema: memorySchemaFromFile(null),
  }};`);
  assert.equal(run("nodeSpec(task).config.thinking_level"), "xhigh");
  assert.equal(run("taskFromNode({name: 'task', spec: nodeSpec(task)}).agent.thinkingLevel"), "xhigh");
  assert.equal(run("taskFromNode({name: 'task', spec: {config: {}}}).agent.thinkingLevel"), undefined);
  run("task.agent.thinking = false;");
  assert.equal(run("'thinking_level' in nodeSpec(task).config"), false);
});

test("using model defaults omits the incompatible budget from the saved spec", () => {
  const run = editor();
  run(`var task = {name: "Task", agent: {
    model: "always-on", thinking: false, thinkingBudget: 0, tools: [], maxTokens: 8192, usesFilesFrom: [], listensTo: [], sources: [],
    memorySchema: memorySchemaFromFile(null),
  }};`);
  assert.equal(run("nodeSpec(task).config.thinking_budget"), 0);
  run("useThinkingDefaults(task);");
  assert.equal(run("'thinking_budget' in nodeSpec(task).config"), false);
});


test("a response timeout is saved only when the author set one, and read back", () => {
  const run = editor();
  run(`var task = {name: "Task", agent: {
    model: "manual", thinking: true, tools: [], maxTokens: 32768, responseTimeout: null, usesFilesFrom: [], listensTo: [], sources: [],
    memorySchema: memorySchemaFromFile(null),
  }};`);
  assert.equal(run("'stream_chunk_timeout_secs' in nodeSpec(task).config"), false);
  run("task.agent.responseTimeout = 600;");
  assert.equal(run("nodeSpec(task).config.stream_chunk_timeout_secs"), 600);
  assert.equal(run("taskFromNode({name: 'task', spec: nodeSpec(task)}).agent.responseTimeout"), 600);
  assert.equal(run("taskFromNode({name: 'task', spec: {config: {}}}).agent.responseTimeout"), null);
});


test("a local model's limits are asked of its server and shown read-only", async () => {
  const run = editor();
  run(`
    var asked = [];
    var session = {conn: {request: (method, params) => {
      asked.push([method, params]);
      return Promise.resolve({context_window: 262144, max_output_tokens: 262144, history_chars: 711000});
    }}};
    workflow.engines = ["vllm"];
    var task = {name: "Task", node: "task", agent: {
      model: "vllm/qwen", baseUrl: "http://localhost:8000/v1", maxTokens: 8192, historyChars: null
    }};
  `);
  assert.equal(run("modelCapabilityValue('vllm/qwen', 'context_window')"), undefined);
  run("ensureLocalModelInfo(task); ensureLocalModelInfo(task);");
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(run("asked.length"), 1);
  assert.equal(run("JSON.stringify(asked[0][1])"),
    JSON.stringify({model: "vllm/qwen", base_url: "http://localhost:8000/v1", max_tokens: 8192}));
  assert.equal(run("modelCapabilityValue('vllm/qwen', 'context_window')"), 262144);
  assert.equal(run("modelCapabilityEditable('vllm/qwen', 'context_window')"), false);
  assert.equal(run("modelCapabilityEditable('vllm/qwen', 'max_output_tokens')"), false);
  assert.equal(run("historyChars(task)"), 711000);

  run("task.agent.maxTokens = 32768; ensureLocalModelInfo(task);");
  assert.equal(run("asked.length"), 2);
});

test("a hosted model is not asked about", () => {
  const run = editor();
  run(`
    var asked = [];
    var session = {conn: {request: (method) => { asked.push(method); return Promise.resolve({}); }}};
    workflow.engines = ["vllm"];
    ensureLocalModelInfo({agent: {model: "gpt-5.6-sol", baseUrl: "", maxTokens: 8192}});
  `);
  assert.equal(run("asked.length"), 0);
});


test("counts are shown with digit grouping and read back with or without it", () => {
  const run = editor();
  assert.equal(run("formatCount(2848248)"), (2848248).toLocaleString());
  assert.equal(run("formatCount(null)"), "");
  assert.equal(run("parseCount('2,848,248')"), 2848248);
  assert.equal(run("parseCount('2848248')"), 2848248);
  assert.equal(run("parseCount('2.848.248')"), 2848248);
  assert.ok(Number.isNaN(run("parseCount('')")));
  assert.ok(Number.isNaN(run("parseCount('12k')")));
});
