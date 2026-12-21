/* A separate opaque host receives only one saved map over a private port. */
const { element, errorText } = window.chatClient;

export function mapPanel(message, id, settings, fetchContent, fresh, viewer) {
  message.classList.add("map");
  const controls = element("div", { class: "actions" });
  const toggle = element("button", { class: "end", type: "button", "aria-expanded": "false" }, "Open interactive map");
  const notice = "Opening this map requests data from Mapbox through the chat server.";
  const note = element("div", { role: "status" }, notice);
  controls.append(toggle);
  message.append(controls, note);
  toggle.onclick = async () => {
    if (toggle.getAttribute("aria-expanded") === "true") return viewer.close();
    toggle.textContent = "Close interactive map";
    note.textContent = "";
    const { pane, status, signal, addControls } = viewer.open("Interactive map", toggle, settings.mapSize === "large");
    status.textContent = "Loading interactive map…";
    function fail(reason) {
      viewer.close();
      note.textContent = reason;
    }
    const timer = setTimeout(() => fail("Map timed out. Try again or ask for a static map."), 50000);
    signal.addEventListener("abort", () => {
      clearTimeout(timer);
      toggle.textContent = "Open interactive map";
      note.textContent = notice;
    });

    const fit = element("button", { class: "end", type: "button", hidden: "" }, "Fit map");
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
    addControls(fit, style);
    pane.append(credits);
    try {
      const data = await fetchContent(id, signal);
      if (signal.aborted) return;
      if (!data.map) throw new Error("Invalid map");
      const frame = element("iframe", {
        title: "Map viewer", sandbox: "allow-scripts",
        referrerpolicy: "no-referrer", src: "map-host.html",
      });
      frame.addEventListener("load", () => {
        if (signal.aborted) return;
        const channel = new MessageChannel();
        const port = channel.port1;
        signal.addEventListener("abort", () => port.close());
        fit.onclick = () => port.postMessage({ fit: true });
        style.onchange = () => port.postMessage({ style: style.value });
        port.onmessage = async (event) => {
          if (signal.aborted) return;
          if (event.data === "ready") {
            port.postMessage(data);
          } else if (event.data?.mounted) {
            clearTimeout(timer);
            status.textContent = "";
            style.value = event.data.style;
            fit.hidden = style.hidden = credits.hidden = false;
          } else if (event.data?.failed) {
            fail("Could not draw this map. Ask for a new route or a static map.");
          } else if (typeof event.data?.tile === "string" &&
                     /^(streets|satellite|dark)\/[0-9]{1,2}\/[0-9]{1,7}\/[0-9]{1,7}$/.test(event.data.tile)) {
            const request = event.data;
            try {
              const { image } = await fetchContent(id + "/tiles/" + request.tile, signal);
              if (!signal.aborted) port.postMessage({ id: request.id, image });
            } catch (error) {
              if (signal.aborted) return;
              status.textContent = errorText(error);
              port.postMessage({ id: request.id });
            }
          }
        };
        frame.contentWindow.postMessage("map", "*", [channel.port2]);
      }, { once: true });
      pane.insertBefore(frame, credits);
    } catch (error) {
      if (signal.aborted) return;
      fail(errorText(error));
    }
  };
  if (fresh && settings.open === "auto" && !document.hidden) toggle.click();
}

export const mapStyle = `
  .msg.map { width: 100%; max-width: none; background: var(--surface-1); border: 1px solid var(--border); }
  .map .actions { margin-block: 8px; flex-wrap: wrap; }
  .map-credits { font-size: 12px; padding: 4px 8px; }
  .map-credits a { color: var(--text-accent); margin-right: 10px; display: inline-block; }
  .viewer select.end { color: var(--text-primary); background-color: var(--surface-0); }
  .map [role=status] { font-size: 13px; color: var(--text-secondary); }
  .map:has([aria-expanded=true]) { border-color: var(--text-accent); }
`;
