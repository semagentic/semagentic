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

for (const started of [true, false]) {
  test(`starting a scheduled conversation reports ${started ? "started" : "busy"} without reactivating the workflow`, async () => {
    const p = page();
    p.run(`
      globalThis.scheduleRequests = [];
      globalThis.scheduleStates = [];
      session.workflowActive = true;
      session.conn.request = async (method, params) => {
        scheduleRequests.push({method, params});
        return {started: ${started}};
      };
      setState = (...state) => scheduleStates.push(state);
    `);

    await p.run(`runScheduleNow("daily")`);

    assert.deepEqual(JSON.parse(p.run("JSON.stringify(scheduleRequests)")),
      [{ method: "run_schedule_now", params: { name: "daily" } }]);
    assert.deepEqual(JSON.parse(p.run("JSON.stringify(scheduleStates.at(-1))")),
      ["idle", started ? "conversation started" : "a conversation is still running, so another was not started"]);
    assert.equal(p.run("session.workflowActive"), true);
    assert.equal(p.run("view.panel"), started ? "jobs" : "run");
  });
}

test("a scheduled conversation that cannot start reports an explicit error", async () => {
  const p = page();
  p.run(`
    globalThis.scheduleStates = [];
    session.conn.request = async () => { throw new Error("workflow is not ready"); };
    setState = (...state) => scheduleStates.push(state);
  `);

  await p.run(`runScheduleNow("daily")`);

  assert.deepEqual(JSON.parse(p.run("JSON.stringify(scheduleStates.at(-1))")),
    ["error", "could not start the scheduled conversation: workflow is not ready"]);
});

for (const enabled of [true, false]) {
  test(`starting and completing a scheduled conversation preserves enabled=${enabled}`, async () => {
    const p = page();
    p.run(`
      workflow.schedules = [{name: "daily", cron: "0 7 * * *", timezone: "UTC", enabled: ${enabled}}];
      session.workflowActive = true;
      session.conn.request = async () => ({started: true});
      globalThis.paintScheduleStatus = () => {};
    `);

    await p.run(`runScheduleNow("daily")`);
    p.run(`updateSchedules({schedules: [{name: "daily", armed: true, outcome: "quiet", next: 1793109600}]});`);

    assert.equal(p.run("workflow.schedules[0].enabled"), enabled);
    assert.equal(p.run("session.schedules[0].outcome"), "quiet");
  });
}

test("time-zone metadata requests preserve IANA names and do not activate the workflow", async () => {
  const p = page();
  p.run(`
    globalThis.zoneRequests = [];
    session.workflowActive = false;
    session.conn.request = async (method, params) => {
      zoneRequests.push({method, params});
      return {offsets: {"America/Los_Angeles": -480}, problems: {}};
    };
  `);

  const result = await p.run('requestTimeZoneOffsets(["America/Los_Angeles"])');

  assert.deepEqual(JSON.parse(JSON.stringify(result)), { offsets: { "America/Los_Angeles": -480 }, problems: {} });
  assert.deepEqual(JSON.parse(p.run("JSON.stringify(zoneRequests)")),
    [{ method: "time_zone_offsets", params: { timezones: ["America/Los_Angeles"] } }]);
  assert.equal(p.run("session.workflowActive"), false);
});
