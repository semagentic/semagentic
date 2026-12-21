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

function control(html, id) {
  const tag = html.match(new RegExp(`<[^>]+\\bid="${id}"[^>]*>`));
  assert.ok(tag, `Missing control ${id}`);
  return tag[0];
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

  assert.equal(run("button.disabled"), true);

  run(`session.conn = {};
       workflow.tasks = [{node: "task-1", name: "Task 1", agent: {}}];
       renderSidebar();`);
  assert.equal(run("button.disabled"), false);
  run("button.onclick(); renderSidebar();");
  assert.equal(run("session.serverActive"), true);
  assert.equal(run('document.getElementById("chatLaunch").hidden'), false);
  run("button.onclick(); renderSidebar();");
  assert.equal(run('document.getElementById("chatLaunch").hidden'), true);
  assert.equal(run("session.serverActive"), false);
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
  run("session.serverTransition = true; renderSidebar();");
  assert.equal(run("open.disabled"), true);
  assert.equal(run("options.disabled"), true);
  run("session.serverTransition = false; info.settings.builtin = false; renderSidebar();");
  assert.equal(run("launch.hidden"), true);
  run('info.settings.builtin = true; workflow.input = "telegram"; renderSidebar();');
  assert.equal(run("launch.hidden"), true);
});

test("Add MCP server stays disabled while an MCP request is busy", () => {
  const run = editor();
  run(`mcp.busy = "saving"; renderMcpPanel(document.getElementById("panel"));`);

  assert.match(control(run('document.getElementById("panel").innerHTML'), "mcpAdd"), /\bdisabled\b/);
});

test("MCP settings and review are locked during startup and while the server runs", () => {
  const run = editor();
  run(`mcp.servers = [{name: "maps", url: "https://maps.example.com", host: "maps.example.com", tools: []}];
       mcp.reviews.maps = {tools: [{name: "route"}]};`);
  for (const state of [{}, {serverTransition: true}, {serverActive: true}]) {
    const html = run(`session = ${JSON.stringify(state)};
                     renderMcpServerPanel(document.getElementById("panel"), "maps");
                     document.getElementById("panel").innerHTML`);
    for (const id of ["mcpApprove", "mcpReview", "mcpSave"]) {
      assert.equal(/\bdisabled\b/.test(control(html, id)), Boolean(state.serverActive || state.serverTransition), id);
    }
  }
});

test("the channel menu defaults to Chat server and lists only relay channels", () => {
  const run = editor();
  run(`renderSettingsPanel(document.getElementById("panel"));`);
  const html = run('document.getElementById("panel").innerHTML');
  const inputs = [...html.matchAll(/data-(?:workflow-input|channel-setup)="([^"]+)"/g)].map(match => match[1]);
  assert.deepEqual(new Set(inputs), new Set(run("Object.keys(CHANNELS)")));
  assert.ok(!inputs.includes("local"));
  assert.equal(run("workflow.input"), "chat_server");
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

  run("configure();");
  assert.equal(run("view.panel"), "channel");
  assert.equal(run("view.channel"), "chat_server");

  run('workflow.input = "telegram"; renderSettingsPanel(panel); configure();');
  assert.equal(run("view.panel"), "channel");
  assert.equal(run("view.channel"), "telegram");
  assert.equal(run("workflow.input"), "telegram");
});

