/* Run with node --test tests/test_model_labels_ui.js. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const LONG = "accounts/fireworks/models/kimi-k3";

function editor() {
  const context = vm.createContext({
    document: { addEventListener() {}, getElementById: () => ({}) },
    window: {},
    esc: (text) => String(text),
    icon: (name) => `<${name}>`,
    systemSettings: () => ({ history_policy: "compaction" }),
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../semagentic/web/workflow.js"), "utf8"), context);
  vm.runInContext(`
    workflow.knownModels = [
      {provider: "Fireworks", model: "${LONG}", label: "kimi-k3",
       context_window: {value: 1040000, editable: false}},
      {provider: "Anthropic", model: "claude-opus-5-5", label: "claude-opus-5-5"},
    ];
  `, context);
  return { run: (code) => vm.runInContext(code, context) };
}

test("a listed id shows its label, and every other name shows as itself", () => {
  const { run } = editor();
  assert.equal(run(`modelLabel("${LONG}")`), "kimi-k3");
  assert.equal(run('modelLabel("claude-opus-5-5")'), "claude-opus-5-5");
  assert.equal(run('modelLabel("accounts/my-team/models/mine")'), "accounts/my-team/models/mine");
  assert.equal(run('modelLabel("vllm/my-model")'), "vllm/my-model");
});

test("a typed label stands for the id, and every other name is its own", () => {
  const { run } = editor();
  assert.equal(run('modelIdFor("kimi-k3")'), LONG);
  assert.equal(run(`modelIdFor("${LONG}")`), LONG);
  assert.equal(run('modelIdFor("gpt-5.6-luna")'), "gpt-5.6-luna");
});

test("an id wins over another entry's label of the same name", () => {
  const { run } = editor();
  run('workflow.knownModels.push({model: "kimi-k3", label: "other"});');
  assert.equal(run('modelIdFor("kimi-k3")'), "kimi-k3");
});

test("a task written with a label still finds the model's limits", () => {
  const { run } = editor();
  assert.equal(run('modelCapabilityValue("kimi-k3", "context_window")'), 1040000);
});

test("a cost mark repeats the sign once for each band", () => {
  const { run } = editor();
  run(`
    workflow.knownModels = [
      {provider: "P", model: "one", cost_band: 1},
      {provider: "P", model: "two", cost_band: 2},
      {provider: "P", model: "three", cost_band: 3},
      {provider: "P", model: "unpriced"},
    ];
  `);
  const signs = (name) => run(`modelCostMark("${name}")`).split("<currency-dollar>").length - 1;
  assert.equal(signs("one"), 1);
  assert.equal(signs("two"), 2);
  assert.equal(signs("three"), 3);
  assert.equal(run('modelCostMark("unpriced")'), "");
  assert.equal(run('modelCostMark("typed-by-hand")'), "");
});

test("a cost mark's tooltip gives the listed price", () => {
  const { run } = editor();
  for (const [price, shown] of [[0.006, "$0.006"], [0.01, "$0.01"], [0.075, "$0.075"], [0.3, "$0.30"], [1, "$1.00"]]) {
    run(`workflow.knownModels = [{provider: "P", model: "m", cost_band: 1, cached_input_price: ${price}}];`);
    assert.ok(run('modelCostMark("m")').includes(`title="${shown} `), shown);
  }
});

test("a cost mark with no price shows its note", () => {
  const { run } = editor();
  run(`workflow.knownModels = [{provider: "P", model: "voice", cost_band: 3, cost_note: "note from the list"}];`);
  assert.equal(run('modelCostMark("voice")').match(/title="([^"]*)"/)[1], "note from the list");
});

test("a cost mark with neither a price nor a note still has a tooltip, without a number", () => {
  const { run } = editor();
  run(`workflow.knownModels = [{provider: "P", model: "voice", cost_band: 3}];`);
  const title = run('modelCostMark("voice")').match(/title="([^"]*)"/)[1];
  assert.ok(title);
  assert.doesNotMatch(title, /\$/);
});

// -- where a model served here is reached -------------------------------------

function withStorage() {
  const ui = editor();
  ui.run(`var stored = {}; window.localStorage = {
    getItem: (key) => (key in stored ? stored[key] : null), setItem: (key, value) => { stored[key] = value; } };
    workflow.engines = ["vllm", "ollama"];`);
  return ui;
}

test("each engine starts at its own address, and one typed for an engine is kept for that engine only", () => {
  const { run } = withStorage();
  assert.equal(run('localBaseUrl("vllm")'), "http://localhost:8000/v1");
  assert.equal(run('localBaseUrl("ollama")'), "http://localhost:11434");
  // A bare id is routed to Ollama, so it starts where Ollama does.
  assert.equal(run('localBaseUrl("")'), "http://localhost:11434");

  run('setLocalBaseUrl("vllm", "http://gpu-box:9000/v1")');
  assert.equal(run('localBaseUrl("vllm")'), "http://gpu-box:9000/v1");
  assert.equal(run('localBaseUrl("ollama")'), "http://localhost:11434");
});

test("a model picked under another engine does not keep the address of the one it replaces", () => {
  const { run } = withStorage();
  run('var task = {agent: {model: "ollama/phi3:mini", baseUrl: "http://localhost:8000/v1"}};');
  run('syncBaseUrl(task, "vllm/qwen")');
  assert.equal(run("task.agent.baseUrl"), "http://localhost:11434");

  // Under the same engine the task's own address stays.
  run('task.agent.baseUrl = "http://localhost:11500"; task.agent.model = "ollama/llama3"');
  run('syncBaseUrl(task, "ollama/phi3:mini")');
  assert.equal(run("task.agent.baseUrl"), "http://localhost:11500");

  // A hosted model carries none.
  run('task.agent.model = "gpt-6-luna"; syncBaseUrl(task, "ollama/llama3")');
  assert.equal(run("task.agent.baseUrl"), "");
});
