/* A call belongs to this tab. The chat cookie and the server choose its destination. */
const { icon, errorText, ProtocolError } = window.chatClient;

export function callControls({ end: button, endChat, input, request, say, showActivity, poll,
                               updateButtons, resizeInput }, rates) {
  button.className = "call";
  let current = null;
  let retryEnd = false;

  function update(state) {
    const label = current ? "Hang up" : retryEnd ? "Retry ending chat" : "Call";
    if (button.textContent !== label) {
      button.replaceChildren(icon(current ? "phone" : retryEnd ? "stop" : "microphone"), label);
      button.classList.toggle("calling", Boolean(current));
      input.placeholder = current ? "Type a message…" : "Press Call or type /invite CODE";
      if (!input.value) resizeInput();
    }
    button.disabled = state.refused || (!current && (!state.loaded || state.busy));
    return current ? (current.started ? "on a call" : "connecting call") : "";
  }

  function close() {
    retryEnd = false;
    const call = current;
    if (!call) return;
    current = null;
    showActivity("");
    clearTimeout(call.timer);
    call.controller.abort();
    call.socket?.close();
    call.audio.close();
    updateButtons();
  }

  button.onclick = async () => {
    if (current || retryEnd) {
      close();
      retryEnd = await endChat() === false;
      updateButtons();
      return;
    }
    say("");
    const call = current = { started: false, controller: new AbortController() };
    updateButtons();
    call.audio = new VoiceCall(null, (data) => {
      const socket = call.socket;
      if (call.started && socket.readyState === WebSocket.OPEN && socket.bufferedAmount < 64000) socket.send(data);
    }, rates);

    function fail(error, fallback) {
      if (current !== call) return;
      close();
      say(errorText(error, fallback));
    }

    try {
      await call.audio.open();
      if (current !== call) return;
      for (const track of call.audio.stream.getTracks()) {
        track.onended = () => fail(null, "The microphone disconnected. Press Call to try again.");
      }
      call.timer = setTimeout(() => fail(null, "The call did not connect. Please try again."), 30000);
      // Establish the chat cookie before opening the socket.
      await request("POST", "/visitor/call", null, call.controller.signal);
      if (current !== call) return;
      const url = new URL("api/visitor/call", document.baseURI);
      url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
      const socket = call.socket = new WebSocket(url);
      socket.onopen = () => { if (current === call) poll(); };
      socket.onclose = () => fail(null, "The call disconnected. Press Call to try again.");
      socket.onmessage = (event) => {
        if (current !== call) return;
        try {
          const frame = JSON.parse(event.data);
          if (frame.error) throw ProtocolError.fromReply(frame);
          if (frame.ended) {
            close();
            say("Call ended.", false);
          } else if (frame.started) {
            clearTimeout(call.timer);
            call.started = true;
            updateButtons();
          } else if (typeof frame.activity === "string") showActivity(frame.activity);
          else if (frame.clear) call.audio.silence();
          else if (frame.data) call.audio.play(frame.data);
        } catch (error) {
          fail(error, "Could not play the call. Please try again.");
        }
      };
    } catch (error) {
      fail(error, error.name === "NotAllowedError"
        ? "Allow microphone access in your browser, then press Call again."
        : "Could not start the call. Check your microphone and browser settings.");
    }
  };
  function canSend(text) {
    if (current?.started || /^\/(invite|start)\s+\S+$/i.test(text)) return true;
    say("Press Call to start talking. You can send this message once connected.", false);
    return false;
  }

  return { close, update, canSend };
}
