/* Run with node --test tests/test_sources_ui.js. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const web = (name) => fs.readFileSync(path.join(__dirname, "../semagentic/web", name), "utf8");
const MODEL = "openai/text-embedding-3-small";
const LARGE = "openai/text-embedding-3-large";
// An object made inside the page's context, as one of this file's own to compare.
const plain = (value) => JSON.parse(JSON.stringify(value));

/** The task model and sidebar, with app state when the test needs it. */
function workflowEditor({ withApp = false } = {}) {
  const elements = new Map();
  const context = vm.createContext({
    document: {
      addEventListener() {},
      createElement: (tag) => ({
        tag, className: "", innerHTML: "",
        toggleAttribute(name, present) { if (present) this[name] = ""; else delete this[name]; },
      }),
      querySelectorAll: () => [],
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, {
          id, value: "", style: {},
          addEventListener() {}, setAttribute() {}, removeAttribute() {},
          querySelectorAll: () => [], querySelector: () => null, focus() {}, select() {},
          append(child) { (this.children ||= []).push(child); },
        });
        return elements.get(id);
      },
    },
    window: { addEventListener() {} },
    console,
    esc: (text) => String(text),
    systemSettings: () => ({}),
    session: {},
    setTimeout: () => 0,
    clearTimeout() {},
    mcpApps: { clear() {} },
    graphProblems: [],
    // Defined by app.js, which this harness does not load.
    renderSourcesTab(task) { context.drawnSources = task.node; },
    renderCodeTab(task) { context.drawnCode = task.node; },
    buildingIndex: (task) => task.node === context.buildingNode,
  });
  vm.runInContext(web("icons.js"), context);
  vm.runInContext(web("messages.js"), context);
  vm.runInContext(web("workflow.js"), context);
  if (withApp) {
    const source = web("app.js");
    vm.runInContext(source.slice(0, source.lastIndexOf("/* -- wiring")), context);
  }
  return { run: (code) => vm.runInContext(code, context), element: (id) => context.document.getElementById(id), context };
}

/** `app.js` up to its wiring, with a connection that records what the Documents tab asks. */
function sourcesPage(answers = {}) {
  const requests = [];
  const checks = [];
  const saves = [];
  const elements = new Map();
  // Timers are held, not run, so a test decides when the tab asks root again.
  const timers = new Map();
  let lastTimer = 0;
  const context = vm.createContext({
    window: { addEventListener() {} },
    console,
    TextEncoder,
    setTimeout: (callback) => { timers.set(++lastTimer, callback); return lastTimer; },
    clearTimeout: (id) => { timers.delete(id); },
    workflow: { recentModels: [], input: "local" },
    view: { panel: "task", tab: "sources" },
    render() {},
    setState() {},
    esc: (text) => String(text),
    document: {
      // Only what the tab's markup names is an element, as on the page.
      getElementById(id) {
        if (id === "iconSprite") return {};
        const drawn = (elements.get("tabContent") || {}).innerHTML || "";
        if (id !== "tabContent" && id !== "codeTabBtn" && !drawn.includes('id="' + id + '"')) return null;
        if (!elements.has(id)) elements.set(id, {
          id, value: "", files: [], click() { this.clicked = true; }, focus() {}, querySelectorAll: () => [],
          classList: { toggle() {} },
          setAttribute(name, value) { this[name] = value; },
          toggleAttribute(name, present) { if (present) this[name] = ""; else delete this[name]; },
          replaceChildren(child) { this.editor = child; },
        });
        return elements.get(id);
      },
    },
  });
  vm.runInContext(web("icons.js"), context);
  vm.runInContext(web("messages.js"), context);
  const source = web("app.js");
  vm.runInContext(source.slice(0, source.lastIndexOf("/* -- wiring")), context);
  context.request = async (method, params, unlogged) => {
    // The workflow check is counted apart: it follows every change to the sources.
    if (method === "check_graph") {
      checks.push(params);
      return answers.check_graph || { problems: [], problem_details: [] };
    }
    requests.push({ method, params, unlogged: unlogged === true });
    // A list of answers is given out one at a time, and its last one from then on.
    const answer = Array.isArray(answers[method])
      ? (answers[method].length > 1 ? answers[method].shift() : answers[method][0])
      : answers[method];
    if (answer instanceof Error) throw answer;
    return answer || { sources: [], embedding_models: [] };
  };
  context.saves = saves;
  vm.runInContext(`
    session.conn = {request};
    // Defined by workflow.js, which this harness does not load.
    currentTask = () => null;
    var sidebarDraws = 0;
    renderSidebar = () => { sidebarDraws += 1; };
    const realAutoSave = autoSave;
    autoSave = async () => { saves.push(JSON.stringify(task.agent.sources)); };
    confirmByTyping = async () => true;
    loadCodeEditor = async () => ({
      createCodeEditor(parent, { path, source, readOnly, onChange }) {
        const dom = { path, source, readOnly, onChange };
        parent.replaceChildren(dom);
        return {
          view: { dom, requestMeasure() {}, destroy() { dom.destroyed = true; } },
          setReadOnly(value) { dom.readOnly = value; },
        };
      },
    });
    // The menu as it was last opened, and the cost mark: both in workflow.js.
    var menu = null;
    openDropdown = (anchor, choices, chosen) => { menu = {anchor, choices, chosen}; };
    costMark = (model) => (model.cost_band ? "$".repeat(model.cost_band) : "");
    var secretsOpened = 0;
    manageSecrets = async () => { secretsOpened += 1; };
    var task = {node: "analyst", saved: true, agent: {sources: []}};
  `, context);
  return {
    requests, checks, saves, run: (code) => vm.runInContext(code, context),
    element: (id) => context.document.getElementById(id),
    settle: () => new Promise((resolve) => setImmediate(resolve)),
    waiting: () => timers.size,
    // Run the timers that are due, and let what they started finish.
    async tick() {
      const due = [...timers.values()];
      timers.clear();
      for (const callback of due) await callback();
    },
  };
}

const file = (relative, size = 10, text = "text") => ({ webkitRelativePath: relative, name: relative.split("/").pop(), size, text: async () => text });

// -- the task's own record of the sources it needs --------------------------------

const entry = (name, indexed = false, embedding = "") => ({ name, indexed, embedding });

test("a task is saved with the sources it needs, and with the search tool when it searches one", () => {
  const { run } = workflowEditor();
  run(`var task = taskFromNode({name: "analyst", spec: {description: "Analyst",
         sources: [{name: "docs", index: {embedding: "${MODEL}"}}, {name: "faq", index: {}}, {name: "templates"}],
         config: {allowed_tools: ["Emit", "DocumentSearch", "WebSearch"]}}, prompt: "p"});`);

  assert.deepEqual(JSON.parse(run("JSON.stringify(task.agent.sources)")),
    [entry("docs", true, MODEL), entry("faq", true), entry("templates")]);
  // The picker never shows the search tool.
  assert.deepEqual(JSON.parse(run("JSON.stringify(task.agent.tools)")), ["WebSearch"]);

  const spec = JSON.parse(run("JSON.stringify(nodeSpec(task))"));
  assert.deepEqual(spec.sources, [{ name: "docs", index: { embedding: MODEL } }, { name: "faq", index: {} }, { name: "templates" }]);
  assert.deepEqual(spec.config.allowed_tools, ["Emit", "DocumentSearch", "WebSearch"]);
});

test("a task that searches none of its sources is saved without the search tool, and one with no sources without the key", () => {
  const { run } = workflowEditor();
  run(`var listed = taskFromNode({name: "analyst", spec: {description: "Analyst", sources: [{name: "templates"}],
         config: {allowed_tools: ["Emit", "WebSearch"]}}, prompt: "p"});
       var plainTask = taskFromNode({name: "other", spec: {description: "Other",
         config: {allowed_tools: ["Emit", "WebSearch"]}}, prompt: "p"});`);

  const listed = JSON.parse(run("JSON.stringify(nodeSpec(listed))"));
  assert.deepEqual(listed.sources, [{ name: "templates" }]);
  assert.deepEqual(listed.config.allowed_tools, ["Emit", "WebSearch"]);
  const none = JSON.parse(run("JSON.stringify(nodeSpec(plainTask))"));
  assert.equal("sources" in none, false);
  assert.deepEqual(none.config.allowed_tools, ["Emit", "WebSearch"]);
});

