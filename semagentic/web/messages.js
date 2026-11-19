/* What the page says when something is wrong, in the page's own terms.
 *
 * Root reports a workflow's problems as sentences written for the command line
 * and the files: they name keys such as `can_interact` and node ids such as
 * `task-3`. Each problem also comes with a code and the values in its sentence
 * (`graph/problems.py`), and this file turns those into what the editor calls
 * things: the task's display name, the Interactive control, the Uses files from
 * field.
 *
 * Every other error the server sends carries a code naming where it was raised
 * (`EigenError.code`). One with a message in `ERROR_MESSAGES` is said that way.
 * Any other is shown as the server's own sentence, marked as a server error
 * and followed by its code, so it can be reported and given a message later.
 * An error the page raised itself is its sentence, tidied.
 */

"use strict";

/** The name the editor shows for task `node`, or `node` when there is no such task. */
function problemTaskName(node) {
  const task = typeof taskByNode === "function" ? taskByNode(node) : null;
  return task ? task.name : node;
}

/** Tools by their names, joined by commas, as what the editor says they do: "run shell commands and write files". */
function problemToolActions(names) {
  const actions = names.split(",").map((name) => {
    if (typeof toolLabel !== "function") return name;
    if (isMcpTool(name)) return "use " + mcpRemoteName(name);
    const label = toolLabel(name);
    return label.charAt(0).toLowerCase() + label.slice(1);
  });
  return actions.length > 1 ? actions.slice(0, -1).join(", ") + " or " + actions[actions.length - 1] : actions[0];
}

// What the editor calls each action an event is raised by, by its spec key.
const ACTION_LABELS = { publishes: "Publishes files" };

// What each kind of workflow problem says, by its code. Each is given the
// problem's values and returns one or two short sentences: what is wrong, and
// what to change in the editor to fix it.
const PROBLEM_MESSAGES = {
  task_name_invalid: (p) =>
    `"${p.task}" is not a valid task name. Use lowercase letters, digits, "-" or "_", up to 64 characters.`,
  prompt_missing: (p) =>
    `${problemTaskName(p.task)} has no system prompt. Write one on its Agent tab.`,
  entrypoint_missing: (p) =>
    `${problemTaskName(p.task)} has no code to run. Set its entry point as "file:function".`,
  entrypoint_no_callable: (p) =>
    `The entry point of ${problemTaskName(p.task)}, "${p.entrypoint}", names no function. Write it as "file:function".`,
  emit_not_allowed: (p) =>
    `${problemTaskName(p.task)} cannot send anything, because its allowed_tools in workflow.yaml leave out Emit. Add Emit to the list.`,
  emit_withheld: (p) =>
    `${problemTaskName(p.task)} cannot send anything, because its disallowed_tools in workflow.yaml include Emit. Remove it.`,
  source_search_not_allowed: (p) =>
    `${problemTaskName(p.task)} cannot search its indexed sources (${p.sources}), because its tool lists in workflow.yaml withhold DocumentSearch. Add DocumentSearch to allowed_tools, or take it out of disallowed_tools.`,
  source_missing: (p) =>
    `${problemTaskName(p.task)} needs its source "${p.source}", which has no files here. Upload them on its Documents tab.`,
  source_index_not_built: (p) =>
    `${problemTaskName(p.task)} searches its source "${p.source}", which has no index yet. Build it on its Documents tab.`,
  connection_duplicate: (p) =>
    `The connection "${p.connection}" from ${problemTaskName(p.source)} to ${problemTaskName(p.target)} is there twice. Delete one.`,
  connection_name_invalid: (p) =>
    `The connection "${p.connection}" from ${problemTaskName(p.source)} to ${problemTaskName(p.target)} has an invalid name. ` +
    `Use lowercase letters, digits, "-" or "_", up to 64 characters.`,
  connection_no_task: (p) =>
    `The connection "${p.connection}" joins "${p.missing}", which is not a task. Delete the connection.`,
  port_clash: (p) =>
    `${problemTaskName(p.task)} is interactive, and also has a connection called "${p.port}", the name its chat ` +
    `${p.side === "input" ? "messages arrive on" : "replies leave on"}. Rename the connection, or turn off Interactive.`,
  no_interactive_task: () =>
    "No task is interactive, so nobody can reach this workflow. Turn on Interactive for the task people should talk to.",
  input_not_open: (p) =>
    `This run was given "${p.endpoint}", which is not an input of this workflow.`,
  schedule_name_duplicate: (p) =>
    `${problemTaskName(p.task)} and ${problemTaskName(p.other)} both have a schedule called "${p.schedule}". Rename one of them.`,
  schedule_too_many: (p) =>
    `${problemTaskName(p.task)} has ${p.count} schedules, and a task can have only one. Delete the others.`,
  scheduled_has_senders: (p) =>
    `${problemTaskName(p.task)} runs on a schedule, so no task can send to it. Remove its connections from ` +
    `${p.senders.split(",").map(problemTaskName).join(", ")}.`,
  scheduled_tasks_connected: (p) =>
    `${problemTaskName(p.task)} and ${problemTaskName(p.other)} both run on schedules and are connected. ` +
    "Keep one schedule, or disconnect them.",
  voice_not_interactive: (p) =>
    `${problemTaskName(p.task)} is on a voice model, so it must be interactive. Choose another model, or remove its schedule.`,
  voice_too_many_workers: (p) =>
    `${problemTaskName(p.task)} takes voice calls, so it can send to one task through one connection. It connects to ` +
    `${p.workers.split(",").map(problemTaskName).join(", ")}. Connect it to one task, which can pass the work on.`,
  voice_tools_need_auto: (p) =>
    `${problemTaskName(p.task)} cannot ${problemToolActions(p.tools)} on a voice call, because ` +
    (p.permissions === "plan"
      ? "Tool's permission is Plan, which allows no changes. "
      : "nobody can approve them during a call. ") +
    "To allow this, change Tool's permission to Auto under Workflow > Settings, or turn these off under Actions allowed.",
  voice_not_local: (p) =>
    `${problemTaskName(p.task)} is on a voice model, which works only on calls from a chat on the Direct chat channel. ` +
    "Choose another model, or set the workflow's channel to Direct chat.",
  scheduled_interactive: (p) =>
    `${problemTaskName(p.task)} runs on a schedule, so it cannot be interactive. Turn off Interactive.`,
  interactive_in_scheduled_run: (p) =>
    `${problemTaskName(p.task)} is interactive but is connected to ${problemTaskName(p.scheduled)}, which runs on a schedule. ` +
    "Turn off Interactive, or disconnect them.",
  listens_no_task: (p) =>
    `${problemTaskName(p.task)} listens to "${p.event}" from "${p.source}", which is not a task. Remove it from Listens to.`,
  listens_own_event: (p) =>
    `${problemTaskName(p.task)} listens to its own "${p.event}" event. Remove it from Listens to.`,
  listens_unknown_event: (p) =>
    `${problemTaskName(p.task)} listens to "${p.event}" from ${problemTaskName(p.source)}, but there is no such event. ` +
    "Remove it from Listens to.",
  listens_event_not_raised: (p) =>
    `${problemTaskName(p.task)} listens to "${p.event}" from ${problemTaskName(p.source)}, which does not raise it. ` +
    `Turn on ${ACTION_LABELS[p.action] || p.action} for ${problemTaskName(p.source)}.`,
  listens_within_run: (p) =>
    `${problemTaskName(p.task)} listens to ${problemTaskName(p.source)}, but both run in the same scheduled run. ` +
    "Send what it needs over a connection instead.",
  listens_without_files: (p) =>
    `${problemTaskName(p.task)} listens to "${p.event}" from ${problemTaskName(p.source)} but does not use its files. ` +
    `Add ${problemTaskName(p.source)} under Uses files from.`,
  files_no_task: (p) =>
    `${problemTaskName(p.task)} uses files from "${p.source}", which is not a task. Remove it from Uses files from.`,
  files_own: (p) =>
    `${problemTaskName(p.task)} lists itself under Uses files from. Remove it.`,
  files_not_published: (p) =>
    `${problemTaskName(p.task)} uses files from ${problemTaskName(p.source)}, which publishes none. ` +
    `Turn on Publishes files for ${problemTaskName(p.source)}.`,
  files_within_run: (p) =>
    `${problemTaskName(p.task)} uses files from ${problemTaskName(p.source)}, but both run in the same scheduled run. ` +
    "Send what it needs over a connection instead.",
};

