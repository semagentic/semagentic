/* Run with node --test tests/test_mcp_apps_ui.js. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

class Node {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this.style = {};
    this.isConnected = true;
    this.textContent = "";
    if (tag === "iframe") {
      this.messages = [];
      this.contentWindow = { postMessage: (message) => this.messages.push(message) };
    }
  }
  append(...nodes) {
    for (const node of nodes) node.parent = this;
    this.children.push(...nodes);
  }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  remove() {
    this.isConnected = false;
    this.parent.children = this.parent.children.filter((node) => node !== this);
  }
  click() { return this.listeners.click(); }
}

function host() {
  const listeners = new Set();
  const timers = new Map();
  let timerId = 0;
  const context = vm.createContext({
    document: { createElement: (tag) => new Node(tag) },
    addEventListener: (_, listener) => listeners.add(listener),
    removeEventListener: (_, listener) => listeners.delete(listener),
    setTimeout: (callback) => { timers.set(++timerId, callback); return timerId; },
    clearTimeout: (id) => timers.delete(id),
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../semagentic/web/messages.js"), "utf8"), context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../chat_serv/static/mcp-apps.js"), "utf8"), context);
  return {
    ...context.mcpApps, listeners, timers,
    message(frame, method, params = {}, id = 1, source = frame.contentWindow, origin = "null") {
      for (const listener of [...listeners]) listener({
        source, origin, data: { jsonrpc: "2.0", id, method, params },
      });
      return frame.messages.at(-1);
    },
  };
}

const URI = "ui://mapbox/map-app/index.html";
const REF = "mapbox://temp/route";
function data() {
  return {
    uri: URI, tool: "mcp__maps__render_map_tool", hash: "approved", context: "server-approval",
    result: { structuredContent: { markers: [{ coordinates: [1, 2] }] } },
    resources: { [REF]: { contents: [{ uri: REF, mimeType: "application/json", text: "{}" }] } },
  };
}
async function opened(h = host(), app = data()) {
  const node = h.panel(app, async () => ({ html: "<html><script>mapApp()</script></html>" }));
  const button = node.children[0];
  await button.click();
  return { h, node, button, status: node.children[1], frame: node.children[2], app };
}
function initialize(h, frame) {
  h.message(frame, "ui/initialize", { protocolVersion: "2026-01-26" });
  h.message(frame, "ui/notifications/initialized", {}, undefined);
}

test("map toggle keeps the viewer button styling in both states", async () => {
  const h = host();
  const node = h.panel(data(), async () => ({ html: "<html>map</html>" }));
  const button = node.children[0];
  assert.equal(button.className, "btn");
  assert.equal(button.textContent, "Open interactive map");
  await button.click();
  assert.equal(button.className, "btn");
  assert.equal(button.textContent, "Close interactive map");
  await button.click();
  assert.equal(button.className, "btn");
  assert.equal(button.textContent, "Open interactive map");
  assert.equal(node.children.length, 2);
});

test("maps mount only on demand, in an opaque sandbox with a fixed CSP", async () => {
  const h = host();
  let loads = 0;
  const node = h.panel(data(), async () => { loads++; return { html: "<html>map</html>" }; });
  assert.equal(loads, 0);
  assert.equal(node.children.length, 2);
  await node.children[0].click();
  const frame = node.children[2];
  assert.equal(loads, 1);
  assert.equal(frame.attributes.sandbox, "allow-scripts");
  assert.equal(frame.attributes.referrerpolicy, "no-referrer");
  assert.match(frame.srcdoc, /default-src 'none'/);
  assert.match(frame.srcdoc, /connect-src https:\/\/api.mapbox.com https:\/\/events.mapbox.com/);
  assert.match(frame.srcdoc, /worker-src blob:/);
  assert.doesNotMatch(frame.srcdoc, /allow-same-origin/);
  assert.equal(node.children.some((child) => child.tag === "script"), false);
});

test("one document is reused across map instances, but each has its own frame", async () => {
  const h = host();
  let loads = 0;
  const load = async () => { loads++; return { html: "<html>map</html>" }; };
  const one = h.panel(data(), load);
  const two = h.panel(data(), load);
  await Promise.all([one.children[0].click(), two.children[0].click()]);
  assert.equal(loads, 1);
  assert.notEqual(one.children[2], two.children[2]);
  h.clear();
  assert.equal(h.listeners.size, 0);
  assert.equal(h.timers.size, 0);
  assert.equal(one.children.length, 2);
});

test("initialization delivers structured results without model text conversion", async () => {
  const { h, frame, app, status } = await opened();
  const reply = h.message(frame, "ui/initialize", { protocolVersion: "2026-01-26" });
  assert.equal(reply.result.protocolVersion, "2026-01-26");
  assert.equal(status.textContent, "");
  const event = h.message(frame, "ui/notifications/initialized");
  assert.equal(event.method, "ui/notifications/tool-result");
  assert.equal(event.params, app.result);
});

test("only captured resources are readable; no tool calls are forwarded", async () => {
  const { h, frame, app } = await opened();
  initialize(h, frame);
  assert.equal(h.message(frame, "resources/read", { uri: REF }).result, app.resources[REF]);
  assert.match(h.message(frame, "resources/read", { uri: "mapbox://temp/other" }).error.message, /not in the saved map/);
  assert.equal(h.message(frame, "tools/call", { name: "Bash" }).error.code, -32601);
  assert.equal(h.message(frame, "ui/open-link", { url: "https://example.org" }).error.code, -32601);
});

function routePayload(exclude) {
  return {
    summary: "Route",
    selfFetch: [{
      tool: "directions",
      params: {
        coordinates: [
          { longitude: -122.4058, latitude: 37.8024 },
          { longitude: -122.099968, latitude: 37.391136 },
        ],
        routing_profile: "mapbox/driving-traffic",
        alternatives: false,
        exclude,
      },
    }],
  };
}

test("directions results omit empty exclusions without modifying the saved result", async () => {
  const app = data();
  const payload = routePayload("");
  app.result = {
    content: [{ type: "text", text: "Route ready" }],
    structuredContent: { rendered: true, mapboxRender: payload },
  };
  const { h, frame } = await opened(host(), app);
  initialize(h, frame);
  const delivered = frame.messages.at(-1).params;
  const params = delivered.structuredContent.mapboxRender.selfFetch[0].params;
  assert.equal(Object.hasOwn(params, "exclude"), false);
  assert.deepEqual(params.coordinates, payload.selfFetch[0].params.coordinates);
  assert.equal(params.routing_profile, "mapbox/driving-traffic");
  assert.equal(payload.selfFetch[0].params.exclude, "");
  assert.deepEqual(delivered.content, app.result.content);
});

test("saved JSON route resources normalize empty exclusions on replay", async () => {
  const app = data();
  const original = JSON.stringify(routePayload(""));
  app.resources[REF].contents[0].text = original;
  const { h, frame } = await opened(host(), app);
  initialize(h, frame);
  const reply = h.message(frame, "resources/read", { uri: REF });
  const payload = JSON.parse(reply.result.contents[0].text);
  assert.equal(Object.hasOwn(payload.selfFetch[0].params, "exclude"), false);
  assert.equal(app.resources[REF].contents[0].text, original);
});

test("metadata payloads normalize empty exclusions without changing other metadata", async () => {
  const app = data();
  app.result = { _meta: { ui: { payload: routePayload(""), other: "kept" }, other: "kept" } };
  const { h, frame } = await opened(host(), app);
  initialize(h, frame);
  const delivered = frame.messages.at(-1).params;
  assert.equal(Object.hasOwn(delivered._meta.ui.payload.selfFetch[0].params, "exclude"), false);
  assert.equal(delivered._meta.ui.other, "kept");
  assert.equal(delivered._meta.other, "kept");
  assert.equal(app.result._meta.ui.payload.selfFetch[0].params.exclude, "");
});

test("malformed saved JSON resources return an explicit bridge error", async () => {
  const app = data();
  app.resources[REF].contents[0].text = "{broken";
  const { h, frame } = await opened(host(), app);
  initialize(h, frame);
  assert.match(h.message(frame, "resources/read", { uri: REF }).error.message, /invalid JSON/);
});

test("real exclusions, invalid nonempty values and other tools are not rewritten", async () => {
  for (const exclude of ["toll,motorway", "point(-122.4 37.8)", "invalid/value", null, 0]) {
    const app = data();
    app.result = { structuredContent: { mapboxRender: routePayload(exclude) } };
    const { h, frame } = await opened(host(), app);
    initialize(h, frame);
    assert.equal(frame.messages.at(-1).params.structuredContent.mapboxRender.selfFetch[0].params.exclude, exclude);
  }
  const app = data();
  const payload = routePayload("");
  payload.selfFetch[0].tool = "isochrone";
  app.result = { structuredContent: { mapboxRender: payload } };
  const { h, frame } = await opened(host(), app);
  initialize(h, frame);
  assert.equal(frame.messages.at(-1).params.structuredContent.mapboxRender.selfFetch[0].params.exclude, "");
});

test("forged frame sources, origins and pre-initialization reads are rejected", async () => {
  const { h, frame } = await opened();
  h.message(frame, "ui/initialize", { protocolVersion: "2026-01-26" }, 1, {});
  h.message(frame, "ui/initialize", { protocolVersion: "2026-01-26" }, 1, frame.contentWindow, "https://evil.example");
  assert.equal(frame.messages.length, 0);
  assert.match(h.message(frame, "resources/read", { uri: REF }).error.message, /Initialize/);
  assert.match(h.message(frame, "ui/initialize", { protocolVersion: "other" }).error.message, /Unsupported/);
});

test("resize messages are finite and clamped; closing removes listeners and timers", async () => {
  const { h, frame, button, node } = await opened();
  initialize(h, frame);
  h.message(frame, "ui/notifications/size-changed", { height: 100000 });
  assert.equal(frame.style.height, "900px");
  h.message(frame, "ui/notifications/size-changed", { height: 0 });
  assert.equal(frame.style.height, "240px");
  h.message(frame, "ui/notifications/size-changed", { height: "100%" });
  assert.equal(frame.style.height, "240px");
  await button.click();
  assert.equal(h.listeners.size, 0);
  assert.equal(h.timers.size, 0);
  assert.equal(node.children.length, 2);
});

test("app failures are visible and failed document fetches can be retried", async () => {
  const h = host();
  const failure = h.panel({ error: "map expired" }, async () => assert.fail("must not fetch"));
  assert.equal(failure.children[0].disabled, true);
  assert.equal(failure.children[1].textContent, "map expired");
  let calls = 0;
  const node = h.panel(data(), async () => {
    if (++calls === 1) throw new Error("not connected");
    return { html: "<html>map</html>" };
  });
  await node.children[0].click();
  assert.match(node.children[1].textContent, /not connected/i);
  await node.children[0].click();
  assert.equal(calls, 2);
  assert.equal(node.children[2].tag, "iframe");
});

test("leaving the conversation cancels a pending mount and invalidates its cache", async () => {
  const h = host();
  let resolve;
  const node = h.panel(data(), () => new Promise((done) => { resolve = done; }));
  const pending = node.children[0].click();
  h.clear();
  resolve({ html: "<html>map</html>" });
  await pending;
  assert.equal(node.children.length, 2);
  assert.equal(h.listeners.size, 0);
  let loads = 0;
  const next = h.panel(data(), async () => { loads++; return { html: "<html>map</html>" }; });
  await next.children[0].click();
  assert.equal(loads, 1);
});

test("the conversation renderer keeps maps visible outside tool details and binds resource requests", async () => {
  const source = fs.readFileSync(path.join(__dirname, "../semagentic/web/app.js"), "utf8");
  const method = source.slice(source.indexOf("  _toolResult(ev) {"), source.indexOf("\n  _done(ev) {"));
  const requests = [];
  const drawn = [];
  let load;
  const context = vm.createContext({
    document: { createElement: (tag) => new Node(tag) },
    view: { panel: "run", jobId: "one" },
    session: {
      node: "test-node",
      conn: { request: async (method, params) => { requests.push({ method, params }); return { html: "map" }; } },
    },
    mcpApps: { panel: (_, callback) => { load = callback; return new Node("panel"); } },
    resultText: () => "Map ready",
    say: (_, kind, label) => { const node = new Node("msg"); node.kind = kind; node.label = label; drawn.push(node); return node; },
    messageBody: (node) => node,
    append: (node) => drawn.push(node),
  });
  vm.runInContext(`this.Turn = class { ${method} };`, context);
  const turn = new context.Turn();
  turn.openTools = new Map();
  turn.nodeName = "planner";
  turn._toolResult({ id: "call", name: data().tool, app: data() });
  const map = drawn.at(-1);
  assert.match(map.kind, /spoken app-view/);
  assert.equal(map.label, "planner");
  await load();
  assert.equal(requests[0].method, "get_mcp_app");
  assert.deepEqual({ ...requests[0].params }, { job_id: "one", call_id: "call", node: "planner" });
  context.view.panel = "task";
  turn.nodeName = "";
  turn._toolResult({ id: "test-call", name: data().tool, app: data() });
  await load();
  assert.deepEqual({ ...requests[1].params }, { job_id: "", call_id: "test-call", node: "test-node" });
});
