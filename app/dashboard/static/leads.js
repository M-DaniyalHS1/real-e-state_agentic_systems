/*
  The "Who to call first" page: reads /dashboard/api/leads and draws one row
  per customer, highest priority first. Refreshes every 30 seconds.

  Each row shows: the score (out of 100), the group ("Call first"...), what
  they want, why they got that score, what to do next, and two buttons:
  "Deal won" and "Lost". Those buttons ask the AI team to update the record
  (a normal, recorded CRM update) and the Monthly report counts the deals.
*/

// How often to refresh, in milliseconds (30 seconds).
var LEADS_REFRESH_MS = 30000;
// The group the person clicked ("call_first", "follow_up", "low"), or null for everyone.
var chosenLevel = null;
// The last data we drew (used when a group is clicked).
var lastLeads = null;
// The four parts of the score: their names and their maximum points.
var PARTS = [
  { key: "budget", label: "Budget clear", max: 30 },
  { key: "viewing", label: "Viewing", max: 30 },
  { key: "needs", label: "Clear needs", max: 20 },
  { key: "engagement", label: "Engagement", max: 20 }
];

// One small bar for one part of the score, e.g. "Budget clear 30/30".
function partBar(part, value) {
  var fillBar = el("div", { class: "bar-fill" });
  fillBar.style.width = Math.round(value * 100 / part.max) + "%";
  fillBar.style.background = "var(--accent)";
  return el("div", { class: "part" }, [
    el("div", { class: "part-label" }, [el("span", {}, part.label), el("span", { class: "muted" }, value + "/" + part.max)]),
    el("div", { class: "bar-track thin" }, fillBar)
  ]);
}

// Show a short message above the list (green for good news, red for a problem).
function leadNotice(text, bad) {
  var box = document.getElementById("lead-notice");
  box.textContent = text;
  box.className = bad ? "alert" : "notice";
  box.hidden = false;
}

// "Deal won" / "Lost" clicked: ask the server, then reload the list.
function markStage(lead, stage, button) {
  button.disabled = true;
  postJson("/dashboard/api/leads/" + encodeURIComponent(lead.id) + "/stage", { stage: stage }, function (error, data) {
    if (error || !data.ok) {
      button.disabled = false;
      leadNotice("Could not update " + lead.name + ". " + (error ? error.message : "The safety rules did not allow it."), true);
      return;
    }
    leadNotice(stage === "won" ? "Congratulations! " + lead.name + " is marked as a deal won. It counts in this month's report."
                               : lead.name + " is marked as lost and leaves this list.");
    loadLeads();
  });
}

// One row: score, name, group, what they want, reasons, next step and buttons.
function leadRow(lead, position) {
  // The round score badge, coloured by group.
  var badge = el("span", { class: "score " + lead.tone, "aria-label": "Score " + lead.score + " out of 100" }, [
    el("b", {}, String(lead.score)), el("small", {}, "/100")
  ]);
  // The reasons as small grey chips.
  var reasons = el("div", { class: "chips-row" }, lead.reasons.map(function (r) { return el("span", { class: "chip-s" }, r); }));
  // The four parts as small bars.
  var parts = el("div", { class: "parts" }, PARTS.map(function (p) { return partBar(p, lead.parts[p.key]); }));
  // Contact details and who looks after them.
  var contact = [lead.channel_label, lead.phone, lead.agent ? "Agent: " + lead.agent : null, "Active " + ago(lead.last_active_at)]
    .filter(Boolean).join(" · ");
  // The two buttons.
  var won = el("button", { type: "button", class: "btn small primary" }, "Deal won");
  var lost = el("button", { type: "button", class: "btn small ghost" }, "Lost");
  won.addEventListener("click", function () { markStage(lead, "won", won); });
  lost.addEventListener("click", function () { markStage(lead, "lost", lost); });
  return el("li", { class: "rank-row" }, [
    el("span", { class: "rank-pos", "aria-hidden": "true" }, String(position)),
    badge,
    el("div", { class: "rank-main" }, [
      el("div", { class: "rank-name" }, [el("strong", {}, lead.name), pill(lead.label, lead.tone),
        lead.do_not_contact ? pill("Asked: no marketing", "bad") : null,
        el("span", { class: "muted small" }, lead.stage_label)]),
      el("span", { class: "muted small" }, lead.wants + " · " + contact),
      reasons, parts
    ]),
    el("div", { class: "rank-side" }, [
      el("span", { class: "next" }, [el("span", { class: "muted small" }, "Next step"), el("strong", {}, lead.next_step)]),
      el("div", { class: "buttons" }, [won, lost])
    ])
  ]);
}

// Draw the page from the server's data.
function drawLeads(d) {
  lastLeads = d;
  // The three group tiles: their counts, and which one is selected.
  ["call_first", "follow_up", "low"].forEach(function (level) { setText("n-" + level, num(d.counts[level])); });
  document.querySelectorAll("#groups .tile-btn").forEach(function (b) {
    b.setAttribute("aria-pressed", String(b.getAttribute("data-level") === chosenLevel));
  });
  document.getElementById("show-all").hidden = !chosenLevel;
  // The list: everyone, or only the chosen group.
  var rows = d.leads.filter(function (l) { return !chosenLevel || l.level === chosenLevel; });
  var list = document.getElementById("rank");
  fill(list, rows.length ? rows.map(function (l, i) { return leadRow(l, i + 1); })
                         : el("li", {}, el("p", { class: "empty" }, "No customers in this group right now.")));
  stamp();
}

// Clicking a group tile shows only that group; clicking it again shows everyone.
document.querySelectorAll("#groups .tile-btn").forEach(function (b) {
  b.addEventListener("click", function () {
    var level = b.getAttribute("data-level");
    chosenLevel = chosenLevel === level ? null : level;
    if (lastLeads) drawLeads(lastLeads);
  });
});
document.getElementById("show-all").addEventListener("click", function () {
  chosenLevel = null;
  if (lastLeads) drawLeads(lastLeads);
});

// Load now, then again every 30 seconds.
function loadLeads() { getData("/dashboard/api/leads", drawLeads); }
loadLeads();
setInterval(loadLeads, LEADS_REFRESH_MS);
