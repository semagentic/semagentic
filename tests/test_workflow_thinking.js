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
      {model: "manual", thinking: {mode: "manual", can_disable: true, supports_budget: true}}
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

test("using model defaults omits the incompatible budget from the saved spec", () => {
  const run = editor();
  run(`var task = {name: "Task", agent: {
    model: "always-on", thinking: false, thinkingBudget: 0, tools: [], maxTokens: 8192
  }};`);
  assert.equal(run("nodeSpec(task).config.thinking_budget"), 0);
  run("useThinkingDefaults(task);");
  assert.equal(run("'thinking_budget' in nodeSpec(task).config"), false);
});
