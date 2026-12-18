/* A separate opaque host receives only one saved map over a private port. */
const { element, errorText } = window.chatClient;

export function mapPanel(message, id, settings, fetchContent, fresh) {
  message.classList.add("map");
  const controls = element("div", { class: "actions" });
  const toggle = element("button", { class: "end", type: "button" }, "Open interactive map");
  const expand = element("button", { class: "end", type: "button", hidden: "" }, "Expand");
  const status = element("div", { role: "status" }, "Opening connects to Mapbox.");
  controls.append(toggle, expand);
  message.append(controls, status);
  let current = null;
  function close() {
    if (!current) return;
    current.controller.abort();
    clearTimeout(current.timer);
    current.port?.close();
    current.frame?.remove();
    current = null;
    toggle.textContent = "Open interactive map";
    status.textContent = "Opening connects to Mapbox.";
    expand.hidden = true;
    message.classList.remove("expanded");
  }
  function resize(large) {
    message.classList.toggle("expanded", large);
    expand.textContent = large ? "Collapse" : "Expand";
    message.scrollIntoView({ block: "nearest" });
  }
  expand.onclick = () => resize(!message.classList.contains("expanded"));
  toggle.onclick = async () => {
    if (current) { close(); return; }
    const opening = current = { controller: new AbortController() };
    toggle.textContent = "Close interactive map";
    status.textContent = "Loading interactive map…";
    opening.timer = setTimeout(() => {
      close();
      status.textContent = "Map timed out. Try again or ask for a static map.";
    }, 50000);
    try {
      const data = await fetchContent(id, opening.controller.signal);
      if (opening !== current || !message.isConnected) return;
      if (typeof data.html !== "string" || !data.result || !data.resources) throw new Error("Invalid map");
      const frame = opening.frame = element("iframe", {
        title: "Map viewer", sandbox: "allow-scripts", allow: "fullscreen",
        referrerpolicy: "no-referrer", src: "map-host.html",
      });
      frame.addEventListener("load", () => {
        if (opening !== current) return;
        const channel = new MessageChannel();
        const port = opening.port = channel.port1;
        port.onmessage = (event) => {
          if (opening !== current) return;
          if (event.data === "ready") {
            port.postMessage(data);
          } else if (typeof event.data?.status === "string") {
            clearTimeout(opening.timer);
            status.textContent = event.data.status;
          }
        };
        frame.contentWindow.postMessage("map", "*", [channel.port2]);
      }, { once: true });
      message.append(frame);
      expand.hidden = false;
      resize(settings.mapSize === "large");
    } catch (error) {
      if (opening !== current) return;
      close();
      status.textContent = errorText(error);
    }
  };
  if (fresh && settings.open === "auto" && !document.hidden) toggle.click();
  return close;
}

export const mapStyle = `
  .msg.map { width: 100%; max-width: none; background: var(--surface-1); border: 1px solid var(--border); }
  .map .actions { margin-block: 8px; flex-wrap: wrap; }
  .map [role=status] { font-size: 13px; color: var(--text-secondary); }
  .map iframe { display: block; width: 100%; height: clamp(260px, 42dvh, 460px); margin-block: 8px;
    border: 0; border-radius: var(--radius); background: var(--surface-0); }
  .map.expanded iframe { height: max(360px, 75dvh); }
`;
