"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function page() {
  const sent = [];
  const context = vm.createContext({
    window: { addEventListener() {} },
    document: { getElementById: () => null },
    SCHEDULE_CHANNEL: "schedule",
    COMPACTION_SCHEDULE: ":compaction",
    MEMORY_CHANNEL: "chat_server",
    console,
    workflow: { tasks: [], recentModels: [], input: "chat_server" },
    view: { panel: "run", jobId: "job-1" },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../semagentic/web/messages.js"), "utf8"), context);
  context.sent = sent;
  const source = fs.readFileSync(path.join(__dirname, "../semagentic/web/app.js"), "utf8");
  vm.runInContext(source.slice(0, source.lastIndexOf("/* -- wiring")), context);
  vm.runInContext(`
    session.conn = {request: async (method, params) => { sent.push({method, params}); return {}; }};
    session.jobs = [{jobId: "job-1", channel: null, run: newRun("first")}];
    say = () => {};
    render = () => {};
    renderSidebar = () => {};
    renderDetail = () => {};
    setState = () => {};
    showServerState = () => {};
    paintJobState = () => {};
    const realSaveWorkflow = saveWorkflow;
    saveWorkflow = async () => {};
  `, context);
  return { sent, run: (code) => vm.runInContext(code, context) };
}

function conversations(p, voice) {
  p.run(`
    globalThis.panelHeader = (icon, title, actions = "") => title + actions;
    globalThis.CHANNELS = {};
    workflow.tasks = [{agent: {model: ${voice} ? "gpt-live-1" : "gpt-5"}}];
    esc = (text) => text;
    icon = () => "";
    jobIcon = () => "";
    jobLabel = () => "";
    jobWhen = () => "";
    jobStatusHtml = () => "";
    session.jobs = [];
    session.serverActive = true;
    globalThis.panel = { querySelectorAll: () => [] };
    renderJobQueue(panel);
  `);
  return p.run("panel.innerHTML");
}

test("History has no workflow chat or call action for either model type", () => {
  for (const voice of [true, false]) {
    const html = conversations(page(), voice);
    assert.match(html, /History/);
    assert.doesNotMatch(html, /beginCall|beginChat|chatInput|chatCall/);
  }
});

test("History shows the local date and time for both today's and earlier saved chats", () => {
  const p = page();
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  p.run(`
    restoreJobs({ jobs: [
      { job_id: "today", status: "ended", last_active: ${today.getTime() / 1000}, events: [], seq: 1 },
      { job_id: "earlier", status: "frozen", last_active: ${yesterday.getTime() / 1000}, events: [], seq: 1 },
    ] });
  `);
  assert.equal(p.run('jobWhen(jobById("today"))'), " · " + today.toLocaleString());
  assert.equal(p.run('jobWhen(jobById("earlier"))'), " · " + yesterday.toLocaleString());
});

test("History leaves visitor chat controls to the sidebar", () => {
  const p = page();
  p.run('workflow.input = "chat_server";');
  assert.doesNotMatch(conversations(p, false), /id="chatOpen"|id="beginChat"|id="beginCall"/);
});

test("an expired transcript on reconnect returns to History", () => {
  const p = page();
  conversations(p, false);
  p.run('renderWorkflowRun(panel, "gone")');
  assert.equal(p.run("view.panel"), "jobs");
  assert.doesNotMatch(p.run("panel.innerHTML"), /chatInput|chatEnd|beginChat/);
});

function focusAfterDrawing(p, { voice = false, status = "running", channel = "chat_server" } = {}) {
  p.run(`
    globalThis.CHANNELS = {};
    globalThis.SCHEDULE_CHANNEL = "schedule";
    globalThis.requestAnimationFrame = () => {};
    workflow.tasks = [{agent: {model: ${voice} ? "gpt-live-1" : "gpt-5"}}];
    WorkflowView = class { handle() {} };
    esc = (text) => text;
    icon = () => "";
    jobStatusHtml = () => "";
    globalThis.focused = 0;
    globalThis.end = {};
    const input = { style: {}, focus() { focused += 1; } };
    const msgs = { classList: { add() {} } };
    globalThis.panel = {};
    document.getElementById = (id) => (
      { chatInput: panel.innerHTML.includes('id="chatInput"') ? input : null, chatSend: {}, chatMsgs: msgs, chatEnd: panel.innerHTML.includes('id="chatEnd"') ? end : null }
    )[id] || null;
    session.jobs = [{ jobId: "job-1", channel: ${JSON.stringify(channel)},
                      run: { status: ${JSON.stringify(status)}, events: [] } }];
    renderWorkflowRun(panel, "job-1");
  `);
  assert.doesNotMatch(p.run("panel.innerHTML"), /id="chat(Input|Call|Send)"/);
  return p.run("focused");
}

test("an open transcript leaves the keyboard alone even while the visitor can type", () => {
  assert.equal(focusAfterDrawing(page()), 0);
  assert.equal(focusAfterDrawing(page(), { status: "waiting_for_input", channel: "chat_server" }), 0);
});

test("a chat page with nothing to type into right away leaves the keyboard alone", () => {
  assert.equal(focusAfterDrawing(page(), { voice: true }), 0);
  assert.equal(focusAfterDrawing(page(), { status: "ended" }), 0);
  assert.equal(focusAfterDrawing(page(), { channel: "telegram" }), 0);
});

for (const status of ["ended", "frozen", "running"]) {
  test(`visitor status ${status} cannot close a Test tab call`, () => {
    const p = page();
    p.run(`
      globalThis.closed = 0;
      globalThis.endCallFor = () => { closed += 1; };
      globalThis.renderDetail = () => {};
      jobById("job-1").run.status = "waiting_for_input";
      updateJob({ job_id: "job-1", status: ${JSON.stringify(status)}, events: [] });
    `);
    assert.equal(p.run("closed"), 0);
    assert.equal(p.run('jobById("job-1").run.status'), status);
  });
}

test("a visitor conversation's row has a microphone once a call was asked for in it", () => {
  const p = page();
  p.run(`
    globalThis.CHANNELS = { chat_server: { icon: "message-circle" } };
    globalThis.called = { channel: "chat_server", run: { events: [{ type: "event", event: { type: "call_requested" } }] } };
    globalThis.typed = { channel: "chat_server", run: { events: [{ type: "event", event: { type: "workflow_prompt", text: "hi" } }] } };
  `);
  assert.equal(p.run("jobIcon(called)"), "microphone");
  assert.equal(p.run("jobIcon(typed)"), "message-circle");
  assert.equal(p.run("jobIcon({ channel: '', run: null })"), "message-chatbot");
});

test("a row already on screen changes its icon when a call is asked for", () => {
  const p = page();
  p.run(`
    globalThis.CHANNELS = { chat_server: { icon: "message-circle" } };
    globalThis.job = { jobId: "j1", channel: "chat_server", run: { status: "running", prompt: "", events: [] } };
    globalThis.drawn = { href: "" };
    globalThis.row = {
      dataset: { jobId: "j1", saved: "false" },
      querySelector: (selector) => selector === "use"
        ? { setAttribute: (name, value) => { drawn[name] = value; } }
        : {},
    };
    document.querySelectorAll = () => [row];
    paintStatus = () => {};
    refreshJobRow(job);
  `);
  assert.equal(p.run("drawn.href"), "#i-message-circle");
  p.run(`job.run.events.push({ type: "event", event: { type: "call_requested" } }); refreshJobRow(job);`);
  assert.equal(p.run("drawn.href"), "#i-microphone");
});

test("History can end a running visitor chat without sending a prompt", async () => {
  const p = page();
  focusAfterDrawing(p, {channel: "chat_server", status: "running"});
  await p.run("end.onclick()");
  assert.deepEqual(JSON.parse(JSON.stringify(p.sent)), [{method: "end_workflow", params: {job_id: "job-1"}}]);
  assert.equal(p.run("view.panel"), "jobs");
});

test("History offers to stop a scheduled run and displays no chat actions", () => {
  const p = page();
  focusAfterDrawing(p, {channel: "schedule", status: "running"});
  assert.match(p.run("panel.innerHTML"), /Stop this run/);
  assert.doesNotMatch(p.run("panel.innerHTML"), /End this chat/);
});

test("a refused end leaves the running transcript visible", async () => {
  const p = page();
  focusAfterDrawing(p, {channel: "chat_server", status: "running"});
  await p.run(`session.conn.request = async () => { throw new Error("refused"); };
               globalThis.problem = ""; say = text => { problem = text; }; end.onclick()`);
  assert.match(p.run("problem"), /refused/i);
  assert.equal(p.run("view.panel"), "run");
});

test("an ended chat is read-only and can still be copied", () => {
  const p = page();
  focusAfterDrawing(p, {channel: "chat_server", status: "ended"});
  assert.match(p.run("panel.innerHTML"), /id="copyRun"/);
  assert.doesNotMatch(p.run("panel.innerHTML"), /id="chatEnd"/);
  assert.equal(p.sent.length, 0);
});

for (const started of [true, false]) {
  test(`starting a scheduled run reports ${started ? "started" : "busy"} without restarting the server`, async () => {
    const p = page();
    p.run(`
      globalThis.scheduleRequests = [];
      globalThis.scheduleStates = [];
      session.serverActive = true;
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
      ["idle", started ? "scheduled run started" : "this task's last run is still going, so another was not started"]);
    assert.equal(p.run("session.serverActive"), true);
    assert.equal(p.run("view.panel"), started ? "jobs" : "run");
  });
}

test("a scheduled run that cannot start reports an explicit error", async () => {
  const p = page();
  p.run(`
    globalThis.scheduleStates = [];
    session.conn.request = async () => { throw ProtocolError.fromReply({ error: "workflow is not ready", code: "root.scheduler.not_ready" }); };
    setState = (...state) => scheduleStates.push(state);
  `);

  await p.run(`runScheduleNow("daily")`);

  const [kind, text] = JSON.parse(p.run("JSON.stringify(scheduleStates.at(-1))"));
  assert.equal(kind, "error");
  // Said as the server's error, with the code it was raised under.
  assert.ok(text.includes(p.run(`serverErrorText("workflow is not ready", "root.scheduler.not_ready")`)));
});

for (const enabled of [true, false]) {
  test(`starting and completing a scheduled run preserves enabled=${enabled}`, async () => {
    const p = page();
    p.run(`
      workflow.schedules = [{name: "daily", repeat: "day", at: "07:00", timezone: "UTC", enabled: ${enabled}}];
      session.serverActive = true;
      session.conn.request = async () => ({started: true});
      globalThis.paintScheduleStatus = () => {};
      globalThis.paintCompactionStatus = () => {};
    `);

    await p.run(`runScheduleNow("daily")`);
    p.run(`updateSchedules({schedules: [{name: "daily", armed: true, outcome: "published", next: 1793109600}]});`);

    assert.equal(p.run("workflow.schedules[0].enabled"), enabled);
    assert.equal(p.run("session.schedules[0].outcome"), "published");
  });
}

test("starting waits for autosave and flushes the current graph and Code draft", async () => {
  const p = page();
  p.run(`
    globalThis.CHANNELS = {};
    globalThis.pendingTaskRenames = new Set();
    const task = {node: "task-1", authored: true, agent: {code: null}};
    workflow.tasks = [task];
    Object.assign(view, {panel: "task", taskId: task.node, tab: "code"});
    workflow.loaded = true;
    taskByNode = () => task;
    renameTask = async () => {};
    renderSidebar = () => {};
    let prompt = "Previous prompt";
    workflowIntoGraph = () => ({nodes: [{name: task.node, prompt, spec: nodeSpec(task)}]});
    nodeSpec = ({agent}) => ({code: agent.code});
    lastSavedGraph = JSON.stringify(workflowIntoGraph());
    const draft = codeDraft(task);
    draft.bundle = {entrypoint: "tools.py", files: {"tools.py": "def predict(): return 'previous'"},
      tools: [{function: "predict", description: "Run inference", inputs: []}]};
    const requests = [];
    let completeAutosave;
    session.conn.request = async (method, params) => {
      requests.push({method, params});
      if (requests.length === 1) return new Promise((resolve) => { completeAutosave = resolve; });
      if (method === "save_graph") return {nodes: [task.node]};
      return {};
    };
    refreshSchedules = async () => {};
    saveWorkflow = realSaveWorkflow;
    const saving = autoSave();
    draft.bundle.files["tools.py"] = "def predict(): return 'result'";
    prompt = "Latest prompt";
    const starting = startServer();
  `);

  assert.equal(p.run("session.serverTransition"), true);
  assert.equal(p.run("requests.length"), 1);
  p.run("completeAutosave({nodes: [task.node]});");
  await p.run("saving");
  await p.run("starting");

  const requests = JSON.parse(p.run("JSON.stringify(requests)"));
  assert.deepEqual(requests.map(({ method }) => method), ["save_graph", "save_graph", "needs_unlock", "start_server"]);
  assert.equal(requests[0].params.nodes[0].spec.code.files["tools.py"], "def predict(): return 'previous'");
  assert.equal(requests[1].params.nodes[0].prompt, "Latest prompt");
  assert.equal(requests[1].params.nodes[0].spec.code.files["tools.py"], "def predict(): return 'result'");
  assert.equal(requests[1].params.nodes[0].spec.code.tools[0].function, "predict");
  assert.equal(p.run("codeChanged(task, draft)"), false);
  assert.equal(p.run("session.serverActive"), true);
  assert.equal(p.run("session.serverTransition"), false);
  assert.equal(p.run("view.panel"), "task");
  assert.equal(p.run("view.taskId"), "task-1");
  assert.equal(p.run("view.tab"), "code");

  await p.run(`
    draft.bundle.files["tools.py"] = "def predict(): return 'unwanted'";
    prompt = "An edit while running";
    autoSave();
  `);
  assert.equal(p.run("requests.at(-1).method"), "save_graph");
  assert.equal(p.run("requests.at(-1).params.nodes[0].prompt"), "An edit while running");
  assert.equal(p.run('requests.at(-1).params.nodes[0].spec.code.files["tools.py"]'), "def predict(): return 'result'");

  await p.run("stopServer()");
  assert.equal(p.run("session.serverActive || session.serverTransition"), false);
});

test("loaded Bash grants require confirmation before starting and cancel leaves the server stopped", async () => {
  const p = page();
  p.run(`
    globalThis.CHANNELS = {};
    globalThis.esc = String;
    refreshSchedules = async () => {};
    workflow.tasks = [{node: "shell", name: "Runner", agent: {tools: ["Bash"]}},
                      {node: "plain", name: "Plain", agent: {tools: []}}];
    const requests = [];
    session.conn.request = async (method, params) => { requests.push({method, params}); return {}; };
    let allow = false;
    let warning;
    confirmByTyping = async (options) => { warning = options; return allow; };
  `);
  await p.run("startServer()");
  assert.equal(p.run("requests.length"), 0);
  assert.equal(p.run("session.serverActive || session.serverTransition"), false);
  assert.match(p.run("warning.body"), /Runner/);
  assert.doesNotMatch(p.run("warning.body"), /Plain/);
  await p.run("allow = true; startServer()");
  assert.equal(p.run("session.serverActive"), true);
  assert.deepEqual(JSON.parse(p.run("JSON.stringify(requests.at(-1))")),
    {method: "start_server", params: {confirmed_bash: ["shell"]}});
});

test("a refused final save keeps the server stopped and releases the editor", async () => {
  const p = page();
  p.run(`
    const requests = [];
    session.conn.request = async (method) => { requests.push(method); };
    saveWorkflow = realSaveWorkflow;
    writeWorkflow = async () => { throw new Error("Invalid Python syntax"); };
  `);

  await p.run("startServer()");

  assert.equal(p.run("requests.length"), 0);
  assert.equal(p.run("session.serverActive || session.serverTransition"), false);
  assert.equal(p.run("view.panel"), "problems");
  assert.equal(p.run("workflowErrors()[0].problem"), "Invalid Python syntax.");
});

test("a refused start is listed in Errors and clears after a successful start", async () => {
  const p = page();
  const problems = [
    "task 'task-1': an agent task needs a prompt",
    "this workflow has no interactive task, so nothing can reach it and nothing it produces can leave",
  ];
  p.run(`
    globalThis.refuseStart = true;
    // Defined by workflow.js, which this harness does not load.
    globalThis.CHANNELS = {};
    esc = (text) => String(text);
    panelHeader = () => "";
    session.conn.request = async (method) => {
      if (method === "start_server" && refuseStart) {
        throw new ProtocolError("this workflow cannot run", false, ${JSON.stringify(problems)});
      }
      return method === "needs_unlock" ? {needed: false} : {};
    };
  `);

  await p.run(`startServer()`);
  assert.equal(p.run("session.serverActive || session.serverTransition"), false);
  assert.equal(p.run("view.panel"), "problems");
  p.run(`globalThis.problemsPanel = {}; renderProblemsPanel(problemsPanel);`);
  const html = p.run("problemsPanel.innerHTML");
  assert.match(html, /Could not start the server/);
  for (const problem of problems) assert.ok(html.includes(p.run(`friendlyError(${JSON.stringify(problem)})`)));

  p.run(`refuseStart = false;`);
  await p.run(`startServer()`);
  assert.equal(p.run("workflowErrors().length"), 0);
  assert.equal(p.run("session.serverActive"), true);
});

test("an autosave failure appears in Errors with its server code and clears after a successful save", async () => {
  const p = page();
  const message = "__init__.py: invalid tool registration. describe what multiply does";
  const code = "graph.task_code.invalid_registration";
  p.run(`
    globalThis.line = { dataset: {} };
    document.getElementById = (id) => (id === "saveState" ? line : null);
    esc = (text) => String(text);
    panelHeader = () => "";
    selectPanel = (panel) => { view.panel = panel; };
    workflow.loaded = true;
    workflowIntoGraph = () => ({nodes: []});
    saveWorkflow = realSaveWorkflow;
    let refused = true;
    writeWorkflow = async () => {
      if (refused) throw ProtocolError.fromReply({error: ${JSON.stringify(message)}, code: ${JSON.stringify(code)}});
      return {nodes: []};
    };
  `);

  await p.run("autoSave()");
  await p.run("autoSave()");
  assert.equal(p.run("workflowErrors().length"), 1);
  assert.equal(p.run("line.hidden"), true);
  assert.equal(p.run("line.title"), "");
  assert.equal(p.run("view.panel"), "run");
  p.run("openWorkflowErrors()");
  assert.equal(p.run("view.panel"), "problems");
  p.run(`globalThis.problemsPanel = {}; renderProblemsPanel(problemsPanel);`);
  assert.ok(p.run("problemsPanel.innerHTML").includes(`Server error: ${message} (code: ${code}).`));

  p.run(`setEditorFailure("settings", ["Could not save settings"]); refused = false;`);
  await p.run("autoSave()");
  assert.equal(p.run("line.dataset.kind"), "ok");
  assert.equal(p.run("workflowErrors().length"), 1);
  assert.equal(p.run("workflowErrors()[0].problem"), "Could not save settings");
});

test("the save error clears when the draft is restored to the saved version", async () => {
  const p = page();
  p.run(`
    workflow.loaded = true;
    workflowIntoGraph = () => ({nodes: []});
    lastSavedGraph = JSON.stringify(workflowIntoGraph());
    setEditorFailure("save", ["Invalid tool registration"]);
  `);
  await p.run("autoSave()");
  assert.equal(p.run("workflowErrors().length"), 0);
});

test("each save updates the Errors row, whose panel lists the problems until they are fixed", async () => {
  const p = page();
  const problem = "task 'task-4' is interactive but is connected to 'task-1', which runs on a schedule";
  p.run(`
    globalThis.line = { dataset: {}, setAttribute(name, value) { this[name] = value; }, removeAttribute(name) { delete this[name]; } };
    document.getElementById = (id) => (id === "saveState" ? line : null);
    esc = (text) => String(text);
    panelHeader = () => "";
    selectPanel = (panel) => { view.panel = panel; };
    renderDetail = () => {};
    // Defined by workflow.js, which this harness does not load.
    globalThis.sidebarDrawn = 0;
    renderSidebar = () => { sidebarDrawn += 1; };
    workflow.loaded = true;
    globalThis.edits = 0;
    workflowIntoGraph = () => ({ edits: edits++ });
    globalThis.savedProblems = [${JSON.stringify(problem)}];
    saveWorkflow = async () => ({ nodes: ["task-1", "task-4"], problems: savedProblems });
  `);

  await p.run("autoSave()");
  assert.equal(p.run("line.dataset.kind"), "ok");
  assert.deepEqual(JSON.parse(p.run("JSON.stringify(graphProblems)")), [problem]);
  assert.ok(p.run("sidebarDrawn") > 0, "the sidebar is redrawn to count them");
  p.run("openWorkflowErrors()");
  assert.equal(p.run("view.panel"), "problems");
  p.run(`globalThis.problemsPanel = {}; renderProblemsPanel(problemsPanel);`);
  assert.ok(p.run("problemsPanel.innerHTML").includes(p.run(`friendlyError(${JSON.stringify(problem)})`)));

  p.run("savedProblems = [];");
  await p.run("autoSave()");
  p.run(`renderProblemsPanel(problemsPanel);`);
  assert.doesNotMatch(p.run("problemsPanel.innerHTML"), /run-problem/);
});

test("time-zone metadata requests preserve IANA names and do not activate the workflow", async () => {
  const p = page();
  p.run(`
    globalThis.zoneRequests = [];
    session.serverActive = false;
    session.conn.request = async (method, params) => {
      zoneRequests.push({method, params});
      return {offsets: {"America/Los_Angeles": -480}, problems: {}};
    };
  `);

  const result = await p.run('requestTimeZoneOffsets(["America/Los_Angeles"])');

  assert.deepEqual(JSON.parse(JSON.stringify(result)), { offsets: { "America/Los_Angeles": -480 }, problems: {} });
  assert.deepEqual(JSON.parse(p.run("JSON.stringify(zoneRequests)")),
    [{ method: "time_zone_offsets", params: { timezones: ["America/Los_Angeles"] } }]);
  assert.equal(p.run("session.serverActive"), false);
});
