/* A voice call, as far as the page goes: the microphone and the speaker.
 *
 * The session with the model is held by the task's runtime, in its container.
 * This file captures audio and plays what comes back, and everything it sends
 * goes through root to that runtime. What is said appears in the chat as events.
 */

"use strict";

// Enough for the first chunk to be scheduled before its start time has passed.
const VOICE_PLAY_LEAD_SECONDS = 0.03;
const MIC_NOT_ALLOWED =
  "The call did not start because the microphone was not allowed. Press Call to try again. If you are not " +
  "asked, allow the microphone in the browser's site settings, or open this page in another browser.";

// What the id of a call in a Test session starts with. Any other is a job's.
const TEST_CALL_PREFIX = "test:";

/** The one call this page has open, or null. */
let activeCall = null;
/** Whether a call is between being asked for and having its microphone. */
let callStarting = false;

function bytesToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let text = "";
  for (let i = 0; i < bytes.length; i++) text += String.fromCharCode(bytes[i]);
  return btoa(text);
}

/** 16-bit samples in base64, as floats for the speaker. */
function base64ToFloats(data) {
  const text = atob(data);
  const count = Math.floor(text.length / 2);
  const out = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    const low = text.charCodeAt(2 * i);
    const high = text.charCodeAt(2 * i + 1);
    const value = (high << 8) | low;
    out[i] = (value >= 0x8000 ? value - 0x10000 : value) / 0x8000;
  }
  return out;
}

class VoiceCall {
  /** `info` is root's answer to `call_info`: the rates of the audio each way. */
  constructor(jobId, sendAudio, info) {
    this.jobId = jobId;
    this.sendAudio = sendAudio;
    this.info = info;
    this.stream = null;
    this.capture = null;
    this.speaker = null;
    this.playing = new Set();
    this.nextStart = 0;
  }

  /** Open the speaker and the microphone. Asked before the call starts, so a refusal starts nothing. */
  async open() {
    // At the hardware's rate. A buffer at any other rate is resampled as it plays.
    this.speaker = new AudioContext();
    this.capture = new AudioContext();
    // A browser may leave a context suspended when too much has happened since the click.
    this.speaker.resume();
    this.capture.resume();
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    await this.capture.audioWorklet.addModule("/voice-worklet.js");
    const node = new AudioWorkletNode(this.capture, "voice-capture", { processorOptions: { rate: this.info.input_rate } });
    node.port.onmessage = (ev) => this.sendAudio(bytesToBase64(ev.data));
    this.capture.createMediaStreamSource(this.stream).connect(node);
    // Some browsers run a node only when it reaches the output. It writes nothing there.
    node.connect(this.capture.destination);
  }

  play(data) {
    const samples = base64ToFloats(data);
    if (!samples.length) return;
    const buffer = this.speaker.createBuffer(1, samples.length, this.info.output_rate);
    buffer.copyToChannel(samples, 0);
    const source = this.speaker.createBufferSource();
    source.buffer = buffer;
    source.connect(this.speaker.destination);
    const at = Math.max(this.speaker.currentTime + VOICE_PLAY_LEAD_SECONDS, this.nextStart);
    source.onended = () => this.playing.delete(source);
    source.start(at);
    this.playing.add(source);
    this.nextStart = at + buffer.duration;
  }

  /** Stop what is queued to play, because the user has started talking over it. */
  silence() {
    for (const source of this.playing) source.stop();
    this.playing.clear();
    this.nextStart = 0;
  }

  close() {
    if (this.stream) for (const track of this.stream.getTracks()) track.stop();
    for (const context of [this.capture, this.speaker]) if (context) context.close();
  }
}

function callOpenFor(jobId) {
  return activeCall !== null && activeCall.jobId === jobId;
}

function closeCall() {
  const call = activeCall;
  activeCall = null;
  if (call) call.close();
}

/** Why a call did not start. The browser's own words are kept, because they say whether it or the system refused. */
function callFailureText(error) {
  return error && error.name === "NotAllowedError"
    ? `${MIC_NOT_ALLOWED} The browser said: ${errorText(error)}`
    : errorText(error);
}

/** Back to Conversations, saying why. A chat that never held anything leaves nothing behind. */
function callDidNotStart(job, error) {
  session.callFailure = callFailureText(error);
  if (!job.run && !job.seq) session.jobs = session.jobs.filter((existing) => existing !== job);
  view.panel = "jobs";
  render();
}

/** Start a call on this job, or hang up the one it has, which ends the conversation.
 *
 * The chat opens only once the microphone is allowed. The browser is asked on every
 * attempt, and whether it asks the person again or repeats a saved answer is its own.
 */
