"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const MODEL = "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4";

function editor() {
  const requests = [];
  const context = vm.createContext({
    window: { addEventListener() {} },
    console,
    MEMORY_CHANNEL: "chat_server",
    SCHEDULE_CHANNEL: "schedule",
    workflow: { recentModels: [], input: "local" },
    view: { panel: "task" },
    render() {},
    setState() {},
  });
  const source = fs.readFileSync(path.join(__dirname, "../semagentic/web/app.js"), "utf8");
  vm.runInContext(source.slice(0, source.lastIndexOf("/* -- wiring")), context);
  context.request = async (method) => {
    requests.push(method);
    return { models: [MODEL] };
  };
  vm.runInContext(`
    session.conn = {request};
    showServerState = () => {};
    persistJobHistory = () => {};
    setState = () => {};
    // Defined by workflow.js, which this harness does not load.
    CHANNELS = {};
  `, context);
  return {
    requests,
    run: (code) => vm.runInContext(code, context),
    settle: () => new Promise((resolve) => setImmediate(resolve)),
  };
}

test("channel passes refresh recent models just like browser passes", async () => {
  const ui = editor();
  ui.run(`updateJob({job_id: "telegram-job", channel: "telegram", seq: 1,
    status: "waiting_for_input", event: {type: "pass_complete"}});`);
  await ui.settle();
  assert.deepEqual(ui.requests, ["recent_models"]);
  assert.equal(ui.run("workflow.recentModels[0]"), MODEL);
});

test("ending a job refreshes recent models without a completed pass", async () => {
  const ui = editor();
  ui.run(`updateJob({job_id: "job", channel: "browser", seq: 1, status: "ended"});`);
  await ui.settle();
  assert.deepEqual(ui.requests, ["recent_models"]);
  assert.equal(ui.run("workflow.recentModels[0]"), MODEL);
});

test("removing a job refreshes recent models", async () => {
  const ui = editor();
  ui.run(`updateJob({job_id: "job", seq: 1, removed: true});`);
  await ui.settle();
  assert.deepEqual(ui.requests, ["recent_models"]);
});

test("stopping the server refreshes models before returning to the editor", async () => {
  const ui = editor();
  await ui.run("stopServer()");
  assert.deepEqual(ui.requests, ["stop_server", "recent_models", "list_schedules"]);
  assert.equal(ui.run("workflow.recentModels[0]"), MODEL);
});
