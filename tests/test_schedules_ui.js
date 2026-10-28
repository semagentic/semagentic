/* Run with node --test tests/test_schedules_ui.js. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function editor() {
  const elements = new Map();
  const runs = [];
  const offsetRequests = [];
  const warnings = [];
  const context = vm.createContext({
    document: {
      addEventListener() {},
      querySelectorAll: () => [],
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, {
          value: "",
          id,
          hidden: true,
          isConnected: true,
          scrollTop: 0,
          offsetTop: 0,
          get offsetHeight() { return parseFloat(this.style.height) || 30; },
          get clientHeight() { return this.offsetHeight - 2; },
          scrollHeight: 60,
          style: {},
          listeners: {},
          addEventListener(name, callback) { this.listeners[name] = callback; },
          setAttribute(name, value) { this[name] = value; },
          removeAttribute(name) { delete this[name]; },
          querySelectorAll: () => [],
          querySelector: () => null,
          focus() { this.focused = true; },
          contains: () => true,
        });
        return elements.get(id);
      },
    },
    window: {},
    console: { warn: (message) => warnings.push(message) },
    getComputedStyle: () => ({ paddingBottom: "21px" }),
    esc: (text) => String(text),
    icon: () => "",
    systemSettings: () => ({}),
    session: { workflowActive: true },
    scheduleStatus: () => null,
    previewSchedule: async () => ({ problem: "", next: [] }),
    whenText: () => "",
    runScheduleNow: (name) => runs.push(name),
    applyPermissions() {},
    requestTimeZoneOffsets: async (timezones) => {
      offsetRequests.push(timezones.slice());
      const standard = { "America/Los_Angeles": -480, "America/New_York": -300, "Europe/Paris": 60, UTC: 0 };
      return { offsets: Object.fromEntries(timezones.map((zone) => [zone, standard[zone] ?? 0])), problems: {} };
    },
    setTimeout: () => 0,
    clearTimeout() {},
    mcpApps: { clear() {} },
  });
  vm.runInContext(fs.readFileSync(
    path.join(__dirname, "../semagentic/web/workflow.js"), "utf8"), context);
  const run = (code) => vm.runInContext(code, context);
  return {
    run, element: (id) => context.document.getElementById(id), runs, offsetRequests, warnings,
    settle: () => new Promise((resolve) => setImmediate(resolve)),
  };
}

function scheduleEditor(cron = "0 7 * * *", overrides = {}) {
  const result = editor();
  const schedule = { name: "daily", cron, timezone: "UTC", message: "", enabled: true, ...overrides };
  result.run(`workflow.input = LOCAL_INPUT;
              workflow.schedules = [${JSON.stringify(schedule)}];
              view.panel = "schedules";
              renderSchedulesPanel(document.getElementById("detailPanel"));`);
  return result;
}

test("schedules and the permission mode are saved with the workflow and read back", () => {
  const { run } = editor();
  run(`workflow.loaded = true;
       workflow.input = LOCAL_INPUT;
       workflow.permissions = "auto";
       workflow.schedules = [{name: "digest", cron: "0 7 * * 1-5", timezone: "UTC", message: "", enabled: true}];`);
  const graph = run("JSON.stringify(workflowIntoGraph())");

  run(`workflow.permissions = "ask"; workflow.schedules = [];`);
  run(`graphIntoWorkflow(${graph})`);

  assert.equal(run("workflow.permissions"), "auto");
  assert.deepEqual(JSON.parse(run("JSON.stringify(workflow.schedules)")),
    [{ name: "digest", cron: "0 7 * * 1-5", timezone: "UTC", message: "", enabled: true }]);
});

test("a workflow loaded with schedules runs with Auto whatever mode it was saved with", () => {
  const { run } = editor();
  run(`graphIntoWorkflow({
    nodes: [], edges: [], input: "local", permissions: "plan",
    schedules: [{name: "daily", cron: "0 7 * * *", timezone: "UTC"}]
  });`);

  assert.equal(run("workflow.permissions"), "auto");
});

test("a workflow loaded without schedules keeps the mode it was saved with", () => {
  const { run } = editor();
  run(`graphIntoWorkflow({ nodes: [], edges: [], input: "local", permissions: "plan", schedules: [] });`);

  assert.equal(run("workflow.permissions"), "plan");
});

test("adding a schedule sets the permission mode to Auto", () => {
  const { run, element } = editor();
  run(`workflow.input = LOCAL_INPUT;
       workflow.permissions = "ask";
       view.panel = "schedules";
       renderSchedulesPanel(document.getElementById("detailPanel"));`);
  element("addSchedule").onclick();

  assert.equal(run("workflow.permissions"), "auto");
});

test("the permission mode cannot be changed while the workflow has schedules", () => {
  const { run, element } = editor();
  run(`workflow.schedules = [{name: "daily", cron: "0 7 * * *", timezone: "UTC", message: "", enabled: true}];
       renderSettingsPanel(document.getElementById("detailPanel"));`);
  assert.match(element("detailPanel").innerHTML, /<select class="settings-input" id="wfPermissions"[^>]* disabled>/);

  run(`workflow.schedules = [];
       renderSettingsPanel(document.getElementById("detailPanel"));`);
  assert.doesNotMatch(element("detailPanel").innerHTML, /id="wfPermissions"[^>]* disabled/);
});

test("only a Local workflow offers schedules in its sidebar", () => {
  const { run } = editor();
  run(`workflow.input = "discord"; view.panel = "schedules";`);
  run(`drawDetail()`);

  assert.equal(run("view.panel"), "settings");
});

test("a pressed switch keeps showing its new state until the pointer leaves it", () => {
  const { run, element } = scheduleEditor();
  // renderDetail redraws the panel in the page; here the panel is redrawn by hand.
  run(`renderDetail = () => renderSchedulesPanel(document.getElementById("detailPanel"));`);
  element("schOn0").onclick();

  assert.equal(run("workflow.schedules[0].enabled"), false);
  assert.match(element("detailPanel").innerHTML, /class="btn schedule-toggle schedule-toggle-held"/);

  const removed = [];
  element("schOn0").classList = { remove: (name) => removed.push(name) };
  element("schOn0").onmouseleave();
  assert.deepEqual(removed, ["schedule-toggle-held"]);
  run(`renderSchedulesPanel(document.getElementById("detailPanel"));`);
  assert.doesNotMatch(element("detailPanel").innerHTML, /schedule-toggle-held/);
});

test("saved schedules that omit enabled use the server's enabled-by-default behavior", () => {
  const { run } = editor();
  run(`graphIntoWorkflow({
    nodes: [], edges: [], input: "local", permissions: "auto",
    schedules: [{name: "daily", cron: "0 7 * * *", timezone: "UTC"}]
  });`);

  assert.equal(run("workflow.schedules[0].enabled"), true);
  assert.match(run("scheduleCard(workflow.schedules[0], 0)"), /aria-checked="true"[^>]*>(<[^>]+>)*Enabled/);
});

test("a saved schedule that is explicitly paused remains paused when loaded", () => {
  const { run } = editor();
  run(`graphIntoWorkflow({
    nodes: [], edges: [], input: "local", permissions: "auto",
    schedules: [{name: "daily", cron: "0 7 * * *", timezone: "UTC", enabled: false}]
  });`);

  assert.equal(run("workflow.schedules[0].enabled"), false);
  assert.match(run("scheduleCard(workflow.schedules[0], 0)"), /aria-checked="false"[^>]*>(<[^>]+>)*Paused/);
});

test("the add schedule button uses the green action style", () => {
  const { run, element } = editor();
  run(`renderSchedulesPanel(document.getElementById("detailPanel"));`);

  assert.match(element("detailPanel").innerHTML,
    /<button class="btn success" id="addSchedule" type="button">/);
});

test("a schedule added from the panel has a name no other schedule has", () => {
  const { run, element } = editor();
  run(`workflow.input = LOCAL_INPUT;
       workflow.schedules = [{name: "schedule-2", cron: "0 7 * * *", timezone: "UTC", message: "", enabled: true}];
       view.panel = "schedules";
       renderSchedulesPanel(document.getElementById("detailPanel"));`);
  element("addSchedule").onclick();

  const names = JSON.parse(run("JSON.stringify(workflow.schedules.map((s) => s.name))"));
  assert.equal(names.length, 2);
  assert.equal(new Set(names).size, 2);
});

test("renaming a schedule to a name another one has keeps the name it had", () => {
  const { run, element } = editor();
  run(`workflow.input = LOCAL_INPUT;
       workflow.schedules = [
         {name: "daily", cron: "0 7 * * *", timezone: "UTC", message: "", enabled: true},
         {name: "weekly", cron: "0 9 * * 1", timezone: "UTC", message: "", enabled: true}];
       view.panel = "schedules";
       renderSchedulesPanel(document.getElementById("detailPanel"));`);

  element("schName1").value = "Daily";
  element("schName1").onchange();
  assert.equal(run("workflow.schedules[1].name"), "weekly");

  element("schName1").value = "Every Monday";
  element("schName1").onchange();
  assert.equal(run("workflow.schedules[1].name"), "every-monday");
});

test("daily schedules show repeat and time controls instead of a cron box", () => {
  const { element } = scheduleEditor();
  const html = element("detailPanel").innerHTML;

  assert.match(html, /value="daily" selected/);
  assert.match(html, /class="schedule-time-picker" id="schTimePicker0"/);
  assert.match(html, /id="schTimeLabel0">07:00 AM<\/span>/);
  assert.doesNotMatch(html, /id="schCron0"|type="checkbox"|type="time"|Run now/);
  assert.doesNotMatch(html, /<option value="custom"|Custom \(advanced\)/);
  assert.match(html, /role="switch"[^>]*aria-checked="true"/);
  assert.match(html, /Start a new conversation now without changing scheduled times/);
  assert.match(html, /Start now/);
  assert.match(html, /class="schedule-time">at [\s\S]*id="schTime0"[\s\S]*class="schedule-zone"[\s\S]*id="schZone0"[\s\S]*<\/span><\/span><\/div>/);
  assert.match(html, /id="schZone0" role="combobox"/);
  assert.doesNotMatch(html, /<datalist|list="timeZones"/);
  assert.doesNotMatch(html, /class="schedule-fields"/);
  assert.match(html, /<\/div><\/div><button class="icon-btn"[^>]*id="schDelete0"/);
  assert.match(html, /<details class="schedule-message" id="schMessageSection0">/);
  assert.match(html, /<textarea class="field-textarea auto-textarea" id="schMessage0"/);
});

for (const [cron, repeat, time, day] of [
  ["5 4 * * *", "daily", "04:05", "1"],
  ["30 18 * * 1-5", "weekdays", "18:30", "1"],
  ["15 9 * * 4", "weekly", "09:15", "4"],
  ["0 9 * * 7", "weekly", "09:00", "0"],
  ["0 * * * *", "hourly", "07:00", "1"],
  ["*/15 * * * *", "quarter-hour", "07:00", "1"],
  ["0 9 1 * *", "custom", "07:00", "1"],
  ["not a cron expression", "custom", "07:00", "1"],
]) {
  test(`saved timing ${cron} is displayed without rewriting it`, () => {
    const { run } = scheduleEditor(cron);
    assert.deepEqual(JSON.parse(run("JSON.stringify(scheduleTiming(workflow.schedules[0]))")), { repeat, time, day });
    assert.equal(run("workflow.schedules[0].cron"), cron);
  });
}

