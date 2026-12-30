/* Run with node --test tests/test_memory_ui.js. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");
const editorScript = require("./helpers/editor");

const web = (name) => fs.readFileSync(path.join(__dirname, "../semagentic/web", name), "utf8");
// An object made inside the page's context, as one of this file's own to compare.
const plain = (value) => JSON.parse(JSON.stringify(value));

const INSTRUCTIONS = "Remember time zones.\nDate confirmed meetings.";

/** The task model, its tabs and its sidebar row, with the Chat server's memory setting as `memory` says. */
function memoryEditor({ memory = true, input = "chat_server", instructions = null } = {}) {
  const elements = new Map();
  const context = vm.createContext({
    document: {
      addEventListener() {},
      createElement: (tag) => ({ tag, className: "", innerHTML: "", setAttribute() {}, toggleAttribute() {} }),
      querySelectorAll: () => [],
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, {
          id, value: "", style: {}, dataset: {},
          addEventListener() {}, setAttribute() {}, removeAttribute() {},
          querySelectorAll: () => [], querySelector: () => null, focus() {}, select() {},
          append(child) { (this.children ||= []).push(child); },
        });
        return elements.get(id);
      },
    },
    window: { addEventListener() {} },
    console,
    getComputedStyle: () => ({ paddingBottom: "21px", lineHeight: "21px" }),
    esc: (text) => String(text),
    systemSettings: () => ({}),
    scheduleStatus: () => null,
    session: {},
    setTimeout: () => 0,
    clearTimeout() {},
    mcpApps: { clear() {} },
    graphProblems: [],
    // Stand-ins for tests that use the task editor without app.js or theme.js.
    renderSourcesTab() {},
    renderCodeTab() {},
    renderTestTab() {},
    buildingIndex: () => false,
    activeTheme: () => "dark",
  });
  vm.runInContext(web("icons.js"), context);
  vm.runInContext(web("messages.js"), context);
  vm.runInContext(web("workflow.js"), context);
  const run = (code) => vm.runInContext(code, context);
  run(`workflow.input = ${JSON.stringify(input)};
       channelInfo("chat_server").settings = {allow_from: [], memory: {enabled: ${memory}, compaction: {}}};
       workflow.tasks = [
         taskFromNode({name: "assistant", spec: {can_interact: true, ${instructions ? "memory_instructions: " + JSON.stringify(instructions) : ""}}, prompt: "p"}),
         taskFromNode({name: "worker", spec: {}, prompt: "p"}),
       ];
       loadMissingMcpServers = () => {};
       ensureLocalModelInfo = () => {};
       refreshThinkingControls = () => {};`);
  const show = (task, tab) => {
    elements.delete("tabBar");
    elements.delete("sbList");
    run(`view.panel = "task"; view.taskId = "${task}"; view.tab = "${tab}"; renderSidebar(); drawDetail();`);
  };
  const hasMemoryTab = () => elements.get("tabBar").children.some((tab) => tab.id === "memoryTabBtn");
  return { context, run, show, hasMemoryTab, element: (id) => context.document.getElementById(id) };
}


function interactionEditor(options) {
  const editor = memoryEditor(options);
  const { run, element } = editor;
  editorScript.runInContext(editor.context);
  run(`const saves = [];
       const missingInstructions = {code: "memory_instructions_missing", params: {task: "assistant"}};
       const requests = [];
       workflow.loaded = true;
       let enabled = channelInfo("chat_server").settings.memory.enabled;
       session.conn = {async request(method, params) {
         requests.push(method);
         if (method === "check_graph" || method === "save_graph") {
           const spec = (params?.nodes || []).find(node => node.name === "assistant")?.spec;
           return {problem_details: enabled && !spec?.memory_instructions ? [missingInstructions] : []};
         }
         if (method !== "set_channel_memory") throw new Error(method);
         saves.push(params.memory);
         enabled = params.memory.enabled;
         return {users: []};
       }};
       render = () => { document.getElementById("tabBar").children = []; drawDetail(); };`);
  return {
    ...editor,
    html: () => element("tabContent").innerHTML,
    select: (value) => element("acceptUserSelect").onchange({target: {value}}),
    errors: () => {
      run('renderProblemsPanel(document.getElementById("detailPanel"))');
      return element("detailPanel").innerHTML;
    },
  };
}

