/* The dashboard: one session, driven over the supervisor's WebSocket.
 *
 * The same client protocol the CLI speaks, and the same order of verbs — ask
 * whether the keychain needs unlocking, start the session, then a run_turn per
 * message with the events rendered as they arrive. Nothing here is a shortcut
 * around the supervisor: the model, the permissions and the agent's workspace
 * are all what it answers, never what this page decided.
 *
 * There is deliberately no shell escape. The CLI's `!` runs a command on the
 * machine the *client* is on, which for a page is the browser; the same key
 * here would mean running commands on the supervisor's host outside the
 * sandbox, which is a capability the seam does not offer and this page is not
 * the place to invent.
 */

"use strict";

/* -- the two choices on the front page ---------------------------------- */

// Model ids route to a provider by prefix in the supervisor, so choosing a
// provider here is choosing a default id — and any id may be typed over it.
const PROVIDERS = {
  openai: {
    model: "gpt-5.6-luna",
    hint: "Routes to the OpenAI-compatible provider. gpt-*, o1-*, o3*, o4-*, " +
          "oai/… and vllm/… all take this path.",
  },
  local: {
    model: "vllm/nvidia/Qwen3.6-35B-A3B-NVFP4",
    hint: "A vllm/… id reaches an OpenAI-compatible server on this machine — " +
          "http://localhost:8000/v1 unless OPENAI_BASE_URL says otherwise — so " +
          "it is the openai provider that will be reported, serving a local " +
          "model.",
  },
};

// How many times to re-ask for a keychain passphrase before giving up, as the
// CLI does. A mistyped one is ordinary; an unbounded loop in front of a store
// that will never open is not.
const UNLOCK_ATTEMPTS = 3;

// How long a connection may be opening before the page says it is still trying.
// Nothing queues a connection here, so a handshake this slow is a supervisor
// that is slow to reach rather than one busy with somebody else — but saying
// nothing at all looks exactly like a hang.
const CONNECT_HINT_MS = 2500;

const HELP = [
  "/help                 show this help",
  "/model [id]           show or switch the active model",
  "/provider             show the active provider and model",
  "/models               list models available from the active provider",
  "/tools                list registered tools",
  "/permissions [mode]   show or set permission mode (ask/auto/plan)",
  "/history              show conversation length",
  "/clear                clear conversation history",
  "/quit, /exit          end the session",
].join("\n");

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
 * the log is written in. How fine it really is depends on the browser, which
 * coarsens these deliberately; what matters is that it is no longer coarser
 * than the hop being measured.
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
 * UTC with microsecond places and no suffix, which is what
 * `logger._now_utc` produces (`%Y-%m-%dT%H:%M:%S.%f`). Matching it exactly is
 * load-bearing rather than tidy: `tools/log_to_csv.py` folds a send and its
 * receive into one row and subtracts the two times, and it declines to
 * subtract a timezone-aware timestamp from a naive one — a trailing `Z` here
 * would pair the rows and then report no latency for any of them.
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
  constructor(message, fatal) {
    super(message);
    this.fatal = Boolean(fatal);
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
  if (payload.method === "log") return true;
  return Boolean(payload.result && Array.isArray(payload.result.events));
}

/** One WebSocket, and the request/response and streaming rules over it.
 *
 * This connection is a view of a session, not the session itself. The session
 * is the supervisor's and outlives any page watching it, so closing this socket
 * detaches and nothing more; opening one again attaches to whatever is still
 * running there. Ending a session is a separate act, and `shutdown` is it.
 */
