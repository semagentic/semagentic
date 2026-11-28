/* The chat page: a chat bubble that talks to the store's chat service.
 *
 * Add one line to each page of the site:
 *
 *   <script src="/chat/semagentic-chat.js" data-api="/chat/api" defer></script>
 *
 *   data-api       the chat service's API address, on this site (required)
 *   data-title     the panel's title (default "Chat with us")
 *   data-greeting  a line shown at the top of the panel
 *   data-color     the bubble's colour (default #2f6fed)
 *   data-side      "right" or "left" (default "right")
 *
 * It draws inside a shadow root, so the site's styles do not change the bubble
 * and the bubble's styles do not change the site. It never inserts the
 * workflow's text as HTML: it builds every element itself, so nothing the
 * workflow writes can run as code on the site. Only http and https links are
 * made clickable. An image the workflow sends is loaded from the chat service,
 * which serves it only to this visitor.
 */
(function () {
  "use strict";

  // The chat service's protocol version. The page ships with the service, so
  // the two are always the same version.
  const PROTOCOL_VERSION = "0.1.0";
  // How often the page asks for new rows: while the panel is open and the tab
  // is in view, and otherwise.
  const OPEN_INTERVAL_MS = 2000;
  const CLOSED_INTERVAL_MS = 60000;
  const ERROR_INTERVAL_MS = 5000;
  // How long a request for new rows offers to be held open, while the panel is open.
  const WAIT_SECONDS = 25;
  const MAX_MESSAGE_CHARS = 8000;
  const INVITE_PARAM = "chat_invite";
  const INVITE_CODE = /^[A-Za-z0-9]{4,32}$/;

  /* -- Markdown, built as elements ---------------------------------------- */

  const LIST_ITEM = /^\s*([-*+]|\d{1,9}[.)])\s+(.*)$/;
  const HEADING = /^\s{0,3}#{1,6}\s+(.*)$/;
  // The inline forms, earliest match first: code, a link, bold, italics, and a
  // bare web address.
  const INLINE = new RegExp([
    "`([^`\\n]+)`",
    "\\[([^\\]\\n]+)\\]\\(([^)\\s]+)\\)",
    "\\*\\*([^*\\n]+)\\*\\*",
    "(?<![A-Za-z0-9])__([^_\\n]+)__(?![A-Za-z0-9])",
    "\\*([^*\\n]+)\\*",
    "(?<![A-Za-z0-9])_([^_\\n]+)_(?![A-Za-z0-9])",
    "(https?:\\/\\/[^\\s<>()]*[^\\s<>().,;:!?'\"])",
  ].join("|"));

  /** A web address that is safe to link to: http or https only. */
  function safeLink(address) {
    try {
      const url = new URL(address);
      return url.protocol === "http:" || url.protocol === "https:" ? url.href : null;
    } catch (error) {
      return null;
    }
  }

  /** The workflow's Markdown as a list of block elements made with `doc`. */
  function renderMarkdown(doc, text) {
    const blocks = [];
    const lines = String(text || "").replace(/\r\n?/g, "\n").split("\n");
    let paragraph = null;
    let list = null;
    let listTag = "";
    const close = () => { paragraph = null; list = null; };
    for (let index = 0; index < lines.length; index++) {
      const line = lines[index];
      if (line.trim().startsWith("```")) {
        close();
        const code = [];
        for (index++; index < lines.length && !lines[index].trim().startsWith("```"); index++) code.push(lines[index]);
        const pre = doc.createElement("pre");
        const element = doc.createElement("code");
        element.textContent = code.join("\n");
        pre.appendChild(element);
        blocks.push(pre);
        continue;
      }
      if (!line.trim()) {
        close();
        continue;
      }
      const item = LIST_ITEM.exec(line);
      if (item) {
        paragraph = null;
        const tag = /^\d/.test(item[1]) ? "ol" : "ul";
        if (!list || listTag !== tag) {
          list = doc.createElement(tag);
          listTag = tag;
          blocks.push(list);
        }
        const li = doc.createElement("li");
        renderInline(doc, li, item[2]);
        list.appendChild(li);
        continue;
      }
      list = null;
      const heading = HEADING.exec(line);
      if (heading) {
        paragraph = null;
        const p = doc.createElement("p");
        const strong = doc.createElement("strong");
        renderInline(doc, strong, heading[1]);
        p.appendChild(strong);
        blocks.push(p);
        continue;
      }
      if (paragraph) {
        paragraph.appendChild(doc.createElement("br"));
      } else {
        paragraph = doc.createElement("p");
        blocks.push(paragraph);
      }
      renderInline(doc, paragraph, line);
    }
    return blocks;
  }

  /** Append `text` to `parent` as text, code, emphasis and links. */
  function renderInline(doc, parent, text) {
    let rest = String(text);
    while (rest) {
      const match = INLINE.exec(rest);
      if (!match) {
        parent.appendChild(doc.createTextNode(rest));
        return;
      }
      if (match.index > 0) parent.appendChild(doc.createTextNode(rest.slice(0, match.index)));
      const [whole, code, linkText, linkAddress, bold, boldUnder, italic, italicUnder, bare] = match;
      if (code !== undefined) {
        const element = doc.createElement("code");
        element.textContent = code;
        parent.appendChild(element);
      } else if (linkText !== undefined) {
        const href = safeLink(linkAddress);
        if (href) parent.appendChild(link(doc, href, linkText));
        else parent.appendChild(doc.createTextNode(whole));
      } else if (bold !== undefined || boldUnder !== undefined) {
        const element = doc.createElement("strong");
        renderInline(doc, element, bold !== undefined ? bold : boldUnder);
        parent.appendChild(element);
      } else if (italic !== undefined || italicUnder !== undefined) {
        const element = doc.createElement("em");
        renderInline(doc, element, italic !== undefined ? italic : italicUnder);
        parent.appendChild(element);
      } else {
        const href = safeLink(bare);
        parent.appendChild(href ? link(doc, href, bare) : doc.createTextNode(bare));
      }
      rest = rest.slice(match.index + whole.length);
    }
  }

  function link(doc, href, text) {
    const element = doc.createElement("a");
    element.setAttribute("href", href);
    element.setAttribute("target", "_blank");
    element.setAttribute("rel", "noopener noreferrer nofollow");
    element.textContent = text;
    return element;
  }

  /** Where an image reply's bytes are, or null for an id that is not a message id. */
  function imagePath(api, id) {
    return /^[0-9]{1,20}$/.test(String(id)) ? api + "/visitor/images/" + id : null;
  }

  /** Whether message id `a` is later than `b`. Ids are compared as digits, since they can pass 2^53. */
  function later(a, b) {
    if (b === null) return true;
    return a.length !== b.length ? a.length > b.length : a > b;
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { renderMarkdown, safeLink, later, imagePath };
    return;
  }

  /* -- the bubble --------------------------------------------------------- */

  const STYLE = `
    :host { all: initial; }
    .bubble { position: fixed; bottom: 20px; width: 56px; height: 56px; border-radius: 50%;
      background: var(--accent); color: #fff; border: none; cursor: pointer; z-index: 2147483000;
      display: flex; align-items: center; justify-content: center; box-shadow: 0 4px 14px rgba(0,0,0,.25); }
    .bubble svg { width: 26px; height: 26px; fill: none; stroke: currentColor; stroke-width: 2;
      stroke-linecap: round; stroke-linejoin: round; }
    .dot { position: absolute; top: 3px; right: 3px; width: 12px; height: 12px; border-radius: 50%;
      background: #e5484d; border: 2px solid #fff; }
    .dot[hidden], .panel[hidden], .status[hidden] { display: none; }
    .panel { position: fixed; bottom: 88px; width: min(380px, calc(100vw - 40px));
      height: min(560px, calc(100vh - 120px)); background: #fff; color: #1a1a1a; border-radius: 12px;
      box-shadow: 0 8px 30px rgba(0,0,0,.25); display: flex; flex-direction: column; z-index: 2147483000;
      font: 14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; }
    .right { right: 20px; } .left { left: 20px; }
    header { display: flex; align-items: center; justify-content: space-between; padding: 12px 14px;
      background: var(--accent); color: #fff; border-radius: 12px 12px 0 0; }
    h2 { font-size: 15px; font-weight: 600; margin: 0; }
    .close { background: none; border: none; color: inherit; font-size: 20px; line-height: 1; cursor: pointer; }
    .log { flex: 1; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 8px; }
    .greeting { color: #555; font-size: 13px; margin: 0; }
    .msg { max-width: 85%; padding: 8px 11px; border-radius: 12px; overflow-wrap: anywhere; }
    .visitor { align-self: flex-end; background: var(--accent); color: #fff; white-space: pre-wrap; }
    .agent { align-self: flex-start; background: #f1f2f4; }
    .agent p { margin: 0 0 6px; } .agent > :last-child { margin-bottom: 0; }
    .agent ul, .agent ol { margin: 0 0 6px; padding-left: 20px; }
    .agent pre { background: #e6e8eb; padding: 8px; border-radius: 6px; overflow-x: auto; margin: 0 0 6px; }
    .agent code { font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 12.5px; }
    .agent a { color: inherit; }
    .agent img { display: block; max-width: 100%; height: auto; border-radius: 8px; }
    .status { color: #b42318; font-size: 12.5px; margin: 0; padding: 0 12px 6px; }
    form { display: flex; gap: 8px; padding: 10px 12px; border-top: 1px solid #e6e8eb; }
    textarea { flex: 1; resize: none; font: inherit; padding: 8px; border: 1px solid #cfd3d8; border-radius: 8px; }
    .send { background: var(--accent); color: #fff; border: none; border-radius: 8px; padding: 0 14px;
      font: inherit; cursor: pointer; }
    .send:disabled { opacity: .6; cursor: default; }
    :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  `;

  function start() {
    const script = document.currentScript;
    if (!script) return;
    if (!script.dataset.api) {
      console.error("semagentic-chat: set data-api to the chat service's address");
      return;
    }
    const address = new URL(script.dataset.api, document.baseURI);
    if (address.origin !== location.origin) {
      // The visitor's cookie belongs to this site, and the service allows no other.
      console.error("semagentic-chat: data-api must be on this site, " + location.origin);
      return;
    }
    const options = {
      api: address.pathname.replace(/\/+$/, ""),
      title: script.dataset.title || "Chat with us",
      greeting: script.dataset.greeting || "",
      color: script.dataset.color && CSS.supports("color", script.dataset.color) ? script.dataset.color : "#2f6fed",
      side: script.dataset.side === "left" ? "left" : "right",
    };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => mount(options));
    else mount(options);
  }

  function element(tag, attributes, text) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(attributes || {})) node.setAttribute(name, value);
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function chatIcon() {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", "M3 20l1.3 -3.9c-2.324 -3.437 -1.426 -7.872 2.1 -10.374c3.526 -2.501 8.59 -2.296 " +
      "11.845 .48c3.255 2.777 3.695 7.266 1.029 10.501c-2.666 3.235 -7.615 4.215 -11.574 2.293l-4.7 1");
    svg.appendChild(path);
    return svg;
  }

  function mount(options) {
    const host = element("div", { "data-semagentic-chat": "" });
    host.style.setProperty("--accent", options.color);
    document.body.appendChild(host);
    const root = host.attachShadow({ mode: "open" });
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(STYLE);
    root.adoptedStyleSheets = [sheet];

    const bubble = element("button", {
      class: "bubble " + options.side, type: "button", "aria-label": "Open chat",
      "aria-expanded": "false", "aria-controls": "semagentic-chat-panel",
    });
    bubble.appendChild(chatIcon());
    const dot = element("span", { class: "dot", hidden: "" });
    bubble.appendChild(dot);

    const panel = element("section", {
      class: "panel " + options.side, id: "semagentic-chat-panel", role: "dialog",
      "aria-label": options.title, hidden: "",
    });
    const header = element("header");
    header.appendChild(element("h2", {}, options.title));
    const close = element("button", { class: "close", type: "button", "aria-label": "Close chat" }, "×");
    header.appendChild(close);
    const log = element("div", { class: "log", role: "log", "aria-live": "polite" });
    if (options.greeting) log.appendChild(element("p", { class: "greeting" }, options.greeting));
    const status = element("p", { class: "status", role: "status", hidden: "" });
    const form = element("form");
    const input = element("textarea", {
      rows: "2", maxlength: String(MAX_MESSAGE_CHARS), placeholder: "Type a message", "aria-label": "Message",
    });
    const send = element("button", { class: "send", type: "submit" }, "Send");
    form.append(input, send);
    panel.append(header, log, status, form);
    root.append(bubble, panel);

    const state = { open: false, loaded: false, lastId: null, seen: new Set(), timer: 0, controller: null };

    function say(text) {
      status.textContent = text;
      status.hidden = !text;
    }

    async function request(method, path, body, signal) {
      const headers = { "Semagentic-Chat-Server": PROTOCOL_VERSION };
      if (body) headers["Content-Type"] = "application/json";
      const response = await fetch(options.api + path, {
        method, headers, body: body ? JSON.stringify(body) : undefined,
        credentials: "same-origin", cache: "no-store", signal,
      });
      const answer = await response.json().catch(() => ({}));
      if (!response.ok) throw Object.assign(new Error(answer.error || "HTTP " + response.status),
        { status: response.status, code: answer.code });
      return answer;
    }

    function show(item) {
      if (!item || typeof item.id !== "string" || state.seen.has(item.id)) return;
      state.seen.add(item.id);
      if (later(item.id, state.lastId)) state.lastId = item.id;
      const fromAgent = item.from === "agent";
      const message = element("div", { class: "msg " + (fromAgent ? "agent" : "visitor") });
      const image = fromAgent && item.image ? imagePath(options.api, item.id) : null;
      if (image) {
        const alt = String(item.image.alt || "");
        const open = element("a", { href: image, target: "_blank", rel: "noopener noreferrer" });
        open.appendChild(element("img", { src: image, alt, title: alt, loading: "lazy" }));
        message.appendChild(open);
      } else if (fromAgent) message.append(...renderMarkdown(document, item.text));
      else message.textContent = String(item.text || "");
      log.appendChild(message);
      log.scrollTop = log.scrollHeight;
      if (fromAgent && state.loaded && !state.open) dot.hidden = false;
    }

    function watching() {
      return state.open && !document.hidden;
    }

    async function poll() {
      clearTimeout(state.timer);
      if (state.controller) state.controller.abort();
      const controller = new AbortController();
      state.controller = controller;
      const started = Date.now();
      let interval = watching() ? OPEN_INTERVAL_MS : CLOSED_INTERVAL_MS;
      try {
        const query = state.lastId === null ? "" : "?after=" + state.lastId + (watching() ? "&wait=" + WAIT_SECONDS : "");
        const answer = await request("GET", "/visitor/chat" + query, null, controller.signal);
        (answer.items || []).forEach(show);
        state.loaded = true;
        if (status.dataset.reach) { say(""); delete status.dataset.reach; }
      } catch (error) {
        if (error.name === "AbortError") return;
        interval = Math.max(interval, ERROR_INTERVAL_MS);
        if (state.open) { say("Can't reach the chat right now."); status.dataset.reach = "1"; }
      }
      if (state.controller !== controller) return;
      state.timer = setTimeout(poll, Math.max(0, interval - (Date.now() - started)));
    }

    async function submit(text) {
      send.disabled = true;
      try {
        await request("POST", "/visitor/messages", { text });
        say("");
        poll();
        return true;
      } catch (error) {
        if (error.status === 429) say("You're sending messages quickly. Please wait a moment.");
        else if (error.status === 413) say("That message is too long.");
        else say("Could not send. Please try again.");
        return false;
      } finally {
        send.disabled = false;
      }
    }

    function setOpen(open) {
      state.open = open;
      panel.hidden = !open;
      bubble.setAttribute("aria-expanded", String(open));
      if (open) {
        dot.hidden = true;
        input.focus();
      }
      poll();
    }

    bubble.addEventListener("click", () => setOpen(!state.open));
    close.addEventListener("click", () => { setOpen(false); bubble.focus(); });
    panel.addEventListener("keydown", (event) => {
      if (event.key === "Escape") { setOpen(false); bubble.focus(); }
    });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); form.requestSubmit(); }
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const text = input.value.trim();
      if (!text || send.disabled) return;
      if (await submit(text)) input.value = "";
    });
    document.addEventListener("visibilitychange", () => poll());

    const url = new URL(location.href);
    const code = url.searchParams.get(INVITE_PARAM);
    if (code !== null) {
      url.searchParams.delete(INVITE_PARAM);
      history.replaceState(history.state, "", url.href);
      if (INVITE_CODE.test(code)) {
        setOpen(true);
        submit("/invite " + code);
        return;
      }
    }
    poll();
  }

  start();
})();