test("the consent message starts filled, saves separately and can be reset while stopped", async () => {
  const { run, show, html, element } = interactionEditor({ instructions: INSTRUCTIONS });
  run('channelInfo("chat_server").settings.default_consent_message = "Remember you next time?"');
  show("assistant", "memory");
  assert.match(html(), /Remember you next time\?<\/textarea>/);
  const field = element("memoryConsent");
  field.value = "  Remember travel preferences?  ";
  field.oninput();
  assert.equal(element("consentDefault").hidden, false);
  await field.onblur({});
  assert.equal(run("saves[0].consent_message"), "Remember travel preferences?");
  await element("consentDefault").onclick();
  assert.equal(run("saves[1].consent_message"), "");
  assert.equal(run('nodeSpec(taskByNode("assistant")).memory_instructions'), INSTRUCTIONS);
  run("session.serverActive = true; render()");
  assert.match(html(), /id="memoryConsent"[^>]+disabled/);
});

test("a built-in voice task can switch memory on and off while staying interactive", async () => {
  const { run, show, html, select } = interactionEditor({ memory: false });
  run(`channelInfo("chat_server").settings.builtin = true;
       workflow.voiceModelPrefixes = ["voice-"];
       taskByNode("assistant").agent.model = "voice-1";`);
  show("assistant", "agent");
  assert.doesNotMatch(html(), /id="acceptUserSelect" disabled/);
  assert.match(html(), /value="no" disabled/);
  await select("memory");
  assert.match(html(), /value="memory" selected/);
  await select("no");
  assert.equal(run('nodeSpec(taskByNode("assistant")).can_interact'), true);
  await select("yes");
  assert.match(html(), /value="yes" selected/);
});

test("Interaction offers a third choice only on Chat server, including from No", async () => {
  const { run, show, hasMemoryTab, html, select } = interactionEditor({ memory: false });
  show("assistant", "agent");
  assert.doesNotMatch(html(), /data-memory-tool/);
  const menu = html().split('id="acceptUserSelect"')[1].split("</select>")[0];
  assert.deepEqual([...menu.matchAll(/<option[^>]*value="([^"]+)"/g)].map(([, value]) => value).sort(),
    ["memory", "no", "yes"]);
  assert.match(menu, /value="yes" selected/);
  await select("no");
  assert.match(html(), /value="no" selected/);
  assert.equal(run('nodeSpec(taskByNode("assistant")).can_interact'), false);
  assert.equal(run("saves.length"), 0);
  await select("memory");
  assert.match(html(), /value="memory" selected/);
  assert.equal(run('nodeSpec(taskByNode("assistant")).can_interact'), true);
  assert.ok(hasMemoryTab());
  show("assistant", "memory");
  assert.doesNotMatch(html(), /memoryUsersRefresh|data-memory-user/);
  for (const id of ["memoryInstructions", "compactionModel", "compactionRepeat", "memoryMaxFacts"]) {
    assert.ok(html().includes(`id="${id}"`), id);
  }
  assert.equal(run('nodeSpec(taskByNode("assistant")).memory_instructions'), run("DEFAULT_MEMORY_INSTRUCTIONS"));
  assert.ok(html().includes(run("esc(DEFAULT_MEMORY_INSTRUCTIONS)")));
  show("assistant", "agent");
  await select("yes");
  assert.match(html(), /value="yes" selected/);
  assert.equal(run('nodeSpec(taskByNode("assistant")).can_interact'), true);
  assert.doesNotMatch(html(), /data-memory-tool/);
  assert.ok(!hasMemoryTab());
  assert.deepEqual(plain(run("saves")), [
    { enabled: true, compaction: { schedule: plain(run("newCompactionSchedule()")) } },
    { enabled: false, compaction: { schedule: plain(run("newCompactionSchedule()")) } },
  ]);
});

test("switching between chat modes refreshes Errors even when the workflow stays the same", async () => {
  const { run, show, select } = interactionEditor();
  show("assistant", "agent");
  run('const graph = JSON.stringify(workflowIntoGraph()); showGraphProblems([missingInstructions], "");');
  assert.equal(run("graphProblems[0].code"), "memory_instructions_missing");
  await select("yes");
  assert.equal(run("JSON.stringify(workflowIntoGraph()) === graph"), true);
  assert.equal(run("workflowErrors().length"), 0);
  await select("memory");
  assert.equal(run("workflowErrors().length"), 0);
  assert.deepEqual(plain(run("requests")), ["set_channel_memory", "check_graph", "set_channel_memory", "save_graph"]);
});

