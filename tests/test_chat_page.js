"use strict";

// The chat server's chat page: how it shows the workflow's text on a store's site.

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const SOURCE = path.join(__dirname, "../chat_serv/shared/semagentic-chat.js");
const { renderMarkdown, safeLink, later, imagePath, activityUpdates } = require(SOURCE);

test("activity skips quick replies, holds each label and clears pending changes on reply", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const changes = [];
  const show = activityUpdates((label) => changes.push(label));
  show("Working");
  t.mock.timers.tick(499);
  show("");
  t.mock.timers.tick(1500);
  assert.deepEqual(changes, []);

  show("Working");
  t.mock.timers.tick(400);
  show("Thinking");
  t.mock.timers.tick(100);
  assert.deepEqual(changes, ["Thinking"]);
  show("Working");
  show("Using mapbox");
  t.mock.timers.tick(1499);
  assert.deepEqual(changes, ["Thinking"]);
  t.mock.timers.tick(1);
  assert.deepEqual(changes, ["Thinking", "Using mapbox"]);

  show("Working");
  show("Using mapbox");
  t.mock.timers.tick(1500);
  assert.deepEqual(changes, ["Thinking", "Using mapbox"]);
  show("Working");
  show("Thinking");
  show("");
  assert.deepEqual(changes, ["Thinking", "Using mapbox", "Working", ""]);
  t.mock.timers.tick(2000);
  assert.equal(changes.length, 4);
});

/** A document that records the elements made with it, and has no way to parse HTML. */
function fakeDocument() {
  return {
    createElement(tag) {
      return {
        tag, children: [], attributes: {}, textContent: "",
        appendChild(child) { this.children.push(child); return child; },
        setAttribute(name, value) { this.attributes[name] = value; },
      };
    },
    createTextNode(text) { return { text }; },
  };
}

function elements(nodes, tag) {
  return nodes.flatMap((node) => node.tag === tag ? [node] : elements(node.children || [], tag));
}

function textOf(node) {
  return node.text ?? (node.children.length ? node.children.map(textOf).join("") : node.textContent);
}

const render = (text) => renderMarkdown(fakeDocument(), text);

test("HTML supplied by the workflow stays literal even beside Markdown", () => {
  const html = '<img src=x onerror="alert(1)"> and <script>alert(2)</script>';
  const nodes = render(html + " **ok**");
  assert.equal(nodes.map(textOf).join(""), html + " ok");
  assert.equal(elements(nodes, "img").length, 0);
  assert.equal(elements(nodes, "script").length, 0);
  assert.deepEqual(elements(nodes, "strong").map(textOf), ["ok"]);
});

function assertExternalLink(nodes, label, url) {
  const links = elements(nodes, "a");
  assert.equal(links.length, 1);
  const { attributes } = links[0];
  assert.equal(textOf(links[0]), label);
  assert.equal(attributes.href, url);
  assert.equal(attributes.target, "_blank");
  const rel = attributes.rel.split(/\s+/);
  for (const policy of ["noopener", "noreferrer", "nofollow"]) assert.ok(rel.includes(policy), policy);
}

test("only HTTP and HTTPS links are clickable and they open apart from the store's page", () => {
  for (const scheme of ["http", "https"]) {
    const url = scheme + "://shop.example/orders/7";
    assertExternalLink(render("[track it](" + url + ")"), "track it", url);
  }
  for (const url of ["javascript:alert(1)", "data:text/html,hi", "not a url"]) {
    assert.equal(safeLink(url), null);
    const nodes = render("[click](" + url + ")");
    assert.equal(elements(nodes, "a").length, 0);
    assert.ok(nodes.map(textOf).join("").includes("click"));
  }
});

test("a bare web address is linked without the punctuation after it", () => {
  const url = "https://shop.example/help";
  const nodes = render("See " + url + ".");
  assertExternalLink(nodes, url, url);
  assert.equal(nodes.map(textOf).join(""), "See " + url + ".");
});

test("list items retain their order and code blocks keep HTML literal", () => {
  const nodes = render("Your order:\n- **2** mugs\n- 1 `tea`\n\n1. Pay\n2. Wait\n\n```\n<b>raw</b>\n```\n_soon_");
  assert.deepEqual(elements(elements(nodes, "ul"), "li").map(textOf), ["2 mugs", "1 tea"]);
  assert.deepEqual(elements(elements(nodes, "ol"), "li").map(textOf), ["Pay", "Wait"]);
  assert.deepEqual(elements(nodes, "code").map(textOf), ["tea", "<b>raw</b>"]);
  assert.equal(elements(nodes, "b").length, 0);
  assert.deepEqual(elements(nodes, "em").map(textOf), ["soon"]);
});

test("underscores inside an identifier survive Markdown rendering", () => {
  const nodes = render("set order_status_code");
  assert.equal(nodes.map(textOf).join(""), "set order_status_code");
  assert.equal(elements(nodes, "em").length, 0);
});

test("message ids are compared as digits, past what a number holds exactly", () => {
  assert.equal(later("10", "9"), true);
  assert.equal(later("9", "10"), false);
  assert.equal(later("9007199254740993", "9007199254740992"), true);
  assert.equal(later("1", null), true);
});

test("an image reply is loaded from the chat server by its message id, and by nothing else", () => {
  assert.equal(imagePath("/chat/api", "47"), "/chat/api/visitor/images/47");
  for (const id of ["../47", "47?x=1", "", "https://evil.example/x.png", 47.5]) {
    assert.equal(imagePath("/chat/api", id), null, String(id));
  }
});

test("the page never parses text as HTML or runs text as code", () => {
  const source = fs.readFileSync(SOURCE, "utf8");

  for (const sink of ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"]) {
    assert.equal(source.includes(sink), false, sink);
  }
});
