/* A Test tab voice call: the microphone and the speaker.
 *
 * The session with the model is held by the task's runtime, in its container.
 * VoiceCall handles the audio. The editor routes it through root to that runtime.
 * What is said appears in the chat as events.
 */

"use strict";

const MIC_NOT_ALLOWED =
  "The call did not start because the microphone was not allowed. Press Call to try again. If you are not " +
  "asked, allow the microphone in the browser's site settings, or open this page in another browser.";

// Prefix used to identify the task whose test microphone is open.
const TEST_CALL_PREFIX = "test:";

/** The one call this page has open, or null. */
let activeCall = null;
/** Whether a call is between being asked for and having its microphone. */
let callStarting = false;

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
  if (!session.conn || session.starting || session.serverTransition || callStarting) return;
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

function playCallAudio(frame) {
  if (!frame.node || !callOpenFor(testCallId(frame.node))) return;
  if (frame.clear) activeCall.silence();
  else if (frame.data) activeCall.play(frame.data);
}

// A page going away ends its call now, rather than when the server notices the
// audio has stopped.
window.addEventListener("pagehide", () => {
  if (activeCall && session.conn) {
    try {
      const node = activeCall.jobId.slice(TEST_CALL_PREFIX.length);
      session.conn.request("end_test_call", { node }).catch(() => {});
    } catch (e) {
      // The connection is going too, and the server will notice.
    }
  }
});