// What each server error the page has a message for says, by its code.
const ERROR_MESSAGES = {
  "root.server.keychain_locked": () => "Unlock the keychain before starting the workflow.",
  "root.server.workflow_not_running": () => "Start the workflow before starting a chat.",
  "supervisor.workspace.code_read_only": () => "Stop the workflow before changing task code.",
};

/** An error sentence with a capital first letter and a full stop, which is all that can be done for one with no code. */
function friendlyError(text) {
  const line = String(text || "").trim();
  if (!line) return "";
  const capital = line[0].toUpperCase() + line.slice(1);
  return /[.!?…:)]$/.test(capital) ? capital : capital + ".";
}

/** A server error as the page says it: its message when the page has one for `code`, otherwise the server's sentence, marked. */
function serverErrorText(text, code) {
  const say = ERROR_MESSAGES[code];
  if (say) return say();
  const sentence = String(text || "").trim().replace(/[.]+$/, "");
  return "Server error: " + sentence + (code ? " (code: " + code + ")" : "") + ".";
}

/** What to show for `error`: a server error by its code (`serverErrorText`), any other the page's own sentence, tidied. */
function errorText(error) {
  if (error && error.fromServer) return serverErrorText(error.message, error.code);
  return friendlyError(String((error && error.message) || error));
}

/** A problem as the editor says it: by its code when that is known, otherwise as a server error.
 *
 * `problem` is one of `problem_details` (`{code, params, text}`), or a plain
 * sentence, which is shown tidied.
 */
function friendlyProblem(problem) {
  if (problem && typeof problem === "object") {
    const say = PROBLEM_MESSAGES[problem.code];
    return say ? say(problem.params || {}) : serverErrorText(problem.text, problem.code);
  }
  return friendlyError(problem);
}

/** Root's own sentence for a problem, kept for a tooltip. Empty for a plain sentence, which is shown as it is. */
function problemSource(problem) {
  return problem && typeof problem === "object" && PROBLEM_MESSAGES[problem.code] ? String(problem.text || "") : "";
}

/** The problems a reply carries: each with its code when root sent them, otherwise each sentence. */
function replyProblems(details, problems) {
  if (Array.isArray(details) && details.length) return details;
  return Array.isArray(problems) ? problems.map(String) : [];
}