test("changing the repeat preserves the chosen time", () => {
  const { run, element } = scheduleEditor("5 4 * * *");
  element("schRepeat0").onchange({ target: { value: "weekdays" } });

  assert.equal(run("workflow.schedules[0].cron"), "5 4 * * 1-5");
});

test("changing the time and weekday updates the saved cron expression", () => {
  const { run, element } = scheduleEditor("0 9 * * 1");
  element("schHour0").value = "04";
  element("schMinute0").value = "45";
  element("schPeriod0").value = "PM";
  element("schPeriod0").onchange();
  assert.equal(run("workflow.schedules[0].cron"), "45 16 * * 1");
  assert.equal(element("schTimeLabel0").textContent, "04:45 PM");
  assert.equal(element("schTime0")["aria-label"], "Conversation start time: 04:45 PM");

  element("schDay0").onchange({ target: { value: "5" } });
  assert.equal(run("workflow.schedules[0].cron"), "45 16 * * 5");
});

for (const [hour, minute, period, cron] of [
  ["12", "00", "AM", "0 0 * * *"],
  ["12", "00", "PM", "0 12 * * *"],
  ["01", "05", "AM", "5 1 * * *"],
  ["11", "59", "PM", "59 23 * * *"],
]) {
  test(`the time picker saves ${hour}:${minute} ${period} as a 24-hour cron time`, () => {
    const { run, element } = scheduleEditor();
    element("schHour0").value = hour;
    element("schMinute0").value = minute;
    element("schPeriod0").value = period;
    element("schHour0").onchange();

    assert.equal(run("workflow.schedules[0].cron"), cron);
  });
}

