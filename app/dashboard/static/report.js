/*
  The Monthly report page: reads /dashboard/api/report?month=YYYY-MM and
  draws the month's numbers. Choosing another month in the list loads that
  month. "Print or save as PDF" opens the browser's print window (the side
  menu and buttons are left out of the print).
*/

// The month on screen ("2026-11"), or "" for this month.
var reportMonth = "";

// One headline tile: a symbol, a label, a big number and a note.
function sumTile(t) {
  return el("div", { class: "tile" }, [
    el("div", { class: "tile-top" }, [el("span", { class: "mark " + t.tone, "aria-hidden": "true" }, t.mark),
                                      el("span", { class: "tile-label" }, t.label)]),
    el("span", { class: "tile-value" }, t.value),
    el("span", { class: "tile-note" }, t.note)
  ]);
}

// One "label: value" pair for the fact lists.
function fact(label, value) {
  return [el("dt", {}, label), el("dd", {}, value)];
}

// Hours in words: 0.4 -> "24 min", 12.5 -> "12.5 h".
function hours(h) {
  return h < 1 ? Math.round(h * 60) + " min" : trim(h) + " h";
}

// Draw the week-by-week columns (two per week: leads and viewings).
function drawWeeks(weeks) {
  // The tallest column sets the scale (at least 1, so empty months still draw).
  var top = Math.max(1, Math.max.apply(null, weeks.map(function (w) { return Math.max(w.leads, w.viewings); })));
  fill(document.getElementById("weeks"), weeks.map(function (w) {
    function column(count, kind) {
      var bar = el("span", { class: "col " + kind, title: count + " " + kind });
      // Height as a share of the tallest column (a sliver when it is not zero).
      bar.style.height = (count ? Math.max(4, Math.round(count * 100 / top)) : 0) + "%";
      return el("span", { class: "col-wrap" }, [el("span", { class: "col-num" }, String(count)), bar]);
    }
    return el("div", { class: "week" }, [
      el("div", { class: "week-cols" }, [column(w.leads, "leads"), column(w.viewings, "views")]),
      el("span", { class: "muted small" }, w.label)
    ]);
  }));
}

// Draw the page from the server's data.
function drawReport(d) {
  // The month list (only filled once; keeps the person's choice).
  var pick = document.getElementById("month");
  if (!pick.options.length) {
    d.months.forEach(function (m) { pick.appendChild(el("option", { value: m.value }, m.label)); });
  }
  pick.value = d.month;
  // The title line: "November 2026" or "December 2026 (so far)".
  setText("updated", d.label + (d.so_far ? " (so far)" : "") + " · updated " + clock(new Date().toISOString()));

  var t = d.time, c = d.cost;
  // --- The five headline tiles ---
  fill(document.getElementById("sum-tiles"), [
    { mark: "＋", tone: "info", label: "Leads received", value: num(d.leads.received),
      note: num(d.leads.hot) + " ready to buy (hot)" },
    { mark: "⌂", tone: "ok", label: "Viewings booked", value: num(d.viewings.booked),
      note: num(d.viewings.by_ai) + " booked by the AI" },
    { mark: "✓", tone: "ok", label: "Deals closed", value: num(d.deals.won),
      note: d.deals.conversion_pct === null ? "No new leads this month" : d.deals.conversion_pct + "% of new leads (conversion)" },
    { mark: "◷", tone: "warn", label: "Staff time saved", value: hours(t.net_hours),
      note: "Worth about " + pkr(t.value_pkr) + " (estimate)" },
    { mark: "₨", tone: "info", label: "AI cost", value: pkr(c.pkr),
      note: c.per_lead_pkr === null ? "No leads yet" : "About " + pkr(c.per_lead_pkr) + " per lead" }
  ].map(sumTile));

  // --- Week by week ---
  drawWeeks(d.weeks);

  // --- Time saved, explained ---
  var jobs = t.jobs.map(function (j) {
    return el("li", {}, [el("span", { class: "grow" }, [el("strong", {}, j.what),
      el("span", { class: "muted small" }, num(j.count) + " × " + trim(j.minutes_each) + " min a person would need")]),
      el("strong", {}, hours(j.count * j.minutes_each / 60))]);
  });
  // Take off the time staff spent approving.
  if (t.staff_minutes) {
    jobs.push(el("li", {}, [el("span", { class: "grow" }, [el("strong", {}, "Minus staff time"),
      el("span", { class: "muted small" }, "Approving drafts and calling customers back")]),
      el("strong", { class: "warn" }, "− " + hours(t.staff_minutes / 60))]));
  }
  fill(document.getElementById("time-jobs"), jobs.length ? jobs : el("li", {}, el("span", { class: "empty" }, "No AI work this month yet.")));
  setText("time-note", "An estimate. The minutes per job and the cost of one staff hour (" + pkr(t.staff_hour_cost_pkr) +
    ") are settings your admin can change. AI cost for the same work: " + pkr(c.pkr) + ".");

  // --- Sales facts ---
  fill(document.getElementById("sales"), [].concat(
    fact("Hot / warm / cold", num(d.leads.hot) + " / " + num(d.leads.warm) + " / " + num(d.leads.cold)),
    fact("Answered within 1 hour", num(d.leads.answered_within_1h) + " of " + num(d.leads.received)),
    fact("Typical first reply", d.leads.median_first_reply_minutes === null ? "–" : trim(d.leads.median_first_reply_minutes) + " min"),
    fact("Viewings per 100 leads", d.viewings.per_100_leads === null ? "–" : trim(d.viewings.per_100_leads)),
    fact("Deals in negotiation now", num(d.deals.negotiating)),
    fact("Follow-ups sent", num(d.messages.followups_sent)),
    fact("Wrote back after a follow-up", num(d.messages.replied_after_followup))
  ));

  // --- AI facts ---
  fill(document.getElementById("ai"), [].concat(
    fact("Replies sent", num(d.messages.replies_sent)),
    fact("Useful results", num(c.outcomes)),
    fact("Cost per useful result", c.per_outcome_pkr === null ? "–" : pkr(c.per_outcome_pkr)),
    fact("AI model calls", num(c.model_calls)),
    fact("Wrong facts stopped", num(d.safety.wrong_facts_stopped)),
    fact("Approved / rejected by staff", num(d.safety.approved) + " / " + num(d.safety.rejected))
  ));
}

// Load one month (or this month when empty).
function loadReport() {
  getData("/dashboard/api/report" + (reportMonth ? "?month=" + encodeURIComponent(reportMonth) : ""), drawReport);
}

// Choosing another month loads it.
document.getElementById("month").addEventListener("change", function () {
  reportMonth = this.value;
  loadReport();
});
// The print button opens the browser's print window ("Save as PDF" is one of its choices).
document.getElementById("print").addEventListener("click", function () { window.print(); });

loadReport();
