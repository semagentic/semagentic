/* The editor's connection to the supervisor, and the one tab that uses it.
 *
 * `workflow.js` is the workflow being authored, which is true whether or not
 * anything is listening on the other end of this socket. This file is the
 * other half: the gate the user meets first, and the Test tab, where one task
 * becomes a running session.
 *
 * Starting a workflow flushes the authored graph with `save_graph`. While
 * stopped, testing a task also saves the graph before `start_session` names
 * the node to run. The supervisor builds the node's workspace from the saved
 * spec and prompt.
 *
 * There is deliberately no shell escape. The CLI's `!` runs a command on the
 * machine the *client* is on, which for a page is the browser; the same key
 * here would mean running commands on the supervisor's host outside the
 * sandbox, which is a capability the seam does not offer and this page is not
 * the place to invent.
 */

"use strict";

// How many times to re-ask for a keychain passphrase before giving up, as the
// CLI does. A mistyped one is ordinary; an unbounded loop in front of a store
// that will never open is not.
const UNLOCK_ATTEMPTS = 3;

// How long a connection may be opening before the page says it is still trying.
// Nothing queues a connection here, so a handshake this slow is a supervisor
// that is slow to reach — but saying nothing at all looks exactly like a hang.
const CONNECT_HINT_MS = 2500;

// The supervisor gives the editor its install-wide autosave interval after the
// page attaches. A pass compares a complete graph snapshot, so a save already
// in flight cannot lose an edit made while it writes an earlier snapshot.
let autoSaveTimer = null;
let lastSavedGraph = null;
let workflowSaveInFlight = null;
let workflowEditInFlight = false;

/** How far this page's clock sits behind the supervisor's, in milliseconds.
 *
 * Zero until the first reply carries the supervisor's reading of its own
 * clock, and zero for good against a supervisor that sends none — an
 * unadjusted stamp is what the log held before, and a page that cannot say
 * what time it is must still be able to say what happened.
 */
let clockOffsetMs = 0;

/** This machine's clock, in epoch milliseconds, as finely as it reads.
 *
 * `Date.now()` is whole milliseconds, and rounding a hop's arrival *down* by
 * up to 999µs is enough to record it as having arrived before it was sent —
 * the frames that cross this seam in well under a millisecond are exactly the
 * ones it mislabels. `performance.now()` is sub-millisecond and measured from
 * `timeOrigin`, so the two together are the same instant with the precision
 * the log is written in.
 */
function nowMs() {
  return (typeof performance !== "undefined" && performance.timeOrigin)
    ? performance.timeOrigin + performance.now()
    : Date.now();
}

/** One `logStamp`-shaped timestamp back into epoch milliseconds.
 *
 * `Date.parse` is not asked to read the fraction: the format has microsecond
 * places and the standard one has three, so what an engine does with the extra
 * digits is its own business. Splitting at the point keeps the reading as fine
 * as the stamp is.
 */
function parseLogStamp(text) {
  if (typeof text !== "string") return NaN;
  const dot = text.lastIndexOf(".");
  if (dot < 0) return Date.parse(`${text}Z`);
  const seconds = Date.parse(`${text.slice(0, dot)}Z`);
  const micros = Number(text.slice(dot + 1).padEnd(6, "0").slice(0, 6));
  return seconds + micros / 1000;
}

/** The moment an entry was observed, in the shape the log is written in.
 *
 * UTC with microsecond places and no suffix, which is what `logger._now_utc`
 * produces (`%Y-%m-%dT%H:%M:%S.%f`). Matching it exactly is load-bearing
 * rather than tidy: `tools/log_to_csv.py` folds a send and its receive into one
 * row and subtracts the two times, and it declines to subtract a
 * timezone-aware timestamp from a naive one — a trailing `Z` here would pair
 * the rows and then report no latency for any of them.
 *
 * Dated in the supervisor's time rather than this machine's. A browser is its
 * own machine whenever the supervisor is not on this one, and two machines
 * agree only as well as whatever disciplines their clocks — so `_observeClock`
 * measures the difference off each reply and every stamp carries it.
 */
function logStamp() {
  const epochMs = nowMs() + clockOffsetMs;
  const whole = Math.floor(epochMs);
  const micros = Math.min(999, Math.round((epochMs - whole) * 1000));
  // ...T02:10:08.796Z -> ...T02:10:08.796123
  return new Date(whole).toISOString().replace("Z", String(micros).padStart(3, "0"));
}

/* -- errors -------------------------------------------------------------- */

class ProtocolError extends Error {
  constructor(message, fatal, problems, details) {
    super(message);
    this.fatal = Boolean(fatal);
    // Each thing wrong, when the supervisor refused because of several: with
    // its code when it sent one (`replyProblems`), otherwise its sentence.
    this.problems = replyProblems(details, problems);
    // Whether the server sent it, and where it raised it. Only `fromReply`
    // sets these: a connection this page could not open or lost is its own
    // error, not the server's.
    this.code = "";
    this.fromServer = false;
  }

  /** The error a failed reply from the server stands for, which `errorText` says as a server error. */
  static fromReply(msg, fallback) {
    const error = new ProtocolError(msg.error || fallback, msg.fatal, msg.problems, msg.problem_details);
    error.code = typeof msg.code === "string" ? msg.code : "";
    error.fromServer = true;
    return error;
  }
}

/* -- the connection ------------------------------------------------------ */

/** Whether this frame is one the log does not record. Two reasons, as on the
 * supervisor side (`transport.is_unlogged`, which decides the same for the
 * frames it writes).
 *
 * A **log frame** would produce another one, without end. A **replay** — the
 * result of `attach` — is a copy of a session's transcript: every frame in it
 * was logged when it was first sent, so recording it again writes that session
 * in a second time, and again on the next attach.
 */
function isUnlogged(payload) {
  if (!payload) return true;
  if (payload.unlogged === true) return true;
  if (payload.method === "log") return true;
  return Boolean(payload.result && Array.isArray(payload.result.events));
}

/** One WebSocket, and the request/response and streaming rules over it.
 *
 * This connection is a view of a session, not the session itself. The session
 * is the supervisor's and outlives any page watching it, so closing this socket
 * detaches and nothing more; opening one again attaches to whatever is still
 * running there. Ending a session is a separate act, and `end_session` is it —
 * a `shutdown` frame arriving here is the supervisor stopping, which is a
 * different thing and not something this page asks for.
 */
class Connection {
  constructor(url) {
    this.url = url;
    this.socket = null;
    // This page's number for each request it sends, which every frame the
    // supervisor sends back for that request carries as `id`. Not the `rid`:
    // root gives a request its rid when it arrives, numbered across the whole
    // project, and this page only learns it from those frames.
    this.nextId = 0;
    this.pending = new Map();   // id -> {resolve, reject}
    this.turn = null;           // {id, rid, onEvent, resolve, reject}
    this.ignored = new Set();   // ids whose result is not awaited
    this.onShutdown = () => {};
    this.onClose = () => {};
    this.onDetached = () => {};  // another page took this session over
    this.onWaiting = () => {};  // still opening after CONNECT_HINT_MS
    this.bestTrip = null;       // narrowest round trip seen, for the clock offset
  }

  open() {
    return new Promise((resolve, reject) => {
      let socket;
      try {
        socket = new WebSocket(this.url);
      } catch (e) {
        reject(new ProtocolError(`cannot open ${this.url}: ${e.message}`, true));
        return;
      }
      this.socket = socket;
      // Nothing holds a handshake waiting for a session, so one that has not
      // opened by now is a supervisor that is slow to reach. Said out loud
      // because silence for this long is indistinguishable from a hang.
      const slow = setTimeout(() => this.onWaiting(), CONNECT_HINT_MS);
      socket.onopen = () => {
        clearTimeout(slow);
        resolve();
      };
      socket.onmessage = (ev) => this._dispatch(ev.data);
      socket.onerror = () => {
        clearTimeout(slow);
        // A browser will not say why a handshake failed, on purpose — so this
        // names both causes rather than asserting one. The first is much the
        // more common, and mentioning the token first has this blame a URL
        // that is usually fine.
        reject(new ProtocolError(
          `could not connect to the supervisor at ${window.location.host}. ` +
          "It may have stopped — a supervisor ends when it is interrupted or " +
          "its terminal closes, and the next one mints a new token, so the URL " +
          "in this tab would then be stale. Restart it and open the URL it " +
          "prints.", true));
      };
      socket.onclose = () => this._closed();
    });
  }

  close() {
    const socket = this.socket;
    this.socket = null;
    if (socket) {
      socket.onclose = null;
      socket.close();
    }
    this._failAll("the connection was closed");
  }

  isOpen() {
    return this.socket !== null && this.socket.readyState === WebSocket.OPEN;
  }

  _closed() {
    this.socket = null;
    this._failAll("the server closed the connection");
    this.onClose();
  }

  _failAll(reason) {
    const waiters = [...this.pending.values()];
    this.pending.clear();
    const turn = this.turn;
    this.turn = null;
    for (const waiter of waiters) waiter.reject(new ProtocolError(reason, true));
    if (turn) turn.reject(new ProtocolError(reason, true));
  }

  _send(payload) {
    if (!this.isOpen()) throw new ProtocolError("the server connection is not open", true);
    // Recorded before the frame it describes goes out, so the supervisor
    // writes the two in the order they happened.
    this._record("send", payload);
    this.socket.send(JSON.stringify(payload));
  }

  /** Report this end's half of one hop to the process that writes the log.
   *
   * The supervisor is the only process that writes the log, so every other
   * process has to report its own half of each message — the runtime and the
   * gateway stream theirs, the terminal client forwards its own, and without
   * this the page's half simply does not exist. A log read afterwards then
   * shows every `super -> cli` frame as a send that nobody received, because
   * nobody said they had.
   *
   * A log frame is never itself recorded: recording one would produce another,
   * without end.
   *
   * Best effort, and never raises. A record is an observation of something
   * that already happened, so failing to file it must not fail the thing.
   */
  _record(status, payload) {
    if (isUnlogged(payload)) return;
    const entry = {
      time: logStamp(),
      status,
      from: status === "send" ? "cli" : "super",
      to: status === "send" ? "super" : "cli",
      message: payload,
    };
    try {
      this.socket.send(JSON.stringify({ method: "log", params: { entry } }));
    } catch (e) {
      // The connection is going, and the record goes with it.
    }
  }

  /** One request, resolved by the result frame carrying its id.
   *
   * `unlogged` keeps the request out of the log, for one whose params are a
   * file's contents.
   */
  request(method, params, unlogged = false) {
    return new Promise((resolve, reject) => {
      const id = ++this.nextId;
      // When it went out, for the reply's reading of the supervisor's clock.
      this.pending.set(id, { resolve, reject, sentAt: nowMs() });
      try {
        this._send({ id, method, params: params || {}, ...(unlogged ? { unlogged: true } : {}) });
      } catch (e) {
        this.pending.delete(id);
        reject(e);
      }
    });
  }

  /** Take one reply's `now` as a reading of the supervisor's clock.
   *
   * The supervisor writes the log, so its clock is the one every entry has to
   * be dated in. This page reports its own half of each hop from whatever its
   * machine believes the time to be, which is only as close to the
   * supervisor's as whatever disciplines the two clocks. A second of
   * disagreement is ordinary between a desktop and a server, and it is enough
   * to have every streamed event recorded as arriving before it was sent.
   *
   * The offset is the usual round-trip estimate: the supervisor's reading,
   * less the midpoint of the two this page took either side of it. That
   * assumes the trip took the same time in both directions, so it is wrong by
   * at most half the round trip — milliseconds, against the seconds it exists
   * to remove, and within what `log_to_csv`'s skew tolerance already absorbs.
   *
   * Every reply is a reading, and the narrowest round trip wins: one that
   * lands on a garbage collection, or answers a turn that ran for a minute,
   * reports that delay as a difference between clocks. Kept per connection, so
   * reopening the page measures again rather than trusting a reading whose
   * machine may have been asleep since.
   */
  _observeClock(sentAt, stamp) {
    const theirs = parseLogStamp(stamp);
    if (!Number.isFinite(theirs)) return;
    // One reading of this clock for both halves of the estimate, so the round
    // trip and the midpoint describe the same trip.
    const arrived = nowMs();
    const roundTrip = arrived - sentAt;
    if (this.bestTrip !== null && roundTrip >= this.bestTrip) return;
    this.bestTrip = roundTrip;
    // Adjusted only by more than the measurement can resolve. The estimate is
    // wrong by up to half the round trip, so an offset smaller than that is
    // two clocks that already agree as closely as this can tell — and shifting
    // them by the noise would put a page served from the supervisor's own host
    // *further* out than leaving it alone.
    const offset = theirs - (sentAt + arrived) / 2;
    clockOffsetMs = Math.abs(offset) > roundTrip / 2 ? offset : 0;
  }

  /** A streamed request: events until the result frame that ends it. */
  stream(method, params, onEvent) {
    return new Promise((resolve, reject) => {
      const id = ++this.nextId;
      this.turn = { id, rid: null, onEvent, resolve, reject, sentAt: nowMs() };
      try {
        this._send({ id, method, params: params || {} });
      } catch (e) {
        this.turn = null;
        reject(e);
      }
    });
  }

  /** A single agent turn, streamed until it finishes. */
  runTurn(prompt, onEvent, node = "") {
    return this.stream("run_turn", { prompt, node }, onEvent);
  }

  /** Hand one prompt to a job. Answered once root accepts the pass.
   *
   * Not a streamed request: what the pass does reaches the page as updates to
   * its job (`onJob`), so any number of jobs can run at once while the
   * connection's one turn stays free for a task's Test session.
   */
  runGraph(params) {
    return this.request("run_graph", params);
  }

  /** Leave, without ending the session this page was watching.
   *
   * Closing a tab says nothing about the work: the session belongs to the
   * supervisor, and this page is one view of it. Dropping the socket is the
   * whole of leaving — the supervisor reads the end of it, detaches, and keeps
   * the runtime, the history and any turn still running for whoever opens the
   * page next.
   */
  sayGoodbye() {
    if (!this.isOpen()) return;
    try {
      this.socket.close();
    } catch (e) {
      /* going anyway */
    }
  }

  /** One frame of the microphone, for this job's voice call. Nothing answers it. */
  sendCallAudio(jobId, data) {
    if (!this.isOpen()) return;
    this.socket.send(JSON.stringify({ method: "call_audio", params: { job_id: jobId, data }, unlogged: true }));
  }

  sendTestCallAudio(node, data) {
    if (!this.isOpen()) return;
    this.socket.send(JSON.stringify({ method: "call_audio", params: { node, data }, unlogged: true }));
  }

  /** Answer an approval request. Its own result is acknowledgement, not news. */
  sendApproval(approvalId, approved) {
    const id = ++this.nextId;
    this.ignored.add(id);
    this._send({
      id,
      method: "approval_decision",
      params: { approval_id: approvalId, approved: Boolean(approved) },
    });
  }

  _dispatch(raw) {
    let msg;
    try {
      msg = JSON.parse(raw);
    } catch (e) {
      console.warn("unreadable frame from the supervisor", e);
      return;
    }

    if (msg.type === "result" && typeof msg.now === "string") {
      const waiting = this.pending.get(msg.id)
        || (this.turn && this.turn.id === msg.id ? this.turn : null);
      if (waiting) this._observeClock(waiting.sentAt, msg.now);
    }

    // After the reading above, so this end's record of the frame that carried
    // it is already dated in the supervisor's time.
    this._record("receive", msg);

    if (msg.type === "shutdown") {
      this.onShutdown(msg.reason || "the server is stopping");
      return;
    }

    if (msg.type === "detached") {
      // The session is still running; this page is simply no longer the one
      // watching it, because another was opened on the same supervisor.
      this.onDetached(msg.reason || "another client attached to this session");
      return;
    }

    if (msg.type === "job") {
      this.onJob(msg);
      return;
    }

    if (msg.type === "call_audio") {
      if (this.onCallAudio) this.onCallAudio(msg);
      return;
    }

    if (msg.type === "schedules") {
      if (this.onSchedules) this.onSchedules(msg);
      return;
    }

    const id = msg.id;

    if (id !== undefined && this.ignored.has(id)) {
      if (msg.type === "result") this.ignored.delete(id);
      return;
    }

    const turn = this.turn;
    if (turn && id !== undefined && id === turn.id) {
      // Kept so a transcript read back later can be matched to this turn,
      // which is recorded under its rid.
      turn.rid = msg.rid;
      if (msg.type === "event") {
        turn.onEvent(msg.event || {});
        return;
      }
      if (msg.type === "result") {
        this.turn = null;
        if (msg.ok) turn.resolve(msg.result || {});
        else turn.reject(ProtocolError.fromReply(msg, "the turn failed"));
        return;
      }
    }

    if (msg.type !== "result") return;
    const waiter = this.pending.get(id);
    if (!waiter) {
      // A result for a request nobody is waiting on. The supervisor answers a
      // frame it could not read with no id, which lands here.
      if (!msg.ok) console.warn("supervisor error:", msg.error);
      return;
    }
    this.pending.delete(id);
    if (msg.ok) waiter.resolve(msg.result || {});
    else waiter.reject(ProtocolError.fromReply(msg, "the request failed"));
  }
}

/* -- what this page is holding ------------------------------------------- */

const el = (id) => document.getElementById(id);

/** One entry in Conversations: one conversation, running, frozen or ended.
 *
 * Root keeps the list, whichever channel a job came in on, and this page is a
 * mirror of it: `updateJob` applies each change root sends, and `restoreJobs`
 * catches up from a whole snapshot. Root keeps every frozen and ended job on
 * disk, up to the workflow's saved-conversations limit, so this page keeps no
 * copy of its own.
 *
 * Its `jobId` is root's name for it. A browser job names itself, and that name
 * is also its conversation key. `channel` is null for a browser job and names
 * the channel otherwise, which is what the rest of the page asks: whether a
 * job is one this page can type into and end. `run` is null until a first
 * prompt has been sent — the queue entry exists before that, the conversation
 * does not.
 */
function jobById(jobId) {
  return session.jobs.find((job) => job.jobId === jobId) || null;
}

function jobChannel(channel) {
  return channel && channel !== "browser" ? channel : null;
}

function newRun(prompt) {
  return { kind: "workflow", node: workflow.name, prompt, events: [], status: "running", error: null };
}

function newJob() {
  const job = {
    jobId: "job-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 6),
    channel: null,
    run: null,
    started: Date.now() / 1000,
  };
  session.jobs.push(job);
  return job;
}

function beginJobRun(job, prompt) {
  job.run = newRun(prompt);
  return job.run;
}

/** Whether a job has no child supervisor behind it: frozen, or ended. */
function isSavedJob(job) {
  return Boolean(job.run && (job.run.status === "ended" || job.run.status === "frozen"));
}

/** When a job last did anything, in seconds, for ordering the saved ones. */
function lastActive(job) {
  return job.lastActive || job.ended || job.started || 0;
}

/** Say whether the active workflow has work in hand.
 *
 * "workflow running" while any job is working on a message, "workflow active"
 * while every open job is waiting for its user's next one. Read from the job
 * statuses root reports, because a channel's jobs run without this page
 * sending anything.
 */
function showWorkflowState() {
  if (!session.workflowActive) return;
  const running = session.jobs.some((job) => job.run && job.run.status === "running");
  setState(running ? "working" : "idle", running ? "working" : "live");
}

/* -- the job list ------------------------------------------------------ */

// A key this page does not write. Whatever a browser holds under it is a copy
// of conversations root keeps itself, so it is removed on connect.
const STALE_JOB_HISTORY_KEY = "semagentic.workflowJobs";

function dropStaleJobHistory() {
  try {
    window.localStorage.removeItem(STALE_JOB_HISTORY_KEY);
  } catch (e) {
    // Storage the page cannot reach holds nothing it would show.
  }
}

/** Apply one change root sent to a job: an event, a new status, or its removal. */
function updateJob(frame) {
  const versions = session.jobVersions;
  if ((versions.get(frame.job_id) || 0) >= frame.seq) return;
  versions.set(frame.job_id, frame.seq);
  const watching = view.panel === "run" && view.jobId === frame.job_id;
  if (frame.removed) {
    refreshRecentModels(session.conn);
    session.jobs = session.jobs.filter((job) => job.jobId !== frame.job_id);
    if (watching) {
      view.panel = "jobs";
      render();
    } else if (view.panel === "jobs") {
      renderDetail();
    }
    return;
  }
  let job = jobById(frame.job_id);
  if (!job) {
    job = { jobId: frame.job_id, run: null };
    session.jobs.push(job);
  }
  // A run is created already "running", so a job's first frame saying the same
  // is still the news that it started, and counts as a change.
  const started = !job.run;
  if (started) job.run = newRun("");
  const statusChanged = started || job.run.status !== frame.status;
  if (statusChanged && frame.status === "ended") refreshRecentModels(session.conn);
  job.channel = jobChannel(frame.channel);
  job.seq = frame.seq;
  job.revision = frame.revision;
  job.senderLabel = frame.sender_label || job.senderLabel;
  job.conversationLabel = frame.conversation_label || job.conversationLabel;
  job.started = frame.started;
  job.ended = frame.ended;
  job.lastActive = frame.last_active;
  job.run.status = frame.status;
  const approvalChanged = job.approval?.approval_id !== frame.approval?.approval_id;
  job.approval = frame.approval || null;
  // Root sends no `call_ended` for a conversation it stops, and the microphone is still open.
  if (statusChanged && (frame.status === "ended" || frame.status === "frozen") &&
      typeof endCallFor === "function") endCallFor(frame.job_id);
  if (statusChanged) showWorkflowState();
  const ev = frame.event;
  if (ev) {
    // A local job is labelled by the message that started it; later messages
    // are turns within it, not a new subject. A channel job is labelled by its
    // latest message.
    if (ev.type === "workflow_prompt" && (job.channel || !job.run.prompt)) job.run.prompt = ev.text;
    job.run.events.push({ type: "event", event: ev });
    if (ev.type === "pass_complete") refreshRecentModels(session.conn);
    if (ev.type === "call_ended" && typeof endCallFor === "function") endCallFor(frame.job_id);
  }
  // Only what this frame changed is drawn again, and only where it is on
  // screen. A frame arrives for every event of every conversation, and drawing
  // the page again for each would replace the element under the pointer and
  // swallow a click that is half done.
  if (watching) {
    if (ev && session.workflowView) session.workflowView.handle(ev);
    if (approvalChanged) paintJobApproval(job);
    // Ending turns the chat read-only: the prompt box and End this chat go.
    if (statusChanged && frame.status === "ended") renderDetail();
    else if (statusChanged || approvalChanged) paintJobState(job);
  } else if (view.panel === "jobs") {
    refreshJobRow(job);
  }
}