test("the time picker offers only valid hours, minutes and periods", () => {
  const { run } = scheduleEditor();
  const html = run('scheduleTimePicker("00:00", 0)');

  assert.equal((html.match(/<option/g) || []).length, 74);
  assert.match(html, /value="12" selected/);
  assert.match(html, /value="00" selected/);
  assert.match(html, /value="AM" selected/);
  assert.doesNotMatch(html, /value="60"/);
});

test("changing the repeat retains the latest time chosen in the open picker", () => {
  const { run, element } = scheduleEditor();
  element("schHour0").value = "05";
  element("schMinute0").value = "30";
  element("schPeriod0").value = "PM";
  element("schMinute0").onchange();
  element("schRepeat0").onchange({ target: { value: "weekdays" } });

  assert.equal(run("workflow.schedules[0].cron"), "30 17 * * 1-5");
});

test("Escape closes the time picker and restores focus to its time display", () => {
  const { element } = scheduleEditor();
  const picker = element("schTimePicker0");
  picker.open = true;
  let prevented = false;
  picker.onkeydown({ key: "Escape", preventDefault() { prevented = true; } });

  assert.equal(picker.open, false);
  assert.equal(element("schTime0").focused, true);
  assert.equal(prevented, true);
});

test("moving focus outside the picker closes it", () => {
  const { element } = scheduleEditor();
  const picker = element("schTimePicker0");
  picker.open = true;
  picker.contains = () => false;
  picker.listeners.focusout({ relatedTarget: {} });

  assert.equal(picker.open, false);
});

