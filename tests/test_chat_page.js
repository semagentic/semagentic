"use strict";

// The chat server's chat page: how it shows the workflow's text on a store's site.

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");

const SOURCE = path.join(__dirname, "../chat_serv/static/semagentic-chat.js");
const { renderMarkdown, safeLink, later, imagePath } = require(SOURCE);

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

/** The elements as compact markup, for comparing. Text is shown as it would be read, not escaped. */
function markup(nodes) {
  return nodes.map((node) => {
    if ("text" in node) return node.text;
    const attributes = Object.entries(node.attributes).map(([name, value]) => ` ${name}="${value}"`).join("");
    const inside = node.children.length ? markup(node.children) : node.textContent;
    return `<${node.tag}${attributes}>${inside}</${node.tag}>`;
  }).join("");
}

function tags(nodes) {
  return nodes.flatMap((node) => ("text" in node ? [] : [node.tag, ...tags(node.children)]));
}

const render = (text) => renderMarkdown(fakeDocument(), text);

test("HTML the workflow writes is shown as text and makes no element", () => {
  const nodes = render('<img src=x onerror="alert(1)"> and <script>alert(2)</script> **ok**');

  assert.deepEqual(tags(nodes), ["p", "strong"]);
  assert.equal(markup(nodes), '<p><img src=x onerror="alert(1)"> and <script>alert(2)</script> <strong>ok</strong></p>');
});

test("only http and https links are made clickable, and they open apart from the store's page", () => {
  assert.equal(markup(render("[track it](https://shop.example/orders/7)")),
    '<p><a href="https://shop.example/orders/7" target="_blank" rel="noopener noreferrer nofollow">track it</a></p>');
  assert.equal(markup(render("[click](javascript:alert(1))")), "<p>[click](javascript:alert(1))</p>");
  assert.equal(safeLink("data:text/html,hi"), null);
  assert.equal(safeLink("not a url"), null);
});

test("a bare web address is linked without the punctuation after it", () => {
  assert.equal(markup(render("See https://shop.example/help.")),
    '<p>See <a href="https://shop.example/help" target="_blank" rel="noopener noreferrer nofollow">' +
    "https://shop.example/help</a>.</p>");
});

test("paragraphs, lists, code and emphasis are built as elements", () => {
  const nodes = render("Your order:\n- **2** mugs\n- 1 `tea`\n\n1. Pay\n2. Wait\n\n```\n<b>raw</b>\n```\n_soon_");

  assert.equal(markup(nodes),
    "<p>Your order:</p>" +
    "<ul><li><strong>2</strong> mugs</li><li>1 <code>tea</code></li></ul>" +
    "<ol><li>Pay</li><li>Wait</li></ol>" +
    "<pre><code><b>raw</b></code></pre>" +
    "<p><em>soon</em></p>");
});

test("lines of one paragraph keep their breaks, and a heading is shown in bold", () => {
  assert.equal(markup(render("## Hours\nMon to Fri\nNine to five")),
    "<p><strong>Hours</strong></p><p>Mon to Fri<br></br>Nine to five</p>");
});

test("underscores inside a word are not emphasis", () => {
  assert.equal(markup(render("set order_status_code")), "<p>set order_status_code</p>");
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