/** Take up root's whole list, as `list_jobs` answers it.
 *
 * A job this page has newer news of than the snapshot keeps what it has. A
 * job the snapshot does not list is kept only if this page began it and has
 * not sent it a prompt yet, or heard of it after the snapshot was taken.
 */
function restoreJobs(snapshot) {
  const present = new Set();
  const jobs = (snapshot.jobs || []).map((entry) => {
    present.add(entry.job_id);
    const current = jobById(entry.job_id);
    if (current && current.seq > entry.seq) return current;
    if ((session.jobVersions.get(entry.job_id) || 0) > entry.seq) return null;
    session.jobVersions.set(entry.job_id, entry.seq);
    const run = newRun(entry.prompt);
    run.status = entry.status;
    run.events = entry.events.map((event) => ({ type: "event", event }));
    return { jobId: entry.job_id, channel: jobChannel(entry.channel), senderLabel: entry.sender_label,
      conversationLabel: entry.conversation_label,
      seq: entry.seq, revision: entry.revision, started: entry.started, ended: entry.ended,
      lastActive: entry.last_active, approval: entry.approval || null, run };
  }).filter(Boolean);
  const kept = session.jobs.filter((job) => !present.has(job.jobId) &&
    (!job.run || job.revision > (snapshot.revision || 0)));
  session.jobs = [...jobs, ...kept];
  session.workflowActive = snapshot.active === true;
}

const session = {
  conn: null,
  status: {},       // the last status payload the supervisor answered with
  node: null,       // the node the live session is on, when there is one
  busy: false,      // a turn is running
  starting: false,  // a start is in progress
  // Frames from `attach`, held until the chat that draws them exists. A
  // session outlives the page, so the ordinary case on a reload is that there
  // is already a transcript to catch up on.
  replay: null,
  // The conversations, as root last said they stand: running, frozen and ended.
  jobs: [],
  jobVersions: new Map(),
  // What the supervisor said this install runs with. Held here rather than
  // read by the panel that shows it, because the autosave timer is set from it
  // as soon as this page attaches, before any panel exists.
  systemSettings: {},
  // The turn being streamed, held here rather than in the call that started it
  // so a chat panel rebuilt mid-turn can hand the turn its new nodes.
  view: null,
  // Whether Start workflow has been clicked. Gates Begin chat: no job can be
  // begun while this is false, though the ended ones can still be read.
  workflowActive: false,
  workflowTransition: false,
  // What root last said about each schedule: when it next comes due, and what
  // became of its last run. One row per schedule, by name.
  schedules: [],
};

// The live chat's own nodes, set when it is drawn and cleared when it is not.
// The transcript belongs to whichever chat is on screen, so nothing appends to
// a panel that has been replaced.
const chat = { msgs: null, input: null, send: null, generation: 0, replaying: false };

/** The project folder this supervisor serves. Read by the Settings panel. */
function projectFolder() {
  return session.project || "";
}

/** What this install runs with. Read by the System settings panel. */
function systemSettings() {
  return session.systemSettings || {};
}

/** Save what changed, and run with what comes back.
 *
 * One field at a time, as it is edited. The supervisor answers with all of the
 * settings as they stand after the write, so a value it adjusted — an unusable
 * interval falling back to its default — reaches this page rather than leaving
 * the two disagreeing.
 */
async function saveSystemSettings(changed) {
  if (!session.conn) return;
  try {
    const saved = await session.conn.request("save_system_settings", { settings: changed });
    applySystemSettings(saved);
    setEditorFailure("settings");
    render();
  } catch (e) {
    setEditorFailure("settings", [errorText(e)]);
  }
}

/** Take the supervisor's settings, and everything on this page that follows them. */
function applySystemSettings(settings) {
  session.systemSettings = settings || {};
  configureAutoSave(session.systemSettings.auto_save_interval_seconds);
}

/** The status the supervisor last reported. Read by the Settings panel. */
function liveStatus() {
  return session.status || {};
}

/** Begin saving at the supervisor-configured interval. */
function configureAutoSave(seconds) {
  const milliseconds = Number(seconds) * 1000;
  if (!Number.isFinite(milliseconds) || milliseconds <= 0) return;
  if (autoSaveTimer !== null) clearInterval(autoSaveTimer);
  autoSaveTimer = setInterval(autoSave, milliseconds);
}

/* -- one piece of connection state, wherever it is being shown ----------- */

// What the last `setState` said. Kept because the element showing it is not
// always the same one: a panel redrawn has to be able to ask what the state is
// rather than wait for it to change again.
const connection = { kind: "idle", text: "not connected" };

function setState(state, text) {
  connection.kind = state;
  connection.text = text;
  paintState();
}

/** Show the connection's state, when there is somewhere it belongs.
 *
 * That is the chat, next to **End this chat**, and nowhere else: what this
 * reports — thinking, live, stopping — is about a conversation, and a page with
 * no conversation on it was reporting a dot that said "connected" and then
 * vanished the moment a session made it worth reading.
 *
 * The states that happen before a chat exists are not lost by this. Connecting,
 * a locked keychain and a refused connection are the gate's, which is the one
 * thing the user cannot get past; a save is the Save button's line. Those say
 * more than a word in a corner could.
 */
function paintState() {
  const dot = el("chatDot");
  if (!dot) return;
  dot.dataset.state = connection.kind;
  el("chatState").textContent = connection.text;
}

/* -- the gate ------------------------------------------------------------ */

/** Put the gate in one state, described in full.
 *
 * Every field is set on every call rather than only the ones that changed:
 * this is the one element the user cannot get past, and a stale button or a
 * left-over error on it is a dead end with no way back.
 */
function gateState({ icon: iconName, title, text, error, ask, button, busy, bad, onSubmit }) {
  el("gate").hidden = false;
  el("gateCard").className = "gate-card" + (bad ? " bad" : "");
  el("gateIcon").setAttribute("href", "#i-" + (iconName || "plug"));
  el("gateTitle").textContent = title;
  el("gateText").textContent = text;
  el("gateError").textContent = error || "";
  el("gateError").hidden = !error;
  el("gatePass").hidden = !ask;
  el("gateBtn").hidden = !button;
  el("gateBtn").textContent = button || "";
  el("gateBtn").disabled = Boolean(busy);
  el("gateSpinner").hidden = !busy;
  el("gateBtn").onclick = onSubmit || null;
  if (ask) {
    el("gatePass").value = "";
    el("gatePass").focus();
  }
}

function closeGate() {
  el("gate").hidden = true;
}

/** Ask for the passphrase and resolve with what was typed.
 *
 * The store on this host is locked, the gateway is the process that opens it
 * and has no terminal to ask on, so the client asks and forwards. This page
 * keeps no copy — the field is cleared the moment it is read.
 */
function askForPassphrase(error) {
  return new Promise((resolve) => {
    const submit = () => {
      const typed = el("gatePass").value;
      el("gatePass").value = "";
      el("gatePass").onkeydown = null;
      resolve(typed);
    };
    gateState({
      icon: "lock",
      title: "Unlock the keychain",
      text: "The server stores secrets such as the agent's model key in the OS keychain. " +
            "Although the passphrase is needed here to unlock that keychain, " +
            "it is not stored anywhere and is needed just this time until the server is restarted.",
      error: error,
      ask: true,
      button: "Unlock",
      onSubmit: submit,
    });
    el("gatePass").onkeydown = (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submit();
      }
    };
  });
}

/** Open the connection, unlock if the gateway asks, then let the user in.
 *
 * Run before anything else on the page is usable. A workflow can be authored
 * against a supervisor that is not answering, but the first thing this app
 * does with one is start a session — so the connection and the keychain are
 * settled at the door rather than three clicks later, in the middle of a task.
 */
async function enterApp() {
  if (!tokenFromUrl()) {
    gateState({
      icon: "alert-triangle",
      title: "This page has no token",
      text: "The server refuses a connection that does not carry one. Open the URL " +
            "the server printed when it started — it has ?token=… on the end.",
      bad: true,
    });
    return;
  }

  gateState({
    icon: "plug",
    title: "Connecting",
    text: "Opening the connection back to the server that served this page.",
    busy: true,
  });
  setState("working", "connecting");

  const conn = new Connection(socketUrl());
  session.conn = conn;
  dropStaleJobHistory();
  session.jobs = [];
  session.jobVersions.clear();
  session.workflowActive = false;
  session.schedules = [];
  conn.onJob = updateJob;
  conn.onSchedules = updateSchedules;
  conn.onCallAudio = playCallAudio;
  forgetChannelSettings();
  forgetMcpServers();
  conn.onWaiting = () => setState("working", "still connecting");
  conn.onDetached = (reason) => {
    session.conn = null;
    session.node = null;
    setState("idle", "detached");
    gateState({
      icon: "alert-triangle",
      title: "Opened somewhere else",
      text: "This page was detached because the session was opened in another tab. " +
            "It is still running there.",
      error: reason,
      button: "Take it back",
      bad: true,
      onSubmit: enterApp,
    });
  };
  conn.onShutdown = (reason) => {
    session.node = null;
    setState("idle", "supervisor stopped");
    gateState({
      icon: "alert-triangle",
      title: "The server stopped",
      text: "Its next run mints a new token, so open the URL that one prints.",
      error: reason,
      bad: true,
    });
  };
  conn.onClose = () => {
    if (session.conn !== conn) return;
    session.conn = null;
    session.node = null;
    setState("error", "disconnected");
    gateState({
      icon: "alert-triangle",
      title: "The connection closed",
      text: "The server is no longer answering on this port.",
      button: "Reconnect",
      bad: true,
      onSubmit: enterApp,
    });
  };

  try {
    await conn.open();
    await unlockIfNeeded(conn);

    // The graph first, because everything below is about a node of it: a
    // session found running is a view of one, and `?node=` names one. A page
    // that attached first would draw a task for that node and then be handed
    // the same node again by the load.
    setState("working", "loading the graph");
    await loadWorkflow(conn);

    // Asked before anything is drawn, because the supervisor may already be
    // running a session this page is a view of. A tab that was closed left its
    // session behind, so the ordinary case on reopening is to take that one up
    // rather than to start a second.
    setState("working", "attaching");
    const caughtUp = await conn.request("attach", { after: 0 });
    session.project = caughtUp.project || "";
    applySystemSettings(caughtUp.system_settings);
    restoreJobs(await conn.request("list_jobs", {}));
    refreshSchedules();
    // Not waited for: the sidebar marks a server waiting for review once the
    // list is in, and nothing else here depends on it.
    loadMcpServers();   // in workflow.js

    if (caughtUp.started) {
      session.status = await conn.request("status", {});
      session.node = session.status.node || caughtUp.node || null;
      session.replay = caughtUp.events || [];
      adoptExistingNode(session.node);
      setState("live", "session live");
    } else if (nodeFromUrl()) {
      setState("working", "starting " + nodeFromUrl());
      session.status = await conn.request("start_session", {
        node: nodeFromUrl(),
        config: { permissions: workflow.permissions },
      });
      session.node = session.status.node || nodeFromUrl();
      adoptExistingNode(session.node);
      setState("live", "session live");
    } else {
      setState("idle", "connected");
      showWorkflowState();
    }
    closeGate();
    render();
    // After the page is drawn, so the dialog opens over the editor it belongs to.
    if (caughtUp.first_attach) await offerSecretsToNewProject();
  } catch (e) {
    conn.close();
    session.conn = null;
    setState("error", "not connected");
    gateState({
      icon: "alert-triangle",
      title: "Cannot start",
      text: "The server did not let this page in.",
      error: errorText(e),
      button: "Try again",
      bad: true,
      onSubmit: enterApp,
    });
  }
}

/** Show a node this page did not author as a task, and open its chat.
 *
 * Two arrivals need it. A workflow lives in the page and a session lives in
 * the supervisor, so a reload holds one and not the other — making a task out
 * of what the supervisor reports is what keeps the conversation reachable
 * instead of stranding a live runtime behind a page that has forgotten it. And
 * `?node=` names a node of the user's real graph, which was never this page's
 * to begin with.
 *
 * Either way the task is marked as not authored here, so nothing on this page
 * offers to write over the files that node already has.
 */
function adoptExistingNode(node) {
  if (!node) return;
  let task = taskByNode(node);
  if (!task) {
    task = addTask();
    task.node = node;
    task.name = node;
    Object.assign(task, lookOf(node));
    task.authored = false;
  }
  task.agent.model = session.status.model || task.agent.model;
  view.panel = "task";
  view.taskId = task.node;
  view.tab = "test";
}

/** Collect the keychain passphrase, but only when the gateway says it is wanted.
 *
 * **Asked and answered on the connection already open.** Dropping it to go and
 * collect a passphrase would mean reconnecting and attaching again for no
 * reason: the connection is good, and `unlock` is a verb it already speaks.
 */
async function unlockIfNeeded(conn) {
  const { needed } = await conn.request("needs_unlock", {});
  if (!needed) return;

  let error = "";
  for (let attemptsLeft = UNLOCK_ATTEMPTS - 1; attemptsLeft >= 0; attemptsLeft--) {
    setState("idle", "keychain locked");
    const passphrase = await askForPassphrase(error);
    if (!conn.isOpen()) {
      throw new ProtocolError("the server closed the connection while it was waiting", true);
    }
    gateState({ icon: "lock", title: "Unlocking", text: "Opening the store on the server's host.", busy: true });
    setState("working", "unlocking");
    try {
      await conn.request("unlock", { passphrase });
      return;
    } catch (e) {
      // A wrong passphrase is ordinary and asks again. A far end that is
      // dying is not disagreeing about the passphrase, and is not retried.
      if (e.fatal || attemptsLeft === 0) throw e;
      error = errorText(e);
    }
  }
}

function tokenFromUrl() {
  return new URLSearchParams(window.location.search).get("token") || "";
}

/** Which node of the user's real graph this page was opened on, if any.
 *
 * Optional, and naming nothing is the ordinary case: the editor authors its
 * own nodes and tests those. `?node=<name>` is how a node that is already in
 * the graph is reached — to try one node's prompt before the rest of it is
 * wired up — and such a node is never written over from here.
 */
function nodeFromUrl() {
  return new URLSearchParams(window.location.search).get("node") || "";
}

function socketUrl() {
  const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${scheme}//${window.location.host}/?token=${encodeURIComponent(tokenFromUrl())}`;
}

/* -- the transcript ------------------------------------------------------ */

function atBottom() {
  if (chat.replaying) return false;
  const box = chat.msgs;
  return !box || box.scrollHeight - box.scrollTop - box.clientHeight < 40;
}

/** Draw recorded events into the chat with `draw`, laying the chat out once.
 *
 * Drawing an event live reads the chat's layout: whether it is scrolled to the
 * bottom, and whether a thinking block has grown past one line. Each read makes
 * the browser lay out the whole chat again, and a saved conversation has
 * thousands of events. While `draw` runs, `atBottom` answers no without reading,
 * and a thinking block stays hidden until its turn moves on to something else.
 * The caller scrolls once when the drawing is done.
 */
function replaying(draw) {
  chat.replaying = true;
  try {
    return draw();
  } finally {
    chat.replaying = false;
  }
}

function append(node) {
  if (!chat.msgs) return node;
  const stick = atBottom();
  chat.msgs.append(node);
  if (stick) chat.msgs.scrollTop = chat.msgs.scrollHeight;
  return node;
}

/** Every line on screen goes through textContent: model and tool output is
 *  text, and rendering it as markup would let a page the agent read decide
 *  what this page does. */
function say(text, kind, label = "") {
  const div = document.createElement("div");
  div.className = "msg " + (kind || "system");
  if (label) {
    const head = document.createElement("div");
    head.className = "msg-label";
    head.textContent = label;
    div.append(head);
  }
  const body = document.createElement("div");
  body.className = "msg-body";
  body.textContent = text;
  div.append(body);
  return append(div);
}

function messageBody(node) {
  if (!node) return node;
  const body = node.querySelector(".msg-body");
  return body || node;
}

function compactArgs(input) {
  if (!input || typeof input !== "object") return "";
  return Object.entries(input)
    .map(([k, v]) => {
      let s = typeof v === "string" ? v : JSON.stringify(v);
      if (s === undefined) s = String(v);
      if (s.length > 60) s = s.slice(0, 60) + "…";
      return `${k}=${s}`;
    })
    .join(" ");
}

function shortOutput(text, limit) {
  const t = String(text).trim();
  limit = limit || 400;
  return t.length <= limit ? t : t.slice(0, limit) + ` … (+${t.length - limit} chars)`;
}

/** What the screen shows of a tool's result.
 *
 * A fetched page is shown by its header -- URL, status and content type -- and
 * not its body. The body is the page's markup, which is there for the model to
 * read, and its first few hundred characters tell a person nothing.
 */
function resultText(ev) {
  const text = String(ev.output || "").trim();
  if (ev.name === "WebFetch" && !ev.is_error) {
    const blank = text.indexOf("\n\n");
    if (blank >= 0) return text.slice(0, blank) + ` … (+${text.length - blank} chars)`;
  }
  return shortOutput(text);
}

/* -- one turn ------------------------------------------------------------ */

/** Renders the event stream of a single turn.
 *
 * Text arrives in chunks and has to keep appending to one node rather than
 * making one per chunk, so the open node is held here and dropped whenever
 * something else interrupts it.
 */
/* -- images in a conversation -------------------------------------------- */

// A stored image's id: the SHA-256 of its bytes.
const MEDIA_ID = /^[0-9a-f]{64}$/;
// The types root serves an image as. Anything else is not drawn.
const MEDIA_TYPES = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);
// Each image fetched, by job and id, so a transcript drawn again asks once.
const mediaUrls = new Map();

/** An <img> for one stored image of a conversation, filled in once root sends it.
 *
 * Asked for over the WebSocket with `get_media`, never by URL: the page's
 * static files are served without the token, and an image of a conversation
 * carries the same authority its transcript does. The bytes become a `Blob`
 * URL of this page's own, so the <img> makes no request of its own.
 */
function mediaImage(jobId, attachment, alt) {
  const img = document.createElement("img");
  img.className = "msg-image";
  img.alt = alt || attachment.alt || "image";
  loadMedia(jobId, attachment.id).then(
    (url) => { img.src = url; },
    () => { img.replaceWith(document.createTextNode("[" + img.alt + ": the image could not be loaded]")); },
  );
  return img;
}

function loadMedia(jobId, id) {
  const key = jobId + "/" + id;
  if (!mediaUrls.has(key)) {
    const pending = (async () => {
      if (!session.conn || !jobId) throw new Error("not connected");
      const result = await session.conn.request("get_media", { job_id: jobId, id });
      if (!result || !MEDIA_TYPES.has(result.content_type)) throw new Error("not an image");
      const raw = atob(String(result.data || ""));
      const bytes = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
      return URL.createObjectURL(new Blob([bytes], { type: result.content_type }));
    })();
    // A failure is not kept, so the next drawing asks again.
    pending.catch(() => mediaUrls.delete(key));
    mediaUrls.set(key, pending);
  }
  return mediaUrls.get(key);
}

class TurnView {
  constructor(nodeName = "") {
    this.nodeName = nodeName;
    this.thinkingNode = null;
    // The answer being streamed: the node it is drawn into, and the markdown
    // source it is drawn from. The source is kept because rendering it is not
    // an append — see `_answer`.
    this.answerNode = null;
    this.answerRaw = "";
    this.renderQueued = false;
    // The tool calls still waiting for their results, by call id, so each
    // result is shown under the call it belongs to. Calls made together arrive
    // before any of their results.
    this.openTools = new Map();
  }

  handle(ev) {
    switch (ev.type) {
      case "text_chunk":     return this._answer(ev.text);
      case "thinking_chunk": return this._chunk("thinkingNode", "thinking", ev.text);
      case "tool_call":      return this._toolCall(ev);
      case "tool_result":    return this._toolResult(ev);
      case "prompt":         return this._plain(ev.text || "", "user");
      case "output":         return this._output(ev.output || {});
      case "notice":         return;
      case "turn_done":      return this._done(ev);
      case "approval_request": return this._approval(ev);
      case "call_started":   return this._plain("Call started", "system");
      case "call_ended":     return this._plain("Call ended", "system");
      case "call_failed":    return this._plain(serverErrorText(ev.detail, ev.code || ""), "system bad");
      case "call_said":
        return ev.role === "user" ? this._plain(ev.text || "", "user") : say(ev.text || "", "agent spoken", ev.node || "");
      default:               return this._plain(JSON.stringify(ev), "system");
    }
  }

  /** What the node emitted, which is its answer rather than a step towards one.
   *
   * Drawn as the reply, not as another tool result. An agent's answer leaves it
   * as an Emit on an open port — the same in a session as in a workflow pass —
   * so this is the one event in the stream that is the thing the user asked for.
   */
  _output(output) {
    const text = String(output.text || "");
    // The images this message carries, by id. Only these are drawn: an image
    // the text names that the message does not list stays as text.
    const listed = new Map((Array.isArray(output.attachments) ? output.attachments : [])
      .filter((item) => item && MEDIA_ID.test(item.id))
      .map((item) => [item.id, item]));
    if (!text && !listed.size) return;
    this._reset();
    if (output.unreachable) {
      say(text, "system note", this._label("[intended message] · " + (output.port || "output")));
      return;
    }
    const stick = atBottom();
    const node = say("", "agent markdown spoken", this.nodeName || output.node || "");
    const body = messageBody(node);
    body.textContent = "";
    const shown = new Set();
    const image = (id, alt) => {
      if (!listed.has(id)) return null;
      shown.add(id);
      return mediaImage(view.jobId, listed.get(id), alt);
    };
    body.append(renderMarkdown(text, { image }));
    // An image the message carries and its text never placed goes underneath.
    for (const [id, item] of listed) {
      if (!shown.has(id)) body.append(mediaImage(view.jobId, item, item.alt));
    }
    if (stick && chat.msgs) chat.msgs.scrollTop = chat.msgs.scrollHeight;
  }

