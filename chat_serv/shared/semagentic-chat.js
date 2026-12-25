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
  const PROTOCOL_VERSION = "0.1.0rc2";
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

  /** Skip quick replies and coalesce changes while the current label is still being read. */
  function activityUpdates(render) {
    let latest = "", displayed = "", timer = null;

    function update() {
      timer = null;
      if (latest === displayed) return;
      displayed = latest;
      render(displayed);
      if (displayed) timer = setTimeout(update, 1500);
    }

    return (label) => {
      if (label === latest) return;
      latest = label;
      if (!label) {
        clearTimeout(timer);
        update();
      } else if (timer === null) {
        if (displayed) update();
        else timer = setTimeout(update, 500);
      }
    };
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { renderMarkdown, safeLink, later, imagePath, activityUpdates };
    return;
  }

  /* -- the bubble --------------------------------------------------------- */

  const DARK_THEME = `
        --surface-0: #121211; --surface-1: #1a1a19; --surface-2: #222221;
        --border: rgba(255,255,255,.10); --border-strong: rgba(255,255,255,.20);
        --text-primary: #e8e8e4; --text-secondary: #bdbdb7; --text-danger: #f09595;
        --text-accent: #85b7eb; --bg-accent: #0c447c; --accent: #378add;
        --text-muted: #92928c; --text-success: #97c459; --text-warning: #ef9f27; --bg-danger: #791f1f;
        --accent-hover: #5ea0e4; --ghost-hover: rgba(255,255,255,.065);
`;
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
      :host(:not([data-theme="light"])) { ${DARK_THEME} }
    }
    :host([data-theme="dark"]) { ${DARK_THEME} }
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
    microphone: "M9 5a3 3 0 0 1 6 0v5a3 3 0 0 1 -6 0z M5 10a7 7 0 0 0 14 0 M8 21h8 M12 17v4",
    phone: "M5 4h4l2 5l-2.5 1.5a11 11 0 0 0 5 5l1.5 -2.5l5 2v4a2 2 0 0 1 -2 2a16 16 0 0 1 -15 -15a2 2 0 0 1 2 -2",
    settings: "M4 6h16 M4 12h16 M4 18h16 M8 4v4 M16 10v4 M10 16v4",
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

  class ProtocolError extends Error {
    static fromReply(reply, status) {
      const error = new ProtocolError(reply.error || "HTTP " + status);
      error.status = status;
      error.code = reply.code;
      return error;
    }
  }

  function errorText(error, fallback = "Cannot reach the chat server. Please try again.") {
    return error instanceof ProtocolError ? error.message : fallback;
  }

  function mount(options) {
    const page = options.page;
    const host = element("div", { "data-semagentic-chat": "" });
    if (options.color) {
      host.style.setProperty("--accent", options.color);
      host.setAttribute("data-custom-color", "");
    }
    document.body.appendChild(host);
    const root = host.attachShadow({ mode: "open" });
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(page ? page.style(STYLE) : STYLE);
    root.adoptedStyleSheets = [sheet];

    if (page) host.setAttribute("data-standalone", "");
    const bubble = element("button", {
      class: "bubble " + options.side, type: "button", "aria-label": "Open chat",
      "aria-expanded": "false", "aria-controls": "semagentic-chat-panel",
    });
    bubble.appendChild(icon("chat"));
    const dot = element("span", { class: "dot", hidden: "" });
    bubble.appendChild(dot);

    const panel = element("section", {
      class: page ? "panel" : "panel " + options.side, id: "semagentic-chat-panel", role: "dialog",
      "aria-label": options.title, hidden: "",
    });
    const header = element("header");
    const resize = element("button", { class: "resize", type: "button", "aria-label": "Resize chat with arrow keys",
      title: "Drag to resize" });
    const actions = element("div", { class: "actions" });
    const end = element("button", { class: "end", type: "button", disabled: "" });
    const close = element("button", { class: "close", type: "button", "aria-label": "Hide chat" }, "×");
    header.append(page ? icon("chat") : resize, element("h2", {}, options.title), actions);
    const log = element("div", { class: "log", role: "log", "aria-live": "polite" });
    const greeting = options.greeting ? element("p", { class: "greeting" }, options.greeting) : null;
    if (greeting) log.appendChild(greeting);
    const status = element("p", { class: "status", role: "status", hidden: "" });
    const activity = page && element("div", { class: "activity", role: "status", "aria-atomic": "true" });
    const showActivity = page && activityUpdates((label) => {
      if (label) activity.replaceChildren(label, element("span", { "aria-hidden": "true" }, "…"));
      else activity.replaceChildren();
    });
    const form = element("form");
    const input = element("textarea", {
      rows: page ? "1" : "2", maxlength: String(MAX_MESSAGE_CHARS),
      placeholder: page ? "Type a message…" : "Type a message", "aria-label": "Message",
    });
    const send = element("button", { class: "send", type: "submit" });
    form.append(input, send);
    panel.append(header, log, status, form);
    const chatState = element("span", { class: "chat-state busy", role: "status" }, "connecting");
    const copy = element("button", { class: "copy", type: "button", hidden: "" });
    let agentLabel = "Assistant";
    let copyTimer;
    if (page) {
      status.before(activity);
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
      window.addEventListener("resize", resizeInput);
      copy.addEventListener("click", copyConversation);
    } else {
      end.textContent = "End chat";
      send.textContent = "Send";
      actions.append(end, close);
      root.append(bubble);
    }
    root.append(panel);

    const state = { open: false, loaded: false, lastId: null, activityId: "", active: false, busy: false, refused: false,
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
      if (!page || panel.hidden) return;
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
        if (message.classList.contains("map")) return agentLabel + "\n[Interactive map]";
        const image = message.querySelector("img");
        return image ? agentLabel + "\n" + (image.alt || "[Image]") : message.innerText;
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
      if (page) {
        stopPoll();
        clearChat();
        input.value = "";
        input.disabled = send.disabled = true;
      }
      say("Please reload the page to keep chatting.");
    }

    function updateButtons() {
      send.disabled = state.busy || state.refused;
      if (!page?.call) end.disabled = state.busy || !state.active;
      if (page) {
        const label = page.call?.update(state) ||
          (state.busy ? "working" : !state.loaded ? "connecting" : state.active ? "waiting" : "new");
        if (chatState.textContent !== label) chatState.textContent = label;
        chatState.classList.toggle("busy", state.busy || !state.loaded);
      }
    }

    function clearChat() {
      state.activityId = "";
      if (page) {
        showActivity("");
        page.clear();
      }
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
      if (!response.ok) {
        const error = ProtocolError.fromReply(answer, response.status);
        if (page && state.open && (response.status === 403 || REFUSED_NOTE.has(error.code))) askToReload();
        throw error;
      }
      return answer;
    }

    function show(item) {
      if (!item || typeof item.id !== "string" || !later(item.id, state.lastId)) return;
      state.lastId = item.id;
      if (item.type === "end") { clearChat(); return; }
      state.active = true;
      const fromAgent = item.from === "agent";
      const message = element("div", { class: "msg " + (fromAgent ? "agent" : "visitor") });
      if (page && fromAgent) message.appendChild(element("div", { class: "msg-label" }, agentLabel));
      const image = fromAgent && item.image ? imagePath(options.api, item.id) : null;
      if (image) {
        const alt = String(item.image.alt || "");
        const open = element("a", { href: image, target: "_blank", rel: "noopener noreferrer" });
        open.appendChild(element("img", { src: image, alt, title: alt, loading: "lazy" }));
        message.appendChild(open);
      } else if (fromAgent) message.append(...renderMarkdown(document, item.text));
      else message.textContent = String(item.text || "");
      log.appendChild(message);
      if (page && fromAgent) page.render(message, item.content, state.loaded);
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
        let query = state.lastId === null ? "" : "?after=" + state.lastId + (watching() ? "&wait=" + WAIT_SECONDS : "");
        // Voice activity arrives on the socket belonging to the calling tab.
        if (page && !page.call) query += (query ? "&" : "?") + "activity=" + state.activityId;
        const answer = await request("GET", "/visitor/chat" + query, null, controller.signal);
        if (state.controller !== controller) return;
        (answer.items || []).forEach(show);
        if (page && !page.call) {
          if (watching() && (answer.items?.length || (answer.activity_id || "") !== state.activityId)) interval = 150;
          state.activityId = answer.activity_id || "";
          showActivity(answer.activity || "");
        }
        state.loaded = true;
        updateButtons();
        if (status.dataset.reach) say("");
      } catch (error) {
        if (error.name === "AbortError" || state.controller !== controller) return;
        if (REFUSED_NOTE.has(error.code)) { askToReload(); return; }
        if (page && !page.call) showActivity("");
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

    let sending = null;
    async function endChat() {
      // Hang up releases the mic immediately. Put the end marker after any typed message in flight.
      if (sending) await sending;
      if (state.refused) return;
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
        say(page?.call ? "Chat ended. Press Call to start a new one." : "Chat ended. Send a message to start a new one.", false);
        if (state.open) input.focus();
      } catch (error) {
        if (REFUSED_NOTE.has(error.code)) askToReload();
        else {
          say("Could not end the chat. Please try again.");
          return false;
        }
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
        resizeInput();
        input.focus();
      }
      poll();
    }

    bubble.addEventListener("click", () => setOpen(!state.open));
    close.addEventListener("click", () => { setOpen(false); bubble.focus(); });
    end.onclick = endChat;
    panel.addEventListener("keydown", (event) => {
      if (!page && event.key === "Escape") { setOpen(false); bubble.focus(); }
    });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && (!page || page.sendOnEnter())) { event.preventDefault(); form.requestSubmit(); }
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const draft = input.value;
      const text = draft.trim();
      if (!text || send.disabled) return;
      if (page?.call && !page.call.canSend(text)) return;
      sending = submit(text);
      if (await sending && input.value === draft) {
        input.value = "";
        resizeInput();
      }
      sending = null;
    });
    document.addEventListener("visibilitychange", () => { if (state.loaded || state.open) poll(); });

    if (page) {
      page.start({ host, root, actions, header, request, say, showActivity, resizeInput,
                   end, endChat, input, poll, updateButtons }).then(begin).catch((error) => {
        state.refused = true;
        panel.hidden = false;
        input.disabled = send.disabled = true;
        say(errorText(error));
      });
    } else begin();

    function begin(taskName) {
      if (taskName) agentLabel = taskName;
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
      if (page) setOpen(true);
      else poll();
    }
  }

  if (document.currentScript?.dataset.core !== undefined) {
    window.chatClient = { mount, element, icon, errorText, ProtocolError };
  } else start();
})();
