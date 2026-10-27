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
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, { value: "", querySelectorAll: () => [] });
        return elements.get(id);
      },
    },
    window: {},
    esc: (text) => String(text),
    icon: (name) => '<svg data-icon="' + name + '"></svg>',
    systemSettings: () => ({}),
    session: { workflowActive: false },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../semagentic/web/workflow.js"), "utf8"), context);
  vm.runInContext("mcp.servers = [];", context);
  return (code) => vm.runInContext(code, context);
}

for (const [id, label, render] of [
  ["addSchedule", "Add schedule", 'renderSchedulesPanel(document.getElementById("panel")); document.getElementById("panel").innerHTML'],
  ["allowAddBtn", "Add host", "renderAllowlistCard()"],
  ["mcpAdd", "Add server", 'renderMcpPanel(document.getElementById("panel")); document.getElementById("panel").innerHTML'],
]) {
  test(`${label} uses the shared green action style and a plus icon`, () => {
    const run = editor();
    assert.match(run(render), new RegExp(
      '<button class="btn success" id="' + id + '" type="button"><svg data-icon="plus"></svg> ' + label + "</button>"));
  });
}

test("Add server stays disabled while an MCP request is busy", () => {
  const run = editor();
  run(`mcp.busy = "saving"; renderMcpPanel(document.getElementById("panel"));`);

  assert.match(run('document.getElementById("panel").innerHTML'),
    /<button class="btn success" id="mcpAdd" type="button" disabled><svg data-icon="plus"><\/svg> Add server<\/button>/);
});

test("the Schedule channel is the final choice below a separator and explains its purpose", () => {
  const run = editor();
  run(`workflow.input = NONE_INPUT; renderSettingsPanel(document.getElementById("panel"));`);
  const html = run('document.getElementById("panel").innerHTML');
  const menu = html.match(/<div class="input-channel-options">([\s\S]*?)<\/div><\/details>/)[1];

  assert.match(html, /<summary class="settings-input">Schedule/);
  assert.match(menu,
    /<hr><button type="button" data-workflow-input="none" title="Starts conversations at scheduled times instead of receiving chat messages\.">Schedule<\/button>$/);
  assert.equal((menu.match(/<hr>/g) || []).length, 1);
  assert.ok(menu.indexOf("Local") < menu.indexOf("Telegram"));
  assert.ok(menu.indexOf("Telegram") < menu.indexOf("Discord"));
  assert.ok(menu.indexOf("Discord") < menu.lastIndexOf("Schedule"));
  assert.doesNotMatch(menu, />None</);
  assert.equal(run("workflowIntoGraph().input"), "none");
});

test("renaming the schedule channel does not change the other channel labels", () => {
  const run = editor();
  assert.equal(run("inputLabel(LOCAL_INPUT)"), "Local");
  assert.equal(run('inputLabel("telegram")'), "Telegram");
  assert.equal(run('inputLabel("discord")'), "Discord");
  assert.equal(run("inputLabel(NONE_INPUT)"), "Schedule");
});