  /** Nothing is being appended to any more: the next event starts its own node.
   *
   * The answer in hand is drawn one last time before it is let go of. A render
   * may be queued for the next frame, and letting the node go with that still
   * pending would lose whatever arrived since the last paint — which is
   * exactly the text right before a tool call.
   */
  _reset() {
    if (this.answerNode) this._renderAnswer();
    this.answerNode = null;
    this.answerRaw = "";
    const stick = atBottom();
    if (this.thinkingNode) this.thinkingNode.classList.remove("pending");
    if (stick && chat.msgs) chat.msgs.scrollTop = chat.msgs.scrollHeight;
    this.thinkingNode = null;
  }

  /** The model's answer, which is markdown often enough to be read as it.
   *
   * The whole answer so far is re-rendered rather than appended to, because
   * markdown is not decidable a chunk at a time: whether a line is a list
   * item, or the second row of a table, or still inside a fence, depends on
   * text that has not arrived. Keeping the source and re-rendering it is the
   * only version of this that is correct mid-stream.
   *
   * Re-rendering is coalesced to one a frame, so the cost is per frame rather
   * than per chunk however fast the tokens arrive.
   */
  _answer(text) {
    if (!text) return;
    const stick = atBottom();
    if (this.thinkingNode) this.thinkingNode.classList.remove("pending");
    if (stick && chat.msgs) chat.msgs.scrollTop = chat.msgs.scrollHeight;
    this.thinkingNode = null;
    if (this.answerNode === null) {
      // An aside, not a reply. What a task writes outside a tool call is
      // addressed to nobody — it is the model narrating its own working, in the
      // message channel rather than the reasoning one. The reply is the Emit,
      // which is drawn as speech by `_output`.
      this.answerNode = say("", "agent markdown aside", this._label("note"));
      this.answerRaw = "";
    }
    this.answerRaw += text;
    this._scheduleRender();
  }

  _scheduleRender() {
    if (this.renderQueued) return;
    this.renderQueued = true;
    const paint = () => {
      this.renderQueued = false;
      this._renderAnswer();
    };
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(paint);
    else setTimeout(paint, 16);
  }

  _renderAnswer() {
    const node = this.answerNode;
    if (!node) return;
    const stick = atBottom();
    const body = messageBody(node);
    body.textContent = "";
    body.append(renderMarkdown(this.answerRaw));
    if (stick && chat.msgs) chat.msgs.scrollTop = chat.msgs.scrollHeight;
  }

  /** The label over a block: the task, and which of its lanes this is.
   *
   * A task has three, and two of them are it talking to itself. Those two are
   * set apart from the reply by how they are drawn, and from each other by this
   * — a shade of italic is too quiet to carry the difference on its own, and a
   * reader who cannot tell the reasoning from a note the task wrote cannot tell
   * what the task was told from what it worked out.
   */
  _label(lane) {
    return this.nodeName ? this.nodeName + " · " + lane : lane;
  }

  _chunk(slot, kind, text) {
    if (!text) return;
    const stick = atBottom();
    if (!this[slot]) this[slot] = say("", kind + " pending", this._label("thinking"));
    const body = messageBody(this[slot]);
    body.textContent += text;
    if (chat.replaying) return;
    const range = document.createRange();
    range.selectNodeContents(body);
    if (range.getClientRects().length > 1) this[slot].classList.remove("pending");
    if (stick && chat.msgs) chat.msgs.scrollTop = chat.msgs.scrollHeight;
  }

  _plain(text, kind) {
    this._reset();
    say(text, kind, this.nodeName || "");
  }

  _toolCall(ev) {
    this._reset();
    const div = document.createElement("div");
    div.className = "tool";
    if (this.nodeName) {
      const label = document.createElement("div");
      label.className = "msg-label";
      label.textContent = this.nodeName;
      div.append(label);
    }
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = "● " + (ev.name || "");
    const args = document.createElement("span");
    args.className = "args";
    args.textContent = " " + compactArgs(ev.input);
    div.append(name, args);
    append(div);
    this.openTools.set(ev.id, div);
  }

  _toolResult(ev) {
    const out = document.createElement("div");
    out.className = "out" + (ev.is_error ? " bad" : "");
    out.textContent = (ev.is_error ? "✗ " : "✓ ") + resultText(ev);
    // One result per call, matched by id. A result with no call waiting for it
    // — anything the runtime reports out of band — gets a block of its own
    // rather than being filed under whichever call happened to come before.
    const call = this.openTools.get(ev.id);
    if (call) {
      call.append(out);
      this.openTools.delete(ev.id);
    } else {
      const div = document.createElement("div");
      div.className = "tool";
      if (this.nodeName) {
        const label = document.createElement("div");
        label.className = "msg-label";
        label.textContent = this.nodeName;
        div.append(label);
      }
      div.append(out);
      append(div);
    }
    if (ev.app && !ev.is_error) {
      const jobId = view.panel === "run" ? view.jobId : "";
      const node = this.nodeName || ev.node || session.node || "";
      const map = say("", "agent spoken app-view", node);
      messageBody(map).append(mcpApps.panel(ev.app, async () => {
        if (!session.conn) throw new Error("not connected");
        return session.conn.request("get_mcp_app", { job_id: jobId, call_id: ev.id, node });
      }));
    }
  }

  _done(ev) {
    this._reset();
    const usage = ev.usage || {};
    const div = document.createElement("div");
    div.className = "done";
    if (this.nodeName) {
      const label = document.createElement("div");
      label.className = "msg-label";
      label.textContent = this.nodeName;
      div.append(label);
    }
    const body = document.createElement("div");
    body.className = "msg-body";
    body.textContent = `[${ev.stop_reason || "done"} · ${usage.summary || ""}]`;
    div.append(body);
    append(div);
  }

  /** The one event that is a question rather than a report.
   *
   * The turn is blocked in the supervisor until this is answered, which is why
   * the card replaces itself with the verdict: an approval that looks
   * answerable twice would leave the user waiting on a decision already made.
   */
  _approval(ev) {
    this._reset();
    append(approvalCard(ev, this.nodeName, (approved) => session.conn.sendApproval(ev.approval_id, approved)));
  }
}

function approvalCard(ev, node, answer) {
  const card = document.createElement("div");
  card.className = "approval";
  if (node) {
    const label = document.createElement("div");
    label.className = "msg-label";
    label.textContent = node;
    card.append(label);
  }

  const head = document.createElement("div");
  head.className = "head";
  head.append(iconEl("alert-triangle"), document.createTextNode(`Approve ${ev.tool_name || "tool"}?`));

  const detail = document.createElement("pre");
  const input = ev.input && typeof ev.input === "object" ? ev.input : {};
  detail.textContent = ev.tool_name === "Bash" && typeof input.command === "string"
    ? input.command : JSON.stringify(input, null, 2);

  const buttons = document.createElement("div");
  buttons.className = "buttons";
  const approve = document.createElement("button");
  approve.type = "button";
  approve.className = "btn primary";
  approve.textContent = "Approve";
  const deny = document.createElement("button");
  deny.type = "button";
  deny.className = "btn";
  deny.textContent = "Deny";
  buttons.append(approve, deny);
  const verdict = document.createElement("div");
  verdict.className = "verdict";
  verdict.setAttribute("role", "status");
  card.append(head, detail, buttons, verdict);

  const decide = async (approved) => {
    approve.disabled = deny.disabled = true;
    verdict.textContent = "";
    try {
      await answer(approved);
      buttons.remove();
      verdict.textContent = approved ? "Approved" : "Denied";
    } catch (error) {
      verdict.textContent = errorText(error);
      approve.disabled = deny.disabled = false;
    }
  };
  approve.onclick = () => decide(true);
  deny.onclick = () => decide(false);
  return card;
}

/** Draw the events of a graph run in one continuous, node-labeled transcript. */
class WorkflowView {
  constructor(channel = "") {
    this.turns = new Map();
    this.channel = channel;
  }

  handle(ev) {
    if (ev.type === "workflow_prompt") {
      say(ev.text || "", "user");
      return;
    }
    if (ev.type === "channel_notice") {
      say(ev.text || "", "system spoken");
      return;
    }
    const node = ev.node || "";
    if (ev.type === "agent_started") {
      this.turns.set(node, new TurnView(node));
      return;
    }
    if (ev.type === "work_transitioned" || ev.type === "call_requested") {
      return;
    }
    if (ev.type === "call_started") {
      this.inCall = true;
      say("Call started", "system");
      return;
    }
    if (ev.type === "call_ended") {
      say("Call ended", "system");
      return;
    }
    if (ev.type === "call_said") {
      if (ev.role === "user") say(ev.text || "", "user");
      else say(ev.text || "", "agent spoken", node);
      return;
    }
    if (ev.type === "agent_finished") {
      const turn = this.turns.get(node);
      if (turn) turn._reset();
      // The detail is the server's error, said as one (`serverErrorText`).
      if (ev.status !== "ok") {
        say(`${node} ${ev.status}` + (ev.detail ? ": " + serverErrorText(ev.detail, ev.code || "") : ""), "system bad");
      }
      return;
    }
    if (ev.type === "pass_complete") {
      // Every output was already drawn as it was produced. What is left to say
      // is that the pass is over, which a workflow that spoke has no need of and
      // one that said nothing does.
      const result = ev.result || {};
      // A call answers out loud, so a pass that was one has said what it had to.
      const called = this.inCall;
      this.inCall = false;
      if (!called && !this.channel && !(result.outputs || []).length && result.status !== "ready" &&
          (result.nodes || []).length &&
          result.nodes.every((outcome) => outcome.status === "ok" &&
            !Object.values(outcome.produced || {}).some(Boolean))) {
        say("No reply was sent. The agent ended without using Emit on an open output port.", "system bad");
      }
      return;
    }
    let turn = this.turns.get(node);
    if (!turn) {
      turn = new TurnView(node);
      this.turns.set(node, turn);
      say(`task ${node}`, "system");
    }
    turn.handle(ev);
  }
}

/** Draw what a session did before this page was watching it.
 *
 * The supervisor keeps the record because the session outlives the pages that
 * watch it, so a page opened after the fact is caught up from that rather than
 * starting blank. The frames are the ones it sent, so they are drawn by the
 * same `TurnView` that draws them live — one per turn, because a view holds the
 * open answer node of the turn it is drawing.
 */
/** Draw recorded frames into the chat, and hand back the last turn's view.
 *
 * The view is returned because a turn may still be running: its remaining
 * chunks have to go on appending to the nodes just drawn rather than starting
 * a second answer beside them.
 */
function replayInto(frames) {
  let view = null;
  let rid = null;
  replaying(() => {
    for (const frame of frames) {
      if (!frame || frame.type !== "event") continue;
      if (view === null || frame.rid !== rid) {
        view = new TurnView();
        rid = frame.rid;
      }
      view.handle(frame.event || {});
    }
  });
  return { view, rid };
}

/** Fill a freshly drawn chat with the conversation the supervisor is holding.
 *
 * The transcript is the seam's and outlives every panel that draws it, so
 * leaving the Test tab and coming back is the same question a client attaching
 * later asks — and it is asked the same way. Nothing is kept in this page to
 * redraw from: a second copy of the record would be a second thing to keep in
 * step with the one the supervisor already keeps.
 *
 * `generation` is what stops a slow answer painting into a panel that has since
 * been replaced. The panel that asked is the only one that may be filled.
 */
async function catchUp(conn, node = session.node || "") {
  const mine = ++chat.generation;
  let caughtUp;
  try {
    caughtUp = await conn.request("attach", { after: 0, node });
  } catch (e) {
    console.warn("could not read the transcript back:", e.message || e);
    return;
  }
  if (mine !== chat.generation || !chat.msgs) return;

  mcpApps.clear();
  chat.msgs.innerHTML = "";
  const { view, rid } = replayInto(caughtUp.events || []);
  // A turn still running keeps the view its own events were just drawn into,
  // so the rest of the answer lands in the same bubble rather than opening a
  // new one under it.
  if (session.busy && view && conn.turn && rid === conn.turn.rid) session.view = view;
  chat.msgs.scrollTop = chat.msgs.scrollHeight;
}

/* -- the Test tab -------------------------------------------------------- */

/** One task's Test tab: the setup card, or the chat once it is running.
 *
 * Called by `workflow.js`, which owns every other tab. This one is here
 * because it is the tab with a session behind it.
 */
function renderTestTab(task) {
  chat.msgs = null;
  const content = el("tabContent");
  if (session.conn && session.node === task.node) renderChat(task, content);
  else {
    renderTestSetup(task, content);
    restoreTestSession(task);
  }
}

/** Restore the selected task's Test session without borrowing another task's. */
async function restoreTestSession(task) {
  if (!session.conn || session.starting || session.busy) return;
  try {
    const caughtUp = await session.conn.request("attach", { after: 0, node: task.node });
    if (!caughtUp.started || caughtUp.node !== task.node || currentTask() !== task || view.tab !== "test") return;
    session.status = await session.conn.request("status", { node: task.node });
    if (currentTask() !== task || view.tab !== "test") return;
    session.node = task.node;
    session.replay = caughtUp.events || [];
    setState("live", "session live");
    renderDetail();
  } catch (e) {
    console.warn("could not restore Test session:", e.message || e);
  }
}

function testIsInteractive(task) {
  return task.authored ? task.agent.canInteract === true : true;
}

/** The panel that starts a session on one task.
 *
 * **Only an interactive task holds a conversation.** Its two open ports are what
 * a person speaks into and hears from, and a task without them has no way to be
 * spoken to. Typing at one of those is not a chat: it is handing the task the
 * message its upstream would have sent, once, to see what it does with it. The
 * panel says which of the two this is, because they read the same on screen and
 * behave differently — a chat goes on, a message is answered and done.
 */
function renderTestSetup(task, content) {
  // The one thing that really makes this button do nothing. An empty system
  // prompt is refused too, by the supervisor — but it is refused with a
  // sentence saying so, which is a better answer than a button greyed out for
  // a reason the user has to guess at from somewhere else on the page.
  let blocked = session.conn ? "" : "Not connected to a supervisor.";
  const chats = testIsInteractive(task);
  const port = chats ? "input" : firstInputPort(task);
  const voice = Boolean(task.agent) && isVoiceModel(task.agent.model);
  if (!blocked && !chats && !port) {
    blocked = "This task has no input port to be given anything on. Make it " +
      "interactive, or connect something to it.";
  }

  content.innerHTML =
    '<div class="test-card"><div class="test-card-hdr">' + icon("flask") +
    (chats ? " Talk to this task" : " Send this task a message") + "</div>" +
    '<div class="panel-note">' +
    (!task.authored
      ? "This node is already in your graph, so nothing here is written over it. "
      : voice
        ? "This task is on a voice model, so you talk to it and hear it answer. What it emits on " +
          '<span style="font-family:var(--font-mono)">output</span> is shown here, and nothing answers ' +
          "what it sends on a connection. The conversation is not kept."
      : chats
        ? 'This task is interactive, so what you type arrives on its ' +
          '<span style="font-family:var(--font-mono)">input</span> port and what it ' +
          'emits on <span style="font-family:var(--font-mono)">output</span> comes back. ' +
          "The conversation is not kept."
        : 'This task is not interactive, so there is no conversation to have with it. ' +
          'What you type is delivered once on its ' +
          '<span style="font-family:var(--font-mono)">' + esc(port || "") + '</span> port, ' +
          "the way its upstream would have delivered it.") +
    "</div>" +
    '<button class="chat-btn" id="startTestBtn"' + (blocked ? ' disabled title="' + esc(blocked) + '"' : "") + ">" +
    (voice ? icon("phone") + " Call" : icon("message-chatbot") + (chats ? " Chat" : " Send a message")) + "</button>" +
    (blocked ? '<div class="empty" style="margin-top:8px">' + esc(blocked) + "</div>" : "") +
    "</div>";

  const button = el("startTestBtn");
  if (!blocked) button.onclick = () => voice ? startTestCall(task) : chats ? startTest(task) : renderTestSeed(task, content);
}

/** Collect the one input a non-interactive task may receive in a Test run. */
function renderTestSeed(task, content) {
  content.innerHTML =
    '<div class="test-card"><div class="test-card-hdr">' + icon("flask") +
    " Send this task a message</div>" +
    '<textarea class="test-input" id="testSeed" rows="1" placeholder="Message for ' +
    esc(task.node) + '…" spellcheck="false"></textarea>' +
    '<button class="chat-btn" id="sendTestSeed">' + icon("arrow-up") +
    " Send this message</button></div>";

  const input = el("testSeed");
  const send = el("sendTestSeed");
  const submitSeed = () => {
    if (input.value.trim()) startTest(task, input.value);
  };
  send.onclick = submitSeed;
  input.oninput = () => resizeTestInput(input);
  input.onkeydown = (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submitSeed();
    }
  };
  resizeTestInput(input);
  input.focus();
}

function resizeTestInput(input) {
  input.style.height = "auto";
  input.style.height = input.scrollHeight + "px";
}

/** Say why a test could not start, under the button that was pressed. */
function testProblem(text) {
  const card = document.querySelector(".test-card");
  if (!card) return;
  const existing = card.querySelector(".test-problem");
  if (existing) existing.remove();
  const line = document.createElement("div");
  line.className = "test-problem";
  line.textContent = friendlyError(text);
  card.append(line);
}

/** Load the graph the supervisor holds, and the model ids it has run.
 *
 * Done at the door, on every connection, because the graph is the thing this
 * page edits and a page that opened on an empty one would offer to save that
 * emptiness over it. It is also what makes the editor pick up where the last
 * tab left off without the user finding a menu item to do it.
 *
 * A graph that will not load is not a reason to keep the user out — the editor
 * works against no supervisor at all. It leaves `workflow.loaded` false, which
 * is what stops the Save button replacing files this page never read.
 */
async function loadWorkflow(conn) {
  // Once per page. A reconnect runs this path again, and a load that replaced
  // the tasks on screen would throw away whatever the user has typed since —
  // a connection dropping is not a reason to lose an unsaved edit. The Save
  // button stays usable because the graph was read on the first connection.
  if (!workflow.loaded) {
    try {
      graphIntoWorkflow(await conn.request("load_graph", {}));
      lastSavedGraph = JSON.stringify(workflowIntoGraph());
      setEditorFailure("load");
      saveState("", "");
      await checkGraphProblems(conn);
    } catch (e) {
      setEditorFailure("load", ["could not load the graph: " + errorText(e)]);
    }
  }
  try {
    // Both halves of the picker, and neither is this page's to hold: the
    // curated ids are the project's known models list, and the recent ones
    // are what the machine has actually run.
    const known = await conn.request("list_known_models", {});
    workflow.knownModels = known.models || [];
    workflow.voiceModelPrefixes = known.voice_model_prefixes || [];
    workflow.newTaskModel = known.new_task_model || "";
    workflow.engines = known.engines || [];
    await refreshRecentModels(conn);
  } catch (e) {
    // A picker offering fewer ids is a smaller inconvenience than a page that
    // will not come up, so this one is noted and dropped.
    console.warn("could not load the model list:", e.message || e);
  }
}

async function refreshRecentModels(conn) {
  if (!conn) return;
  try {
    workflow.recentModels = (await conn.request("recent_models", {})).models || [];
  } catch (e) {
    console.warn("could not refresh recent models:", e.message || e);
  }
}

/** Drop one id from the list the supervisor remembers.
 *
 * The list is what the install ran, so it collects ids nobody meant to keep —
 * a typo, something tried once. Forgetting is the only thing a client may do
 * to it. The answer is the list that is left, so this page and the next one to
 * connect cannot disagree about what is in it.
 *
 * The row is already gone from the menu when this is called: a click that
 * removes something should look like it did, and a supervisor that refuses is
 * reported where the other save failures are.
 */
async function forgetModel(id) {
  if (!session.conn) return;
  try {
    workflow.recentModels = (await session.conn.request("forget_model", { model: id })).models || [];
    setEditorFailure("forget model");
  } catch (e) {
    setEditorFailure("forget model", ["could not forget " + id + ": " + errorText(e)]);
  }
}

/** Delete a task and its sources. An unsaved task only needs a local edit. */
async function deleteTask(task) {
  if (session.workflowTransition || workflowEditInFlight) return;
  workflowEditInFlight = true;
  try {
    // An earlier save can make a task persistent before the delete reaches root.
    await workflowSaveInFlight?.catch(() => {});
    if (task.saved && task.authored) {
      if (!session.conn) {
        setEditorFailure("delete task", ["Reconnect to delete this task and its sources."]);
        return;
      }
      const gone = await session.conn.request("delete_node", { name: task.node });
      const cleanupErrors = (gone.cleanup_errors || []).map((reply) => errorText(ProtocolError.fromReply(reply)));
      setEditorFailure("delete task", cleanupErrors);
      if (!cleanupErrors.length) saveState("ok", `deleted ${task.node} · ${clockTime()}`);
    }
    if (sourcesView.node === task.node) {
      clearTimeout(sourcesView.poll);
      sourcesView.node = "";
    }
    removeTask(task.node);
  } catch (e) {
    setEditorFailure("delete task", [`could not delete ${task.node}: ${errorText(e)}`]);
  } finally {
    workflowEditInFlight = false;
  }
}

/** Ask the user to type a word before something irreversible happens.

 * The page's own dialog rather than `window.prompt`. A browser is free to
 * suppress its built-in dialogs — a page in a sandboxed frame gets none at
 * all, and a user who has ticked "prevent this page from creating more
 * dialogs" gets none after the first — and a suppressed prompt is
 * indistinguishable from a button that does nothing. A confirmation that
 * silently answers "no" is a control the user cannot reach.
 *
 * Typing the word is the confirmation, not a click. A click is what got the
 * user here, and the button that acts stays disabled until the field says the
 * word, so nothing irreversible is one stray press away.
 *
 * Resolves true if they typed it and pressed the button, false for every other
 * way out — cancelling, Escape, or clicking away from the card.
 *
 * `body` is markup, so the caller can name a path in it; the rest is text.
 */
