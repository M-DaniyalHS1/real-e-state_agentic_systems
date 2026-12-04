/*
  Helpers shared by the dashboard, Approvals and sign-in pages:
    * the light / dark switch;
    * server times shown in the reader's own clock;
    * el(): builds page elements SAFELY (text is always plain text, never HTML,
      so a customer's message can never inject code into the page);
    * getData(): asks the server for JSON, and shows a friendly error if it fails;
    * number and time formats (PKR in lakh / crore, "2 min ago"...).
*/

// ---- Light / dark switch ----------------------------------------------------
(function () {
  // The button in the top bar.
  var button = document.getElementById("theme-toggle");
  if (!button) return;
  button.addEventListener("click", function () {
    // Flip the current theme.
    var next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    // Apply it (the CSS changes every colour at once).
    document.documentElement.setAttribute("data-theme", next);
    // Remember it for next time (may fail in private browsing; that is fine).
    try { localStorage.setItem("gat-theme", next); } catch (e) {}
  });
})();

// ---- Times written by the server, shown in the reader's own clock ----------------
// The server writes <time data-local datetime="2026-12-02T06:00:00Z">; here it becomes "Wed 2 Dec, 11:00 AM".
(function () {
  document.querySelectorAll("time[data-local]").forEach(function (node) {
    // Read the time; if it cannot be read, leave the text as it is.
    var when = new Date(node.getAttribute("datetime"));
    if (isNaN(when.getTime())) return;
    // Day and clock, in the reader's language and time zone.
    node.textContent = when.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" }) +
      ", " + when.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  });
})();

// ---- Building elements safely ------------------------------------------------
// el("span", {class: "pill ok"}, "Done") makes <span class="pill ok">Done</span>.
// Children can be text (added as plain text) or other elements.
function el(tag, attrs, children) {
  // Make the element.
  var node = document.createElement(tag);
  // Copy each attribute (class, href, aria-label...).
  Object.keys(attrs || {}).forEach(function (name) {
    var value = attrs[name];
    // Skip empty ones.
    if (value === null || value === undefined || value === false) return;
    node.setAttribute(name, value === true ? "" : String(value));
  });
  // Add the children: text becomes a text node (safe), elements are added as they are.
  [].concat(children === undefined ? [] : children).forEach(function (child) {
    if (child === null || child === undefined) return;
    node.appendChild(typeof child === "object" ? child : document.createTextNode(String(child)));
  });
  return node;
}

// Replace everything inside a box with new elements.
function fill(box, children) {
  box.replaceChildren.apply(box, [].concat(children));
}

// Put plain text into the element with this id.
function setText(id, text) {
  var node = document.getElementById(id);
  if (node) node.textContent = text;
}

// ---- Asking the server for data ----------------------------------------------
// Calls `url`, then gives the JSON to `onData`. Shows an error box if it fails.
function getData(url, onData) {
  var box = document.getElementById("error");
  // "same-origin" sends the sign-in cookie with the request.
  return fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
    .then(function (response) {
      // Signed out (e.g. the session ran out): go to the sign-in page.
      if (response.status === 401) { window.location.href = "/queue/login?next=" + window.location.pathname; return null; }
      // Any other problem: report it below.
      if (!response.ok) throw new Error("The server answered " + response.status + ".");
      return response.json();
    })
    .then(function (data) {
      if (data === null) return;
      // It worked: hide any old error, then draw the data.
      box.hidden = true;
      onData(data);
    })
    .catch(function (error) {
      // Show a short, friendly message (the page tries again on its next refresh).
      box.textContent = "Could not load the latest data. Is the app still running? (" + error.message + ")";
      box.hidden = false;
    });
}

// ---- Buttons that change something ----------------------------------------------
// The secret code the server put in the page (sent with every button click).
function csrfCode() {
  var node = document.getElementById("csrf");
  return node ? node.getAttribute("data-csrf") : "";
}

// Send a button click to the server as JSON, then call `done` with the answer.
function postJson(url, body, done) {
  fetch(url, {
    method: "POST", credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfCode() },
    body: JSON.stringify(body || {})
  }).then(function (r) {
    // Turn the answer into JSON; a failed answer becomes an error message.
    return r.json().catch(function () { return {}; }).then(function (data) {
      if (!r.ok) throw new Error(data.detail || ("The server answered " + r.status + "."));
      return data;
    });
  }).then(function (data) { done(null, data); }, function (error) { done(error); });
}

// ---- Formats -------------------------------------------------------------------
// Whole numbers with commas: 12500 -> "12,500".
function num(n) {
  return n === null || n === undefined ? "–" : Number(n).toLocaleString("en-PK");
}

// Rupees the Pakistani way: 2,450,000 -> "PKR 24.5 lakh", 45,000,000 -> "PKR 4.5 crore".
function pkr(n) {
  if (n === null || n === undefined) return "–";
  var x = Number(n);
  // 1 crore = 10,000,000 and 1 lakh = 100,000.
  if (Math.abs(x) >= 1e7) return "PKR " + trim(x / 1e7) + " crore";
  if (Math.abs(x) >= 1e5) return "PKR " + trim(x / 1e5) + " lakh";
  // Small amounts: show paisa only when below 10 rupees (AI costs can be tiny).
  return "PKR " + (Math.abs(x) < 10 && x !== 0 ? x.toFixed(2) : Math.round(x).toLocaleString("en-PK"));
}

// One decimal place, without a useless ".0": 24.0 -> "24", 24.5 -> "24.5".
function trim(x) {
  return (Math.round(x * 10) / 10).toString();
}

// A time from the server ("2026-12-02T12:38:09Z") as local time, e.g. "5:38 PM".
function clock(iso) {
  return iso ? new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "";
}

// A date as "Wed 3 Dec".
function day(iso) {
  return iso ? new Date(iso).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" }) : "";
}

// How long ago: "just now", "4 min ago", "2 h ago", "3 days ago".
function ago(iso) {
  if (!iso) return "";
  var seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 45) return "just now";
  if (seconds < 3600) return Math.round(seconds / 60) + " min ago";
  if (seconds < 86400) return Math.round(seconds / 3600) + " h ago";
  // One day, or several ("1 day ago", "3 days ago").
  var days = Math.round(seconds / 86400);
  return days + (days === 1 ? " day ago" : " days ago");
}

// The "Updated 5:38 PM" line under the page title.
function stamp() {
  setText("updated", "Updated " + clock(new Date().toISOString()));
}

// A coloured status pill, e.g. pill("Done", "ok").
function pill(text, tone) {
  return el("span", { class: "pill " + (tone || "info") }, text);
}

// The orange number next to "Approvals" in the menu.
function setPendingBadge(count) {
  var badge = document.getElementById("nav-pending");
  if (!badge) return;
  badge.textContent = count;
  badge.hidden = !count;
}