test("a fresh check clears a refused start's missing instructions and keeps unrelated errors", async () => {
  const { run, show, select, errors } = interactionEditor();
  run(`showServerFailure("start", ProtocolError.fromReply({error: "Cannot start", code: "workflow.refused",
         problem_details: [missingInstructions, {code: "", text: "Chat server address missing"}]}));
       setEditorFailure("settings", ["Could not save settings"]);`);
  show("assistant", "agent");
  await select("yes");
  const html = errors();
  assert.match(html, /Chat server address missing/);
  assert.match(html, /Could not save settings/);
  assert.equal(run("workflowErrors().length"), 2);
});

test("other channels keep No and Yes without touching Chat server memory", async () => {
  const { run, show, hasMemoryTab, html, select } = interactionEditor();
  for (const input of ["local", "telegram", "discord", "slack"]) {
    run(`workflow.input = "${input}";`);
    show("assistant", "agent");
    assert.doesNotMatch(html(), /value="memory"|data-memory-tool/);
    assert.ok(!hasMemoryTab());
    await select("no");
    await select("yes");
    assert.match(html(), /value="yes" selected/);
  }
  assert.equal(run("saves.length"), 0);
});

test("turning off memory clears the saved default but keeps edited instructions", async () => {
  const savedDefault =
    "Remember the user's preferences, goals, and commitments that will help in future chats. " +
    "Keep their profile up to date. Save dates for time-sensitive details and remove them when they expire. " +
    "Never store passwords, payment details, or government ID numbers.";
  for (const suffix of ["", " Remember time zones."]) {
    const instructions = savedDefault + suffix;
    const { run, show, select } = interactionEditor({ instructions });
    show("assistant", "agent");
    await select("yes");
    assert.equal(run('nodeSpec(taskByNode("assistant")).memory_instructions'), suffix ? instructions : undefined);
  }
});

test("changing from remembering visitors to No keeps the instructions and turns off memory", async () => {
  const { run, show, html, select } = interactionEditor({ instructions: INSTRUCTIONS });
  show("assistant", "agent");
  assert.match(html(), /value="memory" selected/);
  await select("no");
  assert.match(html(), /value="no" selected/);
  assert.doesNotMatch(html(), /data-memory-tool/);
  assert.equal(run("saves[0].enabled"), false);
  const spec = plain(run('nodeSpec(taskByNode("assistant"))'));
  assert.equal(spec.can_interact, false);
  assert.deepEqual(spec.memory_instructions, INSTRUCTIONS);
  await select("yes");
  assert.doesNotMatch(html(), /data-memory-tool/);
  assert.equal(run("saves.length"), 1);
});

test("moving Chat server interaction to a worker cannot silently change the first task's memory", async () => {
  const { run, show, html, select } = interactionEditor();
  show("worker", "agent");
  assert.match(html(), /id="acceptUserSelect" disabled/);
  await select("yes");
  assert.equal(run("saves.length"), 0);
  assert.equal(run('interactionMode(taskByNode("assistant"))'), "memory");
  show("assistant", "agent");
  await select("no");
  show("worker", "agent");
  await select("memory");
  assert.equal(run('interactionMode(taskByNode("worker"))'), "memory");
  assert.equal(run('interactionMode(taskByNode("assistant"))'), "no");
});

test("removing an extra interactive task leaves memory on for the remaining task", async () => {
  const { run, show, select } = interactionEditor();
  run('taskByNode("worker").agent.canInteract = true');
  show("worker", "agent");
  await select("no");
  assert.equal(run('interactionMode(taskByNode("worker"))'), "no");
  assert.equal(run('interactionMode(taskByNode("assistant"))'), "memory");
  assert.equal(run("saves.length"), 0);
});

test("a failed save keeps the previous interaction, tools and tab", async () => {
  for (const memory of [true, false]) {
    const { run, show, hasMemoryTab, html, select } = interactionEditor({ memory });
    show("assistant", "agent");
    if (!memory) await select("no");
    run(`session.conn.request = async () => { throw new Error("Could not save memory settings"); };`);
    await select(memory ? "no" : "memory");
    assert.equal(run('taskByNode("assistant").agent.canInteract'), memory);
    assert.equal(hasMemoryTab(), memory);
    assert.equal(html().includes("data-memory-tool"), memory);
    assert.match(html(), memory ? /value="memory" selected/ : /value="no" selected/);
    assert.match(html(), /Could not save memory settings/);
  }
});