function confirmByTyping({ title, body, word, action }) {
  return new Promise((resolve) => {
    const scrim = document.createElement("div");
    scrim.className = "confirm";
    scrim.innerHTML =
      '<div class="confirm-card" role="dialog" aria-modal="true">' +
      '<div class="confirm-title">' + esc(title) + "</div>" +
      '<p class="confirm-body">' + body + "</p>" +
      '<label class="confirm-ask" for="confirmWord">Type <b>' + esc(word) +
      "</b> to confirm</label>" +
      '<input class="confirm-input" id="confirmWord" spellcheck="false" autocomplete="off">' +
      '<div class="confirm-actions">' +
      '<button class="btn" data-answer="no" type="button">Cancel</button>' +
      '<button class="btn danger" data-answer="yes" type="button" disabled>' +
      esc(action) + "</button></div></div>";

    const done = (answer) => {
      document.removeEventListener("keydown", onKey, true);
      scrim.remove();
      resolve(answer);
    };
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        done(false);
      }
    };

    const field = scrim.querySelector(".confirm-input");
    const act = scrim.querySelector('[data-answer="yes"]');
    field.oninput = () => {
      act.disabled = field.value.trim().toLowerCase() !== word.toLowerCase();
    };
    field.onkeydown = (e) => {
      if (e.key === "Enter" && !act.disabled) {
        e.preventDefault();
        done(true);
      }
    };
    scrim.onclick = (e) => {
      // Outside the card is a way out, and the same one Cancel is: this dialog
      // is in front of something that cannot be undone, so the answer a stray
      // click gives has to be no.
      if (e.target === scrim) done(false);
      const button = e.target.closest("[data-answer]");
      if (button) done(button.dataset.answer === "yes");
    };
    document.addEventListener("keydown", onKey, true);
    document.body.append(scrim);
    field.focus();
  });
}

/** Reset the project: delete its workflow, sources, settings and state.
 *
 * In the Danger Zone. It clears the workflow, every task's sources, what each task wrote in
 * its workspace, the conversations, the logs and the project's settings. It is
 * the supervisor that does it, because the folder is the supervisor's and this
 * page only ever knew its name.
 *
 * Typing the word confirms the reset before the project is cleared.
 *
 * What is on screen is reloaded afterwards. The page held the workflow that
 * has just been deleted, and leaving those tasks on screen would leave the
 * autosave writing them straight back.
 */
async function resetProject() {
  if (!session.conn) {
    setEditorFailure("reset", ["not connected to a supervisor"]);
    return;
  }
  const folder = projectFolder() || "the project folder";
  const sure = await confirmByTyping({
    title: "Project reset",
    body: "Everything semagentic keeps under <span class=\"danger-path\">" + esc(folder) +
          "</span> is deleted: workflow.yaml, docs/, system/, prepared task code in code/, and everything in .semagentic/ — " +
          "what each task wrote in its workspace, the conversations, the logs and channel state. " +
          "The egress proxy restarts with a fresh configuration and empty logs. There is no going back.",
    word: "yes",
    action: "Project reset",
  });
  if (!sure || session.workflowTransition || workflowEditInFlight) return;

  saveState("", "resetting…");
  // Held for the whole reset, so the autosave cannot write the workflow on
  // screen back between the delete and the reload below.
  workflowEditInFlight = true;
  try {
    await workflowSaveInFlight?.catch(() => {});
    const conn = session.conn;
    const gone = await conn.request("reset_project", {});
    // The workflow, the settings and the remembered models are all files the
    // reset deleted, so each is read again rather than left as it was.
    graphIntoWorkflow(await conn.request("load_graph", {}));
    lastSavedGraph = JSON.stringify(workflowIntoGraph());
    view.taskId = null;
    applySystemSettings(await conn.request("get_system_settings", {}));
    await refreshRecentModels(conn);
    graphProblems = [];
    editorFailures.clear();
    render();
    // The folder is named on the panel the button is on, so the line that
    // reports the click says what happened rather than repeating the path.
    const count = (gone.removed || []).length;
    saveState("ok", `project reset · ${count} entr${count === 1 ? "y" : "ies"} · ${clockTime()}`);
  } catch (e) {
    setEditorFailure("reset", ["could not reset the project: " + errorText(e)]);
  } finally {
    workflowEditInFlight = false;
  }
}

/** Store this install's API keys and tokens in the OS keychain.
 *
 * The gateway reports whether the store needs unlocking and whether it holds
 * keys, so the dialog asks for a passphrase before reading existing values.
 * That passphrase is spent on the read alone: OK asks for one of its own to
 * commit with, which the gateway accepts whatever it is — see
 * `openSecretsDialog`.
 */
/** Open **Manage secrets** for the first page ever to attach to a new project.
 *
 * An empty user keychain needs no unlock prompt, so offer to fill it on the
 * first attach. Projects with credentials already configured skip the dialog.
 * The server reports the first attach once, so a user who closes the dialog is
 * not asked again; the Danger Zone button is still there.
 */
async function offerSecretsToNewProject() {
  try {
    if ((await session.conn.request("secrets_status", {})).has_stored) return;
  } catch (e) {
    return; // the button still works; a failed offer is not a failed connect
  }
  await manageSecrets();
}

async function manageSecrets() {
  if (!session.conn) {
    setEditorFailure("secrets", ["not connected to a supervisor"]);
    return;
  }
  let status;
  try {
    status = await session.conn.request("secrets_status", {});
  } catch (e) {
    setEditorFailure("secrets", ["could not read the keychain status: " + errorText(e)]);
    return;
  }
  const groups = status.groups || [];
  const takesPassphrase = !!status.takes_passphrase;
  let needsUnlock;
  try {
    needsUnlock = (await session.conn.request("needs_unlock", {})).needed;
  } catch (e) {
    setEditorFailure("secrets", ["could not read the keychain state: " + errorText(e)]);
    return;
  }
  if (takesPassphrase && (needsUnlock || status.has_stored)) {
    if ((await unlockSecretsStore()) === null) return; // cancelled, or gave up after three tries
  }

  let values;
  try {
    values = (await session.conn.request("get_secrets", {})) || {};
  } catch (e) {
    setEditorFailure("secrets", ["could not read the stored secrets: " + errorText(e)]);
    return;
  }
  setEditorFailure("secrets");
  await openSecretsDialog(groups, values, takesPassphrase);
}

/** Ask for the keychain passphrase and unlock the store with it, retrying a
 * wrong one up to three times — the same shape {@link unlockIfNeeded} asks
 * in at startup. Resolves the passphrase that worked, or `null` if the user
 * cancelled or ran out of attempts.
 */
async function unlockSecretsStore() {
  const ATTEMPTS = 3;
  let error = "";
  for (let left = ATTEMPTS; left > 0; left--) {
    const typed = await askSecretsPassphrase({
      title: "Unlock the keychain",
      body: "Enter the passphrase that unlocks the OS keychain.",
      action: "Unlock",
      error,
    });
    if (typed === null) return null;
    try {
      await session.conn.request("unlock", { passphrase: typed });
      setEditorFailure("secrets");
      return typed;
    } catch (e) {
      error = errorText(e);
    }
  }
  setEditorFailure("secrets", ["could not unlock the keychain: " + error]);
  return null;
}

/** Wire every "show/hide" toggle a dialog drew next to a password field.
 *
 * One handler for all of them, called once after a dialog's markup is built:
 * each button names the field beside it with `data-toggle`, so nothing here
 * has to know how many fields a given dialog has.
 */
function wireSecretToggles(scrim) {
  scrim.querySelectorAll(".field-eye").forEach((button) => {
    button.onclick = (e) => {
      e.preventDefault();
      const input = scrim.querySelector("#" + button.dataset.toggle);
      if (!input) return;
      const reveal = input.type === "password";
      input.type = reveal ? "text" : "password";
      button.innerHTML = icon(reveal ? "eye-off" : "eye");
      button.title = reveal ? "Hide" : "Show";
    };
  });
}

/** One password field with the show/hide toggle every field of this kind gets. */
function secretField(id, placeholder = "", value = "") {
  return (
    '<div class="secrets-field">' +
    '<input class="confirm-input mono" id="' + esc(id) + '" type="password" ' +
    'autocomplete="off" spellcheck="false"' +
    (placeholder ? ' placeholder="' + esc(placeholder) + '"' : "") +
    ' value="' + esc(value) + '">' +
    '<button class="field-eye" type="button" data-toggle="' + esc(id) + '" tabindex="-1" title="Show">' +
    icon("eye") + "</button></div>"
  );
}

/** A passphrase prompt of its own, apart from the fields dialog: one use
 * unlocks a store that already holds something, another chooses the
 * passphrase a new one is created with. Resolves the typed passphrase, or
 * `null` for Cancel, Escape, or a click outside the card.
 *
 * `confirm: true` asks for it twice and holds the dialog open until the two
 * match — for choosing a passphrase, not for recalling one that is already
 * known, so only the commit prompt uses it.
 */
function askSecretsPassphrase({ title, body, action, error, confirm }) {
  return new Promise((resolve) => {
    const scrim = document.createElement("div");
    scrim.className = "confirm";
    scrim.innerHTML =
      '<div class="confirm-card" role="dialog" aria-modal="true">' +
      '<div class="confirm-title">' + esc(title) + "</div>" +
      '<p class="confirm-body">' + esc(body) + "</p>" +
      '<p class="secrets-error" id="secretsPassError"' + (error ? "" : " hidden") + '>' +
      esc(error || "") + "</p>" +
      secretField("secretsPassInput") +
      (confirm ? secretField("secretsPassConfirm", "Retype to confirm") : "") +
      '<div class="confirm-actions">' +
      '<button class="btn" data-answer="cancel" type="button">Cancel</button>' +
      '<button class="btn primary" data-answer="ok" type="button">' + esc(action) + "</button>" +
      "</div></div>";
    wireSecretToggles(scrim);

    const errEl = () => scrim.querySelector("#secretsPassError");
    const done = (answer) => {
      document.removeEventListener("keydown", onKey, true);
      scrim.remove();
      resolve(answer);
    };
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        done(null);
      }
    };
    const field = scrim.querySelector("#secretsPassInput");
    const confirmField = confirm ? scrim.querySelector("#secretsPassConfirm") : null;
    const submit = () => {
      if (confirmField && field.value !== confirmField.value) {
        errEl().textContent = "The two do not match.";
        errEl().hidden = false;
        confirmField.focus();
        return;
      }
      done(field.value);
    };
    field.onkeydown = (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      if (confirmField) confirmField.focus();
      else submit();
    };
    if (confirmField) {
      confirmField.onkeydown = (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          submit();
        }
      };
    }
    scrim.onclick = (e) => {
      if (e.target === scrim) {
        done(null);
        return;
      }
      const button = e.target.closest("[data-answer]");
      if (!button) return;
      if (button.dataset.answer === "cancel") done(null);
      else submit();
    };
    document.addEventListener("keydown", onKey, true);
    document.body.append(scrim);
    field.focus();
  });
}

/** What a custom secret may be called. The gateway is what decides; the same
 * rule is applied here so a mistyped name is reported while the dialog is
 * still open on it. */
const CUSTOM_SECRET_NAME = /^[A-Z][A-Z0-9_]*$/;
const CUSTOM_SECRET_NAME_MAX = 48;
const CUSTOM_SECRETS_MAX = 24;

/** The "Manage secrets" dialog itself: one field per built-in secret, under
 * the heading of its group, then a row per custom one, already unlocked and
 * filled with what is actually stored. A custom secret is one the user names,
 * for a service this build does not know, such as a third-party tool server's
 * API key. `groups` holds the built-in secrets, each group a `label` and its
 * `fields`, and every other key of `values` is a custom secret.
 *
 * No passphrase field here — reading them used whatever unlocked the store on
 * the way in, and OK asks for its own passphrase to commit with, which is the
 * one this write leaves the store keyed by. Typing the same one back is fine;
 * typing a different one rotates it — either way `set_secrets` starts the file
 * fresh, so what it was keyed with before this write does not have to be given
 * again.
 *
 * OK asks for that passphrase only when something on screen actually differs
 * from what the dialog opened with — an OK pressed on an unedited form has
 * nothing to commit, and asking to unlock the store for a write that changes
 * nothing would be asking for nothing.
 */
function openSecretsDialog(groups, values, takesPassphrase) {
  return new Promise((resolve) => {
    const scrim = document.createElement("div");
    scrim.className = "confirm";
    const names = groups.flatMap((group) => group.fields);
    const rows = groups.map((group) =>
      '<div class="secrets-group">' + esc(group.label) + "</div>" +
      group.fields.map((name) =>
        '<div class="secrets-row">' +
        '<label class="secrets-label" for="secret_' + esc(name) + '">' + esc(name) + "</label>" +
        secretField("secret_" + name, "", values[name] || "") +
        "</div>"
      ).join("")
    ).join("");
    scrim.innerHTML =
      '<div class="confirm-card secrets-card" role="dialog" aria-modal="true">' +
      '<div class="confirm-title">Manage secrets</div>' +
      '<p class="confirm-body">Secrets are stored only in the OS keychain. ' +
      "Changes apply to every project run by this OS user.</p>" +
      rows +
      '<div class="secrets-group">Custom</div>' +
      '<div id="secretsCustom"></div>' +
      '<button class="link-btn" data-answer="add" type="button">' + icon("plus") + " Add secret</button>" +
      '<p class="secrets-error" id="secretsError" hidden></p>' +
      '<div class="confirm-actions">' +
      '<button class="btn" data-answer="clear" type="button">Clear</button>' +
      '<button class="btn" data-answer="cancel" type="button">Cancel</button>' +
      '<button class="btn primary" data-answer="ok" type="button" disabled>OK</button>' +
      "</div></div>";
    wireSecretToggles(scrim);

    const errEl = () => scrim.querySelector("#secretsError");
    const okButton = scrim.querySelector('[data-answer="ok"]');
    const customBox = scrim.querySelector("#secretsCustom");

    /** What is on screen: each built-in field, then each custom row as a name
     * and a value. A custom row with neither is an unused row and is left out. */
    const readFields = () => {
      const builtin = {};
      names.forEach((name) => {
        builtin[name] = scrim.querySelector("#secret_" + name).value;
      });
      const custom = [];
      customBox.querySelectorAll("[data-custom]").forEach((row) => {
        const name = row.querySelector("[data-name]").value.trim();
        const value = row.querySelector(".secrets-field input").value;
        if (name || value.trim()) custom.push([name, value]);
      });
      return { builtin, custom };
    };

    // Set once the stored secrets are drawn, and compared against from then on.
    let opened = null;
    // Disabled until what is on screen differs from what the dialog opened
    // with, so there is nothing to press OK on until there is something to
    // commit.
    const refreshOkState = () => {
      okButton.disabled = opened === null || JSON.stringify(readFields()) === opened;
    };
    names.forEach((name) => {
      scrim.querySelector("#secret_" + name).oninput = refreshOkState;
    });

    let customRows = 0;
    const addCustomRow = (name, value) => {
      const id = "secret_custom_" + customRows++;
      const row = document.createElement("div");
      row.className = "secrets-row";
      row.dataset.custom = "";
      row.innerHTML =
        '<input class="confirm-input secrets-name" data-name type="text" autocomplete="off" ' +
        'spellcheck="false" maxlength="' + CUSTOM_SECRET_NAME_MAX + '" ' +
        'placeholder="NAME_OF_SECRET" value="' + esc(name) + '">' +
        secretField(id, "value", value) +
        '<button class="icon-btn" data-remove type="button" title="Remove this secret">' +
        icon("trash") + "</button>";
      wireSecretToggles(row);
      const nameField = row.querySelector("[data-name]");
      nameField.oninput = () => {
        // A name is stored in capitals, so it is shown that way as it is typed.
        const caret = nameField.selectionStart;
        nameField.value = nameField.value.toUpperCase();
        nameField.setSelectionRange(caret, caret);
        refreshOkState();
      };
      row.querySelector("#" + id).oninput = refreshOkState;
      row.querySelector("[data-remove]").onclick = () => {
        row.remove();
        refreshOkState();
      };
      customBox.append(row);
      return nameField;
    };
    Object.keys(values).filter((name) => !names.includes(name)).forEach((name) => {
      addCustomRow(name, values[name]);
    });
    opened = JSON.stringify(readFields());

    /** Why the custom rows cannot be saved as they stand, or "" when they can. */
    const customProblem = (custom) => {
      const seen = new Set();
      for (const [name, value] of custom) {
        if (!name) return "A custom secret needs a name.";
        if (!CUSTOM_SECRET_NAME.test(name) || name.length > CUSTOM_SECRET_NAME_MAX) {
          return name + " is not a secret name. Use capital letters, digits and _, starting with a letter.";
        }
        if (names.includes(name)) return name + " is a built-in secret. Enter it in its own field.";
        if (seen.has(name)) return name + " is listed twice.";
        if (!value.trim()) return name + " has no value. Enter one, or remove the row.";
        seen.add(name);
      }
      if (custom.length > CUSTOM_SECRETS_MAX) {
        return "At most " + CUSTOM_SECRETS_MAX + " custom secrets can be stored.";
      }
      return "";
    };

    const close = () => {
      document.removeEventListener("keydown", onKey, true);
      scrim.remove();
      resolve();
    };
    const onKey = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        close();
      }
    };
    scrim.onclick = async (e) => {
      if (e.target === scrim) {
        close();
        return;
      }
      const button = e.target.closest("[data-answer]");
      if (!button) return;

      if (button.dataset.answer === "cancel") {
        close();
        return;
      }
      if (button.dataset.answer === "add") {
        addCustomRow("", "").focus();
        return;
      }
      if (button.dataset.answer === "clear") {
        names.forEach((name) => {
          scrim.querySelector("#secret_" + name).value = "";
        });
        customBox.replaceChildren();
        refreshOkState();
        return;
      }

      // OK: every field, as one write — unless nothing on screen differs from
      // what the dialog opened with, in which case there is nothing to commit
      // and asking for a passphrase to write it would be asking for nothing.
      // The button is disabled in that case, but the check stays as the one
      // that actually decides — the button only reflects it.
      const fields = readFields();
      if (JSON.stringify(fields) === opened) {
        close();
        return;
      }
      const problem = customProblem(fields.custom);
      if (problem) {
        errEl().textContent = problem;
        errEl().hidden = false;
        return;
      }
      const newValues = { ...fields.builtin };
      fields.custom.forEach(([name, value]) => {
        newValues[name] = value;
      });

      let writePassphrase = "";
      if (takesPassphrase) {
        // Asked here rather than reused from unlocking to read: a write always
        // starts the store fresh, so this is the passphrase it is keyed by
        // from now on, not a check against whatever it was keyed by before.
        writePassphrase = await askSecretsPassphrase({
          title: "Set a keychain passphrase",
          body: "Choose the passphrase this update stores the keychain under. " +
                "Typing the same one keeps it; typing a different one changes it. " +
                "You will need whichever it is to change these secrets again.",
          action: "OK",
          confirm: true,
        });
        if (writePassphrase === null) return; // aborts the write; fields stay as typed
      }

      button.disabled = true;
      errEl().hidden = true;
      try {
        const saved = await session.conn.request("set_secrets", {
          values: newValues,
          passphrase: writePassphrase || "",
        });
        applySystemSettings(saved);
        close();
        saveState("ok", "secrets updated · " + clockTime());
      } catch (err) {
        // Left open, not closed: a rejected passphrase is retried here rather
        // than by reopening the dialog and retyping every field again.
        button.disabled = false;
        errEl().textContent = errorText(err);
        errEl().hidden = false;
      }
    };
    document.addEventListener("keydown", onKey, true);
    document.body.append(scrim);
  });
}

/** Write the workflow this page holds, as the one graph it is.
 *
 * The supervisor takes a graph, never a node: a graph of one node is still a
 * graph, and changing one task of five is still a changed graph. `save_graph`
 * writes the graph it is given — a node left out of one is a node out of play —
 * which is why this is refused until a load has said what is there.
 */
async function saveWorkflow(conn) {
  while (workflowSaveInFlight) await workflowSaveInFlight.catch(() => {});
  workflowSaveInFlight = writeWorkflow(conn);
  try {
    const saved = await workflowSaveInFlight;
    setEditorFailure("save");
    return saved;
  } catch (error) {
    const problems = error?.problems;
    setEditorFailure("save", problems?.length ? problems : [errorText(error)]);
    throw error;
  } finally {
    workflowSaveInFlight = null;
  }
}

async function writeWorkflow(conn) {
  if (!workflow.loaded) {
    throw new Error(
      "this page has not read the graph on disk, so saving would replace it with " +
      "what is on screen. Reconnect and try again."
    );
  }
  if (pendingTaskRenames.size) await Promise.all(pendingTaskRenames);
  for (const task of workflow.tasks) {
    if (!task.authored || !task.saved || (session.workflowActive && task.agent.code)) continue;
    await renameTask(task, task.name);
  }
  const graph = workflowIntoGraph();
  const codeChanges = new Map();
  if (!session.workflowActive) {
    for (const node of graph.nodes) {
      const task = taskByNode(node.name);
      const draft = codeDrafts.get(task);
      if (!codeChanged(task, draft)) continue;
      const code = copyCodeBundle(draft.bundle);
      node.spec = nodeSpec({ ...task, agent: { ...task.agent, code } });
      codeChanges.set(task, code);
    }
  }
  const saved = await conn.request("save_graph", graph);
  for (const [task, code] of codeChanges) {
    task.agent.code = code;
  }
  // From here these names are what files are called, so a later rename is the
  // supervisor's to carry out. Marked from what it says it wrote rather than
  // from what was sent, so a task is only treated as being on disk once
  // something there answers to its name.
  for (const name of saved.nodes || []) {
    const task = taskByNode(name);
    if (task) task.saved = true;
  }
  lastSavedGraph = JSON.stringify(graph);
  return saved;
}

/** Put the save progress or confirmation beside the run button. */
function saveState(kind, text) {
  const line = el("saveState");
  if (!line) return;
  line.textContent = text;
  line.title = text;
  line.dataset.kind = kind;
  line.hidden = !text;
}

// What the last check said would stop the workflow running: one per problem,
// each with its code (`friendlyProblem`), `[]` when nothing would.
let graphProblems = [];
// A failed operation stays visible until that operation succeeds or is no longer needed.
const editorFailures = new Map();

function setEditorFailure(operation, items = [], title = "") {
  if (items.length) {
    editorFailures.set(operation, { title, items });
    saveState("", "");
  } else if (!editorFailures.delete(operation)) return;
  refreshWorkflowErrors();
}

