/* Only these local presentation preferences may be restored from browser storage. */
const { element, icon } = window.chatClient;
const choices = {
  theme: ["Appearance", { system: "System", light: "Light", dark: "Dark" }],
  size: ["Text size", { normal: "Standard", large: "Large", larger: "Extra large" }],
  spacing: ["Spacing", { normal: "Comfortable", compact: "Compact" }],
  enter: ["Enter key", { send: "Send message", newline: "New line" }],
  open: ["Interactive maps", { auto: "Open automatically", manual: "Open on click" }],
  mapSize: ["Map size", { normal: "Standard", large: "Large" }],
};

export async function preferences({ host, root, actions, resizeInput }, { account, semagentic_version }, maps) {
  const scope = account ? await crypto.subtle.digest("SHA-256", new TextEncoder().encode(account)) : null;
  const key = "chat.v1/" + location.pathname + (scope ? new Uint8Array(scope).join("-") : "guest");
  const settings = {};
  const inputs = {};
  const dialog = element("dialog", { "aria-labelledby": "settings-title" });
  dialog.append(element("h2", { id: "settings-title" }, "Chat settings"));
  const note = element("p", { role: "status" });
  const open = element("button", { type: "button", class: "copy", "aria-label": "Chat settings", title: "Chat settings" });
  open.append(icon("settings"));
  actions.append(open);
  root.append(dialog);
  open.onclick = () => dialog.showModal();

  function apply(values) {
    for (const [name, input] of Object.entries(inputs)) {
      const options = choices[name][1];
      const value = values?.[name];
      settings[name] = typeof value === "string" && Object.hasOwn(options, value) ? value : Object.keys(options)[0];
      input.value = settings[name];
    }
    host.dataset.theme = settings.theme;
    host.dataset.size = settings.size;
    host.dataset.spacing = settings.spacing;
    resizeInput();
  }

  function save(values) {
    apply(values);
    try {
      if (values) localStorage.setItem(key, JSON.stringify(settings));
      else localStorage.removeItem(key);
      note.textContent = "";
    } catch {
      note.textContent = "Browser storage is unavailable. Changes apply to this tab.";
    }
  }

  for (const [name, [label, options]] of Object.entries(choices)) {
    if (!maps && (name === "open" || name === "mapSize")) continue;
    const row = element("label", {}, label);
    const select = inputs[name] = element("select", { "aria-label": label });
    for (const [value, text] of Object.entries(options)) select.append(element("option", { value }, text));
    select.onchange = () => save({ ...settings, [name]: select.value });
    row.append(select);
    dialog.append(row);
  }
  const reset = element("button", { class: "end" }, "Reset settings");
  const done = element("button", { class: "end" }, "Done");
  reset.onclick = () => save(null);
  done.onclick = () => dialog.close();
  const buttons = element("div", { class: "actions" });
  buttons.append(reset, done);
  const about = element("section", { "aria-labelledby": "about-title" });
  const version = element("div", { class: "version" }, "Semagentic server version");
  version.append(element("code", {}, semagentic_version || "Unavailable"));
  about.append(element("h3", { id: "about-title" }, "About"), version);
  dialog.append(note, about, buttons);
  let saved;
  try { saved = JSON.parse(localStorage.getItem(key)); } catch { /* Use defaults. */ }
  apply(saved);
  return settings;
}

export const settingsStyle = `
  :host([data-theme=light]) { color-scheme: light; }
  :host([data-theme=dark]) { color-scheme: dark; }
  :host([data-size=large]) .msg, :host([data-size=large]) textarea { font-size: 17px; }
  :host([data-size=larger]) .msg, :host([data-size=larger]) textarea { font-size: 20px; }
  :host([data-spacing=compact]) .log { gap: 4px; padding-block: 8px; }
  :host([data-spacing=compact]) .msg { line-height: 1.35; padding-block: 3px; }
  dialog { width: min(416px, 94vw); padding: 20px; color: var(--text-primary); background: var(--surface-2);
    border: 1px solid var(--border); border-radius: 12px; font: 14px/1.5 var(--font-sans); }
  dialog::backdrop { background: #0006; }
  dialog label, dialog .version { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 4px; margin-block: 14px; }
  dialog h3 { border-top: 1px solid var(--border); padding-top: 12px; margin: 0; font-size: 15px; font-weight: 500; }
  dialog .version { margin-block: 6px 28px; }
  dialog .version code { font-family: var(--font-mono); overflow-wrap: anywhere; }
  dialog select { font: inherit; background: var(--surface-1); color: inherit; border: 1px solid var(--border-strong);
    border-radius: 6px; padding: 5px; width: 12em; }
  dialog p { color: var(--text-muted); font-size: 13px; }
  dialog .actions { justify-content: space-between; }
  @media (max-width: 360px) {
    dialog { padding: 14px; }
    dialog label { margin-block: 10px; }
  }
`;
