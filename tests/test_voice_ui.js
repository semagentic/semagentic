"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const WEB = path.join(__dirname, "../semagentic/web");
const read = (name) => fs.readFileSync(path.join(WEB, name), "utf8");

function worklet(rate, outRate = 16000) {
  const posted = [];
  let processor = null;
  const context = vm.createContext({
    sampleRate: rate,
    Math,
    Int16Array,
    AudioWorkletProcessor: class { constructor() { this.port = { postMessage: (m) => posted.push(m) }; } },
    registerProcessor(name, cls) { processor = new cls({ processorOptions: { rate: outRate } }); },
  });
  vm.runInContext(read("voice-worklet.js"), context);
  return { processor, posted };
}

test("the microphone becomes frames of 40 ms at 16 kHz, whatever rate it runs at", () => {
  for (const rate of [16000, 44100, 48000]) {
    const { processor, posted } = worklet(rate);
    const block = new Float32Array(128).fill(0.5);
    for (let i = 0; i < Math.ceil(rate / 128); i++) processor.process([[block]]);
    assert.equal(posted.length, 25, `one second at ${rate} Hz`);
    for (const buffer of posted) assert.equal(new Int16Array(buffer).length, 640);
    assert.ok(Math.abs(new Int16Array(posted[5])[0] - 0.5 * 0x7fff) < 2);
  }
});

test("the frames are at whatever rate the voice model wants", () => {
  const { processor, posted } = worklet(48000, 24000);
  const block = new Float32Array(128).fill(0.5);
  for (let i = 0; i < Math.ceil(48000 / 128); i++) processor.process([[block]]);
  assert.equal(posted.length, 25);
  for (const buffer of posted) assert.equal(new Int16Array(buffer).length, 960);
});

test("samples outside the range are clipped, not wrapped", () => {
  const { processor, posted } = worklet(16000);
  processor.process([[new Float32Array(640).fill(1.5)]]);
  assert.equal(new Int16Array(posted[0])[10], 0x7fff);
});

function voicePage({ mic = true, startCall = true, refuseStart = false } = {}) {
  let micAllowed = mic;
  let micAsks = 0;
  const handled = [];
  const started = [];
  const problems = [];
  const drawn = [];
  const ended = [];
  // The `start_test_call` under way: it stays open until the test ends it.
  const streams = [];
  const requests = [];
  const said = [];
  const audioSent = [];
  const sources = [];
  class Ctx {
    constructor() {
      this.currentTime = 1;
      this.destination = {};
      this.audioWorklet = { addModule: async () => {} };
      this.closed = false;
    }
    resume() {}
    createBuffer(_c, length, rate) { return { duration: length / rate, copyToChannel() {} }; }
    createBufferSource() {
      const source = { connect() {}, start(at) { this.at = at; }, stop() { this.stopped = true; } };
      sources.push(source);
      return source;
    }
    createMediaStreamSource() { return { connect() {} }; }
    close() { this.closed = true; }
  }
  const job = { jobId: "job-1", run: null };
  const conn = {
    sendCallAudio: (id, data) => audioSent.push([id, data]),
    sendTestCallAudio: (node, data) => audioSent.push([node, data]),
    stream: (method, params, onEvent) => new Promise((resolve, reject) => {
      requests.push([method, params]);
      streams.push({ onEvent, resolve, reject });
    }),
    request: async (method, params) => {
      requests.push([method, params]);
      if (method === "start_call" && !startCall) throw new Error("refused");
      if (method === "call_info") return { input_rate: 16000, output_rate: 24000 };
      return {};
    },
  };
  const context = vm.createContext({
    window: {
      addEventListener() {},
    },
    navigator: { mediaDevices: { getUserMedia: async () => {
      micAsks += 1;
      if (!micAllowed) throw Object.assign(new Error("Permission denied by system."), { name: "NotAllowedError" });
      return { getTracks: () => [] };
    } } },
    AudioContext: Ctx,
    AudioWorkletNode: class { constructor() { this.port = {}; } connect() {} },
    atob: (s) => Buffer.from(s, "base64").toString("latin1"),
    btoa: (s) => Buffer.from(s, "latin1").toString("base64"),
    Uint8Array, Float32Array, Set, Math, console,
    session: { conn, jobs: [job], node: null },
    chat: { msgs: null, input: null },
    TurnView: class { handle(ev) { handled.push(ev.type); } },
    startTest: async (task) => { started.push(task.node); if (!refuseStart) context.session.node = task.node; },
    testProblem: (text) => problems.push(text),
    setState() {},
    renderDetail: () => { drawn.push(context.session.node); },
    resizeInput() {},
    endSession: async () => { ended.push(context.session.node); context.session.node = null; },
    view: { panel: "run", jobId: "job-1" },
    newJob: () => { const made = { jobId: "job-2", run: null }; context.session.jobs.push(made); return made; },
    jobById: (id) => context.session.jobs.find((existing) => existing.jobId === id),
    beginJobRun: (j) => { j.run = { status: "", events: [] }; return j.run; },
    saveWorkflow: async () => {},
    render: () => {},
    say: (text, kind) => said.push([text, kind]),
    errorText: (e) => e.message,
  });
  vm.runInContext(read("voice.js"), context);
  return {
    context, requests, said, sources, audioSent, job, run: (code) => vm.runInContext(code, context),
    micAsks: () => micAsks, allowMic: () => { micAllowed = true; },
    handled, started, problems, drawn, ended, streams,
    settle: () => new Promise((resolve) => setImmediate(resolve)),
  };
}