test("Interaction cannot change memory during server startup or while running", async () => {
  for (const state of ["serverTransition", "serverActive"]) {
    const { run, show, html, select } = interactionEditor({ memory: false });
    run(`session.${state} = true;`);
    show("assistant", "agent");
    assert.match(html(), /value="memory" disabled/);
    await select("memory");
    run('channelInfo("chat_server").settings.memory.enabled = true; render()');
    assert.match(html(), /id="acceptUserSelect" disabled/);
    await select("yes");
    assert.equal(run("saves.length"), 0);
  }
});

test("saved instructions alone never opens visitor data, settings or Compaction", () => {
  for (const options of [{memory: false}, {input: "telegram"}, {interactive: false}]) {
    const { run, show, element } = memoryEditor({...options, instructions: INSTRUCTIONS});
    if (options.interactive === false) run('taskByNode("assistant").agent.canInteract = false;');
    run("const requests = []; session.conn = {request(method) { requests.push(method); }};");
    show("assistant", "memory");
    assert.match(element("tabContent").innerHTML, /id="memoryInstructions"/);
    assert.doesNotMatch(element("tabContent").innerHTML, /memoryEmbedding|compactionModel|memoryUsersRefresh/);
    assert.deepEqual(plain(run("requests")), []);
  }
});

test("Compaction offers the task's model menu and saves its own model by id", async () => {
  const { run, show, element } = memoryEditor();
  run(`const assistant = taskByNode("assistant");
       assistant.agent.model = "provider/one";
       workflow.knownModels = [
         {provider: "Hosted", model: "provider/one", label: "One", cost_band: 2},
         {provider: "Other", model: "provider/two", label: "Two", cost_band: 1},
         {provider: "Other", model: "voice-live"},
       ];
       workflow.voiceModelPrefixes = ["voice-"];
       workflow.recentModels = ["provider/two", "ollama/local"];
       workflow.engines = ["vllm", "ollama"];
       let menu;
       openDropdown = (button, rows, pick, remove) => { menu = {rows, pick, remove}; };
       globalThis.forgetModel = (id) => { workflow.recentModels = workflow.recentModels.filter(model => model !== id); };
       const memory = channelInfo("chat_server").settings.memory;
       memory.compaction = {instructions: "Keep it brief."};
       memoryPage.users = [];
       render = () => {};
       session.conn = {async request(method, params) {
         if (method === "set_channel_memory") { memory.compaction = params.memory.compaction; return {users: []}; }
         if (method === "get_channel") return {memory};
       }};`);
  const open = (id) => element(id).onclick({ stopPropagation() {} });
  show("assistant", "agent");
  open("modelBtn");
  const taskRows = plain(run("menu.rows"));

  show("assistant", "memory");
  assert.equal(run("compactionModelId(assistant)"), "provider/one");
  open("compactionModel");
  assert.deepEqual(plain(run("menu.rows")).map(row => row.value), taskRows.map(row => row.value));
  run('menu.remove("ollama/local")');
  open("compactionModel");
  assert.equal(run('menu.rows.some(row => row.value === "ollama/local")'), false);
  await run('menu.pick("provider/two")');
  assert.deepEqual(plain(run("memory.compaction")), {instructions: "Keep it brief.", model: "provider/two"});
  show("assistant", "memory");
  assert.equal(run("compactionModelId(assistant)"), "provider/two");

  open("compactionModel");
  run("menu.pick(OTHER_MODEL)");
  assert.equal(element("engineModel").value, "Two");
  open("engineBtn");
  run('menu.pick("ollama")');
  assert.equal(element("engineModel").value, "");
  element("engineModel").value = "my-model";
  await element("engineModel").onblur({relatedTarget: null});
  assert.equal(run("memory.compaction.model"), "ollama/my-model");
  show("assistant", "memory");
  assert.equal(run("assistant.agent.model"), "provider/one");
  await element("compactionUseAgent").onclick();
  run('assistant.agent.model = "provider/two";');
  assert.equal(run("compactionModelId(assistant)"), "provider/two");
});

