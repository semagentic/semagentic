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
      querySelectorAll: () => [],
      createElement: () => ({ style: {} }),
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, {
          value: "",
          children: [],
          get innerHTML() { return this.markup || ""; },
          set innerHTML(markup) { this.markup = markup; this.children = []; },
          append(child) { this.children.push(child); },
          querySelectorAll: () => [],
        });
        return elements.get(id);
      },
    },
    window: {},
    esc: (text) => String(text),
    icon: (name) => '<svg data-icon="' + name + '"></svg>',
    systemSettings: () => ({}),
    session: { serverActive: false },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../semagentic/web/workflow.js"), "utf8"), context);
  vm.runInContext("mcp.servers = [];", context);
  return (code) => vm.runInContext(code, context);
}

for (const [id, label, render] of [
  ["addSchedule", "Add schedule", 'workflow.tasks = [{node: "scout", name: "Scout", authored: true, deps: [], ' +
    'agent: {canInteract: false, usesFilesFrom: [], listensTo: []}}]; ' +
    'renderSchedulesTab(workflow.tasks[0]); document.getElementById("tabContent").innerHTML'],
  ["allowAddBtn", "Add host", "renderAllowlistCard()"],
  ["mcpAdd", "Add MCP server", 'renderMcpPanel(document.getElementById("panel")); document.getElementById("panel").innerHTML'],
]) {
  test(`${label} uses the shared green action style and a plus icon`, () => {
    const run = editor();
    assert.match(run(render), new RegExp(
      '<button class="btn success" id="' + id + '" type="button"><svg data-icon="plus"></svg> ' + label + "</button>"));
  });
}

test("the sidebar starts and stops the server", () => {
  const run = editor();
  run(`view.panel = "settings";
       globalThis.graphProblems = [];
       globalThis.startServer = () => { session.serverActive = true; };
       globalThis.stopServer = () => { session.serverActive = false; };
       renderSidebar();
       const button = document.getElementById("runBtn");`);

  assert.match(run("button.innerHTML"), /Start server$/);
  assert.equal(run("button.disabled"), true);

  run(`session.conn = {};
       workflow.tasks = [{node: "task-1", name: "Task 1", agent: {}}];
       renderSidebar();`);
  assert.equal(run("button.disabled"), false);
  run("button.onclick(); renderSidebar();");
  assert.match(run("button.innerHTML"), /Stop server$/);
  run("button.onclick(); renderSidebar();");
  assert.match(run("button.innerHTML"), /Start server$/);
});

test("Channels and MCP servers appear under Workflow immediately above Conversations", () => {
  const run = editor();
  run(`const workflowRows = document.getElementById("sbWorkflow");
       const systemRows = document.getElementById("sbSystem");
       const labels = (section) => section.children.map((row) => row.innerHTML.replace(/<[^>]*>/g, ""));
       view.panel = "mcpServer";
       globalThis.graphProblems = [];
       mcp.servers = [{ approved: false }];
       renderSidebar();`);

  assert.equal(run("JSON.stringify(labels(workflowRows).slice(-3))"),
    JSON.stringify(["Channels", "MCP servers", "Conversations"]));
  assert.equal(run("JSON.stringify(labels(systemRows))"), JSON.stringify(["Settings"]));
  assert.match(run("workflowRows.children.at(-2).className"), /\bactive\b/);
  assert.match(run("workflowRows.children.at(-2).innerHTML"), /1 MCP server needs review/);

  run('view.panel = "channel"; renderSidebar();');
  assert.match(run("workflowRows.children.at(-3).className"), /\bactive\b/);
});

test("Add MCP server stays disabled while an MCP request is busy", () => {
  const run = editor();
  run(`mcp.busy = "saving"; renderMcpPanel(document.getElementById("panel"));`);

  assert.match(run('document.getElementById("panel").innerHTML'),
    /<button class="btn success" id="mcpAdd" type="button" disabled><svg data-icon="plus"><\/svg> Add MCP server<\/button>/);
});

