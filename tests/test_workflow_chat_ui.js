"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function page({ refuse = false } = {}) {
  const sent = [];
  const context = vm.createContext({
    window: { addEventListener() {} },
    document: { getElementById: () => null },
    LOCAL_INPUT: "local",
    console,
    workflow: { recentModels: [], input: "local", permissions: "auto" },
    view: { panel: "run", jobId: "job-1" },
  });
  const source = fs.readFileSync(path.join(__dirname, "../semagentic/web/app.js"), "utf8");
  vm.runInContext(source.slice(0, source.lastIndexOf("/* -- wiring")), context);
  context.runGraph = async (params) => {
    sent.push(params);
    if (refuse) throw new Error("refused");
  };
  vm.runInContext(`
    session.conn = {runGraph};
    session.jobs = [{jobId: "job-1", channel: null, run: newRun("first")}];
    say = () => {};
    render = () => {};
    setState = () => {};
    showWorkflowState = () => {};
    paintJobState = () => {};
    saveWorkflow = async () => {};
    workflowPromptInputs = () => ({"concierge:input": "make it 9 days"});
  `, context);
  return { sent, run: (code) => vm.runInContext(code, context) };
}

test("a prompt sent while the chat is working is sent to root, which queues it", async () => {
  const p = page();

  await p.run(`runWorkflow("job-1")`);

  assert.equal(p.sent.length, 1);
  assert.equal(p.sent[0].job_id, "job-1");
  assert.equal(p.run(`jobById("job-1").run.status`), "running");
});

test("a refused prompt leaves a working chat working", async () => {
  const p = page({ refuse: true });

  await p.run(`runWorkflow("job-1")`);

  assert.equal(p.run(`jobById("job-1").run.status`), "running");
  assert.equal(p.run(`jobById("job-1").run.error`), null);
});

test("an ended chat takes no prompt", async () => {
  const p = page();
  p.run(`jobById("job-1").run.status = "ended"`);

  await p.run(`runWorkflow("job-1")`);

  assert.equal(p.sent.length, 0);
});