test("Run now saves the latest memory prompt before the scheduled pass starts", async () => {
  const { run, show, element } = interactionEditor({ instructions: INSTRUCTIONS });
  run(`memoryPage.users = [];
       session.serverActive = true;
       session.conn.request = async (method, params) => {
         requests.push({method, params});
         return method === "save_graph" ? {nodes: ["assistant"]} : {started: true};
       };
       setState = () => {};`);
  show("assistant", "memory");
  const prompt = element("memoryInstructions");
  prompt.value = "Keep only current appointments.";
  prompt.oninput();
  await element("compactionRun").onclick();
  const [saved, pass] = plain(run("requests"));
  assert.equal(saved.method, "save_graph");
  assert.equal(saved.params.nodes[0].spec.memory_instructions, prompt.value);
  assert.deepEqual(pass, {method: "run_schedule_now", params: {name: ":compaction"}});
});

function visitorEditor() {
  const editor = memoryEditor({ memory: false });
  editorScript.runInContext(editor.context);
  editor.run(`const body = el("memoryDocumentBody");
    body.replaceChildren = text => { body.textContent = text; };
    el("memoryMarkdown").classList = {toggle() {}};
    function renderMarkdown(text) { return text; }`);
  return editor;
}

test("System Visitors manages profiles and facts even with the task's memory switched off", async () => {
  const { run, element } = visitorEditor();
  run(`render = drawDetail;
       const visitor = { user_id: "u_1", account_label: "Ana", facts: 1 };
       session.conn = {async request(method) {
         if (method === "list_memory_users") return { users: [visitor] };
         if (method === "get_user_memory") return {user: visitor, profile: "Paris",
           facts: [{id: "f_1", text: "Loves trains", category: "Travel", tags: ["rail"]}], unreadable: []};
         throw new Error(method);
       }};
       selectPanel("users");`);
  await new Promise(resolve => setImmediate(resolve));
  const html = () => element("detailPanel").innerHTML;
  assert.match(html(), /data-memory-user="u_1"/);
  assert.doesNotMatch(html(), /memoryForget/);
  await run('openMemoryUser("u_1")');
  assert.match(html(), /memoryForget/);
  assert.match(html(), /Loves trains/);
  assert.doesNotMatch(html(), /compactionModel|memoryInstructions/);
  assert.equal(element("memoryDocumentBody").textContent, "Paris");
  element("memoryEditProfile").onclick();
  assert.equal(element("memoryProfile").value, "Paris");
  element("memoryProfile").value = "Berlin";
  element("memoryProfile").oninput();
  await element("memoryUsersRefresh").onclick();
  assert.equal(element("memoryProfile").value, "Berlin");
  run('memoryPage.filter = "RAIL"');
  assert.match(run("memoryFactsHtml()"), /Loves trains/);
  run('memoryPage.filter = "boats"');
  assert.doesNotMatch(run("memoryFactsHtml()"), /Loves trains/);
});

test("Visitors shows a new caller and refreshes the open profile during the call", async () => {
  const { run, element } = visitorEditor();
  run(`render = drawDetail;
       showServerState = () => {};
       let visitors = [{user_id: "u_0", account_label: "Ben", facts: 1}], profile = "";
       session.conn = {async request(method) {
         if (method === "list_memory_users") return { users: visitors };
         if (method === "get_user_memory") return {user: visitors[0], profile, facts: [], unreadable: []};
         throw new Error(method);
       }};
       const notify = (seq, event) => updateJob({
         job_id: "call", channel: MEMORY_CHANNEL, status: "running", seq, event,
       });
       selectPanel("users");`);
  await new Promise(resolve => setImmediate(resolve));
  run(`visitors.unshift({ user_id: "u_1", account_label: "Ana", facts: 0, profile_chars: 0 });
       notify(1, {type: "call_requested"});`);
  await new Promise(resolve => setImmediate(resolve));
  assert.match(element("detailPanel").innerHTML, /Ana/);
  await run('openMemoryUser("u_1")');
  for (const [seq, name] of [[2, "Ana"], [3, "Annie"]]) {
    run(`profile = "Call me ${name}";
         visitors[0].profile_chars = profile.length;
         notify(${seq}, {type: "tool_result", name: "MemoryUpdateProfile", is_error: false});`);
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(element("memoryDocumentBody").textContent, "Call me " + name);
  }
});

