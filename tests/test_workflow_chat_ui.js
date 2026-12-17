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
    MEMORY_CHANNEL: "chat_server",
    console,
    workflow: { tasks: [], recentModels: [], input: "local", permissions: "auto" },
    view: { panel: "run", jobId: "job-1" },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../semagentic/web/messages.js"), "utf8"), context);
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
    renderSidebar = () => {};
    renderDetail = () => {};
    setState = () => {};
    showServerState = () => {};
    paintJobState = () => {};
    const realSaveWorkflow = saveWorkflow;
    saveWorkflow = async () => {};
    workflowPromptInputs = () => ({"concierge:input": "make it 9 days"});
  `, context);
  return { sent, run: (code) => vm.runInContext(code, context) };
}

function conversations(p, voice) {
  p.run(`
    globalThis.panelHeader = (icon, title, actions) => title + actions;
    globalThis.CHANNELS = {};
    promptReachesVoiceTask = () => ${voice};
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

test("a workflow approval card sends the request identifier and the decision for this conversation", async () => {
  const p = page();
  p.run(`
    function element(tag) {
      return {
        tag, children: [], append(...children) { this.children.push(...children); },
        replaceChildren() { this.children = []; }, setAttribute() {}, remove() {},
      };
    }
    const approvalHost = element("div");
    document.createElement = element;
    document.createTextNode = (text) => text;
    document.getElementById = (id) => id === "jobApproval" ? approvalHost : null;
    globalThis.iconEl = () => "";
    const decisions = [];
    session.conn.request = async (method, params) => { decisions.push({method, params}); };
    const pendingApproval = {approval_id: 42, node: "task-1", tool_name: "CodeTool__multiply", input: {a: 2, b: 3}};
    updateJob({job_id: "job-1", seq: 1, status: "running", approval: pendingApproval});
  `);
  assert.equal(p.run('jobStatus(jobById("job-1")).text'), "Needs approval");
  assert.match(p.run("approvalHost.children[0].children[1].children[1]"), /CodeTool__multiply/);
  await p.run("approvalHost.children[0].children[3].children[0].onclick()");
  assert.equal(p.run("JSON.stringify(decisions)"), JSON.stringify([{
    method: "workflow_approval_decision", params: { job_id: "job-1", approval_id: 42, approved: true },
  }]));
  p.run('updateJob({job_id: "job-1", seq: 2, status: "running", approval: null});');
  assert.equal(p.run("approvalHost.children.length"), 0);
});