/** The same list drives the sidebar count and the Errors page. */
function workflowErrors() {
  const entries = new Map(graphProblems.map((problem) => [friendlyProblem(problem), { problem }]));
  for (const { title, items } of editorFailures.values()) {
    for (const problem of items) entries.set(friendlyProblem(problem), { problem, title });
  }
  return [...entries.values()];
}

function refreshWorkflowErrors() {
  renderSidebar();
  if (view.panel === "problems") renderDetail();
}

/** Take up what root's check of the workflow found, and count them on the sidebar's Errors row.
 *
 * Run on every save and once when the workflow loads, so a problem shows up
 * while the author is still making it. `saved` is the line to show beside the
 * run button. The Errors panel, when it is showing these, is redrawn with them.
 */
function showGraphProblems(problems, saved) {
  graphProblems = Array.isArray(problems) ? problems.slice() : [];
  saveState(saved ? "ok" : "", saved || "");
  refreshWorkflowErrors();
}

function openWorkflowErrors() {
  selectPanel("problems");
}

/** Ask root what would stop the workflow on disk running. For a workflow just loaded, which no save has checked. */
async function checkGraphProblems(conn) {
  try {
    const checked = await conn.request("check_graph", {});
    showGraphProblems(replyProblems(checked.problem_details, checked.problems), "");
  } catch (e) {
    console.warn("could not check the workflow:", e.message || e);
  }
}
/** Show why Start workflow or Stop workflow failed. */
function showRunFailure(action, error) {
  const problems = error?.problems;
  view.panel = "problems";
  setEditorFailure("run", problems?.length ? problems : [errorText(error)], `Could not ${action} the workflow`);
}

function renderProblemsPanel(panel) {
  const errors = workflowErrors();
  panel.innerHTML =
    panelHeader("alert-triangle", "Errors") +
    '<div class="dt-body">' +
    errors.map(({ problem, title }) => {
      const source = problemSource(problem);
      return '<div class="panel-card run-problem"' + (source ? ' title="' + esc(source) + '"' : "") + ">" +
        (title ? "<strong>" + esc(title) + "</strong><br>" : "") + esc(friendlyProblem(problem)) + "</div>";
    }).join("") +
    (errors.length ? "" : '<div class="empty">No errors.</div>') +
    "</div>";
}

async function autoSave() {
  if (!session.conn || !workflow.loaded || session.workflowTransition ||
      workflowSaveInFlight || workflowEditInFlight) return;

  const graphChanged = JSON.stringify(workflowIntoGraph()) !== lastSavedGraph;
  const codeDirty = !session.workflowActive && workflow.tasks.some((task) => codeChanged(task));
  if (!graphChanged && !codeDirty) {
    setEditorFailure("save");
    return;
  }

  saveState("", "saving…");
  const saved = await saveWorkflow(session.conn).catch(() => null);
  if (!saved) return;
  const count = (saved.nodes || []).length;
  showGraphProblems(replyProblems(saved.problem_details, saved.problems),
    `saved ${count} task${count === 1 ? "" : "s"} · ${clockTime()}`);
}

function clockTime() {
  return new Date().toLocaleTimeString();
}

async function startTest(task, seed = "") {
  if (session.starting || session.workflowTransition || !session.conn) return;

  // Asked here as well as at the far end, and not to gate the button: the
  // supervisor's refusal names the file a prompt lives in, which is the right
  // answer for a client that authored one and the wrong one for a page with
  // the box on its other tab. Same rule, said where the user can act on it.
  if (task.authored && !task.agent.prompt.trim()) {
    testProblem(
      "A system prompt is required before this task can be tested. Add one on " +
      "the Agent tab; it defines the agent's complete objective."
    );
    return;
  }

  session.starting = true;
  const startButton = el("startTestBtn");
  const seedButton = el("sendTestSeed");
  if (startButton) startButton.disabled = true;
  if (seedButton) seedButton.disabled = true;
  try {
    // Only what this page authored. A node that came from the user's graph has
    // its own spec and prompt on disk, and this page holds neither — writing
    // what it does hold would replace them with a blank.
    if (task.authored) {
      setState("working", "saving the workflow");
      await saveWorkflow(session.conn);
      saveState("ok", "saved · " + clockTime());
    }

    setState("working", "starting " + task.node);
    session.status = await session.conn.request("start_session", {
      node: task.node,
      test: true,
      // Only what belongs to the run. The model, its limits and the tools are
      // the node's own and were just written into its spec, so sending them
      // here as well would be a second, session-wide copy that the next task's
      // session would inherit.
      config: { permissions: workflow.permissions },
    });
    await refreshRecentModels(session.conn);
    session.node = task.node;
    session.replay = null;
    setState("live", "session live");
    renderDetail();
    await catchUp(session.conn, task.node);
    say(
      `session started · ${session.status.node || task.node} · ${modelLabel(session.status.model)} · ` +
      `${session.status.provider_kind} · permissions ${session.status.permissions}`,
      "system"
    );
    if (seed.trim()) await submit(seed);
  } catch (e) {
    setState("error", "could not start");
    renderDetail();
    testProblem(errorText(e));
  } finally {
    session.starting = false;
  }
}

function renderChat(task, content) {
  const status = session.status || {};
  const stale = status.model && modelIdFor(status.model) !== modelIdFor(task.agent.model);
  const chats = testIsInteractive(task);
  const voice = Boolean(task.agent) && isVoiceModel(status.model || task.agent.model);
  const callOpen = voice && testCallOpen();
  // A voice task works only during a call, so there is nothing to type to until one is open.
  const needsCall = voice && !callOpen;

  content.innerHTML =
    (stale
      ? '<div class="panel-note">This session is running ' + esc(modelLabel(status.model)) +
        ". The model on the Agent tab changed; start the test again to apply it.</div>"
      : "") +
    '<div class="chat-wrap"><div class="chat-msgs" id="chatMsgs"></div>' +
    (chats ? '<div class="chat-input-wrap">' +
    '<textarea class="chat-input" id="chatInput" rows="1" placeholder="' +
    (needsCall ? "Press Call to talk to this task" : "Message the agent…") + '" ' +
    'spellcheck="false"' + (needsCall ? " disabled" : "") + "></textarea>" +
    '<button class="chat-send" id="chatSend" title="Send"' + (needsCall ? " disabled" : "") + ">" + icon("arrow-up") + "</button>" +
    "</div>" : "") +
    // What this chat is running, and the one thing that ends it. Under the
    // conversation rather than over it: the model is what the answers came
    // from, and a button that ends a session should not sit where a button
    // that navigates would.
    '<div class="chat-foot">' +
    '<span class="chat-with">' + esc(modelLabel(status.model || task.agent.model)) +
    (status.provider_kind ? " · " + esc(status.provider_kind) : "") + "</span>" +
    '<span class="chat-state"><span class="dot" id="chatDot"></span>' +
    '<span id="chatState"></span></span>' +
    (voice
      ? '<button class="chat-call' + (callOpen ? " on" : "") + '" id="testCall">' + icon("phone") +
        (callOpen ? "Hang up" : "Call") + "</button>"
      : "") +
    // Hang up ends the test, so a call in progress has no need of this as well.
    (callOpen ? "" : '<button class="chat-end" id="chatEnd" >' + icon("player-stop") + "End this chat</button>") +
    "</div></div>";

  chat.msgs = el("chatMsgs");
  chat.input = el("chatInput");
  chat.send = el("chatSend");

  const endBtn = el("chatEnd");
  if (endBtn) endBtn.onclick = () => endSession();
  const callBtn = el("testCall");
  if (callBtn) callBtn.onclick = () => toggleTestCall(task);
  // The footer exists now, so the state belongs in it rather than in the
  // sidebar. Painted here as well as from `render`, because a chat can be
  // drawn without a full redraw behind it.
  paintState();
  if (chat.send && chat.input) {
    chat.send.onclick = () => submit(chat.input.value);
    chat.input.oninput = () => resizeInput();
    chat.input.onkeydown = (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        submit(chat.input.value);
      }
    };
  }

  // What the session did before this panel existed. A panel is drawn afresh
  // every time this tab is opened, so without this the conversation would look
  // as though it had never happened — while the supervisor was holding all of
  // it the whole time.
  if (session.replay) {
    replayInto(session.replay);
    session.replay = null;
  } else if (session.conn && !session.starting) {
    catchUp(session.conn);
  }
  requestAnimationFrame(() => {
    if (chat.msgs) chat.msgs.scrollTop = chat.msgs.scrollHeight;
  });
  if (chat.input) chat.input.focus();
}

/** Grow the prompt box to fit what is being typed. */
function resizeInput() {
  const box = chat.input;
  if (!box) return;
  box.style.height = "auto";
  box.style.height = box.scrollHeight + "px";
}

async function submit(text) {
  if (typeof testCallOpen === "function" && testCallOpen()) return typeIntoTestCall(text);
  if (session.busy || !session.conn || !text.trim()) return;
  const line = text.trim();
  if (chat.input) {
    chat.input.value = "";
    resizeInput();
  }

  session.busy = true;
  if (chat.send) chat.send.disabled = true;
  setState("working", "thinking");
  say(line, "user");
  session.view = new TurnView();
  try {
    // Read from `session` on every event rather than closed over: a panel
    // rebuilt mid-turn replaces this view with one holding its own nodes.
    await session.conn.runTurn(line, (ev) => session.view.handle(ev), session.node || "");
    setState("live", "session live");
  } catch (e) {
    say(errorText(e), "system bad");
    if (e.fatal) {
      setState("error", "session ended");
      session.node = null;
    } else {
      setState("live", "session live");
    }
  } finally {
    session.busy = false;
    session.view = null;
    if (chat.send) chat.send.disabled = false;
    if (chat.input) chat.input.focus();
  }
}

/** End the session this task is chatting with, and nothing else.
 *
 * One supervisor holds one session at a time, so ending one leaves it able to
 * start the next: the editor stays where it is, this task's Test tab goes back
 * to its setup card, and the supervisor keeps serving. Being finished with a
 * chat is not being finished with the editor.
 *
 * The transcript goes with the session, which is why nothing here tries to keep
 * it: it was the record of a session that has ended.
 */
async function endSession() {
  const conn = session.conn;
  if (!conn) return;
  setState("working", session.busy ? "ending after this turn" : "ending");
  try {
    await conn.request("end_session", { node: session.node || "" });
  } catch (e) {
    // A supervisor that will not answer has not ended the session, so the page
    // says so rather than drawing a setup card over a runtime that is still up.
    setState("error", errorText(e));
    return;
  }
  session.node = null;
  session.status = {};
  session.replay = null;
  chat.msgs = null;
  setState("idle", "no session");
  render();
}

/** One run's transcript as plain text, on the clipboard.
 *
 * Built from the run's own frames rather than scraped from the page, so what is
 * copied is what happened rather than what fitted on screen — a long run is
 * scrolled, and a node whose events were collapsed is still part of it.
 *
 * `clean` is the conversation toggle, so what is copied is what is being looked
 * at: with it on, what was asked and what each task said; with it off, the
 * working too — every tool call, its result, and each task thinking aloud.
 */
function transcriptOf(run, clean) {
  const lines = [];
  const pending = {};
  for (const frame of (run && run.events) || []) {
    if (!frame || frame.type !== "event") continue;
    const ev = frame.event || {};
    const who = ev.node || "";
    if (ev.type === "workflow_prompt" || ev.type === "prompt") {
      lines.push("user: " + String(ev.text || "").trim());
    } else if (ev.type === "output") {
      lines.push(who + ": " + String((ev.output || {}).text || "").trim());
    } else if (ev.type === "call_said") {
      lines.push((ev.role === "user" ? "user" : who) + ": " + String(ev.text || "").trim());
    } else if (clean) {
      continue;
    } else if (ev.type === "text_chunk") {
      // A note the task wrote, not something it said — named as the screen names
      // it, and dropped with the rest of the working when only the conversation
      // is wanted. Streamed a piece at a time, so it is joined onto the line it
      // belongs to rather than starting one of its own.
      const last = lines.length - 1;
      const head = who + " · note: ";
      if (last >= 0 && lines[last].startsWith(head)) lines[last] += ev.text || "";
      else lines.push(head + (ev.text || ""));
    } else if (ev.type === "tool_call") {
      // Written as the screen writes it, and remembered so its result can be
      // put underneath the call it belongs to.
      lines.push(who + " ● " + (ev.name || "") + " " + compactArgs(ev.input));
      pending[ev.id] = lines.length - 1;
    } else if (ev.type === "tool_result") {
      const mark = ev.is_error ? "  ✗ " : "  ✓ ";
      const at = pending[ev.id];
      const text = mark + resultText(ev);
      if (at !== undefined) {
        lines[at] += "\n" + text;
        delete pending[ev.id];
      } else {
        lines.push(who + text);
      }
    } else if (ev.type === "thinking_chunk") {
      const last = lines.length - 1;
      const head = who + " · thinking: ";
      if (last >= 0 && lines[last].startsWith(head)) lines[last] += ev.text || "";
      else lines.push(head + (ev.text || ""));
    } else if (ev.type === "turn_done") {
      lines.push(who + " [" + (ev.stop_reason || "done") + " · " + ((ev.usage || {}).summary || "") + "]");
    }
  }
  if (run && run.error) lines.push("error: " + run.error);
  return lines.join("\n\n");
}

async function copyTranscript(run, button) {
  const text = transcriptOf(run, view.cleanChat === true);
  if (!text) {
    setState("error", "this run has nothing to copy");
    return;
  }
  await copyText(text, button);
}

/** Put `text` on the clipboard, and show a tick on `button` for a moment. */
async function copyText(text, button) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    // Refused in a page served without TLS, or without permission. Falling back
    // to a selection is what leaves the user able to copy it themselves rather
    // than a button that appears to do nothing.
    const box = document.createElement("textarea");
    box.value = text;
    box.style.position = "fixed";
    box.style.opacity = "0";
    document.body.append(box);
    box.select();
    try {
      document.execCommand("copy");
    } finally {
      box.remove();
    }
  }
  if (button) {
    const was = button.innerHTML;
    button.innerHTML = icon("check");
    setTimeout(() => { button.innerHTML = was; }, 1200);
  }
}

/** Where a pass's own input may be put: every open input port in the workflow.
 *
 * Declared rather than deduced. A port with no edge on it used to mean wiring
 * nobody had finished; now a port exists because an edge named it, so what is
 * left is what somebody opened on purpose — an interactive task's `input`
 * included, since that is the same thing arrived at from the flag.
 */
function workflowOpenInputs() {
  const open = [];
  for (const task of workflow.tasks) {
    for (const port of openInputsOf(task)) {
      open.push({
        endpoint: `${task.node}:${port.name}`,
        label: `${task.name} · ${port.name}`,
      });
    }
  }
  return open;
}

function workflowPromptInputs() {
  const open = workflowOpenInputs();
  if (!open.length) return {};
  const typed = (document.getElementById("chatInput") || {}).value || "";
  const prompt = typed.trim();
  return prompt ? { [open[0].endpoint]: prompt } : {};
}

/** Conversations: every conversation root knows of, and Begin chat.
 *
 * This is what Start workflow opens instead of a chat directly — the workflow is
 * now armed for input, and a chat is one conversation of possibly several,
 * same as a real channel conversation would be. Running ones come first.
 * Frozen and ended ones follow, most recently active first. A frozen one is
 * shown as "suspended" and carries on when its user next writes; an ended one
 * opens read-only.
 */
const JOB_STATUS = {
  running: { text: "working", tone: "running" },
  waiting_for_input: { text: "waiting", tone: "success" },
  frozen: { text: "suspended", tone: "ended" },
  ended: { text: "ended", tone: "ended" },
};
const NEW_JOB_STATUS = { text: "new", tone: "success" };

/** What a job's status is called and how its dot looks: one answer for the list and the chat. */
function jobStatus(job) {
  if (job?.approval) return { text: "Needs approval", tone: "running" };
  const run = job ? job.run : null;
  return run ? JOB_STATUS[run.status] || JOB_STATUS.running : NEW_JOB_STATUS;
}

function jobStatusHtml(status, suffix, id) {
  return '<span class="job-status job-status-' + status.tone + '"' + (id ? ' id="' + id + '"' : "") +
    '><span class="job-status-dot"></span>' + esc(status.text + (suffix || "")) + "</span>";
}

/** Point a status already on screen at `status`, changing the element rather than replacing it.
 *
 * Replacing it would swallow a click whose press began on it: a click is only
 * delivered when the press and the release land on the same element.
 */
function paintStatus(shown, status, suffix) {
  shown.className = "job-status job-status-" + status.tone;
  shown.lastChild.nodeValue = status.text + (suffix || "");
}

/** Repaint the status in the chat of the job on screen, if `job` is that job. */
function paintJobState(job) {
  const shown = el("jobState");
  if (!shown || !job || view.panel !== "run" || view.jobId !== job.jobId) return;
  paintStatus(shown, jobStatus(job), "");
}

function paintJobApproval(job) {
  const host = el("jobApproval");
  if (!host) return;
  host.replaceChildren();
  const approval = job?.approval;
  if (approval) {
    host.append(approvalCard(approval, approval.node, (approved) => session.conn.request("workflow_approval_decision", {
      job_id: job.jobId, approval_id: approval.approval_id, approved,
    })));
  }
}

/** What a channel job's conversation is called.
 *
 * The channel's plugin names it: the person in a one-to-one chat, the channel
 * or group where several people write. A conversation saved without a name
 * goes by its latest sender.
 */
function jobName(job) {
  return job.conversationLabel || job.senderLabel || "chat";
}

/** What a job's row in Conversations is labelled with.
 *
 * A channel job's is its name and its latest message. Who sent the message is
 * said where the conversation is not named after them, which is where more
 * than one person writes.
 */
function jobLabel(job) {
  const run = job.run;
  if (!job.channel) return run ? run.prompt || "(no prompt yet)" : "New chat";
  const name = jobName(job);
  // A scheduled run is named after its schedule. Its prompt is the line root
  // wrote to start it, which says the same thing at greater length.
  if (job.channel === SCHEDULE_CHANNEL) return name;
  if (!run || !run.prompt) return name;
  const sender = job.senderLabel && job.senderLabel !== name ? job.senderLabel + ": " : "";
  return name + " · " + sender + run.prompt;
}

/** Whether a voice call was asked for in this job. Its transcript says so, including after a reload. */
function jobHadCall(job) {
  return Boolean(job.run) && job.run.events.some((frame) => frame.event && frame.event.type === "call_requested");
}

/** The icon on a job's row: its chat service's, a clock for a scheduled run, a microphone for a voice call, or a chat bubble. */
function jobIcon(job) {
  if (CHANNELS[job.channel]) return CHANNELS[job.channel].icon;
  if (job.channel === SCHEDULE_CHANNEL) return "clock";
  return jobHadCall(job) ? "microphone" : "message-chatbot";
}

/** When a saved job was last active, as its row says it; nothing for a running one. */
function jobWhen(job) {
  return isSavedJob(job) && lastActive(job) ? " · " + whenText(lastActive(job)) : "";
}

/** Bring one job's row in Conversations up to date.
 *
 * In place, icon, label and status, when the row is already in the group it belongs
 * to — running, or saved. A job new to the list, or one that moved between the
 * groups, changes the order, and only then is the list drawn again; the rest of
 * the page is left alone either way.
 */
function refreshJobRow(job) {
  const row = [...document.querySelectorAll(".job-row")].find((shown) => shown.dataset.jobId === job.jobId);
  if (!row || row.dataset.saved !== String(isSavedJob(job))) {
    renderDetail();
    return;
  }
  row.querySelector("use").setAttribute("href", "#i-" + jobIcon(job));
  row.querySelector(".label").textContent = jobLabel(job);
  paintStatus(row.querySelector(".job-status"), jobStatus(job), jobWhen(job));
}

/** A saved job's time: the time of day if it was today, the date and time if not. */
function whenText(seconds) {
  const date = new Date(seconds * 1000);
  return date.toDateString() === new Date().toDateString() ? date.toLocaleTimeString() : date.toLocaleString();
}

function renderJobQueue(panel) {
  const takesCalls = promptReachesVoiceTask();
  const live = session.jobs.filter((job) => !isSavedJob(job));
  const saved = session.jobs.filter(isSavedJob).sort((a, b) => lastActive(b) - lastActive(a));
  const rows = [...live, ...saved].map((job) => (
    '<div class="sb-item job-row" data-job-id="' + esc(job.jobId) + '" data-saved="' + isSavedJob(job) + '">' +
    icon(jobIcon(job)) +
    '<span class="label">' + esc(jobLabel(job)) + "</span>" +
    jobStatusHtml(jobStatus(job), jobWhen(job)) +
    "</div>"
  ));
  const empty = rows.length
    ? ""
    : '<div class="empty" style="padding:6px 14px">' +
      (!session.workflowActive ? "No conversations yet. Run the workflow to take its first message." :
        CHANNELS[workflow.input] ? "No " + CHANNELS[workflow.input].label + " chats yet." :
          takesCalls ? "No calls yet. Press Call to talk to this workflow." :
            "No chats yet. Begin one to send the workflow its first message.") + '</div>';

  panel.innerHTML =
    '<div class="dt-hdr"><span class="dt-title">Conversations</span>' +
    '<span class="dt-hdr-end">' +
    (workflow.input === LOCAL_INPUT && session.workflowActive ?
      (takesCalls
        ? '<button class="btn success" id="beginCall" title="Start a new call">' + icon("phone") + " Call</button>"
        : '<button class="btn success" id="beginChat" title="Start a new conversation">' +
          icon("plus") + " Begin chat</button>") : "") + '</span></div>' +
    '<div class="dt-body">' +
    (session.callFailure ? '<div class="panel-card run-problem">' + esc(session.callFailure) + "</div>" : "") +
    '<div class="sb-list">' + rows.join("") + empty + "</div></div>";

  for (const row of panel.querySelectorAll(".job-row")) {
    row.onclick = () => {
      view.panel = "run";
      view.jobId = row.dataset.jobId;
      render();
    };
  }
  const callBtn = el("beginCall");
  if (callBtn) callBtn.onclick = () => beginCall();
  const beginBtn = el("beginChat");
  if (beginBtn) beginBtn.onclick = () => {
    const job = newJob();
    view.panel = "run";
    view.jobId = job.jobId;
    render();
  };
}

