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
          querySelector: () => null,
          querySelectorAll: () => [],
        });
        return elements.get(id);
      },
    },
    window: {},
    URL,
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
       channelInfo(MEMORY_CHANNEL).settings = { builtin: true };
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
  assert.equal(run('document.getElementById("chatLaunch").hidden'), false);
  run("button.onclick(); renderSidebar();");
  assert.equal(run('document.getElementById("chatLaunch").hidden'), true);
  assert.match(run("button.innerHTML"), /Start server$/);
});

test("the sidebar offers Open chat only for the running built-in Chat server", () => {
  const run = editor();
  run(`globalThis.graphProblems = [];
       workflow.input = MEMORY_CHANNEL;
       session.conn = {};
       const info = channelInfo(MEMORY_CHANNEL);
       const launch = document.getElementById("chatLaunch");
       const open = document.getElementById("chatOpen");
       const options = document.getElementById("chatOptions");
       info.settings = {builtin: true};
       renderSidebar();`);
  assert.equal(run("launch.hidden"), true);
  run("session.serverActive = true; renderSidebar();");
  assert.equal(run("launch.hidden"), false);
  assert.equal(run("open.disabled"), false);
  assert.equal(run("open.onclick === openVisitorChat"), true);
  assert.equal(run("options.onclick === openChatOptions"), true);
  run("session.serverTransition = true; renderSidebar();");
  assert.equal(run("open.disabled"), true);
  assert.equal(run("options.disabled"), true);
  run("session.serverTransition = false; info.settings.builtin = false; renderSidebar();");
  assert.equal(run("launch.hidden"), true);
  run('info.settings.builtin = true; workflow.input = "telegram"; renderSidebar();');
  assert.equal(run("launch.hidden"), true);
});

test("System groups Settings, Visitors and History and keeps History active for open chats", () => {
  const run = editor();
  run(`const workflowRows = document.getElementById("sbWorkflow");
       const systemRows = document.getElementById("sbSystem");
       const labels = (section) => section.children.map((row) => row.innerHTML.replace(/<[^>]*>/g, ""));
       view.panel = "mcpServer";
       globalThis.graphProblems = [];
       mcp.servers = [{ approved: false }];
       setMemoryUsers([{ facts: 1, profile_chars: 0 }]);
       renderSidebar();`);

  assert.equal(run("JSON.stringify(labels(workflowRows))"),
    JSON.stringify(["Settings", "Channels", "MCP servers", "Allowed hosts"]));
  assert.equal(run("JSON.stringify(labels(systemRows))"), JSON.stringify(["Settings", "Visitors", "History"]));
  assert.match(run("workflowRows.children[2].className"), /\bactive\b/);
  assert.match(run("workflowRows.children[2].innerHTML"), /1 MCP server needs review/);

  run('view.panel = "channel"; renderSidebar();');
  assert.match(run("workflowRows.children[1].className"), /\bactive\b/);
  run('view.panel = "allowlist"; renderSidebar();');
  assert.match(run("workflowRows.children[3].className"), /\bactive\b/);
  for (const [panel, row] of [["system", 0], ["users", 1], ["jobs", 2], ["run", 2]]) {
    run(`view.panel = "${panel}"; renderSidebar();`);
    assert.match(run(`systemRows.children[${row}].className`), /\bactive\b/);
    assert.equal(run("workflowRows.children.some(row => row.className.includes('active'))"), false);
  }
});