test("the time zone changes without rewriting the scheduled time", () => {
  const { run, element } = scheduleEditor("30 18 * * 1-5");
  element("schZone0").value = "Europe/Paris";
  element("schZone0").oninput();
  element("schZone0").onchange();

  assert.equal(run("workflow.schedules[0].timezone"), "Europe/Paris");
  assert.equal(run("workflow.schedules[0].cron"), "30 18 * * 1-5");
});

function zoneEditor() {
  const result = scheduleEditor("0 8 * * 1", { timezone: "America/Los_Angeles" });
  result.run(`timeZoneList = ["America/Los_Angeles", "America/New_York", "Europe/Paris", "UTC"];
              renderDetail = () => { throw new Error("Time zone edits must not replace the form"); };`);
  return result;
}

for (const [minutes, expected] of [
  [-480, "UTC-08:00"], [-210, "UTC-03:30"], [0, "UTC+00:00"], [330, "UTC+05:30"],
  [345, "UTC+05:45"], [630, "UTC+10:30"], [765, "UTC+12:45"],
]) {
  test(`standard UTC offsets format ${minutes} minutes as ${expected}`, () => {
    const { run } = editor();
    assert.equal(run(`formatTimeZoneOffset(${minutes})`), expected);
  });
}

test("the selected time zone shows its standard offset without storing the prefix", async () => {
  const ui = zoneEditor();
  await ui.settle();
  assert.equal(ui.element("schZoneOffset0").textContent, "(UTC-08:00)");
  assert.equal(ui.run('timeZoneLabel("America/Los_Angeles")'), "(UTC-08:00) America/Los_Angeles");

  ui.element("schZone0").onfocus();
  ui.element("schZone0").onkeydown({ key: "Enter", preventDefault() {} });
  assert.equal(ui.element("schZone0").value, "America/Los_Angeles");
  assert.equal(ui.run("workflowIntoGraph().schedules[0].timezone"), "America/Los_Angeles");
  assert.doesNotMatch(ui.run("JSON.stringify(workflowIntoGraph().schedules[0])"), /UTC-08:00|minutes/);
});

test("all dropdown labels include offsets and shared metadata is requested only once", async () => {
  const ui = zoneEditor();
  await ui.settle();
  ui.element("schZone0").onfocus();
  await ui.settle();
  const html = ui.element("schZoneOptions0").innerHTML;

  assert.match(html, /\(UTC-08:00\) America\/Los_Angeles/);
  assert.match(html, /\(UTC-05:00\) America\/New_York/);
  assert.match(html, /\(UTC\+01:00\) Europe\/Paris/);
  assert.match(html, /\(UTC\+00:00\) UTC/);
  ui.element("schZone0").onfocus();
  await ui.settle();
  assert.equal(ui.offsetRequests.length, 2);
  assert.equal(ui.offsetRequests.flat().length, 4);
});

test("searching by UTC offset selects the underlying IANA identifier", async () => {
  const ui = zoneEditor();
  ui.element("schZone0").onfocus();
  await ui.settle();
  ui.element("schZone0").value = "UTC+01:00";
  ui.element("schZone0").oninput();
  assert.match(ui.element("schZoneOptions0").innerHTML, /Europe\/Paris/);
  assert.doesNotMatch(ui.element("schZoneOptions0").innerHTML, /America\/New_York/);
  ui.element("schZone0").onkeydown({ key: "Enter", preventDefault() {} });

  assert.equal(ui.run("workflow.schedules[0].timezone"), "Europe/Paris");
  assert.equal(ui.element("schZone0").value, "Europe/Paris");
  assert.equal(ui.element("schZoneOffset0").textContent, "(UTC+01:00)");
});