test("a task's Code tab sits immediately after Documents, and the Documents tab is wired to the server", () => {
  const { run, element, context } = workflowEditor();
  run(`workflow.tasks = [taskFromNode({name: "analyst", spec: {description: "Analyst"}, prompt: "p"})];
       view.panel = "task"; view.taskId = "analyst"; view.tab = "sources"; drawDetail();`);

  const tabs = element("tabBar").children.map((tab) => tab.innerHTML.split("</svg>").pop());
  assert.deepEqual(tabs.slice(0, 4), ["Agent", "Graph", "Documents", "Code"]);
  assert.equal(context.drawnSources, "analyst");
});

test("the Code tab saves the task bundle with an internal tool grant outside the picker", () => {
  const { run, element, context } = workflowEditor();
  run(`workflow.tasks = [taskFromNode({
         name: "analyst", prompt: "p",
         spec: {config: {allowed_tools: ["ReadFiles", "CodeTool"]},
                code: {folder: "math", files: {"tools.py": "pass"}, entrypoint: "tools.py", description: "Math",
                  tools: [{function: "add", description: "Add numbers", inputs: []}]}}
       })]; view.panel = "task"; view.taskId = "analyst"; view.tab = "code"; drawDetail();`);

  assert.equal(context.drawnCode, "analyst");
  assert.ok(element("tabBar").children.some((tab) => tab.innerHTML.endsWith("Code")));
  assert.deepEqual(plain(run("workflow.tasks[0].agent.tools")), ["ReadFiles"]);
  const spec = plain(run("nodeSpec(workflow.tasks[0])"));
  assert.deepEqual(spec.config.allowed_tools, ["Emit", "CodeTool", "ReadFiles"]);
  assert.equal(spec.code.description, "Math");
  run('workflow.tasks[0].agent.code = null;');
  assert.deepEqual(plain(run("nodeSpec(workflow.tasks[0]).config.allowed_tools")), ["Emit", "ReadFiles"]);
});

test("code folder uploads preserve relative Python paths and skip Markdown, hidden and unsupported files", async () => {
  const page = sourcesPage();
  page.run(`var codeFiles = [
    {webkitRelativePath: "math/tools.py", size: 10, text: async () => "pass\\r\\n"},
    {webkitRelativePath: "math/helpers/extra.py", size: 4, text: async () => "pass"},
    {webkitRelativePath: "math/docs/guide.md", size: 5},
    {webkitRelativePath: "math/docs/.hidden/foo.py", size: 2},
    {webkitRelativePath: "math/deps.txt", size: 2}
  ];`);
  const result = plain(await page.run('readCodeSelection({files: codeFiles, folder: "math", fromFolder: true})'));

  assert.deepEqual(result, {
    bundle: { folder: "math", files: { "tools.py": "pass\n", "helpers/extra.py": "pass" },
      entrypoint: "", description: "", tools: [] },
    skipped: 3,
  });
  await assert.rejects(
    page.run('readCodeSelection({files: [codeFiles[2]], folder: "math", fromFolder: true})'),
    /no visible Python \(\.py\) files/,
  );
  await assert.rejects(page.run('readCodeSelection({files: [], folder: ".math", fromFolder: true})'), /does not start with a dot/);
});

test("the Code tab stages its folder before scanning or reading any files", async () => {
  const { run, element, tick, settle, requests } = sourcesPage({ save_graph: { nodes: ["analyst"] } });
  run('view.tab = "code"; currentTask = () => task; renderCodeTab(task);');
  enableCodeAutosave(run);
  let scans = 0;
  let finishRead;
  const picked = {
    ...file("kiwi/predict.py"),
    text: () => new Promise((resolve) => { finishRead = resolve; }),
  };
  const files = {
    length: 1, 0: picked,
    *[Symbol.iterator]() { scans++; yield picked; },
  };
  const select = () => element("codePick").onchange({ target: { files } });
  const markup = () => element("tabContent").innerHTML;
  assert.equal(element("codeSave"), null);
  assert.equal(element("codeRemove"), null);
  assert.equal(element("codeTab-registration"), null);
  assert.match(markup(), /Upload Python files or a folder of Python code/);
  select();
  assert.match(markup(), /class="panel-card source-card"/);
  assert.match(markup(), /id="codeFolderName" value="kiwi"/);
  assert.match(markup(), /id="codeLoad">Upload/);
  assert.equal(element("codeSave"), null);
  assert.equal(scans, 0);
  assert.equal(element("codeEntrypoint"), null);
  await run("autoSave()");
  assert.deepEqual(requests, []);

  element("codeCancel").onclick();
  assert.equal(element("codeLoad"), null);
  assert.equal(scans, 0);
  select();
  const uploading = element("codeLoad").onclick();
  assert.match(markup(), /Reading code files/);
  assert.match(markup(), /id="codeLoad" disabled/);
  assert.equal(element("codeTabBtn")["aria-busy"], "true");
  assert.equal(scans, 0);
  await tick();
  assert.equal(scans, 1);
  finishRead("def predict(): return 1\n");
  await uploading;
  await settle();
  assert.equal(element("codeLoad"), null);
  assert.equal(element("codeEntrypoint"), null);
  assert.equal(element("codeSave"), null);
  assert.ok(element("codeRemove"));
  assert.ok(element("codeTab-registration"));
  assert.doesNotMatch(markup(), /Upload Python files or a folder of Python code/);
  assert.equal(run("codeRegistrationMark(task)"), "No tool registered");
  assert.equal(run("sidebarDraws"), 1);
  assert.equal(element("codeEditor").editor.source, "def predict(): return 1\n");
  assert.equal(element("codeTabBtn")["aria-busy"], "false");
  await run("autoSave()");
  assert.deepEqual(requests.map(({ method }) => method), ["save_graph"]);
  assert.equal(requests[0].params.nodes[0].spec.code.files["predict.py"], "def predict(): return 1\n");
});

test("the Code tab adds Python files at the top level and hides existing Markdown", async () => {
  const { run, element, tick } = sourcesPage();
  run(`
    view.tab = "code";
    currentTask = () => task;
    task.agent.code = {folder: "kiwi", files: {"main.py": "pass", "docs/guide.md": "Usage"},
      entrypoint: "main.py", description: "", tools: [newCodeRegistration()]};
    renderCodeTab(task);
  `);
  const markup = () => element("tabContent").innerHTML;
  assert.match(markup(), /id="codePickFiles" accept="\.py" multiple hidden/);
  assert.match(markup(), /id="codeTreeDivider" role="separator"[^>]*aria-controls="codeTree"/);
  assert.match(markup(), /<span class="code-tree-name" title="main.py">main.py<\/span>/);
  assert.doesNotMatch(markup(), /docs\/guide\.md|guide\.md/);
  element("codeAddFiles").onclick();
  const picker = element("codePickFiles");
  assert.equal(picker.clicked, true);
  let reads = 0;
  picker.onchange({ target: { files: [
    { name: "main.py", size: 8, text: async () => { reads++; return "# Main"; } },
    { name: "extra.py", size: 4, text: async () => { reads++; return "pass"; } },
    { name: "README.md", size: 8 },
    { name: "notes.txt", size: 8 },
  ] } });
  assert.match(markup(), /4 files selected/);
  assert.match(markup(), /Matching files at the top level will be replaced/);
  assert.equal(reads, 0);
  const uploading = element("codeLoad").onclick();
  await tick();
  await uploading;

  assert.equal(reads, 2);
  assert.match(markup(), /Skipped 2 hidden or unsupported files/);
  assert.deepEqual(plain(run("codeDraft(task).bundle")), {
    folder: "kiwi", files: { "main.py": "# Main", "docs/guide.md": "Usage", "extra.py": "pass" },
    entrypoint: "main.py", description: "",
    tools: [{ function: "", description: "", callStyle: "keywords", inputs: [] }],
  });
});

