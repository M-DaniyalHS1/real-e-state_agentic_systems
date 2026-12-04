/*
  The Overview page: reads /dashboard/api/overview and fills in the boxes.
  It refreshes every 15 seconds, so the numbers stay current.
*/

// How often to refresh, in milliseconds (15 seconds).
var OVERVIEW_REFRESH_MS = 15000;

// Draw everything from the server's numbers.
function drawOverview(d) {
  // The two parts of the data.
  var b = d.business, ai = d.ai;

  // --- Business tiles ---
  setText("t-leads", num(b.new_leads));
  // "+3 more than last week" (green) or "2 fewer than last week" (grey).
  var change = b.new_leads_change;
  var leadNote = document.getElementById("t-leads-note");
  leadNote.textContent = change > 0 ? change + " more than last week" : change < 0 ? (-change) + " fewer than last week" : "Same as last week";
  leadNote.className = "tile-note" + (change > 0 ? " ok" : "");

  setText("t-viewings", num(b.viewings_booked));
  setText("t-viewings-note", b.upcoming_viewings.length ? b.upcoming_viewings.length + " coming up" : "None coming up");

  setText("t-dues", pkr(b.dues_pkr));
  setText("t-dues-note", b.dues_count ? b.dues_count + " payment(s) not paid yet" : "Nothing due");

  setText("t-pending", num(b.pending_approvals));
  var pendingNote = document.getElementById("t-pending-note");
  pendingNote.textContent = b.pending_approvals ? "Oldest one " + ago(b.oldest_pending_at) : "Nothing waiting";
  pendingNote.className = "tile-note" + (b.pending_approvals ? " warn" : " ok");

  // --- Big button when something waits for a person ---
  var cta = document.getElementById("cta");
  cta.hidden = !b.pending_approvals;
  cta.textContent = "Review " + b.pending_approvals + " waiting " + (b.pending_approvals === 1 ? "item" : "items") + " →";
  setPendingBadge(b.pending_approvals);

  // --- Hot / warm / cold bars ---
  var total = b.hot + b.warm + b.cold + b.not_scored;
  setText("leads-total", num(b.new_leads) + " this week");
  var bars = [
    { label: "Ready to buy (hot)", count: b.hot, hint: "call today", colour: "var(--warn-solid)" },
    { label: "Interested (warm)", count: b.warm, hint: "follow up this week", colour: "var(--accent)" },
    { label: "Just browsing (cold)", count: b.cold, hint: "send new listings", colour: "var(--muted)" }
  ];
  fill(document.getElementById("lead-bars"), bars.map(function (bar) {
    // Width of the bar: its share of all enquiries (at least a sliver if not zero).
    var share = total ? Math.max(bar.count ? 3 : 0, Math.round(bar.count * 100 / total)) : 0;
    var fillBar = el("div", { class: "bar-fill" });
    fillBar.style.width = share + "%";
    fillBar.style.background = bar.colour;
    return el("div", { class: "bar-row" }, [
      el("div", { class: "bar-label" }, [el("strong", {}, bar.label), el("span", { class: "muted" }, bar.count + " · " + bar.hint)]),
      el("div", { class: "bar-track" }, fillBar)
    ]);
  }));

  // --- Next viewings ---
  var viewings = document.getElementById("viewings");
  if (!b.upcoming_viewings.length) {
    fill(viewings, el("li", {}, el("span", { class: "empty" }, "No viewings booked yet.")));
  } else {
    fill(viewings, b.upcoming_viewings.map(function (v) {
      return el("li", {}, [
        el("span", { class: "when" }, [day(v.start), el("b", {}, clock(v.start))]),
        el("span", { class: "grow" }, [el("strong", {}, v.client), el("span", { class: "muted small" }, v.place)]),
        el("span", { class: "muted small" }, v.agent)
      ]);
    }));
  }

  // --- Call these first: score, name, what they want, next step ---
  var callList = document.getElementById("call-first");
  if (!d.call_first.length) {
    fill(callList, el("li", {}, el("span", { class: "empty" }, "No open customers yet.")));
  } else {
    fill(callList, d.call_first.map(function (lead) {
      return el("li", {}, [
        el("span", { class: "score small-score " + lead.tone, "aria-label": "Score " + lead.score + " out of 100" },
           el("b", {}, String(lead.score))),
        el("span", { class: "grow" }, [el("strong", {}, lead.name),
                                       el("span", { class: "muted small" }, lead.wants + " · " + lead.reasons.slice(0, 2).join(" · "))]),
        pill(lead.next_step, lead.tone)
      ]);
    }));
  }

  // --- AI tiles: a symbol, a label, a big number and a note ---
  var aiTiles = [
    { mark: "✓", tone: "ok", label: "Jobs handled by AI", value: num(ai.tasks),
      note: num(ai.replies_sent) + " replies and " + num(ai.follow_ups_sent) + " follow-ups sent" },
    { mark: "!", tone: ai.wrong_facts_stopped ? "warn" : "ok", label: "Wrong facts stopped", value: num(ai.wrong_facts_stopped),
      note: "Caught before reaching a customer" },
    { mark: "→", tone: "info", label: "Sent to you first", value: num(ai.sent_to_people),
      note: num(ai.approved) + " approved, " + num(ai.rejected) + " rejected" + (ai.timed_out ? ", " + num(ai.timed_out) + " timed out" : "") },
    { mark: "₨", tone: "info", label: "AI cost this week", value: pkr(ai.cost_pkr),
      note: ai.cost_per_outcome_pkr === null ? "No finished results yet" : "About " + pkr(ai.cost_per_outcome_pkr) + " per useful result" },
    { mark: ai.audit_ok ? "✓" : "!", tone: ai.audit_ok ? "ok" : "bad", label: "History is safe",
      value: ai.audit_ok ? "Yes" : "Check!", note: ai.audit_ok ? "Every step is recorded and untouched" : "The audit diary was changed. Tell your admin." }
  ];
  fill(document.getElementById("ai-tiles"), aiTiles.map(function (t) {
    return el("div", { class: "tile" }, [
      el("div", { class: "tile-top" }, [el("span", { class: "mark " + t.tone, "aria-hidden": "true" }, t.mark),
                                        el("span", { class: "tile-label" }, t.label)]),
      el("span", { class: "tile-value" }, t.value),
      el("span", { class: "tile-note" }, t.note)
    ]);
  }));

  // --- AI assistants table ---
  fill(document.getElementById("agents"), d.agents.map(function (a) {
    return el("tr", {}, [
      el("td", {}, el("strong", {}, a.name)),
      el("td", { class: "muted" }, a.job),
      el("td", {}, num(a.tasks)),
      el("td", {}, pill(a.status, a.tone === "muted" ? "info" : a.tone))
    ]);
  }));

  // "Updated 5:38 PM".
  stamp();
}

// Load now, then again every 15 seconds.
function loadOverview() { getData("/dashboard/api/overview", drawOverview); }
loadOverview();
setInterval(loadOverview, OVERVIEW_REFRESH_MS);
