/* Markdown, as much of it as a model actually answers in.
 *
 * A renderer rather than a parser-plus-serializer: it returns DOM nodes and
 * never HTML text. That is the security property this file exists to have —
 * model output is untrusted, and the one way to be sure a page cannot be
 * injected by what an agent read on a web page is to never build markup from
 * a string. Every piece of author text arrives through `textContent`, and the
 * only attribute set from the document is a link's href, which is checked
 * against a scheme allowlist first.
 *
 * The subset is what answers are written in: headings, emphasis, code spans,
 * fences and indented code, lists, blockquotes, tables, links, rules. Anything
 * unrecognised stays as the literal text it was, which is the right failure
 * for a format nobody declared — an answer is readable prose before it is
 * markdown.
 *
 * `renderMarkdown(text)` returns a DocumentFragment.
 *
 * Images are not fetched from anywhere the text names. A remote image would be
 * a request the model chose, to a host the model chose. The one image this
 * draws is `![alt](media:<id>)`, and only when the caller passes
 * `options.image(id, alt)` and it answers with a node: that is how a message
 * shows the stored images it carries and no others.
 */

"use strict";

(function (global) {

  /* -- inline ------------------------------------------------------------ */

  // Code spans first: a backtick run protects whatever it contains, so `**x**`
  // inside one is not emphasis. Then links, then strong, then emphasis.
  //
  // Kept as source rather than as one compiled regex, because the scan below
  // recurses — emphasis renders its own contents — and a `g` regex carries
  // `lastIndex` on the object. A shared one would have the inner scan rewind
  // the outer one, which is not a slow parse but an endless one.
  const INLINE_SOURCE = [
    "(`+)([\\s\\S]*?)\\1",                                  // 1,2  `code`
    "!?\\[([^\\]]*)\\]\\(([^)\\s]*)(?:\\s+\"[^\"]*\")?\\)",  // 3,4  [text](url)
    "(\\*\\*|__)([\\s\\S]+?)\\5",                           // 5,6  **strong**
    "(\\*|_)([^*_\\s][^*_]*?)\\7",                          // 7,8  *emphasis*
    "(~~)([\\s\\S]+?)\\9",                                  // 9,10 ~~strike~~
  ].join("|");

  // What a link may point at. A model's answer is a document from outside, so
  // `javascript:` and `data:` are not addresses this page will make clickable;
  // such a link renders as its own text instead.
  const SAFE_SCHEME = /^(https?:\/\/|mailto:|#)/i;

  // A stored image of the conversation, named by the SHA-256 of its bytes.
  const MEDIA_REF = /^media:([0-9a-f]{64})$/;

  // The caller's `options.image` for the render in progress, or null. A
  // render is synchronous, so this is set for its whole length and no other.
  let imageFor = null;

  function textNode(text) {
    return document.createTextNode(text);
  }

  function element(tag, text) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /** Append the inline markup in `text` to `parent`. */
  function inlineInto(parent, text) {
    // One scanner per call: this function recurses, and the position of a `g`
    // regex lives on the object rather than in the call.
    const scan = new RegExp(INLINE_SOURCE, "g");
    let at = 0;
    let match;
    while ((match = scan.exec(text)) !== null) {
      if (match.index > at) parent.append(textNode(text.slice(at, match.index)));
      at = match.index + match[0].length;

      if (match[1] !== undefined) {
        // A code span's content is literal, including any markup in it.
        parent.append(element("code", match[2].trim()));
      } else if (match[3] !== undefined) {
        const media = match[0].startsWith("!") && imageFor ? MEDIA_REF.exec(match[4].trim()) : null;
        const image = media ? imageFor(media[1], match[3]) : null;
        parent.append(image || link(match[3], match[4]));
      } else if (match[5] !== undefined) {
        const strong = element("strong");
        inlineInto(strong, match[6]);
        parent.append(strong);
      } else if (match[7] !== undefined) {
        const em = element("em");
        inlineInto(em, match[8]);
        parent.append(em);
      } else {
        const del = element("del");
        inlineInto(del, match[10]);
        parent.append(del);
      }
    }
    if (at < text.length) parent.append(textNode(text.slice(at)));
  }

  function link(label, href) {
    const text = label || href;
    if (!SAFE_SCHEME.test((href || "").trim())) {
      // Not an address this page will follow. The reader still gets to see
      // both halves, as text.
      return textNode(href ? `${text} (${href})` : text);
    }
    const anchor = element("a", text);
    anchor.setAttribute("href", href.trim());
    anchor.setAttribute("target", "_blank");
    anchor.setAttribute("rel", "noopener noreferrer");
    return anchor;
  }

  /* -- blocks ------------------------------------------------------------ */

  const FENCE = /^\s{0,3}(`{3,}|~{3,})\s*([^`]*)$/;
  // The indentation that makes a line code: four spaces, or a tab.
  const INDENTED = /^(?: {4}| {0,3}\t)/;
  const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
  const RULE = /^\s{0,3}([-*_])\s*(?:\1\s*){2,}$/;
  const QUOTE = /^\s{0,3}>\s?(.*)$/;
  const BULLET = /^(\s*)([-*+])\s+(.*)$/;
  const NUMBER = /^(\s*)(\d{1,9})[.)]\s+(.*)$/;
  const TABLE_RULE = /^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$/;

  function isBlank(line) {
    return !line || !line.trim();
  }

  /** Render `text` into a DocumentFragment of block elements.
   *
   * `options.image(id, alt)`, when given, answers for each `![alt](media:<id>)`
   * with the node to draw, or null to leave it as text.
   */
  function renderMarkdown(text, options) {
    const outer = imageFor;
    imageFor = options && typeof options.image === "function" ? options.image : null;
    try {
      return renderBlocks(text);
    } finally {
      imageFor = outer;
    }
  }

  function renderBlocks(text) {
    const out = document.createDocumentFragment();
    const lines = String(text === undefined || text === null ? "" : text).split("\n");
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      if (isBlank(line)) {
        i += 1;
        continue;
      }

      const fence = line.match(FENCE);
      if (fence) {
        i = codeBlock(out, lines, i, fence);
        continue;
      }

      const heading = line.match(HEADING);
      if (heading) {
        const node = element("h" + heading[1].length);
        inlineInto(node, heading[2]);
        out.append(node);
        i += 1;
        continue;
      }

      if (RULE.test(line)) {
        out.append(element("hr"));
        i += 1;
        continue;
      }

      if (QUOTE.test(line)) {
        i = blockquote(out, lines, i);
        continue;
      }

      if (BULLET.test(line) || NUMBER.test(line)) {
        i = list(out, lines, i);
        continue;
      }

      if (line.includes("|") && i + 1 < lines.length && TABLE_RULE.test(lines[i + 1])) {
        i = table(out, lines, i);
        continue;
      }

      // Reached only at the start of a block, so an indented line that
      // continues a paragraph stays part of it.
      if (INDENTED.test(line)) {
        i = indentedCode(out, lines, i);
        continue;
      }

      i = paragraph(out, lines, i);
    }

    return out;
  }

  function codeBlock(out, lines, i, fence) {
    const marker = fence[1][0];
    const width = fence[1].length;
    const language = (fence[2] || "").trim().split(/\s+/)[0];
    const body = [];
    let j = i + 1;
    for (; j < lines.length; j += 1) {
      const closing = lines[j].match(FENCE);
      if (closing && closing[1][0] === marker && closing[1].length >= width) {
        j += 1;
        break;
      }
      body.push(lines[j]);
    }
    const pre = element("pre");
    const code = element("code", body.join("\n"));
    if (language) code.setAttribute("data-language", language);
    pre.append(code);
    out.append(pre);
    return j;
  }

  /** Lines indented as code, drawn with their spacing kept.
   *
   * This is how a model writes a table it has lined up with spaces. Drawn as a
   * paragraph, the browser would collapse those spaces and the columns with
   * them.
   */
  function indentedCode(out, lines, i) {
    const body = [];
    let j = i;
    for (; j < lines.length; j += 1) {
      if (!isBlank(lines[j]) && !INDENTED.test(lines[j])) break;
      body.push(lines[j].replace(INDENTED, ""));
    }
    // Blank lines between indented lines are part of the block; ones after
    // the last are not.
    while (body.length && isBlank(body[body.length - 1])) body.pop();
    const pre = element("pre");
    pre.append(element("code", body.join("\n")));
    out.append(pre);
    return j;
  }

  function blockquote(out, lines, i) {
    const inner = [];
    let j = i;
    for (; j < lines.length; j += 1) {
      const match = lines[j].match(QUOTE);
      if (!match) {
        if (isBlank(lines[j])) break;
        inner.push(lines[j]);  // a lazy continuation line
        continue;
      }
      inner.push(match[1]);
    }
    const quote = element("blockquote");
    quote.append(renderMarkdown(inner.join("\n")));
    out.append(quote);
    return j;
  }

  /** One list, and any list nested inside its items by indentation. */
  function list(out, lines, i) {
    const first = lines[i].match(BULLET) || lines[i].match(NUMBER);
    const ordered = !lines[i].match(BULLET);
    const indent = first[1].length;
    const listNode = element(ordered ? "ol" : "ul");
    if (ordered && first[2] !== "1") listNode.setAttribute("start", first[2]);

    let j = i;
    let item = null;
    let buffer = [];

    const flush = () => {
      if (item === null) return;
      const content = buffer.join("\n");
      // A one-line item is a paragraph nobody wants the margins of, so its
      // inline markup goes straight into the <li>.
      if (buffer.length === 1 || !/\n\s*\n/.test(content)) {
        const parts = content.split("\n");
        inlineInto(item, parts[0]);
        if (parts.length > 1) item.append(renderMarkdown(parts.slice(1).join("\n")));
      } else {
        item.append(renderMarkdown(content));
      }
      listNode.append(item);
      item = null;
      buffer = [];
    };

    for (; j < lines.length; j += 1) {
      const line = lines[j];
      if (isBlank(line)) {
        // A blank line ends the list unless the next line continues an item.
        const next = lines[j + 1];
        if (next === undefined || isBlank(next)) break;
        const continues = next.match(BULLET) || next.match(NUMBER)
          || next.search(/\S/) > indent;
        if (!continues) break;
        buffer.push("");
        continue;
      }

      const marker = line.match(BULLET) || line.match(NUMBER);
      if (marker && marker[1].length <= indent) {
        if ((!!line.match(BULLET)) === ordered) break;  // a different kind of list
        flush();
        item = element("li");
        buffer.push(marker[3]);
        continue;
      }
      if (item === null) break;
      // Deeper than this item's marker: part of the item, with the item's own
      // indentation removed so a nested list starts at column zero.
      buffer.push(line.slice(Math.min(indent + 2, line.search(/\S/))));
    }
    flush();
    out.append(listNode);
    return j;
  }

  function table(out, lines, i) {
    const cells = (line) => {
      let row = line.trim();
      if (row.startsWith("|")) row = row.slice(1);
      if (row.endsWith("|")) row = row.slice(0, -1);
      return row.split("|").map((cell) => cell.trim());
    };

    const head = cells(lines[i]);
    const aligns = cells(lines[i + 1]).map((spec) => {
      const left = spec.startsWith(":");
      const right = spec.endsWith(":");
      if (left && right) return "center";
      if (right) return "right";
      return left ? "left" : "";
    });

    const tableNode = element("table");
    const thead = element("thead");
    const headRow = element("tr");
    head.forEach((cell, index) => {
      const th = element("th");
      inlineInto(th, cell);
      if (aligns[index]) th.style.textAlign = aligns[index];
      headRow.append(th);
    });
    thead.append(headRow);
    tableNode.append(thead);

    const body = element("tbody");
    let j = i + 2;
    for (; j < lines.length; j += 1) {
      if (isBlank(lines[j]) || !lines[j].includes("|")) break;
      const row = element("tr");
      cells(lines[j]).forEach((cell, index) => {
        const td = element("td");
        inlineInto(td, cell);
        if (aligns[index]) td.style.textAlign = aligns[index];
        row.append(td);
      });
      body.append(row);
    }
    tableNode.append(body);

    // Wide tables scroll inside their own box rather than widening the pane.
    const scroller = element("div");
    scroller.className = "table-scroll";
    scroller.append(tableNode);
    out.append(scroller);
    return j;
  }

  function paragraph(out, lines, i) {
    const body = [];
    let j = i;
    for (; j < lines.length; j += 1) {
      const line = lines[j];
      if (isBlank(line) || HEADING.test(line) || RULE.test(line) || FENCE.test(line)
          || QUOTE.test(line) || BULLET.test(line) || NUMBER.test(line)) {
        break;
      }
      body.push(line);
    }
    const node = element("p");
    body.forEach((line, index) => {
      if (index) node.append(element("br"));
      inlineInto(node, line);
    });
    out.append(node);
    return j;
  }

  global.renderMarkdown = renderMarkdown;

})(typeof globalThis !== "undefined" ? globalThis : this);