test("Chat server starts open and respects an explicit invite-only setting", () => {
  const run = editor();
  const settings = () => run('renderChannelSettings("chat_server")');
  assert.match(settings(), /<option value="anyone" selected/);
  assert.doesNotMatch(settings(), /id="channelCreateInvite"/);
  run('channelInfo("chat_server").settings = {builtin: true, admission: "invited", allow_from: []};');
  assert.match(settings(), /<option value="invited" selected/);
  assert.match(settings(), /id="channelCreateInvite"/);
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
    assert.equal(/\bdisabled\b/.test(control(html, "chatHosting")), running);
    assert.doesNotMatch(html, /id="(?:channelServiceUrl|channelSecrets|shareSignin)"/);
    assert.equal(html.includes('id="sharePublish"'), !sharing.public_url);
    assert.equal(html.includes('id="shareStopSharing"'), Boolean(sharing.public_url));
    assert.equal(html.includes('id="shareCopyLink"'), Boolean(sharing.public_url));
    if (sharing?.public_url) assert.ok(html.includes(sharing.public_url));
  }
  run('settings.memory = {enabled: true};');
  const personal = run('renderChannelSettings("chat_server")');
  assert.match(personal, /id="shareSignin"/);
  assert.doesNotMatch(personal, /trycloudflare|id="sharePublicUrl"/);
});

test("built-in chat options offer visitor sign-in only with memory enabled", () => {
  const run = editor();
  run('const settings = {builtin: true, running: true, sharing: {}, admission: "anyone", memory: {enabled: false}};');
  const html = () => run("chatOptionsHtml(settings)");
  assert.match(html(), /id="launchPublish"/);
  assert.doesNotMatch(html(), /id="launchSignin"/);
  run('settings.memory.enabled = true;');
  assert.match(html(), /id="launchSignin"/);
  assert.doesNotMatch(html(), /id="launch(?:Local|Publish)"/);
  assert.doesNotMatch(html(), /\/invite CODE/);
  run('settings.admission = "invited";');
  for (const memory of [true, false]) {
    for (const url of ["", "https://example.test/chat/project/"]) {
      run(`settings.memory.enabled = ${memory}; settings.sharing.public_url = ${JSON.stringify(url)};`);
      assert.match(html(), /\/invite CODE/);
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
  assert.equal(run('channelReady("chat_server")'), false);

  run(`channelInfo("chat_server").settings = {token_present: true, service_url: "https://shop.example/chat/api"};`);
  assert.equal(run('channelReady("chat_server")'), true);
  assert.match(menu(), /data-workflow-input="chat_server"/);
  run('channelInfo("chat_server").settings.token_present = false;');
  assert.equal(run('channelReady("chat_server")'), false);
  assert.doesNotMatch(menu(), /data-workflow-input="chat_server"/);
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
  assert.doesNotMatch(html, /id="(?:channelRendering|channelSharing|chatOpen)"/);
  run('Object.assign(channelInfo("chat_server").settings, {builtin: true, rendering: "html", running: true})');
  const managed = run('renderChannelSettings("chat_server")');
  assert.match(managed, /id="channelRendering" disabled/);
  assert.match(managed, /value="html" selected/);
  assert.doesNotMatch(managed, /id="channelServiceUrl"/);
  assert.match(html, /\/invite K7P2QX9M/);

  run(`channelInfo("telegram").settings = {token_present: true, running: false, admission: "invited",
         rendering: "static", allow_from: [], credentials: {}, service_url: "", max_open_chats: 5};
       channelInvite = {channel: "telegram", code: "K7P2QX9M"};`);
  const telegram = run('renderChannelSettings("telegram")');
  assert.doesNotMatch(telegram, /id="channelServiceUrl"/);
  assert.doesNotMatch(telegram, /id="memoryEnabled"/);
  assert.match(telegram, /id="channelMaxOpen"[^>]*value="5"/);
  assert.match(telegram, /id="channelRendering"/);
  assert.match(telegram, /\/start K7P2QX9M/);
});

test("every channel requires a positive Max concurrent chats limit", () => {
  const run = editor();
  for (const channel of run("Object.keys(CHANNELS)")) {
    run(`channelInfo("${channel}").settings = {allow_from: [], max_open_chats: 100};`);
    const html = run(`renderChannelSettings("${channel}")`);
    const limit = control(html, "channelMaxOpen");
    assert.match(limit, /min="1"/);
    assert.match(limit, /max="1000"/);
    assert.match(limit, /\brequired\b/);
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