test("a conflicting profile save shows the latest profile and keeps the draft for merging", async () => {
  const { run, element } = visitorEditor();
  run(`render = () => {};
       loadMemoryUsers = () => {};
       const saves = [];
       const current = {profile: "Berlin", profile_revision: "second", facts: [], unreadable: []};
       Object.assign(memoryPage, { open: "ana", profile: "Mornings",
         detail: {...current, profile: "Paris", profile_revision: "first"} });
       session.conn = {async request(method, params, unlogged) {
         if (method === "get_user_memory") return current;
         saves.push({method, params, unlogged});
         if (saves.length === 1) throw {fromServer: true, code: "memory.files.profile_changed"};
         return {...current, profile: params.profile, profile_revision: "third"};
       }};`);
  await run('saveMemoryProfile("ana", memoryPage.profile)');

  assert.deepEqual(plain(run("saves[0]")), {method: "set_user_memory_profile",
    params: {user_id: "ana", profile: "Mornings", profile_revision: "first"}, unlogged: true});
  assert.match(run("memoryPage.error"), /profile changed/i);
  run("showMemoryDocument()");
  assert.match(element("memoryDocument").innerHTML, /Berlin/);
  assert.equal(element("memoryProfile").value, "Mornings");

  await run('saveMemoryProfile("ana", memoryPage.profile = "Berlin, mornings")');
  assert.equal(run("saves[1].params.profile_revision"), "second");
  assert.equal(run("memoryPage.profile"), null);
  assert.equal(run("memoryPage.detail.profile"), "Berlin, mornings");
  assert.equal(run("memoryPage.error"), "");
});

test("memory instructions are saved as loaded, and an empty prompt is omitted", () => {
  const { run } = memoryEditor({ instructions: INSTRUCTIONS });

  assert.deepEqual(plain(run(`nodeSpec(taskByNode("assistant")).memory_instructions`)), INSTRUCTIONS);
  assert.equal(run(`"memory_instructions" in nodeSpec(taskByNode("worker"))`), false);
});

test("a blank prompt offers the editable default and keeps the task marked until it is restored", () => {
  const { run, show, element } = memoryEditor({ instructions: INSTRUCTIONS });
  show("assistant", "memory");
  const prompt = element("memoryInstructions");
  prompt.value = "  ";
  prompt.oninput();
  assert.equal(element("memoryDefault").hidden, false);
  assert.ok(run('memoryMark(taskByNode("assistant"))'));
  assert.equal(run('"memory_instructions" in nodeSpec(taskByNode("assistant"))'), false);
  element("memoryDefault").onclick();
  assert.equal(prompt.value, run("DEFAULT_MEMORY_INSTRUCTIONS"));
  assert.equal(element("memoryDefault").hidden, true);
  assert.equal(run('memoryMark(taskByNode("assistant"))'), null);
  prompt.value = INSTRUCTIONS;
  prompt.oninput();
  assert.equal(run('nodeSpec(taskByNode("assistant")).memory_instructions'), INSTRUCTIONS);
});

test("only the interactive task can configure memory when enabled", () => {
  const { show, hasMemoryTab } = memoryEditor();

  show("assistant", "agent");
  assert.ok(hasMemoryTab());
  show("worker", "agent");
  assert.equal(hasMemoryTab(), false);
});

test("with memory off, only a task whose file has instructions keeps its Memory tab", () => {
  for (const options of [{ memory: false }, { input: "telegram" }, { memory: false, instructions: INSTRUCTIONS }]) {
    const editor = memoryEditor(options);
    editor.show("assistant", "agent");
    assert.equal(editor.hasMemoryTab(), Boolean(options.instructions), JSON.stringify(options));
  }
});

test("memory tools appear only when enabled on the interactive task and are never saved", () => {
  const on = memoryEditor({ instructions: INSTRUCTIONS });
  on.show("assistant", "agent");
  const tools = [...on.element("tabContent").innerHTML.matchAll(/data-memory-tool="(\w+)"/g)];
  assert.deepEqual(tools.map(([, name]) => name), ["MemorySearch", "MemorySave", "MemoryForget", "MemoryUpdateProfile"]);
  assert.equal(plain(on.run(`nodeSpec(taskByNode("assistant")).config.allowed_tools`)).some((name) => name.startsWith("Memory")), false);

  on.show("worker", "agent");
  assert.doesNotMatch(on.element("tabContent").innerHTML, /data-memory-tool/);

  const off = memoryEditor({ memory: false, instructions: INSTRUCTIONS });
  off.run('taskByNode("assistant").agent.tools = []');
  off.show("assistant", "agent");
  const html = off.element("tabContent").innerHTML;
  assert.doesNotMatch(html, /data-memory-tool/);
  assert.deepEqual(plain(off.run('nodeSpec(taskByNode("assistant")).config.allowed_tools')), ["Emit"]);
  assert.match(html, /id="addToolBtn"/);
});