async function toggleCall(jobId) {
  if (!session.conn || callStarting) return;
  if (callOpenFor(jobId)) {
    // Hanging up ends the conversation, so there is no chat left to stay on.
    closeCall();
    view.panel = "jobs";
    render();
    try {
      await session.conn.request("end_call", { job_id: jobId });
    } catch (e) {
      session.callFailure = "could not end the call: " + errorText(e);
      render();
    }
    return;
  }
  if (activeCall !== null) {
    say("End the call in the other chat first.", "system bad");
    return;
  }
  const job = jobById(jobId);
  if (!job || (job.run && job.run.status === "ended")) return;

  // Taken off the screen now, so a message showing while the browser asks is not the last attempt's.
  if (session.callFailure) {
    session.callFailure = "";
    render();
  }
  callStarting = true;
  try {
    await saveWorkflow(session.conn);
    const info = await session.conn.request("call_info", { job_id: jobId });
    activeCall = new VoiceCall(jobId, (data) => session.conn.sendCallAudio(jobId, data), info);
    await activeCall.open();
  } catch (e) {
    closeCall();
    callDidNotStart(job, e);
    return;
  } finally {
    callStarting = false;
  }

  if (!job.run) beginJobRun(job, "Voice call");
  job.run.status = "running";
  job.run.error = null;
  session.workflowView = null;
  view.panel = "run";
  view.jobId = jobId;
  render();
  try {
    await session.conn.request("start_call", { job_id: jobId });
  } catch (e) {
    closeCall();
    job.run.status = "waiting_for_input";
    render();
    say(errorText(e), "system bad");
  }
}

/** Start a new chat with a call in it. */
async function beginCall() {
  if (callStarting) return;
  if (activeCall !== null && activeCall.jobId.startsWith(TEST_CALL_PREFIX)) {
    session.callFailure = "End the call on the task's Test tab first.";
    render();
    return;
  }
  // One call per page, so the button leads to the call that is open.
  if (activeCall !== null) {
    view.panel = "run";
    view.jobId = activeCall.jobId;
    render();
    return;
  }
  await toggleCall(newJob().jobId);
}

/** The id a call in `node`'s Test session is known by on this page. */
function testCallId(node) {
  return TEST_CALL_PREFIX + node;
}

/** Whether the Test session on screen has a call open. */
function testCallOpen() {
  return Boolean(session.node) && callOpenFor(testCallId(session.node));
}

/** Open the microphone for a call in `task`'s Test session. Resolves whether it opened. */
async function openTestMic(task) {
  const conn = session.conn;
  const node = task.node;
  callStarting = true;
  try {
    await saveWorkflow(conn);
    const info = await conn.request("call_info", { node });
    activeCall = new VoiceCall(testCallId(node), (data) => conn.sendTestCallAudio(node, data), info);
    await activeCall.open();
    return true;
  } catch (e) {
    closeCall();
    // The setup card if that is on screen, and otherwise the chat.
    if (chat.msgs) say(callFailureText(e), "system bad");
    else testProblem(callFailureText(e));
    return false;
  } finally {
    callStarting = false;
  }
}

/** Hold a call in the Test session that is running, until it ends. */
async function runTestCall(task) {
  session.busy = true;
  session.view = new TurnView();
  setState("live", "on a call");
  renderDetail();
  try {
    await session.conn.stream("start_test_call", { node: task.node }, (ev) => {
      if (session.view) session.view.handle(ev);
    });
  } catch (e) {
    say(errorText(e), "system bad");
  } finally {
    closeCall();
    session.busy = false;
    session.view = null;
    // Hanging up ends the session, and has already drawn what comes next.
    if (session.node === task.node) {
      setState("live", "session live");
      renderDetail();
    }
  }
}

/** Test a task on a voice model: the microphone, then its session, then the call. */
async function startTestCall(task) {
  if (!session.conn || session.starting || session.workflowTransition || callStarting) return;
  if (activeCall !== null) {
    testProblem("End the call that is open first.");
    return;
  }
  // `startTest` is what says so, and there is no reason to ask for the microphone first.
  if (task.authored && !task.agent.prompt.trim()) return startTest(task);
  if (!(await openTestMic(task))) return;
  await startTest(task);
  if (session.node !== task.node) {
    closeCall();
    return;
  }
  await runTestCall(task);
}

/** Hang up, which ends the test as End this chat does, or call again in a test whose call ended by itself. */
async function toggleTestCall(task) {
  if (callOpenFor(testCallId(task.node))) {
    closeCall();
    await endSession();
    return;
  }
  if (session.busy || callStarting) return;
  if (activeCall !== null) {
    say("End the call that is open first.", "system bad");
    return;
  }
  if (await openTestMic(task)) await runTestCall(task);
}

/** Give what was typed to the call in the Test session. */
function typeIntoTestCall(text) {
  const line = text.trim();
  if (!line) return;
  if (chat.input) {
    chat.input.value = "";
    resizeInput();
  }
  say(line, "user");
  session.conn.request("test_call_input", { node: session.node, text: line })
    .catch((e) => say(errorText(e), "system bad"));
}

/** The call has ended on the server's side: hung up, failed, or the session is gone. */
function endCallFor(jobId) {
  if (!callOpenFor(jobId)) return;
  closeCall();
  if (view.panel === "run" && view.jobId === jobId) render();
}

function playCallAudio(frame) {
  if (!callOpenFor(frame.node ? testCallId(frame.node) : frame.job_id)) return;
  if (frame.clear) activeCall.silence();
  else if (frame.data) activeCall.play(frame.data);
}

// A page going away ends its call now, rather than when the server notices the
// audio has stopped.
window.addEventListener("pagehide", () => {
  if (activeCall && session.conn) {
    try {
      const id = activeCall.jobId;
      const ending = id.startsWith(TEST_CALL_PREFIX)
        ? session.conn.request("end_test_call", { node: id.slice(TEST_CALL_PREFIX.length) })
        : session.conn.request("end_call", { job_id: id });
      ending.catch(() => {});
    } catch (e) {
      // The connection is going too, and the server will notice.
    }
  }
});