/** One job's chat: the prompt box, its transcript, and End this chat.
 *
 * `jobId` names the job this panel is watching. An ended job is drawn
 * read-only: its transcript, and nothing to type into or end.
 */
function renderWorkflowRun(panel, jobId) {
  const job = jobById(jobId);
  const run = job ? job.run : null;
  const ended = Boolean(run && run.status === "ended");
  const showPromptBox = !ended && !job?.channel && workflow.input === LOCAL_INPUT;
  const callOpen = typeof callOpenFor === "function" && callOpenFor(jobId);
  // A voice task works only during a call, so there is nothing to type to until one is open.
  const needsCall = showPromptBox && !callOpen && promptReachesVoiceTask();
  const promptInput = showPromptBox
    ? '<div class="chat-input-wrap">' +
      '<textarea class="chat-input" id="chatInput" rows="1" placeholder="' +
      (needsCall ? "Press Call to talk to this task" : "Type a prompt for the workflow…") + '" spellcheck="false"' +
      (needsCall ? " disabled" : "") + '></textarea>' +
      '<button class="chat-send" id="chatSend" title="Run workflow with this prompt"' + (needsCall ? " disabled" : "") + '>' +
      icon("arrow-up") + '</button>' +
      '</div>'
    : "";

  // Off by default: the whole point of the run view is watching the work. The
  // toggle hides the working and leaves the conversation, and hides nothing from
  // the transcript — a run copied while it is on is still the whole run.
  //
  // The icon names where the button goes, not where the view is, which is what
  // its title says too: the chat bubble offers the conversation, the tree offers
  // the working. That is the whole of the state it shows — it is a control, not
  // a readout, so it is not lit to say which view is up.
  const clean = view.cleanChat === true;
  const cleanBtn =
    '<button class="icon-btn" id="cleanChat" type="button" ' +
    'title="' + (clean ? "Show the full transcript" : "Show only the conversation") + '">' +
    icon(clean ? "list-tree" : "message-chatbot") + "</button>";
  const jobHeading = job?.channel
    ? '<span class="channel-job-heading"><span class="dt-title">' +
      esc(CHANNELS[job.channel] ? CHANNELS[job.channel].label :
        job.channel === SCHEDULE_CHANNEL ? "Schedule" : job.channel) + '</span>' +
      '<span class="dt-node">' + esc(jobName(job)) + '</span></span>'
    : '<span class="dt-title">' + esc(workflow.name || "Untitled workflow") + '</span>';

  const header =
    '<div class="dt-hdr"><button class="icon-btn history-back" id="jobsBack" title="Back to conversations">' +
    icon("arrow-left") + '</button>' + jobHeading +
    '<span class="dt-hdr-end">' + cleanBtn +
    (run ? '<button class="icon-btn" id="copyRun" type="button" ' +
      'title="Copy text to clipboard">' + icon("clipboard-text") + "</button>" : "") + "</span></div>";
  // The same status, in the same words, as this job's row in Conversations.
  const footer =
    '<div class="chat-foot">' + jobStatusHtml(jobStatus(job), "", "jobState") +
    // A channel's chat has no end of its own, so this is where one is ended:
    // the sender's next message starts a new conversation.
    (showPromptBox && voiceTaskExists()
      ? '<button class="chat-call' + (callOpen ? " on" : "") + '" id="chatCall">' + icon("phone") +
        (callOpen ? "Hang up" : "Call") + "</button>"
      : "") +
    // Hang up ends the chat, so a call in progress has no need of this as well.
    (ended || callOpen ? "" : '<button class="chat-end" id="chatEnd">' + icon("player-stop") +
      (job?.channel === SCHEDULE_CHANNEL ? "Stop this run" : "End this chat") + "</button>") +
    '</div>';

  panel.innerHTML =
    header +
    '<div class="dt-body">' +
    '<div class="chat-wrap"><div class="chat-msgs" id="chatMsgs"></div>' +
    '<div id="jobApproval" class="job-approval" aria-live="polite"></div>' +
    promptInput +
    footer + '</div></div>';

  chat.msgs = el("chatMsgs");
  if (clean) chat.msgs.classList.add("conversation-only");
  paintJobApproval(job);

  // Replay the client mirror of the server transcript after rebuilding the panel.
  session.workflowView = new WorkflowView(job?.channel || "");
  if (run) {
    replaying(() => {
      for (const frame of run.events || []) {
        if (frame && frame.type === "event") session.workflowView.handle(frame.event || {});
      }
    });
    // The failure that ended a run is not one of its events: a run refused
    // before it starts — a graph whose required inputs are not all fed — never
    // streams one, and a run that dies part-way stops streaming at that point.
    // It is held on the run instead, and replayed last because that is when it
    // happened.
    if (run.error) say(run.error, "system bad");
  }
  chat.input = el("chatInput");
  chat.send = el("chatSend");
  if (chat.send && chat.input) {
    chat.send.onclick = () => runWorkflow(jobId);
    chat.input.oninput = () => resizeInput();
    chat.input.onkeydown = (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        runWorkflow(jobId);
      }
    };
    resizeInput();
    // A voice workflow's box is for the middle of a call, so only a typed one
    // is ready to take a prompt as soon as the page shows.
    if (!promptReachesVoiceTask()) chat.input.focus();
  }
  const cleanToggle = el("cleanChat");
  // Ended jobs open at the beginning; open ones follow their latest message
  // after the browser lays out rendered markdown.
  requestAnimationFrame(() => {
    if (!chat.msgs) return;
    chat.msgs.scrollTop = ended ? 0 : chat.msgs.scrollHeight;
  });
  if (cleanToggle) cleanToggle.onclick = () => {
    // Read from `view` rather than from what this render saw. The panel is not
    // redrawn on a toggle, so a value captured when it was drawn is the same
    // value on every click and the button only ever moves one way.
    //
    // A class on the container rather than a redraw, so turning it off puts the
    // working back exactly as it was instead of replaying the run to rebuild it.
    const now = view.cleanChat !== true;
    view.cleanChat = now;
    const stick = atBottom();
    chat.msgs.classList.toggle("conversation-only", now);
    cleanToggle.innerHTML = icon(now ? "list-tree" : "message-chatbot");
    cleanToggle.title = now ? "Show the full transcript" : "Show only the conversation";
    if (stick) chat.msgs.scrollTop = chat.msgs.scrollHeight;
  };
  const copyRun = el("copyRun");
  if (copyRun) copyRun.onclick = () => copyTranscript(run, copyRun);
  const jobsBack = el("jobsBack");
  if (jobsBack) jobsBack.onclick = () => {
    view.panel = "jobs";
    render();
  };
  const callBtn = el("chatCall");
  if (callBtn) callBtn.onclick = () => toggleCall(jobId);
  const endBtn = el("chatEnd");
  if (endBtn) endBtn.onclick = async () => {
    if (session.conn) {
      try {
        await session.conn.request("end_workflow", { job_id: jobId });
      } catch (e) {
        say("could not end this chat: " + errorText(e), "system bad");
        return;
      }
    }
    // A job root never took a prompt for has no record there to mark ended —
    // Begin chat followed by End this chat leaves nothing behind. One that
    // did is marked ended by root's own update.
    const job = jobById(jobId);
    if (job && !job.seq) session.jobs = session.jobs.filter((existing) => existing !== job);
    view.panel = "jobs";
    render();
  };
}

/** Arm the workflow for input, from Start workflow.
 *
 * What "input" means depends on `workflow.input`: for a channel it is the
 * channel root configures on the relay behind this; for local it is just Conversations opening
 * for **Begin chat** or **Call** to use. Either way nothing may reach the graph before
 * this, which is what keeps a workflow still being authored from taking a
 * message meant for whatever was saved last.
 */
async function startWorkflow() {
  const conn = session.conn;
  if (!conn || session.workflowActive || session.workflowTransition) return;
  if (workflowEditInFlight || session.starting ||
      (typeof callStarting !== "undefined" && callStarting) ||
      workflow.tasks.some((task) => codeDrafts.get(task)?.busy)) {
    showRunFailure("start", new Error("Wait for the current operation to finish before starting the workflow."));
    return;
  }
  document.activeElement?.blur();
  session.workflowTransition = true;
  let saved = false;
  let started = false;
  try {
    if (typeof closeDropdown === "function") closeDropdown();
    render();
    setState("working", "saving workflow");
    await saveWorkflow(conn);
    saved = true;
    // Already unlocked at attach in the ordinary case. Asked again because a
    // relay that restarted since then has its own copy of the store locked.
    if ((await conn.request("needs_unlock", {})).needed && (await unlockSecretsStore()) === null) {
      setState("idle", "workflow not started");
      return;
    }
    setState("working", "starting workflow");
    await conn.request("start_workflow", {});
    started = true;
    session.workflowActive = true;
    if (CHANNELS[workflow.input]) await loadChannelSettings(workflow.input);
    await refreshSchedules();
    view.panel = "jobs";
    setEditorFailure("run");
    showWorkflowState();
  } catch (e) {
    if (started) {
      try {
        await conn.request("stop_workflow", {});
        session.workflowActive = false;
      } catch (_error) { /* Preserve the startup error. */ }
    }
    setState("error", "could not start workflow: " + errorText(e));
    if (saved) showRunFailure("start", e);
    else view.panel = "problems";
  } finally {
    session.workflowTransition = false;
    render();
  }
}

/** Disarm the workflow, from Stop workflow.
 *
 * Root suspends every running conversation, so each carries on when its user
 * next writes after the workflow is started again.
 */
async function stopWorkflow() {
  if (!session.conn || session.workflowTransition) return;
  session.workflowTransition = true;
  try {
    render();
    setState("working", "stopping workflow");
    await session.conn.request("stop_workflow", {});
    session.workflowActive = false;
    await refreshRecentModels(session.conn);
    if (CHANNELS[workflow.input]) await loadChannelSettings(workflow.input);
    await refreshSchedules();
    view.panel = "task";
    setState("idle", "workflow stopped");
    setEditorFailure("run");
  } catch (e) {
    setState("error", "could not stop workflow: " + errorText(e));
    showRunFailure("stop", e);
  } finally {
    session.workflowTransition = false;
    render();
  }
}

async function runWorkflow(jobId) {
  const job = jobById(jobId);
  // A job takes a prompt in any state but ended. Root carries a suspended one
  // on, and queues a prompt for a running one until its current pass is done.
  if (!job || (job.run && job.run.status === "ended") || !session.conn) return;
  const queued = Boolean(job.run && job.run.status === "running");
  const typedPrompt = String((el("chatInput") || {}).value || "");
  const isPromptInput = workflow.input === LOCAL_INPUT;
  const runInputs = isPromptInput ? workflowPromptInputs() : {};

  if (isPromptInput && !Object.keys(runInputs).length) {
    say("type a prompt for the workflow", "system bad");
    return;
  }

  try {
    setState("working", "saving workflow");
    await saveWorkflow(session.conn);
    const run = job.run || beginJobRun(job, typedPrompt);
    run.status = "running";
    // A failed run is one the user may fix and start again on the same record.
    // What is left of the last attempt is its transcript; its error is not,
    // or the transcript would end in a failure that is no longer the outcome.
    run.error = null;
    // A running job's panel is already showing its pass. Drawing it again
    // would replay the whole transcript under the user's pointer.
    if (!queued) {
      session.workflowView = new WorkflowView();
      render();
    }
    if (chat.input) {
      chat.input.value = "";
      resizeInput();
    }

    showWorkflowState();
    // Accepted is all this answers. The pass's events, and its end, arrive as
    // updates to the job (`updateJob`).
    const reply = await session.conn.runGraph(
      { config: { permissions: workflow.permissions }, inputs: runInputs, job_id: jobId }
    );
    // During a call it has gone into the call instead of waiting.
    if (queued && !(reply && reply.in_call)) say("Queued. It runs after the current work finishes.", "system");
  } catch (e) {
    // Refused before it ran, so the job is waiting for a prompt again. A job
    // that was already running is still running its pass.
    if (!queued && job.run && job.run.status === "running") {
      job.run.status = "waiting_for_input";
      job.run.error = errorText(e);
    }
    say(errorText(e), "system bad");
    if (queued) showWorkflowState();
    else setState("error", "workflow failed");
  } finally {
    if (view.panel === "run" && view.jobId === jobId) {
      paintJobState(job);
      return;
    }
    render();
  }
}

/** Send the workflow's permission mode to a session already running.
 *
 * Called by the Settings panel. A permission mode belongs to the run rather
 * than to a node's spec, so it travels as a config override — which is the
 * same thing `start_session` sends and the reason it is the only key there.
 */
async function applyPermissions() {
  if (!session.conn || !session.node) return;
  if (session.status.permissions === workflow.permissions) return;
  try {
    session.status = await session.conn.request("set_config", {
      config: { permissions: workflow.permissions },
    });
    if (view.panel === "settings") renderDetail();
  } catch (e) {
    console.warn("could not apply permissions:", e.message || e);
  }
}

/* -- the Code tab ---------------------------------------------------------- */

const codeDrafts = new WeakMap();
let codeEditor = null;
const MAX_CODE_FILES = 128;
const MAX_CODE_BYTES = 512 * 1024;
const MAX_CODE_TOOLS = 32;
const CODE_INPUT_TYPES = [
  ["string", "Text"], ["integer", "Integer"], ["number", "Number"],
  ["boolean", "True or false"], ["array", "List"], ["object", "Object"],
];

function copyCodeBundle(code) {
  return code ? JSON.parse(JSON.stringify(code)) : null;
}

function pythonCodePaths(bundle) {
  return Object.keys(bundle?.files || {}).filter((path) => path.endsWith(".py")).sort();
}

function codeDraft(task) {
  if (!codeDrafts.has(task)) {
    const code = task.agent.code;
    codeDrafts.set(task, {
      bundle: copyCodeBundle(code),
      selected: code?.entrypoint || pythonCodePaths(code)[0] || "",
      tab: "files", pending: null, busy: "", message: "", error: "",
    });
  }
  return codeDrafts.get(task);
}

function codeBusy(task) {
  return Boolean(codeDrafts.get(task)?.busy);
}

function loadCodeEditor() {
  return import("./code-editor.js");
}

function destroyCodeEditor() {
  codeEditor?.view.destroy();
  codeEditor = null;
}

function preserveCodeEditor(draw) {
  const view = codeEditor?.view;
  const focused = view?.hasFocus;
  try {
    draw();
  } finally {
    if (codeEditor && !codeEditor.view.dom.isConnected) destroyCodeEditor();
    else if (focused && codeEditor?.view === view) view.focus();
  }
}

async function mountCodeEditor(draft) {
  const host = el("codeEditor");
  const { bundle, selected } = draft;
  const readOnly = () => Boolean(codeEditingLocked() || draft.busy);
  if (codeEditor?.bundle === bundle && codeEditor.path === selected) {
    host.replaceChildren(codeEditor.view.dom);
    codeEditor.setReadOnly(readOnly());
    codeEditor.view.requestMeasure();
    return;
  }

  destroyCodeEditor();
  try {
    const { createCodeEditor } = await loadCodeEditor();
    if (el("codeEditor") !== host) return;
    const editor = { bundle, path: selected };
    host.replaceChildren();
    Object.assign(editor, createCodeEditor(host, {
      path: selected,
      source: bundle.files[selected],
      readOnly: readOnly(),
      onChange(source) {
        if (codeEditor !== editor || readOnly()) return;
        bundle.files[selected] = source;
      },
    }));
    codeEditor = editor;
  } catch (error) {
    if (el("codeEditor") !== host) return;
    host.setAttribute("role", "alert");
    host.textContent = "Could not load the code editor. " + errorText(error);
  }
}

function fileTreeName(name) {
  const label = esc(name);
  return '<span class="code-tree-name" title="' + label + '">' + label + "</span>";
}

function fileTree(paths, selected) {
  const root = { folders: new Map(), files: [] };
  for (const path of paths) {
    const parts = path.split("/");
    const name = parts.pop();
    let branch = root;
    for (const folder of parts) {
      if (!branch.folders.has(folder)) branch.folders.set(folder, { folders: new Map(), files: [] });
      branch = branch.folders.get(folder);
    }
    branch.files.push({ name, path });
  }
  function draw(branch) {
    return Array.from(branch.folders, ([name, child]) =>
      '<details open><summary class="code-tree-item folder">' + icon("folder") + fileTreeName(name) +
      '</summary><div class="code-tree-branch">' + draw(child) + "</div></details>"
    ).join("") + branch.files.map(({ name, path }) =>
      '<button class="code-tree-item' + (selected === path ? " active" : "") + '" type="button" data-file-path="' +
      esc(path) + '"' + (selected === path ? ' aria-current="true"' : "") + ">" +
      icon("file-text") + fileTreeName(name) + "</button>"
    ).join("");
  }
  return draw(root);
}

const fileTreeWidths = new Map();
const FILE_TREE_MIN = 15;
const FILE_TREE_MAX = 75;

function fileTreeDivider(prefix) {
  return '<div class="file-tree-divider" id="' + prefix + 'TreeDivider" role="separator" tabindex="0"' +
    ' aria-label="File tree width" aria-controls="' + prefix + 'Tree" aria-orientation="vertical"' +
    ' aria-valuemin="' + FILE_TREE_MIN + '" aria-valuemax="' + FILE_TREE_MAX + '"></div>';
}

function wireFileTreeDivider(prefix) {
  const divider = el(prefix + "TreeDivider");
  const browser = el(prefix + "Browser");
  const tree = el(prefix + "Tree");
  const width = () => browser.clientWidth ? 100 * tree.offsetWidth / browser.clientWidth : 29;
  const announceWidth = () => divider.setAttribute("aria-valuenow", String(Math.round(width())));
  const resize = (percent) => {
    const bounded = Math.max(FILE_TREE_MIN, Math.min(percent, FILE_TREE_MAX));
    fileTreeWidths.set(prefix, bounded);
    browser.style.setProperty("--file-tree-width", bounded + "%");
    divider.setAttribute("aria-valuenow", String(Math.round(bounded)));
  };
  if (fileTreeWidths.has(prefix)) resize(fileTreeWidths.get(prefix));
  else announceWidth();
  divider.onfocus = announceWidth;

  let drag = null;
  divider.onpointerdown = (event) => {
    const available = browser.clientWidth;
    if (event.button !== 0 || drag || !available) return;
    drag = { id: event.pointerId, x: event.clientX, width: width(), available };
    divider.setPointerCapture(event.pointerId);
    divider.focus({ preventScroll: true });
    event.preventDefault();
  };
  divider.onpointermove = (event) => {
    if (drag?.id !== event.pointerId) return;
    resize(drag.width + 100 * (event.clientX - drag.x) / drag.available);
  };
  divider.onlostpointercapture = () => { drag = null; };
  divider.onkeydown = (event) => {
    if (event.key === "ArrowLeft") resize(width() - 4);
    else if (event.key === "ArrowRight") resize(width() + 4);
    else if (event.key === "Home") resize(FILE_TREE_MIN);
    else if (event.key === "End") resize(FILE_TREE_MAX);
    else return;
    event.preventDefault();
  };
}

function fileTabBar(prefix, label, tabs, selected) {
  return '<div class="tabs code-tabs" role="tablist" aria-label="' + label + '">' +
    tabs.map(([key, name, symbol, mark]) => {
      const active = key === selected;
      return '<button type="button" role="tab" class="tab' + (active ? " active" : "") + '" id="' + prefix + 'Tab-' + key +
        '" aria-controls="' + prefix + 'Panel-' + key + '" aria-selected="' + active + '" tabindex="' +
        (active ? "0" : "-1") + '"' + (mark ? ' title="' + esc(mark) + '"' : "") + '>' +
        icon(symbol, mark ? "tab-mark pulsing" : "") + name + "</button>";
    }).join("") + "</div>";
}

function fileTabPanel(prefix, key, active, panel) {
  return '<div class="code-tabpanel" role="tabpanel" id="' + prefix + 'Panel-' + key +
    '" aria-labelledby="' + prefix + 'Tab-' + key + '"' + (active ? ' tabindex="0"' : " hidden") + ">" + panel + "</div>";
}

function wireFileTabs(prefix, tabs, select) {
  tabs.forEach(([key], index) => {
    const tab = el(prefix + "Tab-" + key);
    tab.onclick = () => select(key);
    tab.onkeydown = (event) => {
      let target;
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        const offset = event.key === "ArrowLeft" ? -1 : 1;
        target = (index + offset + tabs.length) % tabs.length;
      } else if (event.key === "Home") target = 0;
      else if (event.key === "End") target = tabs.length - 1;
      else return;
      event.preventDefault();
      select(tabs[target][0]);
    };
  });
}

function codeFolderName(files) {
  return (files[0]?.webkitRelativePath || "").split("/")[0];
}

async function readCodeSelection({ files, folder, fromFolder }) {
  if (!folder || folder.startsWith(".")) throw new Error("Choose a folder whose name does not start with a dot.");
  const accepted = new Map();
  let bytes = 0;
  let skipped = 0;
  for (const file of files) {
    const [parent, ...parts] = fromFolder ? file.webkitRelativePath.split("/") : [folder, file.name];
    const path = parts.join("/");
    if (parent !== folder || !path.endsWith(".py") || parts.some((part) => !part || part.startsWith("."))) {
      skipped++;
      continue;
    }
    if (accepted.has(path)) throw new Error("More than one selected file is named " + path + ".");
    accepted.set(path, file);
    bytes += file.size;
  }
  if (!accepted.size) throw new Error("The selection has no visible Python (.py) files.");
  if (accepted.size > MAX_CODE_FILES || bytes > MAX_CODE_BYTES) {
    throw new Error("A code folder can contain up to 128 files and 512 KiB of text.");
  }
  const contents = Object.fromEntries(await Promise.all(Array.from(accepted, async ([path, file]) =>
    [path, (await file.text()).replace(/\r\n?/g, "\n")]
  )));
  return { bundle: { folder, files: contents, entrypoint: "", description: "", tools: [] }, skipped };
}

function codeChanged(task, draft = codeDrafts.get(task)) {
  return Boolean(draft && JSON.stringify(task.agent.code || null) !== JSON.stringify(draft.bundle));
}

function codeEditingLocked() {
  return session.workflowActive || session.workflowTransition;
}