test("a saved Markdown-only bundle opens without a code editor or an autosave", async () => {
  const { run, element, requests } = sourcesPage();
  run(`
    view.tab = "code";
    currentTask = () => task;
    task.agent.code = {folder: "kiwi", files: {"README.md": "Usage"}, entrypoint: "", description: "", tools: []};
    renderCodeTab(task);
  `);
  enableCodeAutosave(run);
  assert.equal(element("codeEditor"), null);
  assert.equal(element("codeTab-registration"), null);
  assert.match(element("tabContent").innerHTML, /Upload Python files or a folder of Python code/);
  await run("autoSave()");
  assert.deepEqual(requests, []);
  assert.equal(run('task.agent.code.files["README.md"]'), "Usage");
});

function enableCodeAutosave(run) {
  run(`
    workflow.loaded = true;
    workflow.tasks = [task];
    taskByNode = () => task;
    var pendingTaskRenames = new Set();
    renameTask = async () => {};
    nodeSpec = ({agent}) => agent.code ? {code: agent.code} : {};
    workflowIntoGraph = () => ({nodes: [{name: task.node, spec: nodeSpec(task)}]});
    lastSavedGraph = JSON.stringify(workflowIntoGraph());
    autoSave = realAutoSave;
  `);
}

test("the Code tabs show icons and autosave file and registration edits together", async () => {
  const { run, element, settle, requests } = sourcesPage({
    save_graph: [new Error("Invalid registration"), { nodes: ["analyst"] }],
  });
  run(`
    view.tab = "code";
    currentTask = () => task;
    task.agent.code = {folder: "kiwi", files: {"predict.py": "def predict(prompt): return prompt\\n"},
      entrypoint: "", description: "", tools: []};
    renderCodeTab(task);
  `);
  enableCodeAutosave(run);
  await settle();
  const markup = element("tabContent").innerHTML;
  const registrationMarked = () => {
    const marked = element("codeTab-registration")["data-needs-registration"] === "";
    assert.equal(element("codeTabBtn")["data-needs-registration"] === "", marked);
    return marked;
  };
  assert.match(markup, /id="codeTab-files"[^>]*><svg[^>]*><use href="#i-folder"\/><\/svg>Files/);
  assert.match(markup, /id="codeTab-registration"[^>]*><svg[^>]*><use href="#i-tool"\/><\/svg>Tool registration/);
  assert.equal(registrationMarked(), true);
  const editor = element("codeEditor").editor;
  const editedSource = "def predict(prompt): return str(prompt)\n";
  editor.onChange(editedSource);
  run("renderCodeTab(task);");
  assert.equal(element("codeEditor").editor, editor);
  assert.equal(element("codeEntrypoint"), null);
  element("codeTab-files").onkeydown({ key: "ArrowRight", preventDefault() {} });
  assert.equal(editor.destroyed, true);
  assert.equal(element("codeEditor"), null);
  assert.equal(element("codeAddFiles"), null);
  assert.match(element("tabContent").innerHTML, /id="codeTab-registration"[^>]* aria-selected="true"/);
  element("codeEntrypoint").onchange({ target: { value: "predict.py" } });
  assert.equal(element("codeDescription"), null);
  assert.equal(element("codeToolName0"), null);
  element("codeFunction0").oninput({ target: { value: "predict" } });
  assert.equal(registrationMarked(), true);
  element("codeToolDescription0").oninput({ target: { value: "Run inference for a prompt." } });
  assert.equal(registrationMarked(), false);
  element("codeAddInput0").onclick();
  assert.equal(registrationMarked(), true);
  assert.equal(element("codeInputDescription0-0"), null);
  element("codeInputName0-0").oninput({ target: { value: "prompt" } });
  assert.equal(registrationMarked(), false);
  element("codeTab-files").onclick();
  await settle();
  assert.equal(element("codeFunction0"), null);
  assert.equal(element("codeEditor").editor.source, editedSource);

  assert.equal(element("codeSave"), null);
  await run("autoSave()");
  assert.equal(registrationMarked(), false);
  assert.deepEqual(plain(run("task.agent.code.tools")), []);
  await run("autoSave()");
  assert.equal(registrationMarked(), false);
  assert.equal(element("codeEditor").editor.source, editedSource);

  assert.deepEqual(requests.map(({ method }) => method), ["save_graph", "save_graph"]);
  const saved = plain(requests[1].params.nodes[0].spec.code);
  assert.deepEqual(saved.tools, [{ function: "predict", description: "Run inference for a prompt.",
    callStyle: "keywords", inputs: [{ name: "prompt", type: "string", required: true }] }]);
  assert.equal(saved.files["predict.py"], editedSource);
  assert.deepEqual(plain(run("task.agent.code")), saved);
  await run("autoSave()");
  assert.equal(requests.length, 2);

  element("codeTab-registration").onclick();
  const sidebarDraws = run("sidebarDraws");
  element("codeToolDescription0").oninput({ target: { value: "  " } });
  assert.equal(registrationMarked(), true);
  assert.equal(run("codeRegistrationMark(task)"), "Tool registration is incomplete");
  assert.equal(run("sidebarDraws"), sidebarDraws + 1);
  assert.equal(run("task.agent.code.tools[0].description"), "Run inference for a prompt.");
  element("codeToolDescription0").oninput({ target: { value: "Run inference for a prompt." } });
  assert.equal(registrationMarked(), false);
  assert.equal(run("sidebarDraws"), sidebarDraws + 2);
  element("codeTab-files").onclick();
  await settle();

  run("session.serverActive = true; renderCodeTab(task);");
  assert.equal(element("codeEditor").editor.readOnly, true);
  assert.match(element("tabContent").innerHTML, /id="codeRemove"[^>]* disabled/);
  element("codeEditor").editor.onChange("unwanted edit");
  assert.equal(run('codeDraft(task).bundle.files["predict.py"]'), editedSource);
  element("codeTab-registration").onclick();
  assert.equal(element("codeRemove"), null);
  assert.match(element("tabContent").innerHTML, /id="codeEntrypoint" disabled/);
  assert.match(element("tabContent").innerHTML, /id="codeFunction0"[^>]* readonly/);
  assert.match(element("tabContent").innerHTML, /id="codeRemoveTool0"[^>]* disabled/);
});

