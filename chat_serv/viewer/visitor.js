/* The Chat viewer owns sessions, preferences and rich reply presentation. */
import { preferences, settingsStyle } from "./settings.js";
import { mapPanel, mapStyle } from "./maps.js";
import { callControls } from "./call.js";
import { createViewer, viewerStyle } from "./viewer.js";

const { mount, element, errorText } = window.chatClient;

const PAGE_STYLE = `
  :host { position: fixed; inset: 0; height: 100dvh; display: flex; background: var(--surface-0); }
  .panel { --inset: 18px; position: static; margin-inline: auto; width: min(1200px, 100% - 48px);
    height: 100dvh; background: var(--surface-2); border-block: none; border-radius: 0;
    box-shadow: none; padding-bottom: max(10px, env(safe-area-inset-bottom)); }
  header { flex: none; padding: 12px var(--inset); gap: 10px; border-bottom-width: .5px; }
  header > svg { font-size: 17px; color: var(--text-muted); }
  h2 { flex: 1; font-size: 19px; line-height: 25px; }
  .copy { display: flex; align-items: center; background: none; border: 0; border-radius: 5px;
    font-size: 17px; color: var(--text-muted); padding: 4px; cursor: pointer; }
  header .copy:hover:not(:disabled) { background: var(--ghost-hover); color: var(--text-accent); }
  :host([data-custom-color]) header svg { color: var(--on-accent); }
  .log, form, footer, .status, .activity { margin-inline: var(--inset); }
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
  .activity { flex: none; height: 26px; padding-inline: 12px; color: var(--text-secondary);
    font: 13px/20px var(--font-sans); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .activity:empty { visibility: hidden; }
  @media (prefers-reduced-motion: no-preference) {
    .activity span { animation: activity-dots 2.4s ease-in-out infinite; }
    @keyframes activity-dots { 50% { opacity: .55; } }
  }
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
  footer .call { display: flex; align-items: center; gap: 5px; padding: 5px 12px; cursor: pointer;
    border-radius: var(--radius); border: .5px solid transparent; font: 500 14px var(--font-sans);
    background: var(--accent); color: var(--on-accent); }
  footer .call:not(.calling):hover:not(:disabled) { background: var(--accent-hover); }
  footer .call:disabled { cursor: default; opacity: .6; }
  footer .call.calling { background: var(--text-danger); color: var(--surface-2); }
  footer .call.calling:hover { opacity: .9; }
  footer .call.calling svg { transform: rotate(135deg); }
  footer .call svg { font-size: 16px; }
  footer:has(.call) .chat-state { margin-right: auto; }
  @media (max-width: 540px) {
    .panel { width: calc(100% - 16px); }
  }
  @media (max-width: 540px), (max-height: 440px) {
    .panel { --inset: 8px; padding-bottom: env(safe-area-inset-bottom); }
    header { padding: 10px 14px; }
    .log { padding: 16px 6px 10px; }
    .activity { padding-inline: 6px; }
    form, footer { padding-inline: 6px; }
    textarea { font-size: 16px; }
  }
`;

let settings;
let fetchContent;
let viewer;
const sessions = typeof BroadcastChannel === "function" ? new BroadcastChannel(location.pathname) : null;

function clear() {
  page.call?.close();
  viewer?.close();
}

function reload() {
  clear();
  location.reload();
}

async function start(client) {
  const { host, root, actions, header, request, say, resizeInput } = client;
  window.addEventListener("hashchange", () => {
    if (new URLSearchParams(location.hash.slice(1)).get("signin")) reload();
  });
  window.addEventListener("pagehide", clear);
  window.addEventListener("pageshow", (event) => { if (event.persisted) reload(); });
  if (sessions) sessions.onmessage = reload;
  const link = new URL(location.href);
  const signin = new URLSearchParams(link.hash.slice(1)).get("signin");
  if (signin) history.replaceState(null, "", link.pathname + link.search);
  const session = signin ? await request("POST", "/visitor/session", { code: signin })
                         : await request("GET", "/visitor/session");
  if (signin) sessions?.postMessage("changed");
  if (session.account) {
    header.querySelector("h2").textContent = session.account;
    const logout = element("button", { type: "button", class: "end" }, "Sign out");
    logout.onclick = async () => {
      page.call?.close();
      try {
        await request("POST", "/visitor/session", { code: "" });
        sessions?.postMessage("changed");
        reload();
      } catch (error) { say(errorText(error)); }
    };
    actions.prepend(logout);
  }
  const maps = session.capabilities?.interactive_maps === true;
  if (maps) viewer = createViewer(client);
  settings = await preferences(host, root, actions, session.account, maps, resizeInput);
  if (session.capabilities?.voice) page.call = callControls(client, session.capabilities.voice);
  fetchContent = (id, signal) => request("GET", "/visitor/content/" + id, null, signal);
  return session.task_name;
}

function render(message, content, fresh) {
  if (content?.type !== "mapbox" || !/^m_[a-f0-9]{32}$/.test(content.id)) return;
  if (viewer) mapPanel(message, content.id, settings, fetchContent, fresh, viewer);
  else message.append(element("p", {}, "Interactive maps are off. Ask for a static map."));
}

const page = { start, render, clear, sendOnEnter: () => settings.enter === "send",
  style: (base) => base + PAGE_STYLE + settingsStyle + viewerStyle + mapStyle };
mount({ api: new URL("api", document.baseURI).pathname, title: "Chat viewer", page });