test("a call asks for the microphone, then starts", async () => {
  const page = voicePage();
  await page.run('toggleCall("job-1")');
  assert.deepEqual(page.requests.map((r) => r[0]), ["call_info", "start_call"]);
  assert.equal(page.requests[1][1].job_id, "job-1");
  assert.equal(page.micAsks(), 1);
  assert.equal(page.run('callOpenFor("job-1")'), true);
});

test("Call opens a new chat with the call in it", async () => {
  const page = voicePage();
  await page.run("beginCall()");
  assert.equal(page.run("view.panel"), "run");
  assert.equal(page.run("view.jobId"), "job-2");
  assert.equal(page.run('callOpenFor("job-2")'), true);
  assert.equal(page.requests.at(-1)[1].job_id, "job-2");
});

test("a refused microphone goes back to Conversations, says why, and leaves no chat", async () => {
  const page = voicePage({ mic: false });
  page.run('view.panel = "jobs"');
  await page.run("beginCall()");
  assert.deepEqual(page.requests.map((r) => r[0]), ["call_info"]);
  assert.equal(page.run("view.panel"), "jobs");
  assert.ok(page.run("session.callFailure").includes("Permission denied by system."));
  assert.deepEqual(Array.from(page.run("session.jobs.map((job) => job.jobId)")), ["job-1"]);
  assert.equal(page.run("activeCall"), null);
});

test("each Call after a refusal asks for the microphone again, and one allowed clears the failure", async () => {
  const page = voicePage({ mic: false });
  await page.run("beginCall()");
  await page.run("beginCall()");
  assert.equal(page.micAsks(), 2);
  page.allowMic();
  await page.run("beginCall()");
  assert.equal(page.micAsks(), 3);
  assert.equal(page.run("view.panel"), "run");
  assert.equal(page.run("session.callFailure"), "");
});

test("the last failure leaves the screen before the browser is asked again", async () => {
  const page = voicePage({ mic: false });
  await page.run("beginCall()");
  page.run(`globalThis.shownWhileAsking = []; render = () => shownWhileAsking.push(session.callFailure);`);
  await page.run("beginCall()");
  assert.equal(page.run("shownWhileAsking[0]"), "");
  assert.ok(page.run("session.callFailure"));
});

test("a chat that already has a record is kept when the microphone is refused in it", async () => {
  const page = voicePage({ mic: false });
  page.job.run = { status: "waiting_for_input", events: [] };
  await page.run('toggleCall("job-1")');
  assert.equal(page.run("view.panel"), "jobs");
  assert.equal(page.run("session.jobs.length"), 1);
});

test("pressing Call while the browser is asking starts nothing more", async () => {
  const page = voicePage();
  const first = page.run("beginCall()");
  const second = page.run("beginCall()");
  const third = page.run('toggleCall("job-1")');
  await Promise.all([first, second, third]);
  assert.equal(page.run("session.jobs.length"), 2);
  assert.equal(page.micAsks(), 1);
  assert.equal(page.requests.filter((r) => r[0] === "start_call").length, 1);
});

test("Call with a call already open goes to that call and starts no other", async () => {
  const page = voicePage();
  await page.run('toggleCall("job-1")');
  page.run('view.panel = "jobs"');
  const before = page.requests.length;
  await page.run("beginCall()");
  assert.equal(page.run("view.panel"), "run");
  assert.equal(page.run("view.jobId"), "job-1");
  assert.equal(page.requests.length, before);
  assert.equal(page.run("session.jobs.length"), 1);
});

const TASK = '{node: "front", authored: true, agent: {prompt: "p"}}';

test("Call on the Test tab opens the microphone, then the session, then the call", async () => {
  const page = voicePage();
  const running = page.run(`startTestCall(${TASK})`);
  await page.settle();
  assert.deepEqual(page.requests.map((r) => r[0]), ["call_info", "start_test_call"]);
  assert.equal(page.requests[0][1].node, "front");
  assert.deepEqual(page.started, ["front"]);
  assert.equal(page.micAsks(), 1);
  assert.equal(page.run("testCallOpen()"), true);

  page.streams[0].onEvent({ type: "call_said" });
  assert.deepEqual(page.handled, ["call_said"]);

  page.streams[0].resolve({});
  await running;
  assert.equal(page.run("testCallOpen()"), false);
  assert.equal(page.run("session.busy"), false);
});