test("each tool card can be removed, including the last tool, while keeping its code files", async () => {
  const { run, element, requests } = sourcesPage({ save_graph: { nodes: ["analyst"] } });
  run(`
    view.tab = "code";
    currentTask = () => task;
    task.agent.code = {folder: "kiwi", files: {"tools.py": "def multiply(a, b): return a * b"},
      entrypoint: "tools.py", description: "", tools: [
        {function: "multiply", description: "Multiply two numbers"},
        {function: "add", description: "Add two numbers"},
      ]};
    codeDraft(task).tab = "registration";
    renderCodeTab(task);
  `);
  enableCodeAutosave(run);
  const markup = () => element("tabContent").innerHTML;
  assert.equal((markup().match(/<legend>Tool<\/legend><button class="icon-btn" type="button" id="codeRemoveTool\d/g) || []).length, 2);
  element("codeRemoveTool0").onclick();
  assert.deepEqual(plain(run("codeDraft(task).bundle.tools")), [{ function: "add", description: "Add two numbers" }]);
  assert.ok(element("codeRemoveTool0"));
  assert.equal(element("codeRemoveTool1"), null);
  assert.equal(element("codeTab-registration")["data-needs-registration"], undefined);
  element("codeRemoveTool0").onclick();
  assert.equal(element("codeRemoveTool0"), null);
  assert.equal(element("codeTab-registration")["data-needs-registration"], "");
  await run("autoSave()");
  const saved = plain(requests[0].params.nodes[0].spec.code);
  assert.equal(saved.entrypoint, "");
  assert.deepEqual(saved.tools, []);
  assert.equal(saved.files["tools.py"], "def multiply(a, b): return a * b");
});

test("the trash button inside Files clears the code and registrations until another upload", async () => {
  const { run, element, requests, tick } = sourcesPage({ save_graph: { nodes: ["analyst"] } });
  run(`
    view.tab = "code";
    currentTask = () => task;
    task.agent.code = {folder: "kiwi", files: {"tool.py": "def example(): return 1"},
      entrypoint: "tool.py", description: "", tools: [{function: "example", description: "Returns one"}]};
    renderCodeTab(task);
  `);
  enableCodeAutosave(run);
  assert.equal(element("codeTab-registration")["data-needs-registration"], undefined);
  const markup = () => element("tabContent").innerHTML;
  assert.match(markup(), /id="codePanel-files"[^>]*><div class="code-actions">.*<button class="icon-btn" id="codeRemove"[^>]* aria-label="Remove code files and tool registrations"[^>]*><svg[^>]*><use href="#i-trash"/);
  assert.doesNotMatch(markup(), /Upload Python files or a folder of Python code/);
  element("codeRemove").onclick();
  assert.equal(element("codeSave"), null);
  assert.equal(element("codeRemove"), null);
  assert.equal(element("codeEditor"), null);
  assert.equal(element("codeTab-registration"), null);
  assert.equal(element("codePanel-registration"), null);
  assert.match(markup(), /Upload Python files or a folder of Python code/);
  await run("autoSave()");
  assert.equal(run("task.agent.code"), null);
  assert.deepEqual(requests.map(({ method }) => method), ["save_graph"]);
  assert.deepEqual(plain(requests[0].params.nodes[0].spec), {});

  element("codePickFiles").onchange({ target: { files: [
    { name: "new.py", size: 4, text: async () => "pass" },
  ] } });
  const uploading = element("codeLoad").onclick();
  await tick();
  await uploading;
  element("codeTab-registration").onclick();
  assert.match(markup(), /id="codeEntrypoint"[^>]*><option value="" selected>/);
  assert.equal(element("codeRemoveTool0"), null);
});
// -- the mark on a task whose sources are not ready --------------------------------

const NEEDS = [
  { code: "source_missing", params: { task: "analyst", source: "docs" }, text: "x" },
  { code: "source_index_not_built", params: { task: "analyst", source: "faq" }, text: "y" },
  { code: "prompt_missing", params: { task: "analyst" }, text: "z" },
];

test("a task whose sources wait for files or an index is marked on its sidebar row and on its Documents tab", () => {
  const { run, element, context } = workflowEditor();
  run(`workflow.tasks = [taskFromNode({name: "analyst", spec: {description: "Analyst"}, prompt: "p"}),
                         taskFromNode({name: "reviewer", spec: {description: "Reviewer"}, prompt: "p"})];
       view.panel = "task"; view.taskId = "analyst"; view.tab = "sources";`);
  context.graphProblems.push(...NEEDS);
  run("renderSidebar(); drawDetail();");

  // Counted from the problems about its sources only, and only on the task they are about.
  assert.equal(run(`sourceProblems(taskByNode("analyst")).length`), 2);
  assert.equal(run(`sourceProblems(taskByNode("reviewer")).length`), 0);
  const rows = element("sbList").children.map((row) => row.innerHTML);
  assert.match(rows[0], /class="sb-flag pulsing"[^>]*><svg[^>]*><use href="#i-database"/);
  assert.doesNotMatch(rows[1], /class="sb-flag"/);
  // The Documents tab colours its own icon rather than adding a second one.
  const tab = element("tabBar").children.find((button) => button.innerHTML.includes("Documents"));
  assert.match(tab.innerHTML, /class="ic tab-mark pulsing"/);
  assert.match(tab.innerHTML, /<use href="#i-file-text"/);
  assert.doesNotMatch(tab.innerHTML, /sb-flag/);

  // Once nothing is waiting, the mark goes.
  context.graphProblems.length = 0;
  run("renderSidebar(); drawDetail();");
  assert.doesNotMatch(element("sbList").children.slice(-2)[0].innerHTML, /class="sb-flag"/);
});

test("the mark blinks on the task whose index is being built, with nothing waiting too", () => {
  const { run, element, context } = workflowEditor();
  run(`workflow.tasks = [taskFromNode({name: "analyst", spec: {description: "Analyst"}, prompt: "p"}),
                         taskFromNode({name: "reviewer", spec: {description: "Reviewer"}, prompt: "p"})];
       view.panel = "task"; view.taskId = "analyst"; view.tab = "sources";`);
  context.buildingNode = "analyst";
  run("renderSidebar(); drawDetail();");

  const rows = element("sbList").children.map((row) => row.innerHTML);
  assert.match(rows[0], /class="sb-flag pulsing"[^>]*title="Building an index"[^>]*><svg[^>]*><use href="#i-database"/);
  assert.doesNotMatch(rows[1], /class="sb-flag/);
  const tab = element("tabBar").children.find((button) => button.innerHTML.includes("Documents"));
  assert.match(tab.innerHTML, /class="ic tab-mark pulsing"/);
  assert.match(tab.innerHTML, /<use href="#i-file-text"/);
  assert.doesNotMatch(tab.innerHTML, /sb-flag/);

  // When the build ends, the mark is the plain one while a source still waits, and gone otherwise.
  context.buildingNode = "";
  context.graphProblems.push(NEEDS[0]);
  run("renderSidebar();");
  assert.match(element("sbList").children.slice(-2)[0].innerHTML, /class="sb-flag"/);
});

test("an uploaded source needs its first index even when it is not required by the workflow", () => {
  const { run } = workflowEditor({ withApp: true });
  run(`
    const task = taskFromNode({name: "analyst", spec: {sources: [{name: "docs"}]}});
    workflow.tasks = [task];
    sourcesView.node = task.node;
  `);
  assert.equal(run("sourceProblems(task).length"), 0);
  assert.deepEqual(plain(run("sourcesMark(task)")), { pulse: true, title: "1 source needs an index" });
  run('setSourcesListing(task, {sources: [{name: "docs", files: 1, index: {chunks: 1}}]});');
  assert.equal(run("sourcesMark(task)"), null);
});

test("clicking the mark on a task's row opens that task on its Documents tab", () => {
  const { run, element, context } = workflowEditor();
  // Only where the click leads is under test, so nothing is drawn after it.
  run(`workflow.tasks = [taskFromNode({name: "analyst", spec: {description: "Analyst"}, prompt: "p"})];
       view.panel = "jobs"; render = () => {};`);
  context.graphProblems.push(...NEEDS);
  run("renderSidebar();");
  const row = element("sbList").children[0];

  row.onclick({ target: { closest: (selector) => (selector === ".sb-flag" ? { dataset: { taskTab: "sources" } } : null) } });
  assert.deepEqual([run("view.panel"), run("view.taskId"), run("view.tab")], ["task", "analyst", "sources"]);

  // Anywhere else on the row opens the task where a task opens.
  row.onclick({ target: { closest: () => null } });
  assert.equal(run("view.tab"), "agent");
});

test("the Code tab and sidebar flag unregistered Python code even when Documents is open", () => {
  const { run, element } = workflowEditor({ withApp: true });
  run(`
    const python = {folder: "example", files: {"tool.py": "pass"}, entrypoint: "", tools: []};
    workflow.tasks = [
      taskFromNode({name: "analyst", spec: {code: python}}),
      taskFromNode({name: "reviewer", spec: {code: {...python, files: {"readme.md": "Usage"}}}}),
    ];
    graphProblems.push({code: "source_missing", params: {task: "analyst", source: "docs"}});
    view.panel = "task";
    view.taskId = "analyst";
    view.tab = "sources";
    renderSourcesTab = () => {};
    render = () => {};
    renderSidebar();
    drawDetail();
  `);
  const [analyst, reviewer] = element("sbList").children;
  assert.match(analyst.innerHTML, /data-task-tab="code" title="No tool registered"[^>]*><svg[^>]*><use href="#i-tool"/);
  assert.match(analyst.innerHTML, /data-task-tab="sources"[^>]*><svg[^>]*><use href="#i-file-text"/);
  assert.doesNotMatch(reviewer.innerHTML, /data-task-tab="code"/);
  const codeTab = () => element("tabBar").children.findLast((tab) => tab.id === "codeTabBtn");
  assert.equal(codeTab()["data-needs-registration"], "");
  assert.equal(codeTab().title, "No tool registered");

  analyst.onclick({ target: { closest: () => ({ dataset: { taskTab: "code" } }) } });
  assert.deepEqual([run("view.taskId"), run("view.tab"), run("codeDraft(currentTask()).tab")],
    ["analyst", "code", "registration"]);

  run(`
    Object.assign(codeDraft(currentTask()).bundle, {entrypoint: "tool.py",
      tools: [{function: "example", description: "Example tool"}]});
    renderSidebar();
    view.tab = "sources";
    drawDetail();
  `);
  const updated = element("sbList").children.at(-2).innerHTML;
  assert.doesNotMatch(updated, /data-task-tab="code"/);
  assert.match(updated, /data-task-tab="sources"/);
  assert.equal(codeTab()["data-needs-registration"], undefined);
});

test("each kind of source problem is said in the editor's words, naming the task and the source", () => {
  const { run } = workflowEditor();
  for (const problem of NEEDS.slice(0, 2)) {
    const said = run(`friendlyProblem(${JSON.stringify(problem)})`);
    assert.ok(said.includes(problem.params.source), problem.code);
    assert.ok(!said.startsWith("Server error"), problem.code);
  }
});

// -- picking a folder ------------------------------------------------------------

test("a source is named for the folder it was picked from, as a name a folder may have", () => {
  const { run } = sourcesPage();
  const name = (folder) => run(`sourceNameFromFolder(${JSON.stringify(folder)})`);

  assert.equal(name("Company Handbook (2026)"), "company-handbook-2026");
  assert.equal(name("docs"), "docs");
  assert.equal(name("__private__"), "private__");
  assert.equal(name("日本語"), "source");
  assert.equal(name("x".repeat(100)).length, 64);
  for (const folder of ["Company Handbook (2026)", "docs", "__private__", "日本語", "x".repeat(100), ""]) {
    assert.equal(run(`validSourceName(sourceNameFromFolder(${JSON.stringify(folder)}))`), true, folder);
  }
  assert.equal(run(`validSourceName("Docs")`), false);
  assert.equal(run(`validSourceName("../docs")`), false);
});

test("only the Markdown and text files of a picked folder are taken, by their path below it", () => {
  const page = sourcesPage();
  const files = [
    file("Handbook/intro.md"), file("Handbook/hr/Leave.TXT"), file("Handbook/logo.png"),
    file("Handbook/.git/config.md"), file("Handbook/.notes.md"), file("Handbook/huge.md", 101),
  ];
  // The files are objects of this realm, so the function is called with them directly.
  const pick = page.run("pickedSourceFiles");
  const picked = pick(files, [".md", ".markdown", ".txt"], 100);

  assert.equal(picked.folder, "Handbook");
  assert.deepEqual(plain(picked.files.map((taken) => taken.path)), ["intro.md", "hr/Leave.TXT"]);
  assert.equal(picked.skipped, 4);
});

// -- what an index is said to be -------------------------------------------------

test("an index is out of date when its files changed, when it was never built, or when its task asks for another model", () => {
  const { run } = sourcesPage();
  const stale = (listed, index) =>
    run(`sourceIndexSummary(${JSON.stringify(listed)}, ${JSON.stringify(index)}, []).stale`);
  const built = { chunks: 3, embedding: "", stale: false };

  // A source the task does not search has no index to be out of date.
  assert.equal(stale(null, null), false);
  assert.equal(stale(null, built), false);
  assert.equal(stale(entry("docs"), built), false);
  assert.equal(stale(entry("docs", true), built), false);
  assert.equal(stale(entry("docs", true), null), true);
  assert.equal(stale(entry("docs", true), { ...built, stale: true }), true);
  assert.equal(stale(entry("docs", true, MODEL), built), true);
  assert.equal(stale(entry("docs", true, MODEL), { ...built, embedding: MODEL }), false);
});

// -- what the tab asks the server ------------------------------------------------

test("an upload sends each file whole and unlogged, lists the source on the task, and checks the workflow again", async () => {
  const page = sourcesPage();
  const upload = page.run("uploadSource");
  const task = page.run("task");

  await upload(task, { name: "handbook", files: [
    { path: "intro.md", file: file("Handbook/intro.md", 10, "# Intro") },
    { path: "hr/leave.txt", file: file("Handbook/hr/leave.txt", 10, "Leave") },
  ] });

  assert.deepEqual(page.requests.map((sent) => [sent.method, sent.unlogged]), [
    ["add_source_file", true], ["add_source_file", true], ["list_sources", false],
  ]);
  assert.deepEqual(plain(page.requests[1].params), { node: "analyst", source: "handbook", path: "hr/leave.txt", text: "Leave" });
  assert.equal(page.run("sourcesView.pending"), null);
  assert.deepEqual(page.saves.map((saved) => JSON.parse(saved)), [[entry("handbook")]]);
  assert.equal(page.checks.length, 1);
});

test("uploading into a source the task already lists keeps its entry as it was", async () => {
  const page = sourcesPage();
  page.run(`task.agent.sources = [{name: "handbook", indexed: true, embedding: "${MODEL}"}, {name: "faq", indexed: false, embedding: ""}];`);

  await page.run("uploadSource")(page.run("task"), { name: "handbook", files: [{ path: "a.md", file: file("H/a.md") }] });

  assert.deepEqual(plain(page.run("task.agent.sources")), [entry("handbook", true, MODEL), entry("faq")]);
});

test("building an index records it on the task with the chosen model and saves, once root has started it", async () => {
  const page = sourcesPage();

  await page.run(`buildSourceIndex(task, "docs", "${MODEL}")`);

  assert.deepEqual(page.requests.map((sent) => sent.method), ["build_source_index"]);
  assert.deepEqual(plain(page.requests[0].params), { node: "analyst", source: "docs", embedding: MODEL });
  assert.deepEqual(page.saves.map((saved) => JSON.parse(saved)), [[entry("docs", true, MODEL)]]);

  // A rebuild as keyword search changes the entry and does not add a second.
  await page.run(`buildSourceIndex(task, "docs", "")`);
  assert.deepEqual(plain(page.run("task.agent.sources")), [entry("docs", true)]);
});

test("a build the server refuses leaves the task as it was and says why", async () => {
  const page = sourcesPage({ build_source_index: new Error("no key") });
  page.run(`task.agent.sources = [{name: "docs", indexed: false, embedding: ""}];`);

  await page.run(`buildSourceIndex(task, "docs", "${MODEL}")`);

  assert.deepEqual(plain(page.run("task.agent.sources")), [entry("docs")]);
  assert.deepEqual(page.saves, []);
  assert.notEqual(page.run("sourcesView.error"), "");
  assert.equal(page.run("sourcesView.busy"), "");
});

test("removing an index keeps the source on the task, and deleting a source takes it off, each before the server is asked", async () => {
  const start = `task.agent.sources = [{name: "docs", indexed: true, embedding: "${MODEL}"}, {name: "faq", indexed: true, embedding: ""}];`;

  const removed = sourcesPage();
  removed.run(start);
  await removed.run(`removeSourceIndex(task, "docs")`);
  assert.deepEqual(removed.saves.map((saved) => JSON.parse(saved)), [[entry("docs"), entry("faq", true)]]);
  assert.deepEqual(removed.requests.map((sent) => [sent.method, sent.params.source]), [["remove_source_index", "docs"]]);

  const deleted = sourcesPage();
  deleted.run(start);
  await deleted.run(`deleteSource(task, "docs")`);
  assert.deepEqual(deleted.saves.map((saved) => JSON.parse(saved)), [[entry("faq", true)]]);
  assert.deepEqual(deleted.requests.map((sent) => [sent.method, sent.params.source]), [["delete_source", "docs"]]);
});

test("a request marked unlogged carries the mark and is not reported to the log", () => {
  const page = sourcesPage();
  const sent = [];
  page.run("var conn = new Connection('ws://x'); WebSocket = {OPEN: 1};");
  const conn = page.run("conn");
  conn.socket = { readyState: 1, send: (text) => sent.push(JSON.parse(text)) };

  conn.request("add_source_file", { text: "the file" }, true).catch(() => {});
  conn.request("list_sources", {}).catch(() => {});

  const frames = sent.filter((frame) => frame.method !== "log");
  assert.deepEqual(frames.map((frame) => [frame.method, frame.unlogged === true]),
    [["add_source_file", true], ["list_sources", false]]);
  const logged = sent.filter((frame) => frame.method === "log").map((frame) => frame.params.entry.message.method);
  assert.deepEqual(logged, ["list_sources"]);
});

// -- the tab as drawn ------------------------------------------------------------

const LISTING = {
  sources: [
    { name: "docs", files: 3, bytes: 2048, index: { chunks: 9, embedding: MODEL, stale: false }, build: null },
    { name: "faq", files: 1, bytes: 10, index: null, build: null },
  ],
  embedding_models: [
    { id: MODEL, label: "text-embedding-3-small", provider: "OpenAI", secret: "OPENAI_API_KEY", secret_present: true,
      cost_band: 1, input_price: 0.02 },
    { id: LARGE, label: "text-embedding-3-large", provider: "OpenAI", secret: "OPENAI_API_KEY", secret_present: true,
      cost_band: 2, input_price: 0.13 },
  ],
  file_suffixes: [".md", ".markdown", ".txt"],
  max_file_bytes: 100,
};
const OPEN = `currentTask = () => task; renderDetail = () => { draws += 1; renderSourcesTab(task); }; var draws = 0;
              renderSourcesTab(task);`;
const OPEN_INDEX = OPEN + ' el("sourceTab-index").onclick();';

test("Documents opens on Files with a nested raw preview and separate Index controls", async () => {
  const listing = { ...LISTING, sources: [{ ...LISTING.sources[0], file_paths: ["policies/guide.md", "plain.txt"] }] };
  const page = sourcesPage({ list_sources: listing, read_source_file: [{text: "# Guide\n**Policy**"}, {text: "plain"}] });
  page.run(`renderMarkdown = (text) => ({ markdown: text });` + OPEN);
  await page.settle();

  const markup = () => page.element("tabContent").innerHTML;
  assert.match(markup(), /id="sourceTab-files"[^>]* aria-selected="true"/);
  assert.match(markup(), /id="sourceTab-index"[^>]*><svg[^>]*><use href="#i-database"/);
  assert.match(markup(), /class="source-index document-actions">.*id="srcDelete"/);
  assert.match(markup(), /<summary[^>]*>.*title="policies">policies<\/span><\/summary>.*data-file-path="policies\/guide.md"/);
  assert.match(markup(), /id="srcTreeDivider" role="separator"[^>]*aria-controls="srcTree"/);
  assert.equal(page.element("srcDocumentBody").textContent, "# Guide\n**Policy**");
  assert.equal(page.element("srcMarkdown").hidden, false);
  assert.equal(page.element("srcBuild0"), null);
  assert.deepEqual(plain(page.requests[1]), {
    method: "read_source_file", params: { node: "analyst", source: "docs", path: "policies/guide.md" }, unlogged: true,
  });
  page.element("srcMarkdown").onclick();
  assert.equal(page.element("srcMarkdown")["aria-pressed"], "true");
  assert.deepEqual(plain(page.element("srcDocumentBody").editor), { markdown: "# Guide\n**Policy**" });
  assert.equal(page.requests.length, 2);

  page.element("sourceTab-files").onkeydown({ key: "ArrowRight", preventDefault() {} });
  assert.match(markup(), /id="sourceTab-index"[^>]* aria-selected="true"/);
  assert.ok(page.element("srcBuild0"));
  assert.equal(page.element("addSourceFiles"), null);
  assert.equal(page.element("srcDelete"), null);
  assert.equal(page.element("srcDocumentBody"), null);
  page.element("sourceTab-files").onclick();
  assert.equal(page.element("srcMarkdown")["aria-pressed"], "true");
  await page.run('openSourceDocument(task, "docs", "plain.txt")');
  assert.equal(page.element("srcMarkdown").hidden, true);
  assert.equal(page.element("srcDocumentBody").textContent, "plain");
});

test("the Files trash button lets the user choose a source before confirmation", async () => {
  const page = sourcesPage({ list_sources: LISTING });
  page.run(OPEN + ' let confirmation; confirmByTyping = async (options) => { confirmation = options; return false; };');
  await page.settle();
  page.element("srcDelete").onclick({ stopPropagation() {} });
  assert.deepEqual(plain(page.run("menu.choices")), [{ value: "docs", label: "docs" }, { value: "faq", label: "faq" }]);
  page.run('menu.chosen("faq");');
  await page.settle();
  assert.equal(page.run("confirmation.word"), "faq");
  assert.deepEqual(page.requests.map(({ method }) => method), ["list_sources"]);
});

test("a slow document read cannot overwrite a more recent selection", async () => {
  const listing = { ...LISTING, sources: [{ ...LISTING.sources[0], file_paths: ["first.md", "next.md"] }] };
  const page = sourcesPage({ list_sources: listing });
  page.run(`
    let finishFirst;
    session.conn.request = (method, params) => method === "read_source_file"
      ? params.path === "first.md" ? new Promise(resolve => { finishFirst = resolve; }) : Promise.resolve({text: "Next"})
      : request(method, params);
  ` + OPEN);
  await page.settle();
  assert.equal(page.element("srcDocumentBody").textContent, "Loading document…");
  await page.run('openSourceDocument(task, "docs", "next.md")');
  page.run('finishFirst({text: "First"});');
  await page.settle();
  assert.equal(page.element("srcDocumentPath").textContent, "docs/next.md");
  assert.equal(page.element("srcDocumentBody").textContent, "Next");
});

test("deleting a task waits for a save and drops the Documents listing for that name", async () => {
  const page = sourcesPage();
  page.run(`task.saved = false; task.authored = true; sourcesView.node = task.node;
            let finishSave;
            workflowSaveInFlight = new Promise((resolve) => {
              finishSave = () => { task.saved = true; resolve(); };
            });
            let removed = null;
            removeTask = (node) => { removed = node; };
            saveState = () => {};
            const deletion = deleteTask(task);`);
  assert.deepEqual(page.requests, []);
  page.run("finishSave()");
  await page.run("deletion");
  assert.deepEqual(page.requests.map(({ method }) => method), ["delete_node"]);
  assert.equal(page.run("removed"), "analyst");
  assert.equal(page.run("sourcesView.node"), "");
});

test("the Index tab draws one card for each source", async () => {
  const page = sourcesPage({ list_sources: LISTING });
  page.run(`task.agent.sources = [{name: "docs", indexed: true, embedding: "${MODEL}"}, {name: "faq", indexed: false, embedding: ""}];` + OPEN_INDEX);
  await page.settle();

  assert.deepEqual(page.requests.map((sent) => [sent.method, sent.params.node]), [["list_sources", "analyst"]]);
  // The indexed source can be rebuilt or have its index removed. The other can only be built.
  assert.ok(page.element("srcBuild0") && page.element("srcUnindex0"));
  assert.ok(page.element("srcBuild1"));
  assert.equal(page.element("srcUnindex1"), null);
  assert.match(page.element("tabContent").innerHTML, /class="btn next-step"[^>]*id="srcBuild1">/);
  assert.doesNotMatch(page.element("tabContent").innerHTML, /class="btn next-step"[^>]*id="srcBuild0"/);
  // The model the task asks for is the one a rebuild starts on.
  assert.equal(page.run("sourceModel(task, sourcesView.listing.sources[0], sourcesView.listing.embedding_models)"), MODEL);
  assert.match(page.element("tabContent").innerHTML, new RegExp('id="srcEmbedding0"[^>]*title="' + MODEL + '"'));
});

test("Build index sends the search chosen beside it", async () => {
  const page = sourcesPage({ list_sources: LISTING, build_source_index: LISTING });
  page.run(OPEN_INDEX);
  await page.settle();

  page.element("srcSearch1").value = "vector";
  page.element("srcBuild1").onclick();
  await page.settle();

  assert.deepEqual(plain(page.requests[1]), {
    method: "build_source_index", params: { node: "analyst", source: "faq", embedding: MODEL }, unlogged: false,
  });
  assert.deepEqual(plain(page.run("task.agent.sources")), [entry("faq", true, MODEL)]);
});

test("a model picked beside keyword search is not sent", async () => {
  const page = sourcesPage({ list_sources: LISTING, build_source_index: LISTING });
  page.run(OPEN_INDEX);
  await page.settle();

  page.element("srcSearch1").value = "";
  page.element("srcBuild1").onclick();
  await page.settle();

  assert.equal(page.requests[1].params.embedding, "");
});

test("the model is asked for only with vector search, and a choice not built yet is kept when the tab is drawn again", async () => {
  const page = sourcesPage({ list_sources: LISTING });
  page.run(OPEN_INDEX);
  await page.settle();
  const model = () => new RegExp('id="srcModel1"( hidden)?>').exec(page.element("tabContent").innerHTML)[1];

  // faq has no index and nothing chosen, so it starts on vector search with the list's first model.
  assert.equal(model(), undefined);
  assert.equal(page.run("sourceChoice(task, sourcesView.listing.sources[1])"), MODEL);

  page.element("srcSearch1").value = "";
  page.element("srcSearch1").onchange();
  assert.equal(page.element("srcModel1").hidden, true);

  page.run("renderSourcesTab(task)");
  assert.equal(model(), " hidden");
  // The other source's choice is its own.
  assert.equal(page.run("sourceChoice(task, sourcesView.listing.sources[0])"), MODEL);
  assert.equal(page.run("sourceChoice(task, sourcesView.listing.sources[1])"), "");
});

test("a source with nothing chosen starts on keyword search when the list offers no embedding model", async () => {
  const page = sourcesPage({ list_sources: { ...LISTING, embedding_models: [] } });
  page.run(OPEN);
  await page.settle();

  assert.equal(page.run("sourceChoice(task, sourcesView.listing.sources[1])"), "");
});

const NO_KEY = { ...LISTING, embedding_models: LISTING.embedding_models.map((model) => ({ ...model, secret_present: false })) };

test("the model menu has a section for each provider and each model's cost, and the model picked is the one built with", async () => {
  const page = sourcesPage({ list_sources: LISTING, build_source_index: LISTING });
  page.run(OPEN_INDEX);
  await page.settle();

  page.element("srcSearch1").value = "vector";
  page.element("srcSearch1").onchange();
  page.element("srcEmbedding1").onclick({ stopPropagation() {} });
  const menu = page.run("menu");
  assert.deepEqual(plain(menu.choices), [
    { heading: "OpenAI" },
    { value: MODEL, label: "text-embedding-3-small", after: "$" },
    { value: LARGE, label: "text-embedding-3-large", after: "$$" },
  ]);

  menu.chosen(LARGE);
  assert.equal(page.element("srcEmbedding1").title, LARGE);
  page.element("srcBuild1").onclick();
  await page.settle();

  assert.equal(page.requests[1].params.embedding, LARGE);
});

test("vector search cannot be chosen when the project's list offers no embedding model", async () => {
  const page = sourcesPage({ list_sources: { ...LISTING, embedding_models: [] } });
  page.run(OPEN_INDEX);
  await page.settle();

  assert.match(page.element("tabContent").innerHTML, /<option value="vector" disabled/);
});

test("a model whose key is not stored cannot be built with until Manage secrets has stored it", async () => {
  const page = sourcesPage({ list_sources: [NO_KEY, LISTING] });
  page.run(OPEN_INDEX);
  await page.settle();

  // It starts on vector search, which needs the key.
  assert.match(page.element("tabContent").innerHTML, /id="srcBuild1" disabled/);
  // Keyword search needs no key.
  page.element("srcSearch1").value = "";
  page.element("srcSearch1").onchange();
  assert.equal(page.element("srcBuild1").disabled, false);
  page.element("srcSearch1").value = "vector";
  page.element("srcSearch1").onchange();
  assert.equal(page.element("srcBuild1").disabled, true);
  assert.equal(page.element("srcKey1").hidden, false);

  await page.element("srcSecrets1").onclick();
  await page.settle();

  // The dialog was opened, root was asked again, and the choice made before it is still the one shown.
  assert.equal(page.run("secretsOpened"), 1);
  assert.deepEqual(page.requests.map((sent) => sent.method), ["list_sources", "list_sources"]);
  assert.doesNotMatch(page.element("tabContent").innerHTML, /id="srcBuild1" disabled/);
  assert.match(page.element("tabContent").innerHTML, /id="srcModel1">/);
});

test("a source built with a model whose key has gone says so where it is drawn", async () => {
  const page = sourcesPage({ list_sources: NO_KEY });
  page.run(`task.agent.sources = [{name: "docs", indexed: true, embedding: "${MODEL}"}];` + OPEN_INDEX);
  await page.settle();

  assert.match(page.element("tabContent").innerHTML, /id="srcBuild0" disabled/);
  assert.match(page.element("tabContent").innerHTML, /id="srcKey0">/);
});

test("Add document folder opens the folder picker and offers its name and files for upload", async () => {
  const page = sourcesPage({ list_sources: LISTING });
  page.run(OPEN);
  await page.settle();

  assert.match(page.element("tabContent").innerHTML, /Add document folder<\/button>/);
  page.element("addSourceFolder").onclick();
  assert.equal(page.element("srcPick").clicked, true);
  page.element("srcPick").files = [file("Team Handbook/intro.md"), file("Team Handbook/logo.png")];
  page.element("srcPick").onchange();

  assert.equal(page.run("sourcesView.pending.name"), "team-handbook");
  assert.equal(page.run("sourcesView.pending.files.length"), 1);
  // A name that is not a folder name cannot be uploaded under.
  page.element("srcName").value = "Team Handbook";
  page.element("srcName").oninput();
  assert.equal(page.element("srcUpload").disabled, true);
  page.element("srcName").value = "handbook";
  page.element("srcName").oninput();
  assert.equal(page.element("srcUpload").disabled, false);

  page.element("srcUpload").onclick();
  await page.settle();
  await page.settle();
  assert.deepEqual(page.requests.slice(1).map((sent) => [sent.method, sent.params.source || ""]),
    [["add_source_file", "handbook"], ["list_sources", ""]]);
});

test("Add document files stages multiple Markdown and text files in one named source", async () => {
  const page = sourcesPage({ list_sources: LISTING });
  page.run(OPEN);
  await page.settle();

  const markup = () => page.element("tabContent").innerHTML;
  assert.match(markup(), /Add document files<\/button>/);
  assert.match(markup(), /id="srcPickFiles" accept="\.md,\.markdown,\.txt" multiple hidden/);
  page.element("addSourceFiles").onclick();
  const picker = page.element("srcPickFiles");
  assert.equal(picker.clicked, true);
  picker.files = ["intro.md", "notes.txt", ".hidden.md"].map((name) => ({
    ...file(name), webkitRelativePath: "",
  }));
  picker.onchange();
  assert.match(markup(), /2 files selected · 1 left out/);
  assert.equal(page.run("sourcesView.pending.name"), "documents");
  assert.deepEqual(page.requests.map((sent) => sent.method), ["list_sources"]);

  page.element("srcName").value = "handbook";
  page.element("srcName").oninput();
  await page.element("srcUpload").onclick();
  assert.deepEqual(page.requests.filter(({ method }) => method === "add_source_file")
    .map(({ params }) => [params.source, params.path]), [["handbook", "intro.md"], ["handbook", "notes.txt"]]);
  assert.deepEqual(plain(page.run("task.agent.sources")), [entry("handbook")]);
});

test("opening another task's tab asks for that task's sources", async () => {
  const page = sourcesPage({ list_sources: LISTING });
  page.run(OPEN);
  await page.settle();
  page.run(`task = {node: "reviewer", saved: true, agent: {sources: []}}; renderSourcesTab(task);`);
  await page.settle();

  assert.deepEqual(page.requests.map((sent) => sent.params.node), ["analyst", "reviewer"]);
});

// -- a source the task needs whose files are not here ------------------------------

test("a source the task lists that has no files is shown with a way to upload them into it", async () => {
  const empty = { ...LISTING, sources: [LISTING.sources[0], { name: "manuals", files: 0, bytes: 0, index: null, build: null }] };
  const page = sourcesPage({ list_sources: [empty, LISTING] });
  page.run(`task.agent.sources = [{name: "handbook", indexed: true, embedding: "${MODEL}"},
                                  {name: "manuals", indexed: false, embedding: ""},
                                  {name: "docs", indexed: true, embedding: "${MODEL}"}];` + OPEN);
  await page.settle();

  // One card each for the source with no folder and the one whose folder is empty. The one with files is drawn as it is.
  assert.ok(page.element("srcNeed0") && page.element("srcNeed1"));
  assert.equal(page.element("srcNeed2"), null);
  page.element("sourceTab-index").onclick();
  assert.ok(page.element("srcBuild0"));
  assert.equal(page.element("srcBuild1"), null);
  page.element("sourceTab-files").onclick();

  // The upload goes into the source that was asked for, whatever the picked folder is called.
  page.element("srcNeed0").onclick();
  assert.equal(page.element("srcPick").clicked, true);
  page.element("srcPick").files = [file("Old Name/intro.md")];
  page.element("srcPick").onchange();
  assert.equal(page.run("sourcesView.pending.name"), "handbook");
  assert.match(page.element("tabContent").innerHTML, /id="srcName"[^>]* disabled/);

  page.element("srcUpload").onclick();
  await page.settle();
  await page.settle();
  assert.deepEqual(page.requests.slice(1).map((sent) => [sent.method, sent.params.source || ""]),
    [["add_source_file", "handbook"], ["list_sources", ""]]);
  // Its entry is as the workflow had it: still indexed, with its model.
  assert.deepEqual(plain(page.run("task.agent.sources[0]")), entry("handbook", true, MODEL));
  // A new selection can choose its own source name.
  assert.equal(page.run("sourcesView.pickFor"), "");
});

test("a source the task needs can be taken off the task, and an empty folder of that name goes with it", async () => {
  const empty = { ...LISTING, sources: [{ name: "manuals", files: 0, bytes: 0, index: null, build: null }] };
  const page = sourcesPage({ list_sources: [empty], delete_source: LISTING });
  page.run(`task.agent.sources = [{name: "gone", indexed: true, embedding: ""}, {name: "manuals", indexed: false, embedding: ""}];` + OPEN);
  await page.settle();

  // No folder on disk: root is not asked to delete anything.
  page.element("srcForget0").onclick();
  await page.settle();
  assert.deepEqual(plain(page.run("task.agent.sources")), [entry("manuals")]);
  assert.deepEqual(page.requests.map((sent) => sent.method), ["list_sources", "list_sources"]);

  // An empty folder on disk is deleted too.
  page.element("srcForget0").onclick();
  await page.settle();
  assert.deepEqual(plain(page.run("task.agent.sources")), []);
  assert.deepEqual(page.requests.slice(2).map((sent) => [sent.method, sent.params.source]), [["delete_source", "manuals"]]);
});

// -- a build runs on root after its request is answered ---------------------------

const building = (state) => ({
  ...LISTING,
  sources: [LISTING.sources[0], { ...LISTING.sources[1], ...state }],
});
const BUILDING = building({ build: { state: "building" } });
const BUILT = building({ index: { chunks: 2, embedding: "", stale: false }, build: null });

test("a build is recorded on the task as soon as root has started it, and the tab asks again until it ends", async () => {
  const page = sourcesPage({ list_sources: [LISTING, BUILDING, BUILT], build_source_index: BUILDING });
  page.run(OPEN_INDEX);
  await page.settle();

  page.element("srcBuild1").onclick();
  await page.settle();

  // Started, not finished: the task has the index and the source is left alone.
  assert.deepEqual(plain(page.run("task.agent.sources")), [entry("faq", true)]);
  assert.equal(page.run("sourceBuilding(sourcesView.listing.sources[1])"), true);
  assert.equal(page.run("buildingIndex(task)"), true);
  assert.match(page.element("tabContent").innerHTML, /class="source-status building"/);
  assert.match(page.element("tabContent").innerHTML, /id="srcBuild1" disabled/);
  // The other source can still be worked on.
  assert.doesNotMatch(page.element("tabContent").innerHTML, /id="srcBuild0" disabled/);
  assert.equal(page.waiting(), 1);

  await page.tick();
  assert.equal(page.run("sourceBuilding(sourcesView.listing.sources[1])"), true);
  assert.equal(page.waiting(), 1);
  const checked = page.checks.length;

  await page.tick();
  assert.equal(page.run("sourceBuilding(sourcesView.listing.sources[1])"), false);
  assert.equal(page.run("buildingIndex(task)"), false);
  assert.doesNotMatch(page.element("tabContent").innerHTML, /class="source-status building"/);
  assert.doesNotMatch(page.element("tabContent").innerHTML, /class="btn next-step"[^>]*id="srcBuild1"/);
  assert.equal(page.waiting(), 0);
  // The workflow is checked again when the build ends, since it may have been waiting for it.
  assert.equal(page.checks.length, checked + 1);
  // What it asked while waiting is kept out of the log.
  assert.deepEqual(page.requests.slice(2).map((sent) => [sent.method, sent.unlogged]),
    [["list_sources", true], ["list_sources", true]]);
});

test("the tab is not drawn again while a build goes on unchanged, so what is being typed is kept", async () => {
  const page = sourcesPage({ list_sources: [BUILDING] });
  page.run(OPEN);
  await page.settle();
  const drawn = page.run("draws");

  await page.tick();
  await page.tick();

  assert.equal(page.run("draws"), drawn);
  assert.equal(page.waiting(), 1);
});

test("a build that ends while another tab is open draws the sidebar and the task's tabs again, to stop the mark blinking", async () => {
  const page = sourcesPage({ list_sources: [BUILDING, BUILT] });
  page.run(OPEN);
  await page.settle();
  page.run(`view.tab = "agent";`);
  const [drawn, sidebar] = [page.run("draws"), page.run("sidebarDraws")];

  await page.tick();

  assert.equal(page.run("buildingIndex(task)"), false);
  assert.equal(page.run("draws"), drawn + 1);
  assert.ok(page.run("sidebarDraws") > sidebar);
});

test("another task's sources are not taken to be building", async () => {
  const page = sourcesPage({ list_sources: [BUILDING] });
  page.run(OPEN);
  await page.settle();

  assert.equal(page.run(`buildingIndex({node: "reviewer"})`), false);
});

test("a build that failed is said as a server error with its code, beside the index that is still there", async () => {
  const failed = building({ build: { state: "failed", error: "HTTP 500 from the provider", code: "test.provider_failed" } });
  const page = sourcesPage({ list_sources: [failed] });
  page.run(OPEN_INDEX);
  await page.settle();

  const said = page.run(`errorText(ProtocolError.fromReply({error: "HTTP 500 from the provider", code: "test.provider_failed"}, ""))`);
  assert.ok(page.element("tabContent").innerHTML.includes(said));
  assert.equal(page.waiting(), 0);
  // It can be built again.
  assert.doesNotMatch(page.element("tabContent").innerHTML, /id="srcBuild1" disabled/);
});

test("leaving for another task's sources stops asking about the first task's build", async () => {
  const page = sourcesPage({ list_sources: [BUILDING, LISTING] });
  page.run(OPEN);
  await page.settle();
  assert.equal(page.waiting(), 1);

  page.run(`task = {node: "reviewer", saved: true, agent: {sources: []}}; renderSourcesTab(task);`);
  await page.settle();

  assert.equal(page.waiting(), 0);
});