test("History offers Call on a workflow whose way in is a voice task, and Begin chat otherwise", () => {
  const onVoice = conversations(page(), true);
  assert.match(onVoice, /id="beginCall"/);
  assert.doesNotMatch(onVoice, /id="beginChat"/);
  const typed = conversations(page(), false);
  assert.match(typed, /id="beginChat"/);
  assert.doesNotMatch(typed, /id="beginCall"/);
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

test("a built-in visitor chat opens separately from the editor chat and voice controls", () => {
  const p = page();
  p.run('workflow.input = "chat_server"; channelInfo = () => ({settings: {builtin: true}}); ensureChannelSettings = () => {};');
  const html = conversations(p, false);
  assert.match(html, /id="chatOpen"/);
  assert.doesNotMatch(html, /id="beginChat"|id="beginCall"/);
  p.run("channelInfo = () => ({settings: {builtin: false}});");
  assert.doesNotMatch(conversations(p, false), /id="chatOpen"/);
});

function focusAfterDrawing(p, { voice = false, status = null, channel = null } = {}) {
  p.run(`
    globalThis.CHANNELS = {};
    globalThis.SCHEDULE_CHANNEL = "schedule";
    globalThis.requestAnimationFrame = () => {};
    globalThis.callOpenFor = () => false;
    promptReachesVoiceTask = () => ${voice};
    voiceTaskExists = () => ${voice};
    WorkflowView = class { handle() {} };
    esc = (text) => text;
    icon = () => "";
    jobStatusHtml = () => "";
    globalThis.focused = 0;
    const input = { style: {}, focus() { focused += 1; } };
    const msgs = { classList: { add() {} } };
    globalThis.panel = {};
    document.getElementById = (id) => (
      { chatInput: panel.innerHTML.includes('id="chatInput"') ? input : null, chatSend: {}, chatMsgs: msgs }
    )[id] || null;
    session.jobs = [{ jobId: "job-1", channel: ${JSON.stringify(channel)},
                      run: ${status ? `{ status: ${JSON.stringify(status)}, events: [] }` : "null"} }];
    renderWorkflowRun(panel, "job-1");
  `);
  return p.run("focused");
}

test("a typed workflow's chat page takes the keyboard as soon as it is drawn", () => {
  assert.equal(focusAfterDrawing(page()), 1);
  assert.equal(focusAfterDrawing(page(), { status: "waiting_for_input" }), 1);
});

test("a chat page with nothing to type into right away leaves the keyboard alone", () => {
  assert.equal(focusAfterDrawing(page(), { voice: true }), 0);
  assert.equal(focusAfterDrawing(page(), { status: "ended" }), 0);
  assert.equal(focusAfterDrawing(page(), { channel: "telegram" }), 0);
});

for (const [status, closes] of [["ended", 1], ["frozen", 1], ["running", 0]]) {
  test(`a chat whose conversation is ${status} ${closes ? "closes" : "keeps"} its call`, () => {
    const p = page();
    p.run(`
      globalThis.closed = 0;
      globalThis.endCallFor = () => { closed += 1; };
      globalThis.renderDetail = () => {};
      jobById("job-1").run.status = "waiting_for_input";
      updateJob({ job_id: "job-1", status: ${JSON.stringify(status)}, events: [] });
    `);
    assert.equal(p.run("closed"), closes);
  });
}

test("a conversation's row has a microphone once a call was asked for in it", () => {
  const p = page();
  p.run(`
    globalThis.CHANNELS = {};
    globalThis.SCHEDULE_CHANNEL = "schedule";
    globalThis.called = { channel: "", run: { events: [{ type: "event", event: { type: "call_requested" } }] } };
    globalThis.typed = { channel: "", run: { events: [{ type: "event", event: { type: "workflow_prompt", text: "hi" } }] } };
  `);
  assert.equal(p.run("jobIcon(called)"), "microphone");
  assert.equal(p.run("jobIcon(typed)"), "message-chatbot");
  assert.equal(p.run("jobIcon({ channel: '', run: null })"), "message-chatbot");
});

test("a row already on screen changes its icon when a call is asked for", () => {
  const p = page();
  p.run(`
    globalThis.CHANNELS = {};
    globalThis.SCHEDULE_CHANNEL = "schedule";
    globalThis.job = { jobId: "j1", channel: "", run: { status: "running", prompt: "", events: [] } };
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
  assert.equal(p.run("drawn.href"), "#i-message-chatbot");
  p.run(`job.run.events.push({ type: "event", event: { type: "call_requested" } }); refreshJobRow(job);`);
  assert.equal(p.run("drawn.href"), "#i-microphone");
});

test("History shows why a call did not start", () => {
  const p = page();
  assert.doesNotMatch(conversations(p, true), /run-problem/);
  p.run(`session.callFailure = "no microphone"`);
  assert.match(conversations(p, true), /run-problem">no microphone</);
});

test("a prompt sent while the chat is working is sent to root, which queues it", async () => {
  const p = page();

  await p.run(`sendChatPrompt("job-1")`);

  assert.equal(p.sent.length, 1);
  assert.equal(p.sent[0].job_id, "job-1");
  assert.equal(p.run(`jobById("job-1").run.status`), "running");
});

test("a refused prompt leaves a working chat working", async () => {
  const p = page({ refuse: true });

  await p.run(`sendChatPrompt("job-1")`);

  assert.equal(p.run(`jobById("job-1").run.status`), "running");
  assert.equal(p.run(`jobById("job-1").run.error`), null);
});

test("an ended chat takes no prompt", async () => {
  const p = page();
  p.run(`jobById("job-1").run.status = "ended"`);

  await p.run(`sendChatPrompt("job-1")`);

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
