/* Run with node --test tests/test_markdown_media.js. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

// Just enough of the DOM for the renderer, which only creates and appends.
class FakeNode {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.text = "";
  }
  append(...nodes) { this.children.push(...nodes); }
  setAttribute(name, value) { this.attributes[name] = value; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map((c) => c.textContent).join(""); }
}

function renderer() {
  const context = vm.createContext({
    document: {
      createDocumentFragment: () => new FakeNode("#fragment"),
      createElement: (tag) => new FakeNode(tag),
      createTextNode: (text) => { const node = new FakeNode("#text"); node.text = String(text); return node; },
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../semagentic/web/markdown.js"), "utf8"), context);
  return context.renderMarkdown;
}

function find(node, tag) {
  if (node.tag === tag) return [node];
  return node.children.flatMap((child) => find(child, tag));
}

const ID = "a".repeat(64);

test("a listed stored image is drawn where the text places it", () => {
  const asked = [];
  const out = renderer()(`Here:\n\n![the route](media:${ID})`, {
    image: (id, alt) => { asked.push([id, alt]); return new FakeNode("img"); },
  });

  assert.deepEqual(asked, [[ID, "the route"]]);
  assert.equal(find(out, "img").length, 1);
});

test("an image the caller does not answer for stays as text", () => {
  const out = renderer()(`![map](media:${ID})`, { image: () => null });

  assert.equal(find(out, "img").length, 0);
  assert.match(out.textContent, /map \(media:a+\)/);
});

test("a remote image is never drawn, even with a resolver", () => {
  let asked = false;
  const out = renderer()("![x](https://evil.example/pixel.png)", { image: () => { asked = true; return new FakeNode("img"); } });

  assert.equal(asked, false);
  assert.equal(find(out, "img").length, 0);
});

test("without options no image is drawn", () => {
  const out = renderer()(`![map](media:${ID})`);

  assert.equal(find(out, "img").length, 0);
});

// -- indented code ---------------------------------------------------------

test("lines indented four spaces keep the spacing that lines up their columns", () => {
  const out = renderer()("The table:\n\n    name      shares\n    ----------------\n    angel        200\n\nAfter.");

  const [pre] = find(out, "pre");
  assert.equal(pre.textContent, "name      shares\n----------------\nangel        200");
  assert.deepEqual(find(out, "p").map((p) => p.textContent), ["The table:", "After."]);
  assert.equal(find(out, "hr").length, 0);
});

test("a blank line between indented lines stays in the block", () => {
  const out = renderer()("    one\n\n    two\n\n");

  assert.deepEqual(find(out, "pre").map((pre) => pre.textContent), ["one\n\ntwo"]);
});

test("an indented line that continues a paragraph or a list item is not code", () => {
  const paragraph = renderer()("First line\n    second line");
  const item = renderer()("- item\n\n    more of the item\n");

  assert.equal(find(paragraph, "pre").length, 0);
  assert.equal(find(item, "pre").length, 0);
  assert.match(item.textContent, /more of the item/);
});