function codeRegistrationMark(task) {
  const draft = codeDrafts.get(task);
  const bundle = draft ? draft.bundle : task.agent.code;
  const files = bundle?.files || {};
  if (!Object.keys(files).some((path) => path.endsWith(".py"))) return "";
  if (!bundle.tools?.length) return "No tool registered";
  const incomplete = !bundle.entrypoint?.endsWith(".py") || !Object.hasOwn(files, bundle.entrypoint) ||
    bundle.tools.some((tool) => !tool.function?.trim() || !tool.description?.trim() ||
      tool.inputs?.some((input) => !input.name?.trim() || !input.type));
  return incomplete ? "Tool registration is incomplete" : "";
}

function setCodeRegistrationMark(tab, mark) {
  if (!tab) return;
  tab.toggleAttribute("data-needs-registration", Boolean(mark));
  tab.title = mark;
}

function updateCodeRegistrationMark(mark) {
  setCodeRegistrationMark(el("codeTabBtn"), mark);
  setCodeRegistrationMark(el("codeTab-registration"), mark);
}

function newCodeRegistration() {
  return { function: "", description: "", callStyle: "keywords", inputs: [] };
}

function codeRegistration(bundle, python, disabled, textState) {
  const options = (choices, selected) => choices.map(([value, label]) =>
    '<option value="' + esc(value) + '"' + (value === selected ? " selected" : "") + ">" + esc(label) + "</option>"
  ).join("");
  const field = (id, label, value, placeholder, attributes = "") =>
    '<label class="field"><span class="field-label">' + label + '</span>' +
    '<input class="settings-input" id="' + id + '" value="' + esc(value) +
    '" placeholder="' + placeholder + '"' + attributes + textState + "></label>";
  const remove = (id, label) => '<button class="icon-btn" type="button" id="' + id +
    '" title="' + esc(label) + '" aria-label="' + esc(label) + '"' + disabled + ">" + icon("trash") + "</button>";
  const tools = bundle.tools.map((tool, index) =>
    '<fieldset class="code-tool-registration"><legend>Tool</legend>' +
    remove("codeRemoveTool" + index, "Remove tool") +
    '<div class="code-registration-fields">' +
    field("codeFunction" + index, "Function name", tool.function, "predict", ' spellcheck="false"') +
    '<label class="field"><span class="field-label">Call style</span>' +
    '<select class="settings-input" id="codeCallStyle' + index + '"' + disabled + ">" +
    options([["keywords", "Named arguments"], ["dictionary", "One arguments dictionary"]], tool.callStyle || "keywords") +
    '</select></label></div>' +
    field("codeToolDescription" + index, "Tool description", tool.description, "When should the agent use this tool?") +
    '<div class="code-tool-inputs">' + (tool.inputs || []).map((input, inputIndex) => {
      const key = index + "-" + inputIndex;
      return '<div class="code-tool-input">' +
        field("codeInputName" + key, "Parameter name", input.name, "prompt", ' spellcheck="false"') +
        '<label class="field"><span class="field-label">Type</span>' +
        '<select class="settings-input" id="codeInputType' + key + '"' + disabled + ">" +
        options(CODE_INPUT_TYPES, input.type) + "</select></label>" +
        '<label class="code-input-required"><input type="checkbox" id="codeInputRequired' + key + '"' +
        (input.required !== false ? " checked" : "") + disabled + "> Required</label>" +
        remove("codeRemoveInput" + key, "Remove input") + "</div>";
    }).join("") + '</div><button class="btn" type="button" id="codeAddInput' + index + '"' + disabled + ">" +
    icon("plus") + " Add input</button></fieldset>"
  ).join("");
  return '<div class="panel-card code-registration">' +
    '<p class="panel-note">Register a function as a tool so the agent can call it. Choose a Python file, ' +
    'enter the function name, and add its inputs using the Python parameter names.</p>' +
    '<label class="field"><span class="field-label">Python file</span>' +
    '<select class="settings-input" id="codeEntrypoint"' + disabled + ">" +
    options([["", "Choose a Python file"], ...python.map((path) => [path, path])], bundle.entrypoint) + "</select></label>" +
    tools + (bundle.entrypoint ? '<button class="btn success" type="button" id="codeAddTool"' +
    (disabled || (bundle.tools.length >= MAX_CODE_TOOLS ? " disabled" : "")) + ">" + icon("plus") + " Add tool</button>" : "") + "</div>";
}

function wireCodeRegistration(draft, redraw, refreshRegistrationMark) {
  const { bundle } = draft;
  const entrypoint = el("codeEntrypoint");
  if (!entrypoint) return;
  entrypoint.onchange = (event) => {
    bundle.entrypoint = event.target.value;
    if (!bundle.entrypoint) bundle.tools = [];
    else {
      draft.selected = bundle.entrypoint;
      if (!bundle.tools.length) bundle.tools.push(newCodeRegistration());
    }
    redraw();
    el("codeEntrypoint")?.focus();
  };
  if (!bundle.entrypoint) return;
  el("codeAddTool").onclick = () => {
    bundle.tools.push(newCodeRegistration());
    redraw();
    el("codeFunction" + (bundle.tools.length - 1))?.focus();
  };

  const bind = (id, target, key, eventName = "input", value = (field) => field.value) => {
    el(id)["on" + eventName] = (event) => {
      target[key] = value(event.target);
      refreshRegistrationMark();
    };
  };
  bundle.tools.forEach((tool, index) => {
    bind("codeFunction" + index, tool, "function");
    bind("codeToolDescription" + index, tool, "description");
    bind("codeCallStyle" + index, tool, "callStyle", "change");
    el("codeRemoveTool" + index).onclick = () => {
      bundle.tools.splice(index, 1);
      if (!bundle.tools.length) bundle.entrypoint = "";
      redraw();
      (el("codeRemoveTool" + index) || el("codeEntrypoint"))?.focus();
    };
    el("codeAddInput" + index).onclick = () => {
      tool.inputs = [...(tool.inputs || []), { name: "", type: "string", required: true }];
      redraw();
      el("codeInputName" + index + "-" + (tool.inputs.length - 1))?.focus();
    };
    (tool.inputs || []).forEach((input, inputIndex) => {
      const key = index + "-" + inputIndex;
      bind("codeInputName" + key, input, "name");
      bind("codeInputType" + key, input, "type", "change");
      bind("codeInputRequired" + key, input, "required", "change", (field) => field.checked);
      el("codeRemoveInput" + key).onclick = () => { tool.inputs.splice(inputIndex, 1); redraw(); };
    });
  });
}

function codeFilesPanel(draft, python, locked, disabled) {
  const { bundle, selected, pending } = draft;
  return (!python.length && !locked ? '<p class="panel-note">Upload Python files or a folder of Python code.</p>' : "") +
    (pending ? '<div class="panel-card source-card">' +
      (pending.fromFolder ? '<label class="schedule-label" for="codeFolderName">Name</label>' : "") +
      '<div class="source-index">' +
      (pending.fromFolder ? '<input class="settings-input" id="codeFolderName" value="' +
        esc(pending.folder) + '" readonly>' : "") +
      '<button class="btn success" type="button" id="codeLoad"' + disabled + '>Upload</button>' +
      '<button class="btn" type="button" id="codeCancel"' + disabled + '>Cancel</button></div>' +
      '<div class="source-status">' + pending.files.length +
      (pending.files.length === 1 ? " file selected" : " files selected") +
      (!pending.fromFolder && bundle ? ". Matching files at the top level will be replaced." : "") +
      '</div></div>' :
      '<div class="code-actions"><button class="btn success" id="codeUpload" type="button"' + disabled + ">" +
      icon("plus") + (bundle ? " Replace code folder" : " Add code folder") + "</button>" +
      '<button class="btn success" id="codeAddFiles" type="button"' + disabled + ">" +
      icon("plus") + " Add code files</button>" +
      (bundle ? '<button class="icon-btn" id="codeRemove" type="button"' +
        ' title="Remove code files and tool registrations" aria-label="Remove code files and tool registrations"' +
        disabled + ">" + icon("trash") + "</button>" : "") + "</div>") +
    '<input type="file" id="codePick" webkitdirectory multiple hidden' + disabled + ">" +
    '<input type="file" id="codePickFiles" accept=".py" multiple hidden' + disabled + ">" +
    (python.length ? '<div class="code-wrap" id="codeBrowser"><div class="code-tree" id="codeTree">' +
      '<div class="code-tree-item folder">' + icon("folder") + fileTreeName(bundle.folder) +
      '</div><div class="code-tree-branch">' + fileTree(python, selected) + '</div></div>' +
      fileTreeDivider("code") + '<div class="code-editor">' +
      '<div class="code-filename" id="codeFilename">' + esc(selected) + "</div>" +
      '<div class="code-content" id="codeEditor"><p class="panel-note" role="status">Loading editor…</p></div></div></div>' : "");
}

function renderCodeTab(task) {
  const draft = codeDraft(task);
  const { bundle, pending } = draft;
  const locked = codeEditingLocked();
  const disabled = locked || draft.busy ? " disabled" : "";
  const textState = (draft.busy ? " disabled" : "") + (locked ? " readonly" : "");
  const content = el("tabContent");
  const python = pythonCodePaths(bundle);
  const tabs = [["files", "Files", "folder"]];
  if (python.length) tabs.push(["registration", "Tool registration", "tool"]);
  else draft.tab = "files";
  content.innerHTML = fileTabBar("code", "Code", tabs, draft.tab) +
    (locked ? '<p class="panel-note" role="status">Stop the workflow to edit task code.</p>' : "") +
    (draft.busy ? '<p class="panel-note" role="status">' + esc(draft.busy) + "</p>" :
      draft.error ? '<p class="code-error" role="alert">' + esc(draft.error) + "</p>" :
      draft.message ? '<p class="panel-note" role="status">' + esc(draft.message) + "</p>" : "") +
    tabs.map(([key]) => {
      const active = key === draft.tab;
      let panel = "";
      if (active && key === "files") panel = codeFilesPanel(draft, python, locked, disabled);
      if (active && key === "registration") panel = codeRegistration(bundle, python, disabled, textState);
      return fileTabPanel("code", key, active, panel);
    }).join("");

  let registrationMark = codeRegistrationMark(task);
  updateCodeRegistrationMark(registrationMark);
  const refreshRegistrationMark = () => {
    const mark = codeRegistrationMark(task);
    if (mark === registrationMark) return;
    registrationMark = mark;
    if (currentTask() === task) updateCodeRegistrationMark(mark);
    renderSidebar();
  };
  const redraw = () => {
    refreshRegistrationMark();
    if (currentTask() !== task) return;
    el("codeTabBtn")?.setAttribute("aria-busy", String(codeBusy(task)));
    if (view.tab === "code") renderCodeTab(task);
  };
  wireFileTabs("code", tabs, (key) => {
    if (draft.tab === key) return;
    draft.tab = key;
    redraw();
    el("codeTab-" + key)?.focus();
  });
  if (draft.tab === "registration" || !python.length) destroyCodeEditor();
  if (draft.tab === "registration") {
    wireCodeRegistration(draft, redraw, refreshRegistrationMark);
    return;
  }
  const wirePicker = (buttonId, inputId, fromFolder) => {
    const pick = el(inputId);
    const upload = el(buttonId);
    if (upload) upload.onclick = () => pick.click();
    pick.onchange = (event) => {
      const files = event.target.files;
      if (!files?.length || codeEditingLocked() || draft.busy) return;
      const folder = fromFolder ? codeFolderName(files) : bundle?.folder || "Code files";
      draft.pending = { folder, files, fromFolder };
      draft.error = draft.message = "";
      redraw();
      el("codeLoad")?.focus();
    };
  };
  wirePicker("codeUpload", "codePick", true);
  wirePicker("codeAddFiles", "codePickFiles", false);
  if (pending) {
    el("codeLoad").onclick = loadSelection;
    el("codeCancel").onclick = () => {
      draft.pending = null;
      draft.error = "";
      redraw();
      el(pending.fromFolder ? "codeUpload" : "codeAddFiles")?.focus();
    };
  }
  async function loadSelection() {
    if (codeEditingLocked() || draft.busy || draft.pending !== pending) return;
    draft.busy = "Reading code files…";
    draft.error = draft.message = "";
    redraw();
    try {
      // Give the browser a chance to paint the loading state before scanning paths.
      await new Promise((resolve) => setTimeout(resolve, 0));
      const picked = await readCodeSelection(pending);
      if (!pending.fromFolder && draft.bundle) {
        for (const path of Object.keys(draft.bundle.files)) {
          const [root] = path.split("/");
          if (root !== path && Object.hasOwn(picked.bundle.files, root)) {
            throw new Error("The code already has a folder named " + root + ".");
          }
        }
        const files = { ...draft.bundle.files, ...picked.bundle.files };
        const encoder = new TextEncoder();
        const sources = Object.values(files);
        const bytes = sources.reduce((total, source) => total + encoder.encode(source).length, 0);
        if (sources.length > MAX_CODE_FILES || bytes > MAX_CODE_BYTES) {
          throw new Error("A code folder can contain up to 128 files and 512 KiB of text.");
        }
        picked.bundle.files = files;
      }
      if (draft.bundle?.entrypoint && Object.hasOwn(picked.bundle.files, draft.bundle.entrypoint)) {
        const { entrypoint, description, tools } = draft.bundle;
        Object.assign(picked.bundle, { entrypoint, description, tools });
      }
      draft.bundle = picked.bundle;
      draft.selected = picked.bundle.entrypoint || pythonCodePaths(picked.bundle)[0];
      draft.pending = null;
      if (picked.skipped) draft.message = "Skipped " + picked.skipped + " hidden or unsupported files.";
    } catch (error) {
      draft.error = errorText(error);
    } finally {
      draft.busy = "";
      redraw();
    }
  }
  if (!bundle) return;
  const remove = el("codeRemove");
  if (remove) remove.onclick = () => {
    draft.bundle = null;
    draft.selected = draft.error = draft.message = "";
    redraw();
    el("codeUpload")?.focus();
  };
  if (python.length) {
    wireFileTreeDivider("code");
    mountCodeEditor(draft);
  }
  content.querySelectorAll("[data-file-path]").forEach((button) => {
    button.onclick = () => { draft.selected = button.dataset.filePath; redraw(); };
  });
}

/* -- the Documents tab ----------------------------------------------------- */

/** What the Documents tab is showing: one task's source folders, as root last
 * reported them, and the folder picked for upload, if one is waiting.
 *
 * Root reports what is on disk. Which sources the task needs, and which of
 * them it searches, is the task's own `sources`, which this page saves with
 * the workflow.
 */
const sourcesView = {
  node: "", listing: null, loading: false, pending: null, busy: "", error: "", poll: null,
  tab: "files", document: null,
  // The source the folder picker was opened for, when it was opened to bring back a source the task needs.
  pickFor: "",
  // The embedding model picked for a source and not built with yet, by source name. "" is keyword search.
  choices: {},
};
const sourceIndexesWaiting = new WeakMap();

// How often the tab asks root again while an index is being built.
const SOURCES_POLL_MS = 1500;

