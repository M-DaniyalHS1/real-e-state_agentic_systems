/*
  The Live activity page: every 3 seconds it asks /dashboard/api/live for
  the newest tasks and draws them.

  * The big panel shows ONE task with all its steps in order. By default it
    follows the newest task, so a new customer message appears by itself.
    Click a task in "Latest activity" to look at that one instead (click it
    again to go back to following the newest).
  * Steps we have not drawn before fade in, and the newest step glows, so
    you can watch the AI team work step by step.
*/

// How often to ask for new activity, in milliseconds (3 seconds).
var LIVE_REFRESH_MS = 3000;
// The task the person clicked, or null to follow the newest task.
var chosenTask = null;
// Diary numbers of steps already on screen (so only new ones fade in).
var seenSteps = {};
// The last data we drew (used when the person clicks a task).
var lastLive = null;

// The first letters of a name, for the round picture: "Kamran Ali" -> "KA".
function initials(name) {
  return (name || "?").split(/\s+/).filter(Boolean).slice(0, 2).map(function (w) { return w[0].toUpperCase(); }).join("") || "?";
}

// Draw the big panel for one task.
function drawFocus(task) {
  var flow = document.getElementById("flow");
  var empty = document.getElementById("flow-empty");
  var status = document.getElementById("focus-status");
  var message = document.getElementById("focus-message");
  // Nothing has happened yet: show the "waiting" text.
  if (!task) {
    fill(flow, []);
    empty.hidden = false;
    status.hidden = true;
    message.hidden = true;
    return;
  }
  empty.hidden = true;
  // Who and what: "Kamran Ali", "Customer question · Reply Writer · started 5:41 PM".
  setText("focus-avatar", initials(task.who));
  setText("focus-title", task.who);
  setText("focus-meta", task.kind + " · " + task.agent + " · started " + clock(task.started_at));
  // The status pill: "Done", "Waiting for you"...
  status.className = "pill " + task.tone;
  status.textContent = task.status;
  status.hidden = false;
  // What the customer wrote (as plain text).
  message.textContent = task.message;
  message.hidden = !task.message;
  // Is the task still going? Then the last step glows.
  var stillGoing = task.status !== "Done" && task.status !== "Failed";
  // One box per step.
  fill(flow, task.steps.map(function (step, i) {
    // First time we see this step? Then it fades in.
    var isNew = !seenSteps[step.seq];
    seenSteps[step.seq] = true;
    var last = i === task.steps.length - 1;
    var classes = "step" + (isNew ? " new" : "") + (last && stillGoing ? " latest" : "");
    // A tick for good steps, a cross for stopped ones, otherwise the step number.
    var symbol = step.tone === "ok" ? "✓" : step.tone === "bad" ? "✕" : String(i + 1);
    return el("li", { class: classes }, [
      el("span", { class: "num " + step.tone, "aria-hidden": "true" }, symbol),
      el("span", { class: "who-label" }, step.who),
      el("span", { class: "title" }, step.title),
      step.detail ? el("span", { class: "detail" }, step.detail) : null,
      el("span", { class: "time" }, clock(step.at))
    ]);
  }));
}

// Draw the "Busy right now" list.
function drawBusy(busy) {
  var box = document.getElementById("busy");
  if (!busy.length) {
    fill(box, el("li", {}, el("span", { class: "empty" }, "Everyone is free. Nothing is in progress.")));
    return;
  }
  fill(box, busy.map(function (b) {
    // A coloured dot: green = working, amber = waiting for a person.
    var dot = el("span", { class: "dot live-dot", "aria-hidden": "true" });
    dot.style.background = b.tone === "warn" ? "var(--warn-solid)" : "var(--ok)";
    dot.style.marginLeft = "0";
    return el("li", {}, [dot, el("span", { class: "grow" }, [el("strong", {}, b.agent), el("span", { class: "muted small" }, b.doing)])]);
  }));
}

// Draw the "Latest activity" list (each one can be clicked).
function drawRecent(tasks, shownId) {
  var box = document.getElementById("recent");
  if (!tasks.length) {
    fill(box, el("li", {}, el("span", { class: "empty" }, "No activity yet.")));
    return;
  }
  fill(box, tasks.map(function (t) {
    // The last step's title, e.g. "Facts verified".
    var lastStep = t.steps.length ? t.steps[t.steps.length - 1].title : "";
    var button = el("button", { type: "button", class: "row", "aria-pressed": t.id === shownId ? "true" : "false" }, [
      el("span", { class: "grow" }, [el("strong", {}, t.who === t.kind ? t.kind : t.kind + " · " + t.who),
                                     el("span", { class: "muted small" }, lastStep + " · " + ago(t.started_at))]),
      pill(t.status, t.tone)
    ]);
    // Click: show this task above; click the shown one again to follow the newest again.
    button.addEventListener("click", function () {
      chosenTask = chosenTask === t.id ? null : t.id;
      drawLive(lastLive);
    });
    return el("li", {}, button);
  }));
}

// Draw the whole page from the server's data.
function drawLive(d) {
  lastLive = d;
  // The task to show: the one clicked (if it is still in the list), else the newest.
  var picked = d.tasks.filter(function (t) { return t.id === chosenTask; })[0];
  // The clicked task dropped off the list: go back to following the newest.
  if (!picked) chosenTask = null;
  var shown = picked || d.tasks[0] || null;
  drawFocus(shown);
  drawBusy(d.busy);
  drawRecent(d.tasks, shown ? shown.id : null);
  stamp();
}

// Load now, then again every 3 seconds.
function loadLive() { getData("/dashboard/api/live", drawLive); }
loadLive();
setInterval(loadLive, LIVE_REFRESH_MS);
