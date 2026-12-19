/* A separate opaque host receives only one saved map over a private port. */
const { element, errorText } = window.chatClient;

export function mapPanel(message, id, settings, fetchContent, fresh) {
  message.classList.add("map");
  const controls = element("div", { class: "actions" });
  const toggle = element("button", { class: "end", type: "button" }, "Open interactive map");
  const expand = element("button", { class: "end", type: "button", hidden: "" }, "Expand");
  const fit = element("button", { class: "end", type: "button", hidden: "" }, "Fit map");
  const fullscreen = element("button", { class: "end", type: "button", hidden: "" }, "Fullscreen");
  const style = element("select", { class: "end", "aria-label": "Map style", hidden: "" });
  for (const name of ["Streets", "Satellite", "Dark"]) {
    style.append(element("option", { value: name.toLowerCase() }, name));
  }
  const credits = element("div", { class: "map-credits", hidden: "" });
  for (const [text, href] of [["© Mapbox", "https://www.mapbox.com/about/maps/"],
                             ["© OpenStreetMap", "https://www.openstreetmap.org/copyright"],
                             ["Improve this map", "https://apps.mapbox.com/feedback/"]]) {
    credits.append(element("a", { href, target: "_blank", rel: "noopener noreferrer" }, text));
  }
  const notice = "Opening this map requests data from Mapbox through the chat server.";
  const status = element("div", { role: "status" }, notice);
  controls.append(toggle, expand, fit, style, fullscreen);
  message.append(controls, status, credits);
  let current = null;
  function close() {
    if (!current) return;
    current.controller.abort();
    clearTimeout(current.timer);
    current.port?.close();
    current.frame?.remove();
    current = null;
    toggle.textContent = "Open interactive map";
    status.textContent = notice;
    expand.hidden = fit.hidden = style.hidden = fullscreen.hidden = credits.hidden = true;
    if (message.matches(":fullscreen")) document.exitFullscreen();
    message.classList.remove("expanded");
  }
  function resize(large) {
    message.classList.toggle("expanded", large);
    expand.textContent = large ? "Collapse" : "Expand";
    message.scrollIntoView({ block: "nearest" });
  }
  expand.onclick = () => resize(!message.classList.contains("expanded"));
  fit.onclick = () => current?.port?.postMessage({ fit: true });
  style.onchange = () => current?.port?.postMessage({ style: style.value });
  fullscreen.onclick = async () => {
    try {
      if (message.matches(":fullscreen")) await document.exitFullscreen();
      else await message.requestFullscreen();
    } catch { status.textContent = "Fullscreen unavailable. Use Expand instead."; }
  };
  message.onfullscreenchange = () => {
    fullscreen.textContent = message.matches(":fullscreen") ? "Exit fullscreen" : "Fullscreen";
  };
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
      if (!data.map) throw new Error("Invalid map");
      const frame = opening.frame = element("iframe", {
        title: "Map viewer", sandbox: "allow-scripts",
        referrerpolicy: "no-referrer", src: "map-host.html",
      });
      frame.addEventListener("load", () => {
        if (opening !== current) return;
        const channel = new MessageChannel();
        const port = opening.port = channel.port1;
        port.onmessage = async (event) => {
          if (opening !== current) return;
          if (event.data === "ready") {
            port.postMessage(data);
          } else if (event.data?.mounted) {
            clearTimeout(opening.timer);
            status.textContent = "";
            style.value = event.data.style;
            fit.hidden = style.hidden = credits.hidden = false;
            fullscreen.hidden = !document.fullscreenEnabled;
          } else if (event.data?.failed) {
            close();
            status.textContent = "Could not draw this map. Ask for a new route or a static map.";
          } else if (typeof event.data?.tile === "string" &&
                     /^(streets|satellite|dark)\/[0-9]{1,2}\/[0-9]{1,7}\/[0-9]{1,7}$/.test(event.data.tile)) {
            const request = event.data;
            try {
              const { image } = await fetchContent(id + "/tiles/" + request.tile, opening.controller.signal);
              if (opening === current) port.postMessage({ id: request.id, image });
            } catch (error) {
              if (opening !== current) return;
              status.textContent = errorText(error);
              port.postMessage({ id: request.id });
            }
          }
        };
        frame.contentWindow.postMessage("map", "*", [channel.port2]);
      }, { once: true });
      message.insertBefore(frame, credits);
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
  .map .map-credits { font-size: 12px; }
  .map .map-credits a { color: var(--text-accent); margin-right: 10px; display: inline-block; }
  .map select.end { color: var(--text-primary); background-color: var(--surface-0); }
  .msg.map:fullscreen { display: flex; flex-direction: column; padding: 12px; overflow: auto; }
  .map:fullscreen iframe { flex: 1; min-height: 160px; }
  .map [role=status] { font-size: 13px; color: var(--text-secondary); }
  .map iframe { display: block; width: 100%; height: clamp(260px, 42dvh, 460px); margin-block: 8px;
    border: 0; border-radius: var(--radius); background: var(--surface-0); }
  .map.expanded iframe { height: max(360px, 75dvh); }
`;