test("Visitors stays hidden until a fact or a profile is saved", () => {
  const run = editor();
  run(`globalThis.graphProblems = [];
       const visible = () => {
         renderSidebar();
         return document.getElementById("sbSystem").children.some(row => row.innerHTML.endsWith("Visitors"));
       };`);
  assert.equal(run("visible()"), false);
  assert.equal(run("setMemoryUsers([{facts: 0, profile_chars: 0}]); visible()"), false);
  assert.equal(run("setMemoryUsers([{facts: 0, profile_chars: 6}]); visible()"), true);
  assert.equal(run("setMemoryUsers([]); visible()"), false);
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

test("MCP settings and review are locked during startup and while the server runs", () => {
  const run = editor();
  run(`mcp.servers = [{name: "maps", url: "https://maps.example.com", host: "maps.example.com", tools: []}];
       mcp.reviews.maps = {tools: [{name: "route"}]};`);
  for (const state of ["serverTransition", "serverActive"]) {
    const html = run(`session = {${state}: true};
                     renderMcpServerPanel(document.getElementById("panel"), "maps");
                     document.getElementById("panel").innerHTML`);
    assert.match(html, /Stop the server before/);
    for (const id of ["mcpApprove", "mcpReview", "mcpSave"]) {
      assert.match(html, new RegExp('id="' + id + '" type="button" disabled'));
    }
  }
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

test("the channel menu defaults to Chat server and lists only relay channels", () => {
  const run = editor();
  run(`renderSettingsPanel(document.getElementById("panel"));`);
  const html = run('document.getElementById("panel").innerHTML');
  const menu = html.match(/<div class="input-channel-options">([\s\S]*?)<\/div><\/details>/)[1];
  // A chat service without its bot token is offered as a link to set it up.
  const inputs = [...menu.matchAll(/data-(?:workflow-input|channel-setup)="([^"]+)"/g)].map((match) => match[1]);

  assert.deepEqual(inputs, ["chat_server", "telegram", "discord", "slack"]);
  assert.doesNotMatch(menu, /data-workflow-input="local"/);
  assert.equal(run("workflow.input"), "chat_server");
  assert.match(html, /<summary class="settings-input">Chat server/);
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

test("Configure opens Chat server by default and follows the selected service", () => {
  const run = editor();
  run(`view.panel = "settings";
       globalThis.render = () => {};
       const panel = document.getElementById("panel");
       renderSettingsPanel(panel);
       const configure = () => document.getElementById("wfChannelConfigure").onclick();`);

  assert.match(run("panel.innerHTML"), /<\/details><button[^>]+id="wfChannelConfigure"[^>]*>Configure<\/button>/);
  run("configure();");
  assert.equal(run("view.panel"), "channel");
  assert.equal(run("view.channel"), "chat_server");

  run('workflow.input = "telegram"; renderSettingsPanel(panel); configure();');
  assert.equal(run("view.panel"), "channel");
  assert.equal(run("view.channel"), "telegram");
  assert.equal(run("workflow.input"), "telegram");
});

test("each channel is shown by its label", () => {
  const run = editor();
  assert.equal(run('inputLabel("local")'), "Choose a channel");
  assert.equal(run('inputLabel("telegram")'), "Telegram");
  assert.equal(run('inputLabel("discord")'), "Discord");
  assert.equal(run('inputLabel("slack")'), "Slack");
  assert.equal(run('inputLabel("chat_server")'), "Chat server");
});

test("Chat server uses the chat bubble in Channels and the input picker", () => {
  const run = editor();
  run(fs.readFileSync(path.join(__dirname, "../semagentic/web/icons.js"), "utf8"));
  run('const panel = document.getElementById("panel"); renderChannelsPanel(panel);');
  assert.match(run("ICON_SYMBOLS"), /id="i-message-circle"/);
  assert.match(run("panel.innerHTML"), /href="#i-message-circle"\/><\/svg><span>Chat server<\/span>/);
  assert.match(run('inputChannelOption("chat_server")'), /href="#i-message-circle"/);
});

test("Chat server starts open and respects an explicit invite-only setting", () => {
  const run = editor();
  const settings = () => run('renderChannelSettings("chat_server")');
  assert.match(settings(), /<option value="anyone" selected>Anyone who can message it/);
  assert.doesNotMatch(settings(), /Create invite/);
  run('channelInfo("chat_server").settings = {builtin: true, admission: "invited", allow_from: []};');
  assert.match(settings(), /<option value="invited" selected>Invited users only/);
  assert.match(settings(), /Create invite/);
});

test("the built-in channel offers remote access and copy before and after startup", () => {
  const run = editor();
  run(`const panel = document.getElementById("panel");
       const settings = {builtin: true, running: false, sharing: null, admission: "anyone", allow_from: []};
       channelInfo("chat_server").settings = settings;`);
  for (const running of [false, true]) for (const sharing of [{}, {public_url: "https://test.trycloudflare.com/chat/"}]) {
    run(`settings.sharing = ${JSON.stringify(sharing)};
         settings.running = ${running};
         renderChannelPanel(panel, "chat_server");`);
    const html = run("panel.innerHTML");
    assert.equal(run('channelReady("chat_server")'), true);
    assert.match(html, /Channels<\/button><div class="panel-hdr">Channel settings<\/div>/);
    assert.match(html, /chatHosting[\s\S]*channelRefresh[\s\S]*channelAdmission[\s\S]*channelMaxOpen/);
    assert.equal(html.includes('id="chatHosting" disabled'), running);
    assert.doesNotMatch(html, /channel-guide|channelServiceUrl|channelSecrets|Local only|Open chat|Visitor sign-in/);
    assert.match(html, /Remote access/);
    assert.equal(html.includes("Start sharing"), !sharing.public_url);
    assert.equal(html.includes("once you start the server"), !running && Boolean(sharing.public_url));
    assert.equal(html.includes("Stop sharing"), Boolean(sharing?.public_url));
    assert.equal(html.includes("Copy link"), Boolean(sharing?.public_url));
    if (sharing?.public_url) assert.ok(html.includes(sharing.public_url));
  }
  run('settings.memory = {enabled: true};');
  const personal = run('renderChannelSettings("chat_server")');
  assert.match(personal, /Remote access[\s\S]*Stop sharing[\s\S]*Visitor sign-in[\s\S]*Create sign-in link[\s\S]*Copy link/);
  assert.doesNotMatch(personal, /Open chat|Local only|trycloudflare|Shared chat URL/);
});

test("built-in chat options offer visitor sign-in only with memory enabled", () => {
  const run = editor();
  run('const settings = {builtin: true, running: true, sharing: {}, admission: "anyone", memory: {enabled: false}};');
  const html = () => run("chatOptionsHtml(settings)");
  assert.match(html(), /Local only[\s\S]*Open chat[\s\S]*Remote access[\s\S]*Start sharing/);
  assert.match(html(), /Remote access[\s\S]*Link lifetime[\s\S]*24 hours[\s\S]*48 hours[\s\S]*72 hours[\s\S]*Start sharing/);
  assert.doesNotMatch(html(), /Visitor sign-in|Create sign-in link/);
  run('settings.memory.enabled = true;');
  assert.match(html(), /Local only[\s\S]*Remote access[\s\S]*Visitor sign-in[\s\S]*Create sign-in link/);
  assert.match(html(), /Link lifetime[\s\S]*24 hours[\s\S]*48 hours[\s\S]*72 hours/);
  assert.doesNotMatch(html(), /id="launchLocal"|Start sharing|Custom HTTPS domain/);
  assert.doesNotMatch(html(), /\/invite CODE/);
  run('settings.admission = "invited";');
  for (const memory of [true, false]) {
    for (const url of ["", "https://example.test/chat/project/"]) {
      run(`settings.memory.enabled = ${memory}; settings.sharing.public_url = ${JSON.stringify(url)};`);
      assert.match(html(), /Create invite[\s\S]*\/invite CODE/);
    }
  }
});

test("changing hosting clears the invite and rechecks which workflows can run", async () => {
  const run = editor();
  run(`const requests = [];
       globalThis.render = () => {};
       globalThis.checkGraphProblems = conn => conn.request("check_graph", {});
       channelInvite = {channel: "chat_server", code: "sample"};
       session.conn = {request: async (method, params) => { requests.push([method, params]); return {builtin: false}; }};
       channelInfo("chat_server").settings = {builtin: true, running: false};
       wireChannelSettings("chat_server");
       const hosting = document.getElementById("chatHosting");
       hosting.value = "external";`);
  await run("hosting.onchange()");
  assert.deepEqual(JSON.parse(run("JSON.stringify(requests)")), [
    ["set_chat_hosting", {channel: "chat_server", builtin: false}],
    ["check_graph", {}],
  ]);
  assert.equal(run('channelInfo("chat_server").settings.builtin'), false);
  assert.equal(run("channelInvite"), null);
});

test("relay status updates an open channel panel without redrawing its fields", () => {
  const run = editor();
  run(`const info = channelInfo("chat_server");
       info.settings = {builtin: true, running: true, state: "connecting", allow_from: []};
       const label = document.getElementById("channelState-chat_server");`);
  assert.match(run('renderChannelSettings("chat_server")'), /id="channelState-chat_server"[^>]*>Connecting…/);
  run('updateChannelState({channel:"chat_server", state:"connected"})');
  assert.equal(run("label.textContent"), "Running");
  assert.match(run('renderChannelSettings("chat_server")'), />Running</);
  run('updateChannelState({channel:"chat_server", state:"degraded", detail:"Retrying"})');
  assert.equal(run("label.textContent"), "Retrying");
  run('updateChannelState({channel:"chat_server", state:"connected"})');
  assert.equal(run("label.textContent"), "Running");
  run('info.settings.running = false');
  assert.equal(run('channelStatus("chat_server")'), "Not running");
});

test("Open chat uses the browser's forwarded editor address without its token", async () => {
  const run = editor();
  await run(`
    window.location = new URL("http://localhost:18123/?token=private");
    const tab = {location: {replace(url) { this.href = url; }}};
    window.open = () => tab;
    session.conn = {request: async () => ({url: "/chat/project/open/key"})};
    openVisitorChat();
  `);
  assert.equal(run("tab.location.href"), "http://localhost:18123/chat/project/open/key");
  assert.equal(run("tab.opener"), null);
});

test("the external chat server needs both its token and its chat server address", () => {
  const run = editor();
  const menu = () => {
    run(`renderSettingsPanel(document.getElementById("panel"));`);
    return run('document.getElementById("panel").innerHTML');
  };

  run(`channelInfo("chat_server").settings = {token_present: true, service_url: ""};`);
  assert.doesNotMatch(menu(), /data-workflow-input="chat_server"/);
  assert.equal(run('channelStatus("chat_server")'), "Address missing");

  run(`channelInfo("chat_server").settings = {token_present: true, service_url: "https://shop.example/chat/api"};`);
  assert.match(menu(), /data-workflow-input="chat_server"/);
});

test("the chat server channel's settings ask for its address and leave out the rendering choice", () => {
  const run = editor();
  run(`channelInfo("chat_server").settings = {token_present: true, running: false, admission: "invited",
         rendering: "static", allow_from: [], credentials: {CHAT_SERVER_TOKEN: "CHAT_SERVER_TOKEN"},
         service_url: "https://shop.example/chat/api", max_open_chats: 100};
       channelInvite = {channel: "chat_server", code: "K7P2QX9M"};`);
  const html = run('renderChannelSettings("chat_server")');

  assert.match(html, /id="channelServiceUrl" value="https:\/\/shop.example\/chat\/api"/);
  assert.match(html, /id="channelMaxOpen"[^>]*value="100"/);
  assert.match(run('channelGuideHtml("chat_server")'), /Set up this channel/);
  assert.doesNotMatch(html, /id="channelRendering"|Remote access|Visitor sign-in|chatOpen/);
  run('Object.assign(channelInfo("chat_server").settings, {builtin: true, rendering: "html", running: true})');
  const managed = run('renderChannelSettings("chat_server")');
  assert.match(managed, /id="channelRendering" disabled/);
  assert.match(managed, /value="html" selected/);
  assert.doesNotMatch(managed, /id="channelServiceUrl"/);
  assert.match(html, /<code>\/invite K7P2QX9M<\/code>/);

  run(`channelInfo("telegram").settings = {token_present: true, running: false, admission: "invited",
         rendering: "static", allow_from: [], credentials: {}, service_url: "", max_open_chats: 5};
       channelInvite = {channel: "telegram", code: "K7P2QX9M"};`);
  const telegram = run('renderChannelSettings("telegram")');
  assert.doesNotMatch(telegram, /id="channelServiceUrl"/);
  assert.doesNotMatch(telegram, /id="memoryEnabled"/);
  assert.match(telegram, /id="channelMaxOpen"[^>]*value="5"/);
  assert.match(telegram, /id="channelRendering"/);
  assert.match(telegram, /<code>\/start K7P2QX9M<\/code>/);
});

test("every channel requires a positive Max concurrent chats limit", () => {
  const run = editor();
  for (const channel of run("Object.keys(CHANNELS)")) {
    run(`channelInfo("${channel}").settings = {allow_from: [], max_open_chats: 100};`);
    const html = run(`renderChannelSettings("${channel}")`);
    assert.match(html, /Max concurrent chats/);
    assert.match(html, /id="channelMaxOpen"[^>]*min="1" max="1000" required[^>]*value="100"/);
    assert.doesNotMatch(html, /no limit|unlimited/i);
  }
});

test("the chat server channel's settings are sent to root by the names root takes", async () => {
  const run = editor();
  run(`var sent = [];
       globalThis.render = () => {};
       session.conn = { request: async (method, params) => { sent.push([method, params]); return {}; } };
       channelInfo("chat_server").settings = {token_present: true, running: false, admission: "invited",
         rendering: "static", allow_from: [], credentials: {}, service_url: "", max_open_chats: 100};
       wireChannelSettings("chat_server");
       document.getElementById("channelServiceUrl").value = "https://shop.example/chat/api";`);
  await run(`document.getElementById("channelServiceUrl").onchange()`);
  const change = run(`document.getElementById("channelMaxOpen").onchange`);
  await change({target: {reportValidity: () => false, valueAsNumber: 0}});
  await change({target: {reportValidity: () => true, valueAsNumber: 4}});

  assert.equal(run("JSON.stringify(sent)"), JSON.stringify([
    ["set_channel_service_url", {channel: "chat_server", service_url: "https://shop.example/chat/api"}],
    ["set_channel_max_open_chats", {channel: "chat_server", max_open_chats: 4}],
  ]));
});

test("a new connection is named after the task it leads to, numbered when that task already has one", () => {
  const run = editor();
  run(`workflow.tasks = ["task-1", "task-2", "task-3"].map((node) =>
         ({ node, name: node, authored: true, deps: [], agent: { canInteract: false, usesFilesFrom: [], listensTo: [] } }));`);

  assert.equal(run(`defaultEdgeLabel(taskByNode("task-3"), "task-2")`), "task-3");
  run(`addDep(taskByNode("task-3"), "task-2", "")`);
  assert.equal(run(`defaultEdgeLabel(taskByNode("task-3"), "task-1")`), "task-3-2");
});
