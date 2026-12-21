/* Run with node --test tests/test_messages_ui.js. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function messages() {
  const context = vm.createContext({
    // The editor's tasks, by node id: what a message names a task by.
    taskByNode: (node) => ({ "task-3": { name: "Task 3" }, publisher: { name: "Publisher" } })[node] || null,
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../semagentic/web/messages.js"), "utf8"), context);
  return (code) => vm.runInContext(code, context);
}

test("every kind of problem the workflow check reports has a message of its own", () => {
  const run = messages();
  const source = fs.readFileSync(path.join(__dirname, "../semagentic/graph/spec.py"), "utf8");
  const calls = [...source.matchAll(/\bProblem\s*\(\s*(?:code\s*=\s*)?(?:["']([\w.]+)["'])?/g)];
  assert.ok(calls.length, "expected workflow problems in spec.py");
  const codes = calls.map((call) => {
    assert.ok(call[1], "unrecognized problem code at " + source.slice(call.index, call.index + 80));
    return call[1];
  });

  const known = JSON.parse(run("JSON.stringify(Object.keys(PROBLEM_MESSAGES))"));
  assert.deepEqual(codes.filter((code) => !known.includes(code)), []);
  // Each can be said whatever values it is given, without throwing.
  for (const code of known) {
    const said = run(`friendlyProblem({ code: ${JSON.stringify(code)}, text: "t",
      params: new Proxy({}, { get: () => "task-3" }) })`);
    assert.ok(said.length > 0, code);
  }
});

test("a problem names each task by the name the editor shows, and keeps root's sentence for its tooltip", () => {
  const run = messages();
  const problem = { code: "files_not_published", params: { task: "task-3", source: "publisher" },
    text: "task 'task-3' uses the files of 'publisher', but 'publisher' publishes nothing" };
  const said = run(`friendlyProblem(${JSON.stringify(problem)})`);

  assert.ok(said.includes("Task 3") && said.includes("Publisher"));
  assert.ok(!said.includes("task-3"));
  assert.equal(run(`problemSource(${JSON.stringify(problem)})`), problem.text);
});

test("a problem with no message of its own is said as a server error with its code, and a plain error retains its detail", () => {
  const run = messages();
  const untranslated = run(`friendlyProblem({ code: "brand_new", params: {}, text: "something broke" })`);

  assert.equal(untranslated, run(`serverErrorText("something broke", "brand_new")`));
  assert.ok(untranslated.includes("something broke") && untranslated.includes("brand_new"));
  assert.match(run(`friendlyProblem("cannot save: disk full")`), /disk full/i);
  assert.equal(run(`problemSource("cannot save")`), "");
});

test("a server error is said by its message when the page has one, otherwise as the server's sentence with its code", () => {
  const run = messages();
  run(`ERROR_MESSAGES["test.known"] = () => "Known.";`);
  const server = (code) => `errorText({ fromServer: true, message: "raw text", code: ${JSON.stringify(code)} })`;

  assert.equal(run(server("test.known")), "Known.");
  assert.ok(run(server("test.unknown")).includes("raw text"));
  assert.ok(run(server("test.unknown")).includes("test.unknown"));
  assert.notEqual(run(server("test.unknown")), run(`errorText(new Error("raw text"))`),
    "an error the page raised itself is not marked as the server's");
});

test("a reply's problems are taken with their codes when root sent them", () => {
  const run = messages();
  const details = [{ code: "prompt_missing", params: { task: "task-3" }, text: "x" }];

  assert.deepEqual(JSON.parse(run(`JSON.stringify(replyProblems(${JSON.stringify(details)}, ["x"]))`)), details);
  assert.deepEqual(JSON.parse(run(`JSON.stringify(replyProblems(undefined, ["x"]))`)), ["x"]);
});

test("every error the page shows is said through errorText, and a server reply's only through fromReply", () => {
  const web = path.join(__dirname, "../semagentic/web");
  const shownRaw = [];
  const builtByHand = [];
  for (const file of fs.readdirSync(web).filter((name) => name.endsWith(".js") && name !== "messages.js")) {
    let inFromReply = false;
    fs.readFileSync(path.join(web, file), "utf8").split("\n").forEach((line, i) => {
      const where = `${file}:${i + 1}`;
      // `fromReply` is the one place a reply becomes an error.
      if (/static fromReply\(/.test(line)) inFromReply = true;
      else if (inFromReply && /^  }$/.test(line)) inFromReply = false;
      if (inFromReply) return;
      // A log line may keep the raw message, and so may a connection error the
      // page builds from the browser's own, which is not shown until `errorText` says it.
      if (/\b(e|err|error)\.message\b/.test(line) && !/console\.|new ProtocolError\(/.test(line)) shownRaw.push(where);
      if (/new ProtocolError\(\s*msg\b/.test(line)) builtByHand.push(where);
    });
  }

  assert.deepEqual(shownRaw, []);
  assert.deepEqual(builtByHand, []);
});
