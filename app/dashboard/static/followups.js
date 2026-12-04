/*
  The Follow-ups page: reads /dashboard/api/followups and shows
    * how the automatic reminders work (and the "Draft follow-ups now" button),
    * how many quiet customers are waiting, due, drafted or reminded,
    * the list of customers who have not replied, and
    * the reminders that went out (and whether the customer wrote back).
  Refreshes every 20 seconds.
*/

// How often to refresh, in milliseconds (20 seconds).
var FOLLOWUPS_REFRESH_MS = 20000;

// Each state in words, with its colour.
var STATES = {
  waiting: { text: "Not due yet", tone: "info" },
  due: { text: "Reminder due", tone: "warn" },
  drafted: { text: "Waiting for your OK", tone: "warn" },
  sent: { text: "Reminder sent", tone: "ok" }
};

// "in 5 h" / "in 2 days" / "now" for a time in the future.
function inTime(iso) {
  var seconds = (new Date(iso).getTime() - Date.now()) / 1000;
  if (seconds <= 0) return "now";
  if (seconds < 3600) return "in " + Math.max(1, Math.round(seconds / 60)) + " min";
  if (seconds < 86400) return "in " + Math.round(seconds / 3600) + " h";
  var days = Math.round(seconds / 86400);
  return "in " + days + (days === 1 ? " day" : " days");
}

// One quiet customer: name, how we reach them, their language, and when the reminder is due.
function quietRow(c) {
  var state = STATES[c.state] || { text: c.state, tone: "info" };
  // The grey line under the name.
  var when = c.state === "waiting" ? "Reminder " + inTime(c.due_at)
           : c.state === "due" ? (c.reachable ? "Reminder will be drafted at the next check" : "We have no way to reach them")
           : c.state === "drafted" ? "Check it in Approvals" : "Now it is their turn";
  return el("li", {}, [
    el("span", { class: "grow" }, [
      el("strong", {}, c.name),
      el("span", { class: "muted small" }, c.channel + " · " + c.language + " · our last message " + ago(c.last_ours)),
      el("span", { class: "small" }, when)
    ]),
    pill(state.text, state.tone)
  ]);
}

// One reminder that went out: who, the exact text, when, and did they write back.
function sentRow(s) {
  return el("li", { class: "sent-row" }, [
    el("div", { class: "sent-head" }, [
      el("strong", {}, s.name),
      el("span", { class: "muted small" }, s.channel + " · " + ago(s.sent_at)),
      pill(s.replied ? "Wrote back" : "No reply yet", s.replied ? "ok" : "info")
    ]),
    el("p", { class: "quote small" }, s.message)
  ]);
}

// Draw the page from the server's data.
function drawFollowups(d) {
  var st = d.settings;
  // The explanation, with the real wait time from the settings.
  setText("how-line", "If a customer does not answer our message for " + st.wait + ", the Follow-up Assistant writes one short, " +
    "friendly reminder in the customer's own language (English or Roman Urdu). It waits in Approvals for your OK, " +
    "and each customer gets only one reminder until they write again.");
  var auto = document.getElementById("auto-line");
  auto.textContent = st.auto ? "✓ Automatic check is on: every " + st.check_minutes + " min." : "Automatic check is off. Use the button to draft reminders.";
  auto.className = "small " + (st.auto ? "ok" : "warn");
  // The four counts.
  ["waiting", "due", "drafted", "sent"].forEach(function (k) { setText("n-" + k, num(d.counts[k])); });
  setText("n-due-note", d.counts.due ? "Press the button, or wait for the next check" : "Nobody right now");
  setText("n-sent-note", d.replied_recent + " of " + d.sent_recent + " wrote back (last 30 days)");
  // The quiet customers.
  fill(document.getElementById("quiet"), d.customers.length ? d.customers.map(quietRow)
       : el("li", {}, el("span", { class: "empty" }, "Everyone has replied. Nothing to remind.")));
  // The reminders sent.
  setText("sent-rate", d.sent.length ? "Latest " + d.sent.length : "");
  fill(document.getElementById("sent"), d.sent.length ? d.sent.map(sentRow)
       : el("li", {}, el("span", { class: "empty" }, "No reminders sent yet.")));
  stamp();
}

// The "Draft follow-ups now" button.
document.getElementById("run-now").addEventListener("click", function () {
  var button = this;
  var box = document.getElementById("run-notice");
  button.disabled = true;
  button.textContent = "Drafting…";
  postJson("/dashboard/api/followups/run", {}, function (error, data) {
    button.disabled = false;
    button.textContent = "Draft follow-ups now";
    box.hidden = false;
    // A problem: red box.
    if (error) { box.className = "alert"; box.textContent = "Could not draft follow-ups. " + error.message; return; }
    // Done: green box with what happened.
    box.className = "notice";
    box.textContent = data.drafted
      ? data.drafted + " reminder" + (data.drafted === 1 ? "" : "s") + " drafted. They are waiting in Approvals for your OK."
      : "Nobody is due a reminder right now.";
    loadFollowups();
  });
});

// Load now, then again every 20 seconds.
function loadFollowups() { getData("/dashboard/api/followups", drawFollowups); }
loadFollowups();
setInterval(loadFollowups, FOLLOWUPS_REFRESH_MS);
