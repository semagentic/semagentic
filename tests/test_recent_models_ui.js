"use strict";

const assert = require("node:assert/strict");
const vm = require("node:vm");
const { test } = require("node:test");
const editorScript = require("./helpers/editor");

const MODEL = "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4";

function editor() {
  const requests = [];
  const context = vm.createContext({
    window: { addEventListener() {} },
    document: { addEventListener() {} },
    console,
    MEMORY_CHANNEL: "chat_server",
    SCHEDULE_CHANNEL: "schedule",
    workflow: { recentModels: [], input: "local" },
    view: { panel: "task" },
    render() {},
    setState() {},
  });
  editorScript.runInContext(context);
  context.request = async (method) => {
    requests.push(method);
    if (method === "list_schedules") return { schedules: [{ name: "daily", armed: false }] };
    if (method === "recent_models") return { models: [MODEL] };
    return {};
  };
  vm.runInContext(`
    session.conn = {request};
    showServerState = () => {};
    setState = () => {};
    // Defined by workflow.js, which this harness does not load.
    CHANNELS = {};
    paintScheduleStatus = () => {};
    paintCompactionStatus = () => {};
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
  assert.ok(ui.requests.includes("recent_models"));
  assert.equal(ui.run("workflow.recentModels[0]"), MODEL);
});

test("ending a job refreshes recent models without a completed pass", async () => {
  const ui = editor();
  ui.run(`updateJob({job_id: "job", channel: "browser", seq: 1, status: "ended"});`);
  await ui.settle();
  assert.ok(ui.requests.includes("recent_models"));
  assert.equal(ui.run("workflow.recentModels[0]"), MODEL);
});

test("removing a job refreshes recent models", async () => {
  const ui = editor();
  ui.run(`updateJob({job_id: "job", seq: 1, removed: true});`);
  await ui.settle();
  assert.ok(ui.requests.includes("recent_models"));
  assert.equal(ui.run("workflow.recentModels[0]"), MODEL);
});

test("stopping the server refreshes recent models and disarms the displayed schedule", async () => {
  const ui = editor();
  ui.run('session.serverActive = true; session.schedules = [{name: "daily", armed: true}];');
  await ui.run("stopServer()");
  assert.equal(ui.run("session.serverActive"), false);
  assert.equal(ui.run('session.schedules.find(row => row.name === "daily").armed'), false);
  assert.ok(ui.requests.includes("stop_server"));
  assert.ok(ui.requests.indexOf("recent_models") > ui.requests.indexOf("stop_server"));
  assert.equal(ui.run("workflow.recentModels[0]"), MODEL);
});