test("the MCP review approval button uses the shared green action style", () => {
  const run = editor();
  const html = run(`mcp.reviews.maps = {tools: [{name: "route"}, {name: "map"}]};
                    renderMcpReview({name: "maps"});`);

  assert.match(html, /<button class="btn success" id="mcpApprove" type="button">Approve these 2 tools<\/button>/);
});

test("Add task in the empty panel uses the next-step style and adds a task when clicked", () => {
  const run = editor();
  run("addTask = () => { workflow.tasks.push({ node: 'task-1' }); }; drawDetail();");

  assert.match(run('document.getElementById("detailPanel").innerHTML'),
    /<button class="chat-btn next-step" id="firstTaskBtn" type="button"><svg data-icon="plus"><\/svg> Add task<\/button>/);
  run('document.getElementById("firstTaskBtn").onclick();');
  assert.equal(run("workflow.tasks[0].node"), "task-1");
});

test("the next task starts at Task 1 after the last task is removed", () => {
  const run = editor();
  run(`render = () => {}; selectTask = () => {}; nameTheTask = () => {};
       const first = addTask();
       removeTask(first.node);
       var replacement = addTask();`);

  assert.equal(run("replacement.node"), "task-1");
  assert.equal(run("replacement.name"), "Task 1");
});

test("the channel menu lists Chat and the supported chat services", () => {
  const run = editor();
  run(`renderSettingsPanel(document.getElementById("panel"));`);
  const html = run('document.getElementById("panel").innerHTML');
  const menu = html.match(/<div class="input-channel-options">([\s\S]*?)<\/div><\/details>/)[1];
  // A chat service without its bot token is offered as a link to set it up.
  const inputs = [...menu.matchAll(/data-(?:workflow-input|channel-setup)="([^"]+)"/g)].map((match) => match[1]);

  assert.deepEqual(inputs, ["local", "telegram", "discord", "slack"]);
  assert.match(menu, /data-workflow-input="local">Chat<\/button>/);
});

test("a configured channel can be chosen and still leads to its settings", () => {
  const run = editor();
  run(`channelInfo("slack").settings = {token_present: true};`);
  run(`renderSettingsPanel(document.getElementById("panel"));`);
  const html = run('document.getElementById("panel").innerHTML');

  assert.match(html, /data-workflow-input="slack"/);
  assert.match(html, /data-channel-setup="slack"/);
  // A channel without its token can only be set up.
  assert.doesNotMatch(html, /data-workflow-input="telegram"/);
  assert.match(html, /data-channel-setup="telegram"/);
});

test("Configure opens the selected service's settings or the Channels list when Chat is selected", () => {
  const run = editor();
  run(`view.panel = "settings";
       globalThis.render = () => {};
       const panel = document.getElementById("panel");
       renderSettingsPanel(panel);
       const configure = () => document.getElementById("wfChannelConfigure").onclick();`);

  assert.match(run("panel.innerHTML"), /<\/details><button[^>]+id="wfChannelConfigure"[^>]*>Configure<\/button>/);
  run("configure();");
  assert.equal(run("view.panel"), "channels");

  run('workflow.input = "telegram"; renderSettingsPanel(panel); configure();');
  assert.equal(run("view.panel"), "channel");
  assert.equal(run("view.channel"), "telegram");
  assert.equal(run("workflow.input"), "telegram");
});

test("each channel is shown by its label", () => {
  const run = editor();
  assert.equal(run("inputLabel(LOCAL_INPUT)"), "Chat");
  assert.equal(run('inputLabel("telegram")'), "Telegram");
  assert.equal(run('inputLabel("discord")'), "Discord");
  assert.equal(run('inputLabel("slack")'), "Slack");
});

test("a new connection is named after the task it leads to, numbered when that task already has one", () => {
  const run = editor();
  run(`workflow.tasks = ["task-1", "task-2", "task-3"].map((node) =>
         ({ node, name: node, authored: true, deps: [], agent: { canInteract: false, usesFilesFrom: [], listensTo: [] } }));`);

  assert.equal(run(`defaultEdgeLabel(taskByNode("task-3"), "task-2")`), "task-3");
  run(`addDep(taskByNode("task-3"), "task-2", "")`);
  assert.equal(run(`defaultEdgeLabel(taskByNode("task-3"), "task-1")`), "task-3-2");
});