test("a typed IANA alias receives offset metadata without replacing the input", async () => {
  const ui = zoneEditor();
  const input = ui.element("schZone0");
  input.value = "Etc/UTC";
  input.oninput();
  input.onchange();
  await ui.settle();

  assert.equal(ui.element("schZone0"), input);
  assert.equal(ui.run("workflow.schedules[0].timezone"), "Etc/UTC");
  assert.equal(ui.element("schZoneOffset0").textContent, "(UTC+00:00)");
});

test("metadata updates preserve the time zone highlighted by keyboard navigation", async () => {
  const ui = zoneEditor();
  await ui.settle();
  ui.run(`requestTimeZoneOffsets = (names) => new Promise((resolve) => {
    globalThis.resolveZoneOffsets = () => resolve({
      offsets: Object.fromEntries(names.map((name) => [name, {"America/New_York": -300, "Europe/Paris": 60, UTC: 0}[name]])),
      problems: {}
    });
  });`);
  ui.element("schZone0").onfocus();
  ui.element("schZone0").onkeydown({ key: "ArrowDown", preventDefault() {} });
  ui.run("resolveZoneOffsets()");
  await ui.settle();

  assert.equal(ui.element("schZone0")["aria-activedescendant"], "schZoneOption0-1");
  ui.element("schZone0").onkeydown({ key: "Enter", preventDefault() {} });
  assert.equal(ui.run("workflow.schedules[0].timezone"), "America/New_York");
});

test("a failed offset request is visible and never displayed as UTC zero", async () => {
  const ui = zoneEditor();
  await ui.settle();
  ui.run(`timeZoneOffsets.clear();
          requestTimeZoneOffsets = async () => { throw new Error("connection lost"); };`);
  ui.element("schZone0").onfocus();
  await ui.settle();

  assert.equal(ui.element("schZoneOffset0").textContent, "(unavailable)");
  assert.match(ui.element("schZoneOptions0").innerHTML, /Could not read time-zone UTC offsets: connection lost/);
  assert.doesNotMatch(ui.element("schZoneOptions0").innerHTML, /UTC\+00:00/);
  assert.ok(ui.warnings.some((message) => message.includes("connection lost")));

  ui.run(`requestTimeZoneOffsets = async (names) => ({
    offsets: Object.fromEntries(names.map((name) => [name, {"America/Los_Angeles": -480, "America/New_York": -300, "Europe/Paris": 60, UTC: 0}[name]])),
    problems: {}
  });`);
  ui.element("schZone0").onfocus();
  await ui.settle();
  assert.equal(ui.element("schZoneOffset0").textContent, "(UTC-08:00)");
  assert.doesNotMatch(ui.element("schZoneOptions0").innerHTML, /connection lost/);
});

test("unknown time zone offsets retain the server's diagnostic", async () => {
  const { run } = editor();
  run(`requestTimeZoneOffsets = async () => ({offsets: {}, problems: {"Mars/Olympus": "Unknown time zone"}});`);
  await run('ensureTimeZoneOffsets(["Mars/Olympus"])');

  assert.equal(run('timeZoneLabel("Mars/Olympus")'), "(unavailable) Mars/Olympus");
  assert.equal(run('timeZoneOffsets.get("Mars/Olympus").problem'), "Unknown time zone");
});

test("missing offset metadata and invalid numeric offsets are rejected explicitly", async () => {
  const { run } = editor();
  run(`requestTimeZoneOffsets = async () => ({offsets: {}, problems: {}});`);
  await assert.rejects(run('ensureTimeZoneOffsets(["UTC"])'), /did not return a UTC offset/);
  assert.equal(run('timeZoneOffsets.has("UTC")'), false);
  run(`requestTimeZoneOffsets = async () => ({offsets: {}, problems: {UTC: ""}});`);
  await assert.rejects(run('ensureTimeZoneOffsets(["UTC"])'), /invalid time-zone error/);
  assert.throws(() => run("formatTimeZoneOffset(1.5)"), /integer number of minutes/);
});

test("the time zone suggestions are owned by the field and show all choices when opened", () => {
  const { element } = zoneEditor();
  element("schZone0").onfocus();

  assert.equal(element("schZoneOptions0").hidden, false);
  assert.match(element("schZoneOptions0").innerHTML, /America\/Los_Angeles/);
  assert.match(element("schZoneOptions0").innerHTML, /America\/New_York/);
  assert.equal(element("schZone0")["aria-expanded"], "true");
  assert.equal(element("schZone0")["aria-activedescendant"], "schZoneOption0-0");
});

