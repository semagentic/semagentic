/* The Chat viewer keeps one rich reply open alongside the conversation. */
const { element, icon } = window.chatClient;

export function createViewer({ root, host, resizeInput }) {
  let current;
  function close() {
    if (!current) return;
    const { pane, divider, controller, trigger } = current;
    current = null;
    controller.abort();
    pane.remove();
    divider.remove();
    trigger.setAttribute("aria-expanded", "false");
    trigger.removeAttribute("aria-controls");
    resizeInput();
  }

  function open(title, trigger, large) {
    close();
    const pane = element("section", { class: "viewer", id: "viewer", "aria-label": title });
    const bar = element("header");
    const heading = element("h2", {}, title);
    const expand = element("button", { type: "button", class: "end expand" });
    const fullscreen = element("button", { type: "button", class: "end" }, "Fullscreen");
    const dismiss = element("button", { type: "button", class: "copy", title: "Close viewer", "aria-label": "Close viewer" });
    dismiss.append(icon("x"));
    const status = element("div", { role: "status" });
    const divider = element("div", { class: "viewer-divider", role: "separator", tabindex: "0",
      "aria-label": "Resize viewer", "aria-controls": pane.id, title: "Drag or use the arrow keys to resize" });
    const controller = new AbortController();
    current = { pane, divider, controller, trigger };
    trigger.setAttribute("aria-expanded", "true");
    trigger.setAttribute("aria-controls", pane.id);
    bar.append(heading, expand, fullscreen, dismiss);
    pane.append(bar, status);
    root.prepend(pane, divider);
    sizeViewer(host, current, expand, large, resizeInput);

    fullscreen.hidden = !document.fullscreenEnabled;
    fullscreen.onclick = async () => {
      try {
        if (pane.matches(":fullscreen")) await document.exitFullscreen();
        else await pane.requestFullscreen();
      } catch { status.textContent = "Fullscreen unavailable. Use Expand instead."; }
    };
    pane.onfullscreenchange = () => {
      fullscreen.textContent = pane.matches(":fullscreen") ? "Exit fullscreen" : "Fullscreen";
    };
    dismiss.onclick = () => {
      close();
      trigger.focus();
    };
    return { pane, status, signal: controller.signal, addControls: (...items) => expand.before(...items) };
  }
  return { open, close };
}

function sizeViewer(host, { pane, divider, controller, trigger }, expand, large, resizeInput) {
  let stacked, fraction, size, expanded;
  function layout(position) {
    const column = getComputedStyle(host).flexDirection === "column";
    const reorient = stacked !== column;
    if (reorient) fraction = undefined;
    stacked = column;
    const available = stacked ? host.clientHeight - divider.offsetHeight : host.clientWidth - divider.offsetWidth;
    if (available <= 0) return;
    const min = Math.min(stacked ? 180 : 320, available * 0.42);
    const max = Math.max(min, available - (stacked ? 235 : 320));
    const initial = stacked ? 0.46 : 0.60;
    const preferred = large ? (stacked ? 0.64 : 0.72) : initial;
    size = Math.round(Math.max(min, Math.min(max, position ?? available * (fraction ?? preferred))));
    if (position !== undefined) fraction = size / available;
    pane.style.flexBasis = size + "px";
    divider.setAttribute("aria-orientation", stacked ? "horizontal" : "vertical");
    divider.setAttribute("aria-valuemin", Math.round(min / available * 100));
    divider.setAttribute("aria-valuemax", Math.round(max / available * 100));
    divider.setAttribute("aria-valuenow", Math.round(size / available * 100));
    expand.hidden = max <= available * initial;
    expanded = size >= Math.round(Math.min(max, available * (initial + 0.05)));
    expand.textContent = expanded ? "Collapse" : "Expand";
    resizeInput();
    if (reorient) trigger.scrollIntoView({ block: "nearest" });
  }
  expand.onclick = () => {
    large = !expanded;
    fraction = undefined;
    layout();
  };
  divider.onpointerdown = (event) => {
    if (event.button !== 0 || !event.isPrimary) return;
    const start = size;
    divider.setPointerCapture(event.pointerId);
    divider.onpointermove = (move) => {
      if (move.pointerId !== event.pointerId) return;
      layout(start + (stacked ? move.clientY - event.clientY : move.clientX - event.clientX));
    };
  };
  divider.onlostpointercapture = () => { divider.onpointermove = null; };
  divider.onkeydown = (event) => {
    const back = stacked ? "ArrowUp" : "ArrowLeft";
    const forward = stacked ? "ArrowDown" : "ArrowRight";
    if (event.key === back) layout(size - 24);
    else if (event.key === forward) layout(size + 24);
    else if (event.key === "Home") layout(0);
    else if (event.key === "End") layout(Infinity);
    else return;
    event.preventDefault();
  };
  window.addEventListener("resize", () => layout(), { signal: controller.signal });
  layout();
}

export const viewerStyle = `
  .viewer { --inset: 16px; display: flex; flex-direction: column; min-width: 0; min-height: 0;
    container-type: inline-size; background: var(--surface-2); color: var(--text-primary); font: 14px/1.5 var(--font-sans); }
  .viewer ~ .panel { --inset: 10px; width: auto; height: auto; min-width: 0; min-height: 0; flex: 1; border: 0; }
  .viewer header { justify-content: flex-start; flex-wrap: wrap; padding-block: 9px; gap: 6px; }
  .viewer .end { padding: 4px 10px; }
  .viewer .copy { font-size: 18px; margin-left: auto; }
  .viewer [role=status]:not(:empty) { padding: 6px var(--inset); overflow-wrap: anywhere; }
  .viewer iframe { display: block; width: 100%; flex: 1; min-height: 0; border: 0; }
  .viewer:fullscreen .expand { display: none; }
  .viewer-divider { flex: 0 0 9px; display: grid; place-items: center; cursor: col-resize;
    touch-action: none; background: var(--surface-0); outline-offset: -2px; }
  .viewer-divider::before { content: ""; width: 3px; height: 42px; border-radius: 3px; background: var(--border-strong); }
  .viewer-divider:is(:hover, :active, :focus-visible)::before { background: var(--accent); }
  @container (max-width: 600px) {
    .viewer h2 { display: none; }
    .viewer header { padding: 7px 8px; gap: 5px; font-size: 13px; }
    .viewer .end { padding: 4px 6px; }
  }
  @container (max-width: 359px) {
    .viewer header { padding-inline: 5px; gap: 3px; font-size: 12px; }
    .viewer .end { padding-inline: 4px; }
  }
  @media (max-width: 740px) and (min-height: 481px), (max-width: 580px) {
    :host { flex-direction: column; }
    .viewer-divider { cursor: row-resize; }
    .viewer-divider::before { width: 42px; height: 3px; }
  }
`;