class Connection {
  constructor(url) {
    this.url = url;
    this.socket = null;
    this.nextRid = 0;
    this.pending = new Map();   // rid -> {resolve, reject}
    this.turn = null;           // {rid, onEvent, resolve, reject}
    this.ignored = new Set();   // rids whose result is not awaited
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
    this._failAll("the supervisor closed the connection");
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
    if (!this.isOpen()) throw new ProtocolError("the supervisor connection is not open", true);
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

  /** One request, resolved by the result frame carrying its rid. */
  request(method, params) {
    return new Promise((resolve, reject) => {
      const rid = ++this.nextRid;
      // When it went out, for the reply's reading of the supervisor's clock.
      this.pending.set(rid, { resolve, reject, sentAt: nowMs() });
      try {
        this._send({ rid, method, params: params || {} });
      } catch (e) {
        this.pending.delete(rid);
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

  /** A turn: events until the result frame that ends it. */
  runTurn(prompt, onEvent) {
    return new Promise((resolve, reject) => {
      const rid = ++this.nextRid;
      this.turn = { rid, onEvent, resolve, reject, sentAt: nowMs() };
      try {
        this._send({ rid, method: "run_turn", params: { prompt } });
      } catch (e) {
        this.turn = null;
        reject(e);
      }
    });
  }

  /** Leave, without ending the session this page was watching.
   *
   * Closing a tab says nothing about the work: the session belongs to the
   * supervisor, and this page is one view of it. Dropping the socket is the
   * whole of leaving — the supervisor reads the end of it, detaches, and keeps
   * the runtime, the history and any turn still running for whoever opens the
   * page next. Ending a session is a thing the user asks for, and `endSession`
   * is where that is asked.
   */
  sayGoodbye() {
    if (!this.isOpen()) return;
    try {
      this.socket.close();
    } catch (e) {
      /* going anyway */
    }
  }

  /** Answer an approval request. Its own result is acknowledgement, not news. */
  sendApproval(approvalId, approved) {
    const rid = ++this.nextRid;
    this.ignored.add(rid);
    this._send({
      rid,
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
      const waiting = this.pending.get(msg.rid)
        || (this.turn && this.turn.rid === msg.rid ? this.turn : null);
      if (waiting) this._observeClock(waiting.sentAt, msg.now);
    }

    // After the reading above, so this end's record of the frame that carried
    // it is already dated in the supervisor's time.
    this._record("receive", msg);

    if (msg.type === "shutdown") {
      this.onShutdown(msg.reason || "the supervisor is stopping");
      return;
    }

    if (msg.type === "detached") {
      // The session is still running; this page is simply no longer the one
      // watching it, because another was opened on the same supervisor.
      this.onDetached(msg.reason || "another client attached to this session");
      return;
    }

    const rid = msg.rid;

    if (this.ignored.has(rid)) {
      if (msg.type === "result") this.ignored.delete(rid);
      return;
    }

    const turn = this.turn;
    if (turn && rid === turn.rid) {
      if (msg.type === "event") {
        turn.onEvent(msg.event || {});
        return;
      }
      if (msg.type === "result") {
        this.turn = null;
        if (msg.ok) turn.resolve();
        else turn.reject(new ProtocolError(msg.error || "the turn failed", msg.fatal));
        return;
      }
    }

    if (msg.type !== "result") return;
    const waiter = this.pending.get(rid);
    if (!waiter) {
      // A result for a request nobody is waiting on. The supervisor answers a
      // frame it could not read with a null rid, which lands here.
      if (!msg.ok) console.warn("supervisor error:", msg.error);
      return;
    }
    this.pending.delete(rid);
    if (msg.ok) waiter.resolve(msg.result || {});
    else waiter.reject(new ProtocolError(msg.error || "the request failed", msg.fatal));
  }
}

/* -- the page ------------------------------------------------------------ */

const el = (id) => document.getElementById(id);

const ui = {
  main: el("main"),
  facts: el("facts"),
  dot: el("dot"),
  stateText: el("stateText"),
  chatToggle: el("chatToggle"),
  stopBtn: el("stopBtn"),
  paneTitle: el("paneTitle"),
  paneLede: el("paneLede"),
  liveNote: el("liveNote"),
  providers: el("providers"),
  model: el("model"),
  modelHint: el("modelHint"),
  permissions: el("permissions"),
  unlockField: el("unlockField"),
  passphrase: el("passphrase"),
  startBtn: el("startBtn"),
  setupError: el("setupError"),
  chat: el("chat"),
  transcript: el("transcript"),
  composer: el("composer"),
  input: el("input"),
  sendBtn: el("sendBtn"),
};

const session = {
  conn: null,
  status: {},      // the last status payload the supervisor answered with
  busy: false,     // a turn is running
  starting: false, // a start is in progress, possibly waiting on a passphrase
};

/* -- header -------------------------------------------------------------- */

function setState(state, text) {
  ui.dot.dataset.state = state;
  ui.stateText.textContent = text;
}

function setFacts(status) {
  ui.facts.textContent = "";
  if (!status || !status.model) return;
  const pairs = [
    ["model", status.model],
    ["provider", status.provider_kind],
    ["permissions", status.permissions],
    ["node", status.node],
    ["workspace", status.workspace],
  ];
  for (const [key, value] of pairs) {
    if (!value) continue;
    const span = document.createElement("span");
    const label = document.createElement("b");
    label.textContent = key + " ";
    span.append(label, document.createTextNode(String(value)));
    ui.facts.append(span);
  }
}

/* -- transcript ---------------------------------------------------------- */

function atBottom() {
  const t = ui.transcript;
  return t.scrollHeight - t.scrollTop - t.clientHeight < 40;
}

function append(node) {
  const stick = atBottom();
  ui.transcript.append(node);
  if (stick) ui.transcript.scrollTop = ui.transcript.scrollHeight;
  return node;
}

/** Every line on screen goes through textContent: model and tool output is
 *  text, and rendering it as markup would let a page the agent read decide
 *  what this page does. */
function say(text, kind) {
  const div = document.createElement("div");
  div.className = "msg " + (kind || "system");
  div.textContent = text;
  return append(div);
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

/* -- one turn ------------------------------------------------------------ */

/** Renders the event stream of a single turn.
 *
 * Text arrives in chunks and has to keep appending to one node rather than
 * making one per chunk, so the open node is held here and dropped whenever
 * something else interrupts it.
 */
class TurnView {
  constructor() {
    this.thinkingNode = null;
    // The answer being streamed: the node it is drawn into, and the markdown
    // source it is drawn from. The source is kept because rendering it is not
    // an append — see :meth:`_answer`.
    this.answerNode = null;
    this.answerRaw = "";
    this.renderQueued = false;
    // The tool call still waiting for its result, so the result can be shown
    // under the call it belongs to rather than on its own.
    this.lastTool = null;
  }

  handle(ev) {
    switch (ev.type) {
      case "text_chunk":    return this._answer(ev.text);
      case "thinking_chunk": return this._chunk("thinkingNode", "thinking", ev.text);
      case "tool_call":     return this._toolCall(ev);
      case "tool_result":   return this._toolResult(ev);
      case "prompt":        return this._plain(ev.text || "", "user");
      case "notice":        return this._plain("! " + (ev.text || ""), "system note");
      case "turn_done":     return this._done(ev);
      case "approval_request": return this._approval(ev);
      default:              return this._plain(JSON.stringify(ev), "system");
    }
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
    this.thinkingNode = null;
    this.lastTool = null;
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
    this.thinkingNode = null;
    this.lastTool = null;
    if (this.answerNode === null) {
      this.answerNode = say("", "agent markdown");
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
    node.textContent = "";
    node.append(renderMarkdown(this.answerRaw));
    if (stick) ui.transcript.scrollTop = ui.transcript.scrollHeight;
  }

  _chunk(slot, kind, text) {
    if (!text) return;
    this.lastTool = null;
    if (!this[slot]) this[slot] = say("", kind);
    this[slot].textContent += text;
    if (atBottom()) ui.transcript.scrollTop = ui.transcript.scrollHeight;
  }

  _plain(text, kind) {
    this._reset();
    say(text, kind);
  }

  _toolCall(ev) {
    this._reset();
    const div = document.createElement("div");
    div.className = "tool";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = "● " + (ev.name || "");
    const args = document.createElement("span");
    args.className = "args";
    args.textContent = " " + compactArgs(ev.input);
    div.append(name, args);
    append(div);
    this.lastTool = div;
  }

  _toolResult(ev) {
    const out = document.createElement("div");
    out.className = "out" + (ev.is_error ? " bad" : "");
    out.textContent = (ev.is_error ? "✗ " : "✓ ") + shortOutput(ev.output || "");
    // One result per call. A result that arrives with no call in front of it —
    // anything the runtime reports out of band — gets a block of its own
    // rather than being filed under whichever call happened to come before.
    if (this.lastTool) {
      this.lastTool.append(out);
      this.lastTool = null;
    } else {
      const div = document.createElement("div");
      div.className = "tool";
      div.append(out);
      append(div);
    }
  }

  _done(ev) {
    this._reset();
    const usage = ev.usage || {};
    const div = document.createElement("div");
    div.className = "done";
    div.textContent = `[${ev.stop_reason || "done"} · ${usage.summary || ""}]`;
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
    const card = document.createElement("div");
    card.className = "approval";

    const head = document.createElement("div");
    head.className = "head";
    head.textContent = `⚠ approve ${ev.tool_name || "tool"}?`;

    const detail = document.createElement("pre");
    const input = ev.input && typeof ev.input === "object" ? ev.input : {};
    detail.textContent = input.command || input.path || JSON.stringify(input, null, 2);

    const buttons = document.createElement("div");
    buttons.className = "buttons";
    const approve = document.createElement("button");
    approve.className = "btn primary";
    approve.textContent = "Approve";
    const deny = document.createElement("button");
    deny.className = "btn";
    deny.textContent = "Deny";
    buttons.append(approve, deny);

    card.append(head, detail, buttons);
    append(card);

    const answer = (approved) => {
      buttons.remove();
      const verdict = document.createElement("div");
      verdict.className = "verdict";
      verdict.textContent = approved ? "approved" : "denied";
      card.append(verdict);
      session.conn.sendApproval(Number(ev.approval_id || 0), approved);
    };
    approve.onclick = () => answer(true);
    deny.onclick = () => answer(false);
  }
}

/* -- starting and stopping ----------------------------------------------- */

function tokenFromUrl() {
  return new URLSearchParams(window.location.search).get("token") || "";
}

/** Which node this page is a session on, when it is a particular one.
 *
 * Read from the URL the same way the token is, and optional: naming nothing
 * asks for a session with no graph behind it, which the supervisor runs as a
 * graph of one node. That is what this page is by default — a chat with a
 * single agent — and ?node=<name> is how it attaches to a node of a real graph
 * instead.
 */
function nodeFromUrl() {
  return new URLSearchParams(window.location.search).get("node") || "";
}

function socketUrl() {
  const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${scheme}//${window.location.host}/?token=${encodeURIComponent(tokenFromUrl())}`;
}

/** Draw what a session did before this page was watching it.
 *
 * The supervisor keeps the record because the session outlives the pages that
 * watch it, so a page opened after the fact is caught up from that rather than
 * starting blank. The frames are the ones it sent, so they are drawn by the
 * same `TurnView` that draws them live — one per turn, because a view holds the
 * open answer node of the turn it is drawing.
 */
function replayInto(frames) {
  let view = null;
  let rid = null;
  for (const frame of frames) {
    if (!frame || frame.type !== "event") continue;
    if (view === null || frame.rid !== rid) {
      view = new TurnView();
      rid = frame.rid;
    }
    view.handle(frame.event || {});
  }
}

/** The pane, with no session behind it.
 *
 * The chat goes, because there is nothing to say anything to; the pane stays,
 * because it is where the next session is started from.
 */
function showIdle(message) {
  showChat(false);
  ui.chatToggle.hidden = true;
  ui.startBtn.hidden = false;
  ui.stopBtn.hidden = true;
  ui.liveNote.hidden = true;
  ui.paneTitle.textContent = "Start a session";
  ui.paneLede.hidden = false;
  setControlsEnabled(true);
  setFacts(null);
  setState("idle", message || "not connected");
}

/** The pane and the chat, side by side, with a session running. */
function showLive(status) {
  ui.chatToggle.hidden = false;
  showChat(true);
  ui.startBtn.hidden = true;
  ui.stopBtn.hidden = false;
  ui.liveNote.hidden = false;
  ui.paneTitle.textContent = "Session";
  ui.paneLede.hidden = true;
  ui.unlockField.hidden = true;
  setFacts(status);
  setState("live", "session live");
}

/** Show or hide the chat. Nothing else on the page moves.
 *
 * The pane keeps its width either way, so this only ever fills or empties the
 * space beside it.
 */
function showChat(visible) {
  ui.chat.hidden = !visible;
  ui.chatToggle.textContent = visible ? "Hide chat" : "Show chat";
  ui.chatToggle.setAttribute("aria-pressed", String(visible));
  if (visible) ui.transcript.scrollTop = ui.transcript.scrollHeight;
}

/** The controls that name what to start. Frozen only while starting one. */
function setControlsEnabled(enabled) {
  for (const control of [ui.model, ui.permissions, ...providerInputs()]) {
    control.disabled = !enabled;
  }
}

function providerInputs() {
  return Array.from(ui.providers.querySelectorAll("input[name=provider]"));
}

function setupError(text) {
  ui.setupError.textContent = text;
  ui.setupError.hidden = !text;
}

async function startSession() {
  // The Start button is also what submits a passphrase, so a click while a
  // start is already in progress belongs to that start and not to a new one.
  if (session.starting) return;
  setupError("");
  if (!tokenFromUrl()) {
    setupError(
      "This page was opened without a token, so the supervisor will refuse " +
      "the connection. Open the URL the supervisor printed when it started — " +
      "it has ?token=… on the end."
    );
    return;
  }

  session.starting = true;
  ui.startBtn.disabled = true;
  setState("working", "connecting");

  const conn = new Connection(socketUrl());
  session.conn = conn;
  conn.onWaiting = () => {
    // Nothing is queued any more — a session accepts whoever opens the page,
    // and a slow handshake is only ever slow.
    setState("working", "connecting");
  };
  conn.onDetached = (reason) => {
    say(reason, "system note");
    session.conn = null;
    showIdle("detached");
    setupError(
      "This page was detached because the session was opened somewhere else. " +
      "The session is still running there; press Start session to take it back."
    );
  };
  conn.onShutdown = (reason) => {
    // Said in both places, because the transcript is about to be hidden and
    // this is the one explanation for why the session ended on its own.
    say(reason, "system note");
    endSession(reason);
    setupError(`${reason}. Its next run mints a new token, so open the URL it prints.`);
  };
  conn.onClose = () => {
    if (session.conn === conn) {
      say("the supervisor closed the connection", "system bad");
      session.conn = null;
      showIdle("disconnected");
      setupError("The supervisor closed the connection.");
    }
  };

  try {
    await conn.open();
    // Clears the "waiting for a turn" notice if one was shown; harmless if not.
    setupError("");
    await unlockIfNeeded(conn);

    // Asked first, because the supervisor may already be running the session
    // this page is for. A tab that was closed left its session behind, so the
    // ordinary case on reopening is to take that one up rather than to ask for
    // a second one.
    setState("working", "attaching");
    const caughtUp = await conn.request("attach", { after: 0 });

    let status;
    ui.transcript.textContent = "";
    if (caughtUp.started) {
      replayInto(caughtUp.events || []);
      status = await conn.request("status", {});
      session.status = status;
      showLive(status);
      say(
        `reattached · ${status.node || nodeFromUrl()} · ${status.model} · ${status.provider_kind}\n` +
        `everything above happened while this page was closed`,
        "system"
      );
    } else {
      setState("working", "starting session");
      status = await conn.request("start_session", {
        node: nodeFromUrl(),
        config: { model: ui.model.value.trim(), permissions: ui.permissions.value },
      });
      session.status = status;
      showLive(status);
      say(`session started · ${status.node || nodeFromUrl()} · ${status.model} · ${status.provider_kind}\ntype /help for commands`, "system");
    }
    ui.input.focus();
  } catch (e) {
    conn.close();
    session.conn = null;
    setupError(String(e.message || e));
    setState("error", "not connected");
  } finally {
    session.starting = false;
    ui.startBtn.disabled = false;
    ui.startBtn.textContent = "Start session";
  }
}

/** Show the passphrase field and resolve with what the user types.
 *
 * The Start button doubles as this form's submit, because a second button for
 * the same act — begin the session — would be one to explain.
 */
function askForPassphrase() {
  return new Promise((resolve) => {
    ui.unlockField.hidden = false;
    ui.passphrase.value = "";
    ui.startBtn.textContent = "Unlock and start";
    ui.startBtn.disabled = false;
    ui.passphrase.focus();

    const submit = () => {
      ui.startBtn.removeEventListener("click", submit);
      ui.passphrase.removeEventListener("keydown", onKey);
      ui.startBtn.disabled = true;
      const typed = ui.passphrase.value;
      ui.passphrase.value = "";
      resolve(typed);
    };
    const onKey = (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submit();
      }
    };
    ui.startBtn.addEventListener("click", submit);
    ui.passphrase.addEventListener("keydown", onKey);
  });
}

/** Collect the keychain passphrase, but only when the gateway says it is wanted.
 *
 * Same reasoning as the CLI's prompt: the gateway is the process that opens
 * the store and has no terminal to ask on, so the client asks and forwards.
 * This page keeps no copy — the field is cleared the moment it is read.
 *
 * **Asked and answered on the connection already open.** Dropping it to go and
 * collect a passphrase would mean reconnecting and attaching again for no
 * reason: the connection is good, and `unlock` is a verb it already speaks.
 */
async function unlockIfNeeded(conn) {
  const { needed } = await conn.request("needs_unlock", {});
  if (!needed) {
    ui.unlockField.hidden = true;
    return;
  }

  setupError("This host's keychain is locked. Enter its passphrase to start a session.");
  for (let attemptsLeft = UNLOCK_ATTEMPTS - 1; attemptsLeft >= 0; attemptsLeft--) {
    setState("idle", "keychain locked");
    const passphrase = await askForPassphrase();
    if (!conn.isOpen()) {
      throw new ProtocolError("the supervisor closed the connection while it was waiting", true);
    }
    setupError("");
    setState("working", "unlocking");
    try {
      await conn.request("unlock", { passphrase });
      ui.unlockField.hidden = true;
      return;
    } catch (e) {
      // A wrong passphrase is ordinary and asks again. A far end that is
      // dying is not disagreeing about the passphrase, and is not retried.
      if (e.fatal || attemptsLeft === 0) throw e;
      setupError(String(e.message || e));
    }
  }
}

/** End the session. ``reason`` is set when the far end is the one ending it.
 *
 * Asking to stop during a turn is answered when that turn is over, not before:
 * the supervisor is writing events and is not reading requests until it has
 * finished. So the wait is real and is said out loud rather than looking like
 * a button that did nothing.
 */
async function endSession(reason) {
  const conn = session.conn;
  session.conn = null;
  ui.stopBtn.disabled = true;
  if (session.busy && !reason) setState("working", "stopping after this turn");
  if (conn) {
    try {
      if (conn.isOpen() && !reason) await conn.request("shutdown", {});
    } catch (e) {
      // The supervisor is already going, which is what was being asked for.
    }
    conn.close();
  }
  ui.stopBtn.disabled = false;
  showIdle(reason ? "session ended" : "not connected");
}

/* -- commands ------------------------------------------------------------ */

async function refreshStatus() {
  session.status = await session.conn.request("status", {});
  setFacts(session.status);
  return session.status;
}

/** A slash command. Returns false when the session should end. */
async function runCommand(line) {
  const [cmd, ...rest] = line.trim().split(/\s+/);
  const arg = rest.join(" ").trim();

  switch (cmd) {
    case "/quit":
    case "/exit":
      return false;

    case "/help":
      say(HELP, "system");
      break;

    case "/clear":
      await session.conn.request("clear_history", {});
      say("history cleared.", "system");
      break;

    case "/history": {
      const status = await refreshStatus();
      say(`${status.history_messages || 0} messages in history.`, "system");
      break;
    }

    case "/tools": {
      const status = await refreshStatus();
      say((status.tool_names || []).map((n) => "  · " + n).join("\n") || "(none)", "system");
      break;
    }

    case "/provider": {
      const status = await refreshStatus();
      say(`provider: ${status.provider_kind}  model: ${status.model}`, "system");
      break;
    }

    case "/models": {
      say("asking the provider…", "system");
      const models = await session.conn.request("models", {});
      say(models && models.length ? models.map((m) => "  " + m).join("\n") : "(none)", "system");
      break;
    }

    case "/model": {
      if (!arg) {
        say(`current model: ${session.status.model}`, "system");
        break;
      }
      // The supervisor answers with the status the session is actually running
      // with, including which provider that id routed to.
      session.status = await session.conn.request("set_config", { config: { model: arg } });
      setFacts(session.status);
      say(`model → ${session.status.model} (provider: ${session.status.provider_kind})`, "system");
      break;
    }

    case "/permissions": {
      if (!arg) {
        say(`permissions: ${session.status.permissions}`, "system");
        break;
      }
      if (!["ask", "auto", "plan"].includes(arg)) {
        say("mode must be one of: ask, auto, plan", "system bad");
        break;
      }
      session.status = await session.conn.request("set_config", { config: { permissions: arg } });
      setFacts(session.status);
      say(`permissions → ${session.status.permissions}`, "system");
      break;
    }

    default:
      say(`unknown command: ${cmd} (try /help)`, "system bad");
  }
  return true;
}

/* -- sending ------------------------------------------------------------- */

async function submit(text) {
  if (session.busy || !text.trim()) return;
  const line = text.trim();

  ui.input.value = "";
  resizeInput();
  say(line, "user");

  if (line.startsWith("/")) {
    try {
      if (!(await runCommand(line))) await endSession(null);
    } catch (e) {
      say(String(e.message || e), "system bad");
      if (e.fatal) await endSession("the session ended");
    }
    return;
  }

  session.busy = true;
  ui.sendBtn.disabled = true;
  setState("working", "thinking");
  const view = new TurnView();
  try {
    await session.conn.runTurn(line, (ev) => view.handle(ev));
    setState("live", "session live");
  } catch (e) {
    say(String(e.message || e), "system bad");
    if (e.fatal) {
      setState("error", "session ended");
      await endSession("the session ended");
    } else {
      setState("live", "session live");
    }
  } finally {
    session.busy = false;
    ui.sendBtn.disabled = false;
    ui.input.focus();
  }
}

function resizeInput() {
  ui.input.style.height = "auto";
  ui.input.style.height = Math.min(ui.input.scrollHeight, window.innerHeight * 0.4) + "px";
}

/* -- wiring -------------------------------------------------------------- */

function selectedProvider() {
  const checked = ui.providers.querySelector("input[name=provider]:checked");
  return checked ? checked.value : "openai";
}

function applyProvider() {
  const provider = PROVIDERS[selectedProvider()];
  ui.model.value = provider.model;
  ui.modelHint.textContent = provider.hint;
  applyToLiveSession();
}

/** Send a control's new value to the session it is describing.
 *
 * The pane stays on screen while a session runs, so a control changed there
 * means what `/model` and `/permissions` mean and is sent the same way. The
 * supervisor's answer is what the header then shows: it decides which provider
 * an id routed to, and this end would only be guessing.
 */
async function applyToLiveSession() {
  // Only a running session has anything to apply to: before one, these
  // controls are describing what to start rather than what is running.
  if (!session.conn || session.starting || !session.conn.isOpen()) return;
  const config = {
    model: ui.model.value.trim(),
    permissions: ui.permissions.value,
  };
  if (config.model === session.status.model && config.permissions === session.status.permissions) {
    return;
  }
  try {
    session.status = await session.conn.request("set_config", { config });
    setFacts(session.status);
    say(`model ${session.status.model} · provider ${session.status.provider_kind} · permissions ${session.status.permissions}`,
        "system");
  } catch (e) {
    say(String(e.message || e), "system bad");
  }
}

ui.providers.addEventListener("change", applyProvider);
ui.model.addEventListener("change", applyToLiveSession);
ui.permissions.addEventListener("change", applyToLiveSession);
ui.chatToggle.addEventListener("click", () => showChat(ui.chat.hidden));
ui.startBtn.addEventListener("click", startSession);
ui.stopBtn.addEventListener("click", () => endSession(null));

ui.composer.addEventListener("submit", (e) => {
  e.preventDefault();
  submit(ui.input.value);
});

ui.input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    submit(ui.input.value);
  }
});

ui.input.addEventListener("input", resizeInput);

window.addEventListener("pagehide", () => {
  if (session.conn) session.conn.sayGoodbye();
});

applyProvider();
showIdle("not connected");