test("typing filters time zones without replacing the input or schedule name", () => {
  const { run, element } = zoneEditor();
  const input = element("schZone0");
  const name = element("schName0");
  input.value = "pAr";
  input.oninput();

  assert.match(element("schZoneOptions0").innerHTML, /Europe\/Paris/);
  assert.doesNotMatch(element("schZoneOptions0").innerHTML, /America\/New_York/);
  assert.equal(element("schZone0"), input);
  assert.equal(element("schName0"), name);
  assert.equal(run("workflow.schedules[0].cron"), "0 8 * * 1");
});

test("ArrowDown and Enter select the next time zone without changing the schedule time", () => {
  const { run, element } = zoneEditor();
  const input = element("schZone0");
  input.onfocus();
  input.onkeydown({ key: "ArrowDown", preventDefault() {} });
  input.onkeydown({ key: "Enter", preventDefault() {} });

  assert.equal(run("workflow.schedules[0].timezone"), "America/New_York");
  assert.equal(run("workflow.schedules[0].cron"), "0 8 * * 1");
  assert.equal(input.value, "America/New_York");
  assert.equal(element("schZoneOptions0").hidden, true);
  assert.equal(input["aria-activedescendant"], undefined);
});

test("ArrowUp wraps to the last time zone", () => {
  const { run, element } = zoneEditor();
  const input = element("schZone0");
  input.onfocus();
  input.onkeydown({ key: "ArrowUp", preventDefault() {} });
  input.onkeydown({ key: "Enter", preventDefault() {} });

  assert.equal(run("workflow.schedules[0].timezone"), "UTC");
});

test("clicking a time zone keeps focus in the field and commits the selection", () => {
  const { run, element } = zoneEditor();
  const input = element("schZone0");
  input.onfocus();
  let prevented = false;
  const target = { closest: () => ({ dataset: { zone: "Europe/Paris" } }) };
  element("schZoneOptions0").onpointerdown({ target, preventDefault() { prevented = true; } });
  element("schZoneOptions0").onclick({ target });

  assert.equal(prevented, true);
  assert.equal(input.value, "Europe/Paris");
  assert.equal(run("workflow.schedules[0].timezone"), "Europe/Paris");
  assert.equal(element("schZoneOptions0").hidden, true);
});

for (const key of ["Escape", "Tab"]) {
  test(`${key} dismisses time zone suggestions without changing the saved zone`, () => {
    const { run, element } = zoneEditor();
    const input = element("schZone0");
    input.onfocus();
    input.onkeydown({ key, preventDefault() {} });

    assert.equal(element("schZoneOptions0").hidden, true);
    assert.equal(input["aria-expanded"], "false");
    assert.equal(run("workflow.schedules[0].timezone"), "America/Los_Angeles");
  });
}

test("the time zone toggle opens and closes suggestions without moving to the name field", () => {
  const { element } = zoneEditor();
  const toggle = element("schZoneToggle0");
  toggle.onclick();
  assert.equal(element("schZoneOptions0").hidden, false);
  assert.equal(element("schZone0").focused, true);

  toggle.onclick();
  assert.equal(element("schZoneOptions0").hidden, true);
  assert.equal(element("schName0").focused, undefined);
});

test("a full time zone name can still be entered even when it is absent from suggestions", () => {
  const { run, element } = zoneEditor();
  const input = element("schZone0");
  input.value = " Etc/UTC ";
  input.oninput();
  input.onchange();
  input.onblur();

  assert.equal(run("workflow.schedules[0].timezone"), "Etc/UTC");
  assert.equal(input.value, "Etc/UTC");
  assert.match(element("schZoneOptions0").innerHTML, /No matching time zones/);
  assert.equal(element("schZoneOptions0").hidden, true);
});

test("UTC is available when the browser cannot enumerate time zones", () => {
  const { run } = editor();
  run(`timeZoneList = null;
       Intl = { DateTimeFormat: () => ({resolvedOptions: () => ({timeZone: "Europe/Paris"})}) };`);

  assert.deepEqual(JSON.parse(run("JSON.stringify(timeZoneOptions())")), ["Europe/Paris", "UTC"]);
});

test("interval schedules do not show an irrelevant time control", () => {
  const { run, element } = scheduleEditor();
  element("schRepeat0").onchange({ target: { value: "quarter-hour" } });

  assert.equal(run("workflow.schedules[0].cron"), "*/15 * * * *");
  assert.doesNotMatch(element("detailPanel").innerHTML, /id="schTime0"|id="schCron0"/);
});