/** A source name made from a folder's name: `valid_node_name` in `graph/spec.py`. */
function sourceNameFromFolder(folder) {
  const name = String(folder || "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|-+$/g, "").slice(0, 64);
  return name || "source";
}

function validSourceName(name) {
  return /^[a-z0-9][a-z0-9_-]{0,63}$/.test(name);
}

/** The selected files that a source takes, and how many it leaves out.
 *
 * A folder selection comes with relative paths that start with the folder's
 * name. A file selection comes with filenames. A file is left out if it is not one of
 * `suffixes`, is larger than `maxBytes`, or is in a folder or has a name that
 * starts with a dot.
 */
function pickedSourceFiles(files, suffixes, maxBytes) {
  const taken = [];
  let skipped = 0;
  let folder = "";
  for (const file of files) {
    const parts = String(file.webkitRelativePath || file.name).split("/");
    if (parts.length > 1) folder = folder || parts[0];
    const path = parts.slice(parts.length > 1 ? 1 : 0);
    const name = path[path.length - 1].toLowerCase();
    if (path.some((part) => part.startsWith(".")) || !suffixes.some((suffix) => name.endsWith(suffix)) ||
        file.size > maxBytes) {
      skipped += 1;
      continue;
    }
    taken.push({ path: path.join("/"), file });
  }
  return { folder, files: taken, skipped };
}

/** What one source's index is, in words: from the task's own entry and what root found on disk. */
function sourceIndexSummary(entry, index, models) {
  if (!entry || !entry.indexed) return { text: "Not indexed", stale: false };
  if (!index) return { text: "Index not built", stale: true };
  const model = models.find((known) => known.id === index.embedding);
  const how = index.embedding ? "keyword and vector search (" + (model ? model.label : index.embedding) + ")" : "keyword search";
  const stale = index.stale || index.embedding !== entry.embedding;
  return {
    text: (stale ? "Index out of date · " : "Index complete · ") + index.chunks +
      (index.chunks === 1 ? " passage" : " passages") + " · " + how,
    stale,
  };
}

/** The task's own entry for the source called `name`, if it has one. */
function sourceEntry(task, name) {
  return task.agent.sources.find((source) => source.name === name);
}

/** Put the source called `name` on the task, or change the entry it has, keeping its place in the list. */
function setSourceEntry(task, name, changes) {
  if (sourceEntry(task, name)) {
    task.agent.sources = task.agent.sources.map((source) => (source.name === name ? { ...source, ...changes } : source));
  } else {
    task.agent.sources = task.agent.sources.concat([{ name, indexed: false, embedding: "", ...changes }]);
  }
}

function dropSourceEntry(task, name) {
  task.agent.sources = task.agent.sources.filter((source) => source.name !== name);
}

/** Whether root is building this source's index now. */
function sourceBuilding(source) {
  return Boolean(source.build && source.build.state === "building");
}

function sourceNeedsIndex(source) {
  return source.files > 0 && !source.index;
}

function unbuiltSourceIndexes(task) {
  return sourceIndexesWaiting.get(task) ?? task.agent.sources.filter((source) => !source.indexed).map((source) => source.name);
}

/** Whether root is building one of `task`'s indexes, as the Documents tab last heard.
 *
 * A build is started from its task's Documents tab, which keeps asking about
 * that task until another task's Documents tab is opened.
 */
function buildingIndex(task) {
  return sourcesView.node === task.node && Boolean(sourcesView.listing) &&
    (sourcesView.listing.sources || []).some(sourceBuilding);
}

/** Take root's report of the task's sources, and ask again shortly if an index is being built.
 *
 * A build runs on root after its request is answered, so its end is something
 * this page has to ask about.
 */
function setSourcesListing(task, listing) {
  if (sourcesView.node !== task.node) return;
  const previous = typeof sourcesMark === "function" ? sourcesMark(task) : null;
  sourcesView.listing = listing;
  const sources = listing.sources || [];
  sourceIndexesWaiting.set(task, sources.filter(sourceNeedsIndex).map((source) => source.name));
  const selected = sourcesView.document;
  if (selected && !sources.some((source) =>
    source.name === selected.source && source.file_paths?.includes(selected.path))) {
    sourcesView.document = null;
  }
  clearTimeout(sourcesView.poll);
  sourcesView.poll = sources.some(sourceBuilding)
    ? setTimeout(() => pollSources(task), SOURCES_POLL_MS)
    : null;
  const mark = typeof sourcesMark === "function" ? sourcesMark(task) : null;
  if (previous?.title !== mark?.title || previous?.pulse !== mark?.pulse) renderSidebar();
}

async function pollSources(task) {
  sourcesView.poll = null;
  if (!session.conn || sourcesView.node !== task.node) return;
  if (sourcesView.busy) {
    // A change in hand answers with a report of its own.
    sourcesView.poll = setTimeout(() => pollSources(task), SOURCES_POLL_MS);
    return;
  }
  const before = JSON.stringify(sourcesView.listing);
  try {
    // Unlogged: the same question every moment of a build.
    const listing = await session.conn.request("list_sources", { node: task.node }, true);
    if (sourcesView.node !== task.node) return;
    setSourcesListing(task, listing);
  } catch (e) {
    sourcesView.error = errorText(e);
  }
  // Drawn again only when something changed, so a name being typed or a
  // choice being made is not thrown away while a build runs.
  if (JSON.stringify(sourcesView.listing) !== before || sourcesView.error) {
    if (sourcesView.poll) {
      redrawSources(task);
    } else {
      // A build that ended may have been what the workflow was waiting for.
      await checkGraphProblems(session.conn);
      // The sidebar row and the Documents tab mark the build, whichever tab is open.
      renderSidebar();
      if (currentTask() === task) renderDetail();
    }
  }
}

function bytesText(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
  return (bytes / (1024 * 1024)).toFixed(1) + " MB";
}

function redrawSources(task) {
  if (currentTask() === task && view.tab === "sources") renderDetail();
}

async function loadSources(task) {
  if (!session.conn) return;
  const loading = {};
  sourcesView.loading = loading;
  sourcesView.error = "";
  try {
    // A task's sources are a folder made when it is saved.
    if (!task.saved) await autoSave();
    const listing = await session.conn.request("list_sources", { node: task.node });
    if (sourcesView.loading === loading) setSourcesListing(task, listing);
  } catch (e) {
    if (sourcesView.loading === loading) sourcesView.error = errorText(e);
  } finally {
    if (sourcesView.loading === loading) sourcesView.loading = false;
  }
  redrawSources(task);
}

/** Run one change to the task's sources, showing `label` while it runs. `work` answers the new listing. */
async function sourcesAction(task, label, work) {
  if (sourcesView.busy || !session.conn) return;
  sourcesView.busy = label;
  sourcesView.error = "";
  redrawSources(task);
  try {
    setSourcesListing(task, await work());
    // What is on disk changed, and so may what the workflow still needs.
    await checkGraphProblems(session.conn);
  } catch (e) {
    sourcesView.error = errorText(e);
  } finally {
    sourcesView.busy = "";
  }
  redrawSources(task);
}

async function uploadSource(task, pending) {
  await sourcesAction(task, "Uploading…", async () => {
    let sent = 0;
    for (const { path, file } of pending.files) {
      sourcesView.busy = "Uploading " + (sent + 1) + " of " + pending.files.length + "…";
      redrawSources(task);
      // Unlogged: the request is the file.
      await session.conn.request(
        "add_source_file", { node: task.node, source: pending.name, path, text: await file.text() }, true,
      );
      sent += 1;
    }
    sourcesView.pending = null;
    // Listed on the task, so the workflow says which sources it needs.
    setSourceEntry(task, pending.name, {});
    await autoSave();
    const listing = await session.conn.request("list_sources", { node: task.node });
    const selected = sourcesView.document;
    if (sourcesView.node === task.node && selected?.source === pending.name &&
        pending.files.some(({ path }) => path === selected.path)) {
      openSourceDocument(task, selected.source, selected.path, selected.preview);
    }
    return listing;
  });
}

/** Ask root to build one index. The reply says the build has started, and the tab then asks until it is over. */
async function buildSourceIndex(task, source, embedding) {
  await sourcesAction(task, "Starting to build the index of " + source + "…", async () => {
    const listing = await session.conn.request("build_source_index", { node: task.node, source, embedding });
    // Saved once root has taken the build, so the next session of this task is granted the index.
    setSourceEntry(task, source, { indexed: true, embedding });
    delete sourcesView.choices[source];
    await autoSave();
    return listing;
  });
}

async function removeSourceIndex(task, source) {
  await sourcesAction(task, "Removing the index of " + source + "…", async () => {
    setSourceEntry(task, source, { indexed: false, embedding: "" });
    delete sourcesView.choices[source];
    await autoSave();
    return session.conn.request("remove_source_index", { node: task.node, source });
  });
}

/** Take a source the task needs off the task, when its files are not here. An empty folder left on disk goes too. */
async function forgetSource(task, source) {
  await sourcesAction(task, "Removing " + source + "…", async () => {
    dropSourceEntry(task, source);
    delete sourcesView.choices[source];
    await autoSave();
    const onDisk = sourcesView.listing.sources.some((listed) => listed.name === source);
    return onDisk
      ? session.conn.request("delete_source", { node: task.node, source })
      : session.conn.request("list_sources", { node: task.node });
  });
}

async function deleteSource(task, source) {
  const sure = await confirmByTyping({
    title: "Delete source",
    body: "This deletes the task's copy of every file in <b>" + esc(source) + "</b>, and its index.",
    word: source,
    action: "Delete source",
  });
  if (!sure) return;
  await sourcesAction(task, "Deleting " + source + "…", async () => {
    dropSourceEntry(task, source);
    delete sourcesView.choices[source];
    await autoSave();
    return session.conn.request("delete_source", { node: task.node, source });
  });
}

/** The embedding model the source's next build would use, or "" for keyword search.
 *
 * What was picked on this tab comes first, then what the task asks for, then
 * what the index on disk was built with. A source with none of these starts on
 * vector search with the first model the list offers, or on keyword search
 * when it offers none.
 */
function sourceChoice(task, source) {
  if (source.name in sourcesView.choices) return sourcesView.choices[source.name];
  const entry = sourceEntry(task, source.name);
  if (entry && entry.indexed) return entry.embedding;
  if (source.index) return source.index.embedding;
  const models = (sourcesView.listing && sourcesView.listing.embedding_models) || [];
  return models.length ? models[0].id : "";
}

/** The embedding model the source's card shows: the one chosen, or else the first the list offers. */
function sourceModel(task, source, models) {
  return sourceChoice(task, source) || (models[0] ? models[0].id : "");
}

/** The name the card shows for the embedding model `id`: its label in the list, or the id when the list has none. */
function embeddingLabel(models, id) {
  const model = models.find((known) => known.id === id);
  return model ? model.label : id;
}

/** The embedding model menu: one section per provider, in the list's order, each model with its cost mark. */
function embeddingChoices(models) {
  const choices = [];
  let provider = null;
  for (const model of models) {
    if (model.provider !== provider) {
      provider = model.provider;
      choices.push({ heading: provider });
    }
    choices.push({ value: model.id, label: model.label, after: costMark(model) });
  }
  return choices;
}

/** What to say when `model`'s API key is not stored, or "" when it is. */
function sourceKeyNote(model) {
  return model && !model.secret_present
    ? model.secret + " is not stored. Add it in Manage secrets to build with this model."
    : "";
}

function sourceCard(task, source, number, models) {
  const entry = sourceEntry(task, source.name);
  const indexed = Boolean(entry && entry.indexed);
  const summary = sourceIndexSummary(entry, source.index, models);
  const chosen = sourceChoice(task, source);
  const shown = sourceModel(task, source, models);
  const keyNote = sourceKeyNote(models.find((model) => model.id === chosen));
  const building = sourceBuilding(source);
  const failed = source.build && source.build.state === "failed";
  const firstBuild = sourceNeedsIndex(source);
  // A source whose index is being built is left alone until the build is over.
  const busy = sourcesView.busy || building ? " disabled" : "";
  return '<div class="panel-card source-card">' +
    '<div class="source-header"><div class="source-title">' + icon("folder") + "<b>" + esc(source.name) + "</b>" +
    '<span class="source-size">' + source.files + (source.files === 1 ? " file" : " files") + " · " +
    esc(bytesText(source.bytes)) + "</span></div></div>" +
    (building
      ? '<div class="source-status building" role="status">Building…</div>'
      : '<div class="source-status' + (summary.stale ? " stale" : "") + '">' + esc(summary.text) + "</div>") +
    (failed
      ? '<div class="source-status failed">The last build failed. ' +
        esc(errorText(ProtocolError.fromReply(source.build, "the build failed"))) + "</div>"
      : "") +
    // The search and what is done with it, which keyword search needs as much as vector search.
    '<div class="source-index">' +
    '<select class="settings-input" id="srcSearch' + number + '" aria-label="Search for ' + esc(source.name) + '"' + busy + ">" +
    // With no embedding model in the project's list there is nothing to build vector search with.
    '<option value="vector"' + (chosen ? " selected" : "") + (models.length || chosen ? "" : " disabled") +
    ">Keyword and vector search" + (models.length ? "" : " (no embedding model in known_models.yaml)") + "</option>" +
    '<option value=""' + (chosen ? "" : " selected") + ">Keyword search</option>" +
    "</select>" +
    '<button class="btn' + (firstBuild ? " next-step" : "") + '" type="button" id="srcBuild' + number + '"' +
    (busy || keyNote ? " disabled" : "") + ">" + icon("hammer") +
    (indexed && source.index ? " Rebuild index" : " Build index") + "</button>" +
    (indexed
      ? '<button class="btn" type="button" id="srcUnindex' + number + '"' + busy + ">Remove index</button>"
      : "") +
    "</div>" +
    // The model and its key, a group of their own, asked for only when vector search is chosen.
    '<div class="source-model" id="srcModel' + number + '"' + (chosen ? "" : " hidden") + ">" +
    '<span class="source-model-label">Embedding model</span>' +
    '<button class="prop-input prop-picker" type="button" id="srcEmbedding' + number + '" aria-label="Embedding model for ' +
    esc(source.name) + '" title="' + esc(shown) + '"' + busy + ">" + esc(embeddingLabel(models, shown)) + "</button>" +
    '<button class="btn" type="button" id="srcSecrets' + number + '"' + busy + ">Manage secrets</button>" +
    "</div>" +
    '<div class="source-status stale" id="srcKey' + number + '"' + (keyNote ? "" : " hidden") + ">" + esc(keyNote) + "</div>" +
    "</div>";
}

/** Wire one source card's search and model choices, and its buttons. */
function wireSourceCard(task, source, number, models) {
  const search = el("srcSearch" + number);
  const model = el("srcEmbedding" + number);
  const build = el("srcBuild" + number);
  let picked = sourceModel(task, source, models);
  const embedding = () => (search.value ? picked : "");
  // A choice changes the card in place, so the list that was changed keeps the focus.
  const choose = () => {
    sourcesView.choices[source.name] = embedding();
    const keyNote = sourceKeyNote(models.find((known) => known.id === embedding()));
    el("srcModel" + number).hidden = !search.value;
    el("srcKey" + number).hidden = !keyNote;
    el("srcKey" + number).textContent = keyNote;
    build.disabled = Boolean(keyNote);
  };
  search.onchange = choose;
  model.onclick = (event) => {
    event.stopPropagation();
    openDropdown(model, embeddingChoices(models), (id) => {
      picked = id;
      model.textContent = embeddingLabel(models, id);
      model.title = id;
      choose();
    });
  };
  el("srcSecrets" + number).onclick = async () => {
    await manageSecrets();
    // Root says again which keys are stored.
    await loadSources(task);
  };
  build.onclick = () => buildSourceIndex(task, source.name, embedding());
  const unindex = el("srcUnindex" + number);
  if (unindex) unindex.onclick = () => removeSourceIndex(task, source.name);
}

/** The card for a source the task needs whose files are not here.
 *
 * A workflow brought in from a project file lists its sources and has none of
 * their files. This is where they are put back: the upload goes into the
 * source of this name, and the workflow cannot be started until it has.
 */
function neededSourceCard(entry, number) {
  const busy = sourcesView.busy ? " disabled" : "";
  return '<div class="panel-card source-card">' +
    '<div class="source-header"><div class="source-title">' + icon("folder") + "<b>" + esc(entry.name) + "</b></div></div>" +
    '<div class="source-status stale">This task needs this source, and its files are not here. Upload them' +
    (entry.indexed ? ", then build its index." : ".") + "</div>" +
    '<div class="source-index">' +
    '<button class="btn success" type="button" id="srcNeed' + number + '"' + busy + ">" + icon("plus") + " Upload files</button>" +
    '<button class="btn" type="button" id="srcForget' + number + '"' + busy + ">Remove from task</button></div></div>";
}

function sourceBrowser(sources) {
  const selected = sourcesView.document;
  return '<div class="code-wrap document-browser" id="srcBrowser"><div class="code-tree" id="srcTree" aria-label="Source folders">' +
    sources.map((source) =>
      '<details data-source-folder="' + esc(source.name) + '" open>' +
        '<summary class="code-tree-item folder">' + icon("folder") + fileTreeName(source.name) + '</summary>' +
        '<div class="code-tree-branch">' + fileTree(source.file_paths || [], selected?.source === source.name ? selected.path : "") +
        '</div></details>'
    ).join("") + "</div>" + fileTreeDivider("src") + '<div class="code-editor"><div class="code-filename document-filename">' +
    '<span id="srcDocumentPath"></span>' +
    '<button class="icon-btn" type="button" id="srcMarkdown" aria-label="Markdown preview" aria-pressed="false" hidden>' +
    icon("markdown") + '</button></div><div class="document-body" id="srcDocumentBody" tabindex="0" aria-labelledby="srcDocumentPath"></div></div></div>';
}

function paintSourceDocument() {
  const browser = el("srcBrowser");
  if (!browser) return;
  const selected = sourcesView.document;
  for (const button of browser.querySelectorAll("[data-file-path]")) {
    const active = selected?.path === button.dataset.filePath &&
      selected.source === button.closest("[data-source-folder]").dataset.sourceFolder;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
  }
  const body = el("srcDocumentBody");
  const toggle = el("srcMarkdown");
  const ready = Boolean(selected && selected.text !== null && !selected.error);
  const preview = ready && selected.preview;
  toggle.hidden = !ready || !/\.(md|markdown)$/i.test(selected.path);
  toggle.classList.toggle("on", preview);
  toggle.setAttribute("aria-pressed", String(preview));
  toggle.title = preview ? "Show raw text" : "Show Markdown preview";
  el("srcDocumentPath").textContent = selected ? selected.source + "/" + selected.path : "Preview";
  body.className = "document-body" + (preview ? " msg markdown" : ready ? " document-raw" : "");
  if (preview) body.replaceChildren(renderMarkdown(selected.text));
  else body.textContent = selected ? selected.error || (ready ? selected.text : "Loading document…") : "No documents to preview.";
  body.setAttribute("role", selected?.error ? "alert" : ready ? "region" : "status");
  body.scrollTop = body.scrollLeft = 0;
}

async function openSourceDocument(task, source, path, preview = false) {
  const selected = { source, path, preview, text: null, error: "" };
  sourcesView.document = selected;
  const paint = () => {
    if (sourcesView.document === selected && currentTask() === task && view.tab === "sources") paintSourceDocument();
  };
  paint();
  try {
    selected.text = (await session.conn.request("read_source_file", { node: task.node, source, path }, true)).text;
  } catch (error) {
    selected.error = errorText(error);
  }
  paint();
}

function wireSourceBrowser(task, sources) {
  const browser = el("srcBrowser");
  if (!browser) return;
  wireFileTreeDivider("src");
  for (const button of browser.querySelectorAll("[data-file-path]")) {
    button.onclick = () => {
      const path = button.dataset.filePath;
      const source = button.closest("[data-source-folder]").dataset.sourceFolder;
      const selected = sourcesView.document;
      if (selected?.source !== source || selected.path !== path || selected.error) openSourceDocument(task, source, path);
    };
  }
  el("srcMarkdown").onclick = () => {
    sourcesView.document.preview = !sourcesView.document.preview;
    paintSourceDocument();
  };
  const first = sources.find((source) => source.file_paths?.length);
  if (!sourcesView.document && first) openSourceDocument(task, first.name, first.file_paths[0]);
  else paintSourceDocument();
}

function renderSourcesTab(task) {
  if (sourcesView.node !== task.node) {
    clearTimeout(sourcesView.poll);
    Object.assign(sourcesView, {
      node: task.node, listing: null, loading: false, pending: null, busy: "", error: "", poll: null, pickFor: "",
      choices: {}, tab: "files", document: null,
    });
  }
  const content = el("tabContent");
  const mark = typeof sourcesMark === "function" ? sourcesMark(task) : null;
  const tabs = [["files", "Files", "folder"], ["index", "Index", "database", mark?.pulse ? mark.title : ""]];
  const selected = sourcesView.tab;
  const draw = (panel) => {
    content.innerHTML = fileTabBar("source", "Documents", tabs, selected) +
      tabs.map(([key]) => fileTabPanel("source", key, key === selected, key === selected ? panel : "")).join("");
    wireFileTabs("source", tabs, (key) => {
      if (sourcesView.tab === key) return;
      sourcesView.tab = key;
      redrawSources(task);
      el("sourceTab-" + key)?.focus();
    });
  };
  if (!session.conn) {
    draw('<div class="empty">Not connected to a server.</div>');
    return;
  }
  const error = sourcesView.error ? '<div class="panel-card run-problem">' + esc(sourcesView.error) + "</div>" : "";
  const listing = sourcesView.listing;
  if (!listing) {
    draw(error || '<div class="empty" role="status">Loading…</div>');
    if (!sourcesView.loading && !sourcesView.error) loadSources(task);
    return;
  }
  // The sources the task lists that have no file on disk, and the folders that are drawn as they are.
  const filesOf = (name) => (listing.sources.find((source) => source.name === name) || { files: 0 }).files;
  const needed = task.agent.sources.filter((entry) => !filesOf(entry.name));
  const present = listing.sources.filter((source) => !needed.some((entry) => entry.name === source.name));
  const status = error + (sourcesView.busy ? '<div class="panel-note source-busy" role="status">' + esc(sourcesView.busy) + "</div>" : "");
  if (selected === "index") {
    const models = listing.embedding_models || [];
    draw(status + (present.length
      ? present.map((source, number) => sourceCard(task, source, number, models)).join("")
      : '<div class="empty">Add documents on the Files tab to build an index.</div>'));
    present.forEach((source, number) => wireSourceCard(task, source, number, models));
    return;
  }

  const suffixes = listing.file_suffixes || [];
  const pending = sourcesView.pending;
  const busy = sourcesView.busy ? " disabled" : "";
  const deletable = present.filter((source) => !sourceBuilding(source));
  draw(status +
    (pending
      ? '<div class="panel-card source-card">' +
        '<label class="schedule-label" for="srcName">Name</label>' +
        '<div class="source-index"><input class="settings-input" id="srcName" spellcheck="false" value="' +
        // An upload for a source the task needs goes in under that source's name.
        esc(pending.name) + '"' + (sourcesView.busy || pending.fixed ? " disabled" : "") + ">" +
        '<button class="btn success" type="button" id="srcUpload"' + busy + ">" +
        (listing.sources.some((source) => source.name === pending.name) ? "Add to source" : "Upload") + "</button>" +
        '<button class="btn" type="button" id="srcCancel"' + busy + ">Cancel</button></div>" +
        '<div class="source-status">' + pending.files.length + (pending.files.length === 1 ? " file" : " files") +
        (pending.folder ? " from " + esc(pending.folder) : " selected") +
        (pending.skipped ? " · " + pending.skipped + " left out (not Markdown or text, too large, or hidden)" : "") +
        "</div></div>"
      : '<div class="source-index document-actions">' +
        '<button class="btn success" id="addSourceFolder" type="button"' + busy + ">" + icon("plus") + " Add document folder</button>" +
        '<button class="btn success" id="addSourceFiles" type="button"' + busy + ">" + icon("plus") + " Add document files</button>" +
        (present.length ? '<button class="icon-btn" id="srcDelete" type="button" aria-label="Delete source" title="Delete source"' +
          (busy || (deletable.length ? "" : " disabled")) + ">" + icon("trash") + "</button>" : "") + "</div>") +
    needed.map(neededSourceCard).join("") +
    (present.length || needed.length || pending ? "" : '<div class="empty" style="padding:6px 0">No documents yet.</div>') +
    '<input type="file" id="srcPick" webkitdirectory multiple hidden' + busy + ">" +
    '<input type="file" id="srcPickFiles" accept="' + esc(suffixes.join(",")) + '" multiple hidden' + busy + ">" +
    (present.length ? sourceBrowser(present) : ""));

  wireSourceBrowser(task, present);
  const trash = el("srcDelete");
  if (trash) trash.onclick = (event) => {
    if (deletable.length === 1) return deleteSource(task, deletable[0].name);
    event.stopPropagation();
    const choices = deletable.map(({ name }) => ({ value: name, label: name }));
    openDropdown(trash, choices, (name) => deleteSource(task, name), null, false, true);
  };
  const folderPicker = el("srcPick");
  const filePicker = el("srcPickFiles");
  const openPicker = (picker, source = "") => {
    sourcesView.pickFor = source;
    picker.click();
  };
  needed.forEach((entry, number) => {
    el("srcNeed" + number).onclick = () => openPicker(folderPicker, entry.name);
    el("srcForget" + number).onclick = () => forgetSource(task, entry.name);
  });
  const addFolder = el("addSourceFolder");
  const addFiles = el("addSourceFiles");
  if (addFolder) addFolder.onclick = () => openPicker(folderPicker);
  if (addFiles) addFiles.onclick = () => openPicker(filePicker);
  const stageSelection = (files, fallbackName, emptyMessage) => {
    const picked = pickedSourceFiles(files, suffixes, listing.max_file_bytes || 0);
    const wanted = sourcesView.pickFor;
    sourcesView.pickFor = "";
    sourcesView.error = picked.files.length ? "" : emptyMessage;
    sourcesView.pending = picked.files.length
      ? { ...picked, name: wanted || sourceNameFromFolder(picked.folder || fallbackName), fixed: Boolean(wanted) }
      : null;
    redrawSources(task);
  };
  folderPicker.onchange = () => stageSelection(folderPicker.files, "source", "That folder holds no Markdown or text files.");
  filePicker.onchange = () => stageSelection(filePicker.files, "documents", "Select Markdown or plain text files.");
  if (pending) {
    const name = el("srcName");
    const upload = el("srcUpload");
    name.oninput = () => {
      pending.name = name.value.trim();
      upload.disabled = !validSourceName(pending.name);
      upload.textContent = listing.sources.some((source) => source.name === pending.name) ? "Add to source" : "Upload";
    };
    upload.disabled = Boolean(sourcesView.busy) || !validSourceName(pending.name);
    upload.onclick = () => uploadSource(task, pending);
    el("srcCancel").onclick = () => {
      sourcesView.pending = null;
      redrawSources(task);
    };
  }
}

/* -- schedules ----------------------------------------------------------- */

/** What root last recorded of the schedule `name`, or null. Read by the Schedules panel. */
function scheduleStatus(name) {
  return session.schedules.find((row) => row.name === name) || null;
}

/** Take up root's answer about the schedules, pushed or asked for. */
function updateSchedules(listing) {
  session.schedules = (listing && listing.schedules) || [];
  paintScheduleStatus();   // in workflow.js
}

async function refreshSchedules() {
  if (!session.conn) return;
  try {
    updateSchedules(await session.conn.request("list_schedules", {}));
  } catch (e) {
    console.warn("could not read the schedules:", e.message || e);
  }
}

/** When a schedule, as the editor holds it, next comes due, or why it cannot, as root reads it. */
async function previewSchedule(schedule) {
  if (!session.conn) throw new Error("not connected");
  return session.conn.request("preview_schedule", { schedule });
}

async function requestTimeZoneOffsets(timezones) {
  if (!session.conn) throw new Error("not connected");
  return session.conn.request("time_zone_offsets", { timezones });
}

/** Run one schedule's task now, without changing its next scheduled time. */
async function runScheduleNow(name) {
  if (!session.conn) return;
  try {
    setState("working", "saving workflow");
    await saveWorkflow(session.conn);
    const result = await session.conn.request("run_schedule_now", { name });
    if (result.started) {
      setState("idle", "scheduled run started");
      view.panel = "jobs";
      render();
    } else {
      setState("idle", "this task's last run is still going, so another was not started");
    }
  } catch (e) {
    setState("error", "could not start the scheduled run: " + errorText(e));
  }
}

/** Let a schedule that root stopped after repeated failures run again. */
async function resumeSchedule(name) {
  if (!session.conn) return;
  try {
    updateSchedules(await session.conn.request("resume_schedule", { name }));
  } catch (e) {
    setState("error", "could not resume the schedule: " + errorText(e));
  }
}

/* -- wiring -------------------------------------------------------------- */

window.addEventListener("pagehide", () => {
  if (session.conn) session.conn.sayGoodbye();
});

// The browser's own menu on a right-click is for web pages, and none of its
// entries does anything for a button or a row of this app. It is kept where it
// has a use: in a text field, for cut and paste, and over selected text, for
// copy.
document.addEventListener("contextmenu", (e) => {
  const target = e.target instanceof Element ? e.target : null;
  if (target && target.closest("input, textarea, [contenteditable]")) return;
  const selection = window.getSelection();
  if (selection && !selection.isCollapsed && String(selection).trim()) return;
  e.preventDefault();
});

render();
enterApp();