test("a refused microphone on the Test tab says why and starts no session", async () => {
  const page = voicePage({ mic: false });
  await page.run(`startTestCall(${TASK})`);
  assert.deepEqual(page.started, []);
  assert.equal(page.problems.length, 1);
  assert.equal(page.run("activeCall"), null);
});

test("a task with no prompt is told so before the microphone is asked for", async () => {
  const page = voicePage();
  await page.run('startTestCall({node: "front", authored: true, agent: {prompt: ""}})');
  assert.equal(page.micAsks(), 0);
  assert.deepEqual(page.started, ["front"]);
});

test("a test session that does not start closes the microphone again", async () => {
  const page = voicePage({ refuseStart: true });
  await page.run(`startTestCall(${TASK})`);
  assert.equal(page.run("activeCall"), null);
  assert.ok(!page.requests.some((r) => r[0] === "start_test_call"));
});

test("hanging up a test ends its session, and calling again works in one whose call ended", async () => {
  const page = voicePage();
  const first = page.run(`startTestCall(${TASK})`);
  await page.settle();

  // The call ends by itself, and the chat stays with its session.
  page.streams[0].resolve({});
  await first;
  assert.equal(page.run("session.node"), "front");
  assert.deepEqual(page.ended, []);

  const second = page.run(`toggleTestCall(${TASK})`);
  await page.settle();
  assert.equal(page.streams.length, 2);
  assert.equal(page.micAsks(), 2);

  await page.run(`toggleTestCall(${TASK})`);
  assert.deepEqual(page.ended, ["front"]);
  assert.equal(page.run("activeCall"), null);
  page.streams[1].resolve({});
  await second;
  assert.equal(page.run("session.node"), null);
});

test("what is typed during a test call goes into the call", async () => {
  const page = voicePage();
  const running = page.run(`startTestCall(${TASK})`);
  await page.settle();
  page.run('typeIntoTestCall("hello")');
  assert.equal(JSON.stringify(page.requests.at(-1)), JSON.stringify(["test_call_input", { node: "front", text: "hello" }]));
  assert.equal(page.said.at(-1)[0], "hello");
  page.streams[0].resolve({});
  await running;
});

test("audio from a test call plays only on that call", async () => {
  const page = voicePage();
  const running = page.run(`startTestCall(${TASK})`);
  await page.settle();
  const before = page.sources.length;
  page.run('playCallAudio({node: "other", data: "AAAA"})');
  assert.equal(page.sources.length, before);
  page.run('playCallAudio({node: "front", data: "AAAA"})');
  assert.equal(page.sources.length, before + 1);
  page.streams[0].resolve({});
  await running;
});

test("Call in Conversations does not start while a test call is open", async () => {
  const page = voicePage();
  const running = page.run(`startTestCall(${TASK})`);
  await page.settle();
  page.run('view.panel = "jobs"');
  await page.run("beginCall()");
  assert.equal(page.run("view.panel"), "jobs");
  assert.ok(page.run("session.callFailure"));
  page.streams[0].resolve({});
  await running;
});

test("a call root refuses closes the microphone, says why in the chat, and leaves it waiting", async () => {
  const page = voicePage({ startCall: false });
  await page.run('toggleCall("job-1")');
  assert.equal(page.run('callOpenFor("job-1")'), false);
  assert.equal(page.said.length, 1);
  assert.equal(page.job.run.status, "waiting_for_input");
});

test("a call ended by the server stays on its chat, which can call again", async () => {
  const page = voicePage();
  await page.run('toggleCall("job-1")');
  page.run('endCallFor("job-1")');
  assert.equal(page.run('callOpenFor("job-1")'), false);
  assert.equal(page.run("view.panel"), "run");
});

test("clicking again hangs up", async () => {
  const page = voicePage();
  await page.run('toggleCall("job-1")');
  await page.run('toggleCall("job-1")');
  assert.deepEqual(page.requests.map((r) => r[0]), ["call_info", "start_call", "end_call"]);
  assert.equal(page.run('callOpenFor("job-1")'), false);
  assert.equal(page.run("view.panel"), "jobs");
});