test("saved non-preset timing is preserved until another repeat is chosen", () => {
  const { run, element } = scheduleEditor("0 9 1 * *");
  assert.match(element("detailPanel").innerHTML, /<option value="" selected disabled>Saved timing<\/option>/);
  assert.doesNotMatch(element("detailPanel").innerHTML, /<option value="custom"|Custom \(advanced\)/);
  assert.equal(run("workflow.schedules[0].cron"), "0 9 1 * *");

  element("schRepeat0").onchange({ target: { value: "daily" } });
  assert.equal(run("workflow.schedules[0].cron"), "0 7 * * *");
  assert.doesNotMatch(element("detailPanel").innerHTML, /id="schCron0"/);
});

test("the automatic runs switch pauses and enables only its schedule", () => {
  const { run, element } = scheduleEditor();
  element("schOn0").onclick();

  assert.equal(run("workflow.schedules[0].enabled"), false);
  assert.match(element("detailPanel").innerHTML, /aria-checked="false"[^>]*>(<[^>]+>)*Paused/);
  assert.equal(run("workflow.schedules[0].cron"), "0 7 * * *");

  element("schOn0").onclick();
  assert.equal(run("workflow.schedules[0].enabled"), true);
});

test("start now opens a conversation from the named schedule without changing or enabling it", () => {
  const { run, element, runs } = scheduleEditor("0 7 * * *", { enabled: false });
  element("schRun0").onclick();

  assert.deepEqual(runs, ["daily"]);
  assert.equal(run("workflow.schedules[0].cron"), "0 7 * * *");
  assert.equal(run("workflow.schedules[0].enabled"), false);
});

test("multiple schedules have independent conversation actions", () => {
  const { run, element, runs } = scheduleEditor();
  run(`workflow.schedules.push({name: "evening", cron: "0 18 * * *", timezone: "UTC", message: "", enabled: true});
       renderSchedulesPanel(document.getElementById("detailPanel"));`);
  element("schRun0").onclick();
  element("schRun1").onclick();
  element("schOn1").onclick();

  assert.deepEqual(runs, ["daily", "evening"]);
  assert.equal(run("workflow.schedules[0].enabled"), true);
  assert.equal(run("workflow.schedules[1].enabled"), false);
});

test("the schedule preview shows only the first start time followed by its repeat pattern", () => {
  const { run } = scheduleEditor("*/15 * * * *", { timezone: "America/Los_Angeles" });
  run(`schedulePreviews.set("*/15 * * * *|America/Los_Angeles",
         {problem: "", next: [1793079000, 1793079900, 1793080800]});
       globalThis.formattedStarts = [];
       scheduleTime = (seconds, zone) => {
         formattedStarts.push({seconds, zone});
         return "Mon, Oct 26, 10:30 PM";
       };`);

  assert.equal(run("schedulePreviewHtml(workflow.schedules[0])"),
    "Scheduled times start on: Mon, Oct 26, 10:30 PM. Repeat every 15 minutes.");
  assert.deepEqual(JSON.parse(run("JSON.stringify(formattedStarts)")),
    [{ seconds: 1793079000, zone: "America/Los_Angeles" }]);
});

for (const [cron, repeat] of [
  ["0 7 * * *", "every day"],
  ["0 7 * * 1-5", "on weekdays"],
  ["0 9 * * 1", "every Monday"],
  ["0 9 * * 7", "every Sunday"],
  ["0 * * * *", "every hour"],
  ["*/15 * * * *", "every 15 minutes"],
  ["0 9 1 * *", "according to the saved timing"],
]) {
  test(`the schedule preview summarizes ${repeat}`, () => {
    const { run } = scheduleEditor(cron);
    run(`schedulePreviews.set(${JSON.stringify(cron + "|UTC")},
           {problem: "", next: [1793109600, 1793196000, 1793282400]});`);

    assert.equal(run("schedulePreviewHtml(workflow.schedules[0])"),
      "Scheduled times start on: " + run('scheduleTime(1793109600, "UTC")') + ". Repeat " + repeat + ".");
  });
}

test("a schedule preview problem stays visible instead of a repeat summary", () => {
  const { run } = scheduleEditor();
  run(`schedulePreviews.set("0 7 * * *|UTC", {problem: "Unknown time zone", next: []});`);

  const html = run("schedulePreviewHtml(workflow.schedules[0])");
  assert.match(html, /Unknown time zone/);
  assert.doesNotMatch(html, /Scheduled times start on:|Repeat/);
});

