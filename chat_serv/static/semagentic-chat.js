/* The chat page: a chat bubble that talks to the store's chat server.
 *
 * Add one line to each page of the site:
 *
 *   <script src="/chat/semagentic-chat.js" data-api="/chat/api" defer></script>
 *
 *   data-api       the chat server's API address, on this site (required)
 *   data-title     the panel's title (default "Chat with us")
 *   data-greeting  a line shown at the top of the panel
 *   data-color     the bubble's colour (default follows the system theme)
 *   data-side      "right" or "left" (default "right")
 *   data-identity  the sign-in note the store's server signed, on a page for a
 *                  logged-in visitor (omit it for a visitor who is not)
 *
 * It draws inside a shadow root, so the site's styles do not change the bubble
 * and the bubble's styles do not change the site. It never inserts the
 * workflow's text as HTML: it builds every element itself, so nothing the
 * workflow writes can run as code on the site. Only http and https links are
 * made clickable. An image the workflow sends is loaded from the chat server,
 * which serves it only to this visitor.
 */
(function () {
  "use strict";

  // The chat server's protocol version. The page ships with the chat server, so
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
  // The chat server's answers that refuse the page's sign-in note. Only a
  // page the store's server renders again carries a new one.
  const REFUSED_NOTE = new Set(["identity_refused", "identity_expired", "no_identity_secret", "signin_required"]);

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
    :host {
      all: initial;
      color-scheme: light dark;
      --font-sans: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, system-ui, sans-serif;
      --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      --surface-0: #f3f3f0; --surface-1: #fbfbf9; --surface-2: #fff;
      --border: rgba(0,0,0,.12); --border-strong: rgba(0,0,0,.22);
      --text-primary: #1b1b19; --text-secondary: #4a4a44; --text-danger: #a5271f;
      --text-accent: #1a5da5; --bg-accent: #dbe9f8; --accent: #2573c7;
      --text-muted: #6d6d66; --text-success: #45711b; --text-warning: #855205; --bg-danger: #fadedc;
      --accent-hover: #1b5fa8; --ghost-hover: rgba(0,0,0,.05); --on-accent: #fff; --radius: 8px;
    }
    @media (prefers-color-scheme: dark) {
      :host {
        --surface-0: #121211; --surface-1: #1a1a19; --surface-2: #222221;
        --border: rgba(255,255,255,.10); --border-strong: rgba(255,255,255,.20);
        --text-primary: #e8e8e4; --text-secondary: #bdbdb7; --text-danger: #f09595;
        --text-accent: #85b7eb; --bg-accent: #0c447c; --accent: #378add;
        --text-muted: #92928c; --text-success: #97c459; --text-warning: #ef9f27; --bg-danger: #791f1f;
        --accent-hover: #5ea0e4; --ghost-hover: rgba(255,255,255,.065);
      }
    }
    *, *::before, *::after { box-sizing: border-box; }
    [hidden] { display: none !important; }
    .bubble { position: fixed; bottom: 20px; width: 56px; height: 56px; border-radius: 50%;
      background: var(--accent); color: var(--on-accent); border: none; cursor: pointer; z-index: 2147483000;
      display: flex; align-items: center; justify-content: center; box-shadow: 0 4px 14px rgba(0,0,0,.25); }
    svg { width: 1em; height: 1em; flex: none; fill: none; stroke: currentColor; stroke-width: 2;
      stroke-linecap: round; stroke-linejoin: round; }
    .bubble svg { font-size: 26px; }
    .dot { position: absolute; top: 3px; right: 3px; width: 12px; height: 12px; border-radius: 50%;
      background: var(--text-danger); border: 2px solid var(--surface-2); }
    .panel { --max-width: calc(100vw - 40px); --max-height: calc(100dvh - 108px);
      position: fixed; bottom: 88px; box-sizing: border-box;
      width: clamp(min(320px, var(--max-width)), var(--panel-width, 500px), var(--max-width));
      height: clamp(min(300px, var(--max-height)), var(--panel-height, 580px), var(--max-height));
      background: var(--surface-1); color: var(--text-primary); overflow: hidden;
      border-radius: 12px; border: 1px solid var(--border);
      box-shadow: 0 12px 36px rgba(0,0,0,.20); display: flex; flex-direction: column; z-index: 2147483000;
      font: 14px/1.55 var(--font-sans); }
    .right { right: 20px; } .left { left: 20px; }
    header { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 24px;
      background: var(--surface-2); border-bottom: 1px solid var(--border); }
    :host([data-custom-color]) header, :host([data-custom-color]) .visitor {
      background: var(--accent); color: var(--on-accent);
    }
    h2 { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
      font-size: 16px; font-weight: 500; margin: 0; }
    .actions { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
    .end, .close, .resize { background: transparent; color: inherit; cursor: pointer; font: inherit; }
    .end { border: 1px solid var(--border-strong); border-radius: var(--radius); padding: 4px 12px; font-weight: 500; }
    .end:disabled { opacity: .65; cursor: default; }
    .close { width: 28px; height: 28px; padding: 0; border: 0; border-radius: 7px; font-size: 21px; line-height: 1; }
    header button:not(:disabled):hover { background: rgba(0,0,0,.16); }
    header :focus-visible { outline-color: currentColor; }
    .resize { position: absolute; top: 0; width: 22px; height: 22px; border: 0; touch-action: none; }
    .resize::before { content: ""; position: absolute; top: 6px; width: 6px; height: 6px;
      border-top: 2px solid currentColor; }
    .right .resize { left: 0; cursor: nwse-resize; }
    .right .resize::before { left: 6px; border-left: 2px solid currentColor; }
    .left .resize { right: 0; cursor: nesw-resize; }
    .left .resize::before { right: 6px; border-right: 2px solid currentColor; }
    .log { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; padding: 16px;
      display: flex; flex-direction: column; gap: 8px; }
    .greeting { color: var(--text-secondary); font-size: 14px; margin: 0; }
    .msg { max-width: 85%; padding: 6px 10px; border-radius: var(--radius); overflow-wrap: anywhere; }
    .visitor { align-self: flex-end; background: var(--bg-accent); color: var(--text-accent); white-space: pre-wrap; }
    .agent { align-self: flex-start; background: var(--surface-2); }
    .agent p { margin: 0 0 6px; } .agent > :last-child { margin-bottom: 0; }
    .agent ul, .agent ol { margin: 0 0 6px; padding-left: 20px; }
    .agent pre { background: var(--surface-0); padding: 8px; border-radius: 6px; overflow-x: auto; margin: 0 0 6px; }
    .agent code { font-family: var(--font-mono); font-size: 13px; }
    .agent a { color: inherit; }
    .agent img { display: block; max-width: 100%; height: auto; border-radius: 8px; }
    .status { color: var(--text-secondary); font-size: 13px; margin: 0; padding: 0 12px 6px; }
    .status.error { color: var(--text-danger); }
    form { display: flex; gap: 8px; padding: 10px 12px; border-top: 1px solid var(--border); }
    textarea { flex: 1; min-width: 0; resize: none; font: 15px/1.5 var(--font-sans); padding: 9px 11px;
      background: var(--surface-2); color: var(--text-primary); border: 1px solid var(--border); border-radius: var(--radius); }
    .send { background: var(--accent); color: var(--on-accent); border: none; border-radius: 8px; padding: 0 14px;
      font: inherit; cursor: pointer; }
    .send:disabled { opacity: .45; cursor: default; }
    :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
    @media (max-width: 540px), (max-height: 440px) {
      .panel { --max-height: calc(100dvh - 92px); width: calc(100vw - 24px); bottom: 78px; }
      .panel.right { right: 12px; } .panel.left { left: 12px; }
      header { padding-inline: 12px; }
      .resize { display: none; }
    }
  `;

  // The standalone page follows the editor's conversation view without loading editor assets.
  const PAGE_STYLE = `
    :host { position: fixed; inset: 0; background: var(--surface-0); }
    .panel { --inset: 18px; inset: 0; margin-inline: auto; width: min(1200px, 100% - 48px);
      height: 100dvh; background: var(--surface-2); border-block: none; border-radius: 0;
      box-shadow: none; padding-bottom: max(10px, env(safe-area-inset-bottom)); }
    header { flex: none; padding: 12px var(--inset); gap: 10px; border-bottom-width: .5px; }
    header > svg { font-size: 17px; color: var(--text-muted); }
    h2 { flex: 1; font-size: 19px; line-height: 25px; }
    .copy { display: flex; align-items: center; background: none; border: 0; border-radius: 5px;
      font-size: 17px; color: var(--text-muted); padding: 4px; cursor: pointer; }
    header .copy:hover:not(:disabled) { background: var(--ghost-hover); color: var(--text-accent); }
    :host([data-custom-color]) header svg { color: var(--on-accent); }
    .log, form, footer, .status { margin-inline: var(--inset); }
    .log { padding: 26px 12px 12px; gap: 10px; scrollbar-width: thin; }
    .msg { flex: none; }
    .msg-label { margin-bottom: 4px; color: var(--text-accent); font: 600 12px/1.3 var(--font-mono); }
    .agent p, .agent ul, .agent ol, .agent pre { margin-bottom: 10px; }
    .agent li { margin: 3px 0; }
    .agent pre, .agent code { background: var(--surface-1); border: .5px solid var(--border); }
    .agent pre { padding: 10px 12px; }
    .agent code { font-size: 13.5px; border-radius: 4px; padding: 1px 5px; }
    .agent pre code { border: 0; padding: 0; }
    .agent a { color: var(--text-accent); }
    .agent img { margin: 6px 0; border: 1px solid var(--border); border-radius: 6px; }
    .status { overflow-wrap: anywhere; }
    form, footer { flex: none; gap: 6px; align-items: flex-end; border-top: .5px solid var(--border); }
    textarea { min-height: 40px; max-height: min(30dvh, 200px); overflow-y: auto; border-width: .5px; }
    textarea:focus { outline: none; border-color: var(--text-accent); }
    .send { display: flex; align-items: center; justify-content: center; flex: none;
      width: 32px; height: 32px; padding: 0; margin-bottom: 4px; border-radius: 50%; font-size: 17px; }
    :host(:not([data-custom-color])) .send:hover:not(:disabled) { background: var(--accent-hover); }
    footer { display: flex; align-items: center; justify-content: flex-end; gap: 8px; flex-wrap: wrap; padding: 7px 12px; }
    .chat-state { display: flex; align-items: center; gap: 7px; color: var(--text-muted);
      font: 13px var(--font-mono); }
    .chat-state::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--text-success); }
    .chat-state.busy::before { background: var(--text-warning); }
    footer .end { display: flex; align-items: center; gap: 5px; padding: 5px 10px; font: 14px var(--font-sans);
      color: var(--text-danger); background: var(--bg-danger); border: .5px solid transparent; }
    footer .end svg { font-size: 16px; }
    footer .end:hover:not(:disabled) { border-color: var(--text-danger); }
    @media (max-width: 540px) {
      .panel { width: calc(100% - 16px); }
    }
    @media (max-width: 540px), (max-height: 440px) {
      .panel { --inset: 8px; padding-bottom: env(safe-area-inset-bottom); }
      header { padding: 10px 14px; }
      .log { padding: 16px 6px 10px; }
      form, footer { padding-inline: 6px; }
      textarea { font-size: 16px; }
    }
  `;

  function start() {
    const script = document.currentScript;
    if (!script) return;
    if (!script.dataset.api) {
      console.error("semagentic-chat: set data-api to the chat server's address");
      return;
    }
    const address = new URL(script.dataset.api, document.baseURI);
    if (address.origin !== location.origin) {
      // The visitor's cookie belongs to this site, and the chat server allows no other.
      console.error("semagentic-chat: data-api must be on this site, " + location.origin);
      return;
    }
    const options = {
      api: address.pathname.replace(/\/+$/, ""),
      title: script.dataset.title || "Chat with us",
      greeting: script.dataset.greeting || "",
      color: script.dataset.color && CSS.supports("color", script.dataset.color) ? script.dataset.color : "",
      side: script.dataset.side === "left" ? "left" : "right",
      identity: script.dataset.identity || "",
      standalone: script.dataset.standalone !== undefined,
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

  // Tabler outline paths from semagentic/web/icons.js (MIT, see NOTICE.md).
  const icons = {
    chat: "M3 20l1.3 -3.9c-2.324 -3.437 -1.426 -7.872 2.1 -10.374c3.526 -2.501 8.59 -2.296 " +
      "11.845 .48c3.255 2.777 3.695 7.266 1.029 10.501c-2.666 3.235 -7.615 4.215 -11.574 2.293l-4.7 1",
    send: "M12 5v14 M18 11l-6 -6l-6 6",
    stop: "M5 5m0 2a2 2 0 0 1 2 -2h10a2 2 0 0 1 2 2v10a2 2 0 0 1 -2 2h-10a2 2 0 0 1 -2 -2z",
    copy: "M9 5h-2a2 2 0 0 0 -2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2 -2v-12a2 2 0 0 0 -2 -2h-2 " +
      "M9 5a2 2 0 0 1 2 -2h2a2 2 0 0 1 0 4h-2a2 2 0 0 1 -2 -2z M9 12h6 M9 16h6",
    check: "M5 12l5 5l10 -10",
    x: "M18 6l-12 12 M6 6l12 12",
  };

  function icon(name) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", icons[name]);
    svg.appendChild(path);
    return svg;
  }

  function mount(options) {
    const host = element("div", { "data-semagentic-chat": "" });
    if (options.color) {
      host.style.setProperty("--accent", options.color);
      host.setAttribute("data-custom-color", "");
    }
    document.body.appendChild(host);
    const root = host.attachShadow({ mode: "open" });
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(options.standalone ? STYLE + PAGE_STYLE : STYLE);
    root.adoptedStyleSheets = [sheet];

    if (options.standalone) host.setAttribute("data-standalone", "");
    const bubble = element("button", {
      class: "bubble " + options.side, type: "button", "aria-label": "Open chat",
      "aria-expanded": "false", "aria-controls": "semagentic-chat-panel",
    });
    bubble.appendChild(icon("chat"));
    const dot = element("span", { class: "dot", hidden: "" });
    bubble.appendChild(dot);

    const panel = element("section", {
      class: options.standalone ? "panel" : "panel " + options.side, id: "semagentic-chat-panel", role: "dialog",
      "aria-label": options.title, hidden: "",
    });
    const header = element("header");
    const resize = element("button", { class: "resize", type: "button", "aria-label": "Resize chat with arrow keys",
      title: "Drag to resize" });
    const actions = element("div", { class: "actions" });
    const end = element("button", { class: "end", type: "button", disabled: "" });
    const close = element("button", { class: "close", type: "button", "aria-label": "Hide chat" }, "×");
    header.append(options.standalone ? icon("chat") : resize, element("h2", {}, options.title), actions);
    const log = element("div", { class: "log", role: "log", "aria-live": "polite" });
    const greeting = options.greeting ? element("p", { class: "greeting" }, options.greeting) : null;
    if (greeting) log.appendChild(greeting);
    const status = element("p", { class: "status", role: "status", hidden: "" });
    const form = element("form");
    const input = element("textarea", {
      rows: options.standalone ? "1" : "2", maxlength: String(MAX_MESSAGE_CHARS),
      placeholder: options.standalone ? "Type a message…" : "Type a message", "aria-label": "Message",
    });
    const send = element("button", { class: "send", type: "submit" });
    form.append(input, send);
    panel.append(header, log, status, form);
    const chatState = element("span", { class: "chat-state busy", role: "status" }, "connecting");
    const copy = element("button", { class: "copy", type: "button", hidden: "" });
    let copyTimer;
    if (options.standalone) {
      copyIcon("copy", "Copy text to clipboard");
      actions.append(copy);
      send.setAttribute("aria-label", "Send message");
      send.title = "Send message";
      send.append(icon("send"));
      end.append(icon("stop"), "End this chat");
      const footer = element("footer");
      footer.append(chatState, end);
      panel.append(footer);
      input.addEventListener("input", resizeInput);
      copy.addEventListener("click", copyConversation);
    } else {
      end.textContent = "End chat";
      send.textContent = "Send";
      actions.append(end, close);
      root.append(bubble);
    }
    root.append(panel);

    const state = { open: false, loaded: false, lastId: null, active: false, busy: false, refused: false,
      timer: 0, controller: null };
    const edge = options.side === "left" ? 1 : -1;
    let drag = null;
    const sizePanel = (width, height) => {
      panel.style.setProperty("--panel-width", width + "px");
      panel.style.setProperty("--panel-height", height + "px");
    };
    resize.addEventListener("pointerdown", (event) => {
      if (!event.isPrimary || event.button !== 0) return;
      const { width, height } = panel.getBoundingClientRect();
      drag = { x: event.clientX, y: event.clientY, width, height };
      resize.setPointerCapture(event.pointerId);
    });
    resize.addEventListener("pointermove", (event) => {
      if (!drag || !resize.hasPointerCapture(event.pointerId)) return;
      sizePanel(drag.width + edge * (event.clientX - drag.x), drag.height + drag.y - event.clientY);
    });
    resize.addEventListener("lostpointercapture", () => { drag = null; });
    resize.addEventListener("keydown", (event) => {
      const move = { ArrowLeft: [-24, 0], ArrowRight: [24, 0], ArrowUp: [0, -24], ArrowDown: [0, 24] }[event.key];
      if (!Array.isArray(move)) return;
      event.preventDefault();
      const { width, height } = panel.getBoundingClientRect();
      sizePanel(width + edge * move[0], height - move[1]);
    });

    function say(text, error = true) {
      delete status.dataset.reach;
      status.textContent = text;
      status.hidden = !text;
      status.classList.toggle("error", error && Boolean(text));
      chatState.hidden = Boolean(text);
    }

    function resizeInput() {
      if (!options.standalone) return;
      input.style.height = "auto";
      input.style.height = input.scrollHeight + input.offsetHeight - input.clientHeight + "px";
    }

    function copyIcon(name, label) {
      copy.replaceChildren(icon(name));
      copy.title = label;
      copy.setAttribute("aria-label", label);
    }

    async function copyConversation() {
      const lines = Array.from(log.querySelectorAll(".msg"), (message) => {
        if (message.classList.contains("visitor")) return "You\n" + message.innerText;
        const image = message.querySelector("img");
        return image ? "Assistant\n" + (image.alt || "[Image]") : message.innerText;
      });
      try {
        await navigator.clipboard.writeText(lines.join("\n\n"));
        copyIcon("check", "Copied");
      } catch (error) {
        copyIcon("x", "Copy failed");
      }
      clearTimeout(copyTimer);
      copyTimer = setTimeout(() => copyIcon("copy", "Copy text to clipboard"), 1500);
    }

    // Polling stops: every request would be refused until the page is reloaded.
    function askToReload() {
      state.refused = true;
      say("Please reload the page to keep chatting.");
    }

    function updateButtons() {
      send.disabled = state.busy;
      end.disabled = state.busy || !state.active;
      if (options.standalone) {
        const label = state.busy ? "working" : !state.loaded ? "connecting" : state.active ? "waiting" : "new";
        if (chatState.textContent !== label) chatState.textContent = label;
        chatState.classList.toggle("busy", state.busy || !state.loaded);
      }
    }

    function clearChat() {
      log.replaceChildren(...(greeting ? [greeting] : []));
      dot.hidden = true;
      copy.hidden = true;
      state.active = false;
      updateButtons();
    }

    async function request(method, path, body, signal) {
      const headers = { "Semagentic-Chat-Server": PROTOCOL_VERSION };
      if (body) headers["Content-Type"] = "application/json";
      if (options.identity) headers["Semagentic-Identity"] = options.identity;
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
      if (!item || typeof item.id !== "string" || !later(item.id, state.lastId)) return;
      state.lastId = item.id;
      if (item.type === "end") { clearChat(); return; }
      state.active = true;
      const fromAgent = item.from === "agent";
      const message = element("div", { class: "msg " + (fromAgent ? "agent" : "visitor") });
      if (options.standalone && fromAgent) message.appendChild(element("div", { class: "msg-label" }, "Assistant"));
      const image = fromAgent && item.image ? imagePath(options.api, item.id) : null;
      if (image) {
        const alt = String(item.image.alt || "");
        const open = element("a", { href: image, target: "_blank", rel: "noopener noreferrer" });
        open.appendChild(element("img", { src: image, alt, title: alt, loading: "lazy" }));
        message.appendChild(open);
      } else if (fromAgent) message.append(...renderMarkdown(document, item.text));
      else message.textContent = String(item.text || "");
      log.appendChild(message);
      copy.hidden = false;
      log.scrollTop = log.scrollHeight;
      if (fromAgent && state.loaded && !state.open) dot.hidden = false;
    }

    function watching() {
      return state.open && !document.hidden;
    }

    function stopPoll() {
      clearTimeout(state.timer);
      if (state.controller) state.controller.abort();
      state.controller = null;
    }

    async function poll() {
      stopPoll();
      if (state.busy || state.refused) return;
      const controller = new AbortController();
      state.controller = controller;
      const started = Date.now();
      let interval = watching() ? OPEN_INTERVAL_MS : CLOSED_INTERVAL_MS;
      try {
        const query = state.lastId === null ? "" : "?after=" + state.lastId + (watching() ? "&wait=" + WAIT_SECONDS : "");
        const answer = await request("GET", "/visitor/chat" + query, null, controller.signal);
        if (state.controller !== controller) return;
        (answer.items || []).forEach(show);
        state.loaded = true;
        updateButtons();
        if (status.dataset.reach) say("");
      } catch (error) {
        if (error.name === "AbortError" || state.controller !== controller) return;
        if (REFUSED_NOTE.has(error.code)) { askToReload(); return; }
        interval = Math.max(interval, ERROR_INTERVAL_MS);
        if (state.open) { say("Can't reach the chat right now."); status.dataset.reach = "1"; }
      }
      state.timer = setTimeout(poll, Math.max(0, interval - (Date.now() - started)));
    }

    async function submit(text) {
      state.busy = true;
      updateButtons();
      try {
        await request("POST", "/visitor/messages", { text });
        state.active = true;
        say("");
        return true;
      } catch (error) {
        if (REFUSED_NOTE.has(error.code)) askToReload();
        else if (error.status === 429) say("You're sending messages quickly. Please wait a moment.");
        else if (error.status === 413) say("That message is too long.");
        else say("Could not send. Please try again.");
        return false;
      } finally {
        state.busy = false;
        updateButtons();
        poll();
      }
    }

    async function endChat() {
      state.busy = true;
      updateButtons();
      stopPoll();
      try {
        const answer = await request("POST", "/visitor/end");
        if (answer.id !== null && (typeof answer.id !== "string" || !/^[0-9]{1,20}$/.test(answer.id))) {
          throw new Error("Missing end marker in chat server response");
        }
        if (typeof answer.id === "string" && later(answer.id, state.lastId)) state.lastId = answer.id;
        clearChat();
        input.value = "";
        resizeInput();
        say("Chat ended. Send a message to start a new one.", false);
        if (state.open) input.focus();
      } catch (error) {
        if (REFUSED_NOTE.has(error.code)) askToReload();
        else say("Could not end the chat. Please try again.");
      } finally {
        state.busy = false;
        updateButtons();
        poll();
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
    end.addEventListener("click", endChat);
    panel.addEventListener("keydown", (event) => {
      if (!options.standalone && event.key === "Escape") { setOpen(false); bubble.focus(); }
    });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); form.requestSubmit(); }
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const draft = input.value;
      const text = draft.trim();
      if (!text || send.disabled) return;
      if (await submit(text) && input.value === draft) {
        input.value = "";
        resizeInput();
      }
    });
    document.addEventListener("visibilitychange", () => poll());

    if (options.standalone) {
      // Opening a shared link on the current chat page changes only the fragment.
      window.addEventListener("hashchange", () => {
        if (new URLSearchParams(location.hash.slice(1)).get("signin")) location.reload();
      });
      const link = new URL(location.href);
      const signin = new URLSearchParams(link.hash.slice(1)).get("signin");
      if (signin) history.replaceState(null, "", link.pathname + link.search);
      const session = signin ? request("POST", "/visitor/session", { code: signin })
                             : request("GET", "/visitor/session");
      session.then(({ account }) => {
        if (account) {
          header.querySelector("h2").textContent = account;
          const logout = element("button", { type: "button", class: "end" }, "Sign out");
          logout.onclick = async () => {
            try {
              await request("POST", "/visitor/session", { code: "" });
              location.reload();
            } catch (error) { say(error.message); }
          };
          actions.prepend(logout);
        }
        begin();
      }).catch((error) => {
        state.refused = true;
        panel.hidden = false;
        input.disabled = send.disabled = true;
        say(error.message);
      });
      return;
    }
    begin();

    function begin() {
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
      if (options.standalone) setOpen(true);
      else poll();
    }
  }

  start();
})();