test("chunks play one after another, and an interruption stops them", async () => {
  const page = voicePage();
  await page.run('toggleCall("job-1")');
  const chunk = Buffer.alloc(4800).toString("base64"); // 100 ms at 24 kHz
  page.context.chunk = chunk;
  page.run('playCallAudio({job_id: "job-1", data: chunk}); playCallAudio({job_id: "job-1", data: chunk});');
  const [first, second] = page.sources;
  assert.ok(Math.abs(second.at - first.at - 0.1) < 1e-9);
  page.run('playCallAudio({job_id: "job-1", clear: true})');
  assert.ok(first.stopped && second.stopped);
});

test("audio for another chat is not played", async () => {
  const page = voicePage();
  await page.run('toggleCall("job-1")');
  page.context.chunk = Buffer.alloc(100).toString("base64");
  page.run('playCallAudio({job_id: "job-2", data: chunk})');
  assert.equal(page.sources.length, 0);
});

test("the call ending on the server's side closes the microphone", async () => {
  const page = voicePage();
  await page.run('toggleCall("job-1")');
  page.run('endCallFor("job-1")');
  assert.equal(page.run('callOpenFor("job-1")'), false);
});

test("samples decode as signed 16-bit", () => {
  const page = voicePage();
  page.context.encoded = Buffer.from([0x00, 0x80, 0xff, 0x7f, 0x00, 0x00]).toString("base64");
  const out = page.run("Array.from(base64ToFloats(encoded))");
  assert.equal(out[0], -1);
  assert.ok(out[1] > 0.99);
  assert.equal(out[2], 0);
});

function appPage() {
  const said = [];
  const context = vm.createContext({
    window: { addEventListener() {} },
    document: { getElementById: () => null },
    LOCAL_INPUT: "local",
    console,
    workflow: { recentModels: [], input: "local", permissions: "auto" },
    view: { panel: "run", jobId: "job-1" },
  });
  vm.runInContext(read("messages.js"), context);
  const source = read("app.js");
  vm.runInContext(source.slice(0, source.lastIndexOf("/* -- wiring")), context);
  context.record = (text, kind, label) => said.push([text, kind, label]);
  vm.runInContext("say = record; view = {panel: 'run'};", context);
  return { said, run: (code) => vm.runInContext(code, context) };
}

test("a call is drawn in the chat, and none of its events shows as raw data", () => {
  const page = appPage();
  page.run(`
    const v = new WorkflowView();
    v.handle({type: "call_requested"});
    v.handle({type: "call_started", node: "front"});
    v.handle({type: "call_said", role: "user", text: "hello", node: "front"});
    v.handle({type: "call_said", role: "model", text: "hi", node: "front"});
    v.handle({type: "call_ended", node: "front"});
    v.handle({type: "pass_complete", result: {nodes: [{status: "ok", produced: {}}], outputs: []}});
  `);
  const texts = page.said.map((s) => s[0]);
  assert.ok(texts.includes("hello") && texts.includes("hi"));
  assert.equal(page.said.filter((s) => /bad/.test(s[1])).length, 0, "a call needs no Emit to have answered");
  assert.ok(!texts.some((t) => t.startsWith("{")));
});

test("a tool a call cannot run is said as what it does, not by its internal name", () => {
  const page = appPage();
  page.run(`
    globalThis.toolLabel = (name) => ({ Bash: "Run shell commands", Write: "Write files" })[name] || name;
    globalThis.isMcpTool = (name) => name.startsWith("mcp__");
    globalThis.mcpRemoteName = (name) => name.split("__")[2];
  `);
  const said = page.run(`friendlyProblem({ code: "voice_tools_need_auto", text: "t",
    params: { task: "front", tools: "Bash,Write,mcp__s__lookup", permissions: "plan" } })`);
  assert.ok(said.includes("run shell commands") && said.includes("write files") && said.includes("lookup"));
  assert.ok(!said.includes("Bash") && !said.includes("mcp__"));
});

test("a typed pass that sent nothing is still told so after a call", () => {
  const page = appPage();
  page.run(`
    const w = new WorkflowView();
    w.handle({type: "call_started", node: "front"});
    w.handle({type: "pass_complete", result: {nodes: [{status: "ok", produced: {}}], outputs: []}});
    w.handle({type: "pass_complete", result: {nodes: [{status: "ok", produced: {}}], outputs: []}});
  `);
  assert.equal(page.said.filter((s) => /bad/.test(s[1])).length, 1);
});

test("the copied transcript has what was said on the call", () => {
  const page = appPage();
  const out = page.run(`transcriptOf({events: [
    {type: "event", event: {type: "call_said", role: "user", text: "hello", node: "front"}},
    {type: "event", event: {type: "call_said", role: "model", text: "hi", node: "front"}},
  ]}, true)`);
  assert.ok(String(out).includes("user: hello"));
  assert.ok(String(out).includes("front: hi"));
});

test("audio frames are not reported back to the log", () => {
  const page = appPage();
  assert.equal(page.run('isUnlogged({type: "call_audio", data: "x", unlogged: true})'), true);
});