test("an empty schedule preview reports the missing start time", () => {
  const { run } = scheduleEditor();
  run(`schedulePreviews.set("0 7 * * *|UTC", {problem: "", next: []});`);

  const html = run("schedulePreviewHtml(workflow.schedules[0])");
  assert.match(html, /No upcoming scheduled time was returned/);
  assert.doesNotMatch(html, /Invalid Date|Scheduled times start on:/);
});

test("a stopped workflow does not add an activation message to the schedule", () => {
  const { run, element } = scheduleEditor();
  run(`session.workflowActive = false;
       renderSchedulesPanel(document.getElementById("detailPanel"));`);

  const html = element("detailPanel").innerHTML;
  assert.match(html, /Each enabled schedule starts a new conversation at its set time/);
  assert.match(html, /id="schRun0" disabled title="First activate the workflow using Run workflow in the sidebar/);
  assert.doesNotMatch(html, /Waiting for workflow activation/);
  assert.doesNotMatch(html, /Off until you click Run workflow/);
  assert.equal(run("scheduleStatusHtml(workflow.schedules[0], 0)"), "");
});

test("removing the activation message leaves run failures visible", () => {
  const { run } = scheduleEditor();
  run(`session.workflowActive = false;
       scheduleStatus = () => ({outcome: "failed", detail: "model unavailable"});`);

  assert.equal(run("scheduleStatusHtml(workflow.schedules[0], 0)"), "Last run failed: model unavailable.");
});

test("message sizing measures text without bottom padding, then adds padding and borders", () => {
  const { run, element } = scheduleEditor();
  const message = element("schMessage0");
  const measured = [];
  Object.defineProperty(message, "scrollHeight", {
    get() {
      measured.push({ height: message.style.height, paddingBottom: message.style.paddingBottom });
      return 360;
    },
  });
  run('resizeFieldTextarea(document.getElementById("schMessage0"))');

  assert.deepEqual(measured, [
    { height: "auto", paddingBottom: "0" },
    { height: "383px", paddingBottom: "" },
  ]);
  assert.equal(message.style.paddingBottom, "");
  assert.equal(message.style.height, "383px");
});

test("autosizing includes extra wraps when a panel scrollbar narrows the textbox", () => {
  const { run, element } = scheduleEditor();
  const message = element("schMessage0");
  Object.defineProperty(message, "scrollHeight", {
    get() { return message.style.height === "auto" ? 300 : 380; },
  });
  run('resizeFieldTextarea(document.getElementById("schMessage0"))');

  assert.equal(message.style.height, "382px");
  assert.equal(message.scrollHeight, message.clientHeight);
});

test("the message grows and shrinks on input without replacing the form", () => {
  const { run, element } = scheduleEditor();
  const message = element("schMessage0");
  run(`renderDetail = () => { throw new Error("Typing must not replace the message field"); };`);
  message.value = "A long message\nwith several lines";
  message.scrollHeight = 480;
  message.oninput({ target: message });
  assert.equal(message.style.height, "503px");
  assert.equal(run("workflow.schedules[0].message"), message.value);

  message.value = "Short";
  message.scrollHeight = 60;
  message.oninput({ target: message });
  assert.equal(message.style.height, "83px");
  assert.equal(run("workflow.schedules[0].message"), "Short");
});

test("opening the optional message sizes content that was hidden", () => {
  const { element } = scheduleEditor();
  const section = element("schMessageSection0");
  const message = element("schMessage0");
  assert.equal(message.style.height, undefined);
  section.open = true;
  message.scrollHeight = 300;
  section.listeners.toggle();

  assert.equal(message.style.height, "323px");
});

test("a saved message is sized when its expanded section is first rendered", () => {
  const { run, element } = editor();
  element("schMessageSection0").open = true;
  element("schMessage0").scrollHeight = 420;
  run(`workflow.input = LOCAL_INPUT;
       workflow.schedules = [{name: "daily", cron: "0 7 * * *", timezone: "UTC", message: "Saved instructions", enabled: true}];
       view.panel = "schedules";
       renderSchedulesPanel(document.getElementById("detailPanel"));`);

  assert.equal(element("schMessage0").style.height, "443px");
  assert.equal(run("workflow.schedules[0].message"), "Saved instructions");
});

test("existing messages stay visible and the side delete action removes the schedule", () => {
  const { run, element } = scheduleEditor("0 7 * * *", { message: "Check for updates" });
  assert.match(element("detailPanel").innerHTML, /<details class="schedule-message" id="schMessageSection0" open>/);
  assert.match(element("detailPanel").innerHTML, /Check for updates/);

  element("schDelete0").onclick();
  assert.equal(run("workflow.schedules.length"), 0);
});
