/* Read-only Mapbox MCP Apps host for the editor. Viewer documents run only inside sandboxed frames. */
"use strict";

(function (global) {
  const APP_URI = "ui://mapbox/map-app/index.html";
  const PROTOCOL = "2026-01-26";
  const documents = new Map();
  const active = new Set();
  const CSP = [
    "default-src 'none'",
    "script-src 'unsafe-inline' https://api.mapbox.com",
    "style-src 'unsafe-inline' https://api.mapbox.com",
    "connect-src https://api.mapbox.com https://events.mapbox.com",
    "img-src data: blob: https://api.mapbox.com",
    "font-src https://api.mapbox.com",
    "worker-src blob:",
    "base-uri 'none'",
    "form-action 'none'",
  ].join("; ");

  function mapPayload(payload) {
    if (!payload || !Array.isArray(payload.selfFetch)) return payload;
    const selfFetch = payload.selfFetch.map((entry) => {
      if (!entry || entry.tool !== "directions" || !entry.params || entry.params.exclude !== "") return entry;
      // Directions accepts "" as no exclusions; its app validator requires omission.
      const params = { ...entry.params };
      delete params.exclude;
      return { ...entry, params };
    });
    return selfFetch.some((entry, i) => entry !== payload.selfFetch[i]) ? { ...payload, selfFetch } : payload;
  }

  function toolResult(result) {
    const structured = result && result.structuredContent;
    const payload = mapPayload(structured && structured.mapboxRender);
    const ui = result && result._meta && result._meta.ui;
    const uiPayload = mapPayload(ui && ui.payload);
    let normalized = result;
    if (structured && payload !== structured.mapboxRender) {
      normalized = { ...normalized, structuredContent: { ...structured, mapboxRender: payload } };
    }
    if (ui && uiPayload !== ui.payload) {
      normalized = { ...normalized, _meta: { ...result._meta, ui: { ...ui, payload: uiPayload } } };
    }
    return normalized;
  }

  function mapResource(resource) {
    const contents = resource.contents.map((item) => {
      if (item.mimeType !== "application/json" || typeof item.text !== "string") return item;
      const payload = JSON.parse(item.text);
      const normalized = mapPayload(payload);
      return normalized === payload ? item : { ...item, text: JSON.stringify(normalized) };
    });
    return contents.some((item, i) => item !== resource.contents[i]) ? { ...resource, contents } : resource;
  }

  async function loadDocument(app, load) {
    const key = app.tool + "/" + app.context;
    const cached = documents.get(key);
    if (cached && cached.expires > Date.now()) return cached.promise;
    const promise = load();
    documents.set(key, { promise, expires: Date.now() + 300000 });
    if (documents.size > 8) documents.delete(documents.keys().next().value);
    try {
      const result = await promise;
      if (!result || typeof result.html !== "string") throw new Error("The map app has no HTML document.");
      return result;
    } catch (error) {
      documents.delete(key);
      throw error;
    }
  }

  function panel(app, load) {
    const outer = document.createElement("div");
    outer.className = "mcp-app";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn";
    button.textContent = "Open interactive map";
    const status = document.createElement("div");
    status.setAttribute("role", "status");
    outer.append(button, status);
    if (app.error || app.uri !== APP_URI) {
      button.disabled = true;
      status.textContent = app.error || "This interactive app is not supported.";
      return outer;
    }
    let frame = null;
    let removeBridge = null;
    let generation = 0;
    function close() {
      generation += 1;
      if (removeBridge) removeBridge();
      removeBridge = null;
      if (frame) frame.remove();
      frame = null;
      active.delete(close);
      button.textContent = "Open interactive map";
      button.disabled = false;
      status.textContent = "";
    }
    button.addEventListener("click", async () => {
      if (frame) { close(); return; }
      const opening = ++generation;
      active.add(close);
      button.disabled = true;
      status.textContent = "Loading interactive map...";
      try {
        const resource = await loadDocument(app, load);
        if (opening !== generation || !outer.isConnected) return;
        frame = document.createElement("iframe");
        removeBridge = mount(frame, app, resource.html, status);
        outer.append(frame);
        button.textContent = "Close interactive map";
      } catch (error) {
        if (opening !== generation) return;
        status.textContent = "The interactive map could not be loaded: " + errorText(error);
        active.delete(close);
      } finally {
        if (opening === generation) button.disabled = false;
      }
    });
    return outer;
  }

  function mount(frame, app, html, status) {
    frame.title = "Interactive Mapbox map";
    frame.setAttribute("sandbox", "allow-scripts");
    frame.setAttribute("referrerpolicy", "no-referrer");
    frame.setAttribute("allow", "fullscreen");
    const disconnect = bridge(frame, app, status);
    frame.srcdoc = '<!doctype html><meta http-equiv="Content-Security-Policy" content="' + CSP + '">' + html;
    return disconnect;
  }

  function bridge(frame, app, status) {
    let initialized = false;
    let closed = false;
    const fullscreen = document.fullscreenEnabled && typeof frame.requestFullscreen === "function";
    let modes = ["inline"];
    const mode = () => document.fullscreenElement === frame ? "fullscreen" : "inline";
    function changed() {
      if (initialized) notify("ui/notifications/host-context-changed", { displayMode: mode() });
    }
    async function display(id, requested) {
      // Browser activation is required to enter fullscreen. Denials leave the actual mode unchanged.
      try {
        if (requested === "fullscreen" && modes.includes(requested) && !document.fullscreenElement &&
            navigator.userActivation?.isActive) await frame.requestFullscreen();
        if (requested === "inline" && mode() === "fullscreen") await document.exitFullscreen();
      } catch { /* Report the browser's current mode. */ }
      send({ id, result: { mode: mode() } });
    }
    const timer = setTimeout(() => {
      status.textContent = "The map application did not initialize. Close it and try again.";
    }, 20000);
    function send(message) {
      if (!closed && frame.contentWindow) frame.contentWindow.postMessage({ jsonrpc: "2.0", ...message }, "*");
    }
    function notify(method, params) { send({ method, params }); }
    function receive(event) {
      // A sandbox without allow-same-origin has an opaque ("null") origin.
      if (event.source !== frame.contentWindow || event.origin !== "null") return;
      const message = event.data;
      if (!message || message.jsonrpc !== "2.0" || typeof message.method !== "string") return;
      const { id, method } = message;
      const params = message.params || {};
      const request = typeof id === "number" || typeof id === "string";
      const fail = (text) => { if (request) send({ id, error: { code: -32602, message: text } }); };
      if (method === "ui/initialize" && request) {
        if (params.protocolVersion !== PROTOCOL) { fail("Unsupported MCP Apps protocol version."); return; }
        initialized = true;
        const offered = params.appCapabilities?.availableDisplayModes;
        modes = fullscreen && (!offered || (Array.isArray(offered) && offered.includes("fullscreen")))
          ? ["inline", "fullscreen"] : ["inline"];
        clearTimeout(timer);
        status.textContent = "";
        send({ id, result: {
          protocolVersion: PROTOCOL,
          hostInfo: { name: "semagentic", version: "0.1" },
          hostCapabilities: { serverResources: {} },
          hostContext: { displayMode: mode(), availableDisplayModes: modes },
        } });
      } else if (!initialized) {
        fail("Initialize the map application first.");
      } else if (method === "ui/notifications/initialized") {
        notify("ui/notifications/tool-result", toolResult(app.result));
      } else if (method === "ui/request-display-mode" && request) {
        display(id, params.mode);
      } else if (method === "resources/read" && request) {
        if (typeof params.uri !== "string" || !Object.hasOwn(app.resources || {}, params.uri)) {
          fail("This resource is not in the saved map. Regenerate the map to obtain fresh data.");
        } else {
          try {
            send({ id, result: mapResource(app.resources[params.uri]) });
          } catch (error) {
            if (!(error instanceof SyntaxError)) throw error;
            fail("The saved map resource contains invalid JSON. Regenerate the map.");
          }
        }
      } else if (method === "ui/notifications/size-changed") {
        if (Number.isFinite(params.height)) frame.style.height = Math.min(900, Math.max(240, params.height)) + "px";
      } else if (request) {
        send({ id, error: { code: -32601, message: "This map host is read-only; this operation is not supported." } });
      }
    }
    global.addEventListener("message", receive);
    if (fullscreen) document.addEventListener("fullscreenchange", changed);
    return () => {
      closed = true;
      clearTimeout(timer);
      global.removeEventListener("message", receive);
      if (fullscreen) document.removeEventListener("fullscreenchange", changed);
    };
  }

  global.mcpApps = {
    mount,
    panel,
    clear() {
      for (const close of [...active]) close();
      documents.clear();
    },
  };
})(typeof window === "undefined" ? globalThis : window);
