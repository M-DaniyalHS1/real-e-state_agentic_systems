/*
  The behaviour of the customer chat page.

  What it does:
    1. When the page opens, it asks the server for this customer's chat so far
       (GET /chat/api/messages) and draws it.
    2. When the customer presses Send, it shows their message straight away
       with "agents are working…" under it, and sends it (POST /chat/api/messages).
       The server runs the AI team and answers with the whole chat.
    3. While a reply is still waiting for a manager's approval, it asks again
       every 3 seconds. Once the manager approves, the reply appears with a
       green "approved" line.

  Safety: every text (the customer's and the assistant's) is put on the page
  with textContent, which always shows text as text, never as HTML, so a
  message can never add buttons, links or scripts to the page.
*/
(function () {
  // The parts of the page we use.
  var list = document.getElementById("messages");
  var welcome = document.getElementById("welcome");
  var form = document.getElementById("composer");
  var input = document.getElementById("text");
  var sendBtn = document.getElementById("send");
  var nameInput = document.getElementById("name");
  var errorBox = document.getElementById("error");
  // The timer that checks for approved replies (so we never run two at once).
  var timer = null;
  // True while a message is being sent (stops double sends).
  var busy = false;

  // ---- light / dark switch (same saved choice as the dashboard) ----
  document.getElementById("theme-toggle").addEventListener("click", function () {
    // Flip the current theme.
    var next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    // Remember it (private browsing can block this, so we try carefully).
    try { localStorage.setItem("gat-theme", next); } catch (e) {}
  });

  // ---- small helpers ----

  // Make a page element with a class and plain text inside.
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    // textContent = always plain text (safe).
    if (text != null) node.textContent = text;
    return node;
  }

  // "2026-12-03T17:42:00Z" -> "10:42 PM" in the customer's own time.
  function clock(iso) {
    var d = new Date(iso);
    return isNaN(d) ? "" : d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }

  // A rough guess at the language while the server is still working, so the
  // "agents are working" line matches what the customer typed. (The server
  // decides properly with app/language.py; this only picks the waiting text.)
  var URDU_HINTS = /\b(mein|hai|hain|chahiye|kya|kitna|kitne|ghar|makan|kiraya|aap|mujhe|koi|nahi|abhi|wala|wali|batayen|qeemat)\b/i;
  function workingText(text) {
    return URDU_HINTS.test(text) ? "Agents aap ke message par kaam kar rahe hain…"
                                 : "Our AI agents are working on your message…";
  }

  // The three bouncing dots.
  function dots() {
    var d = el("span", "dots");
    d.setAttribute("aria-hidden", "true");
    d.appendChild(el("i")); d.appendChild(el("i")); d.appendChild(el("i"));
    return d;
  }

  // Show or hide the red error line.
  function showError(text) {
    errorBox.textContent = text || "";
    errorBox.hidden = !text;
  }

  // Scroll to the newest message.
  function toBottom() { list.scrollTop = list.scrollHeight; }

  // ---- drawing the chat ----

  // One customer message bubble (on the right).
  function customerBubble(text, at) {
    var b = el("p", "bubble mine", text);
    if (at) b.appendChild(el("span", "meta", clock(at)));
    return b;
  }

  // One listing card: every detail on its own line, e.g.
  //   1 kanal house, DHA Phase 5 Lahore
  //   DHA Phase 5 Lahore, Lahore
  //   PKR 9.5 crore · For sale
  //   5 bedrooms
  //   20 marla
  //   basement, servant quarters, park facing
  //   Ref P-012
  // The details come from the database (not from the AI), and were approved with the reply.
  function listingCard(c) {
    var card = el("div", "card");
    card.appendChild(el("strong", "card-title", c.title));
    card.appendChild(el("span", "card-place", c.place));
    card.appendChild(el("span", "card-price", c.price + " · " + c.deal));
    (c.details || []).forEach(function (d) { card.appendChild(el("span", "card-line", d)); });
    if (c.features && c.features.length) card.appendChild(el("span", "card-line muted", c.features.join(", ")));
    // The reference, small: the customer can type it to ask about this listing or book a viewing.
    card.appendChild(el("span", "card-ref", "Ref " + c.ref));
    return card;
  }

  // The assistant's side: an approved reply bubble, or a small status line.
  function assistantItem(item) {
    // An approved reply: the text, any listing cards, then "✓ Approved by sales manager · 10:42".
    if (item.state === "sent") {
      var b = el("div", "bubble them");
      b.appendChild(el("p", "reply-text", item.text));
      if (item.listings && item.listings.length) {
        var cards = el("div", "cards");
        item.listings.forEach(function (c) { cards.appendChild(listingCard(c)); });
        b.appendChild(cards);
      }
      // Offered viewing times: one button per time; tapping it sends its number ("1", "2"...).
      if (item.choices && item.choices.length) {
        var row = el("div", "chips");
        item.choices.forEach(function (n) {
          var btn = el("button", "chip", n);
          btn.type = "button";
          btn.addEventListener("click", function () { send(n); });
          row.appendChild(btn);
        });
        b.appendChild(row);
      }
      // A booked viewing gets a green edge, so it stands out.
      if (item.kind === "booked") b.className += " booked";
      var meta = el("span", "meta");
      meta.appendChild(el("span", "approved", "✓ " + item.approved));
      if (item.at) meta.appendChild(document.createTextNode(" · " + clock(item.at)));
      b.appendChild(meta);
      return b;
    }
    // Otherwise a status line: working / waiting for approval / our team will reply.
    var s = el("p", "status " + item.state);
    // Bouncing dots while something is still happening.
    if (item.state === "working" || item.state === "waiting") s.appendChild(dots());
    s.appendChild(el("span", null, item.text));
    return s;
  }

  // Redraw the whole chat from the server's list.
  function draw(data) {
    var items = (data && data.messages) || [];
    // Remove everything except the welcome block...
    Array.prototype.slice.call(list.children).forEach(function (child) {
      if (child !== welcome) list.removeChild(child);
    });
    // ...show the welcome only before the first message...
    welcome.hidden = items.length > 0;
    // ...then add each message in order.
    items.forEach(function (item) {
      list.appendChild(item.from === "customer" ? customerBubble(item.text, item.at) : assistantItem(item));
    });
    toBottom();
    // Something still waiting? Check again in 3 seconds. Otherwise stop checking.
    clearTimeout(timer);
    if (data && data.pending) timer = setTimeout(refresh, 3000);
  }

  // ---- talking to the server ----

  // Ask for the chat so far.
  function refresh() {
    fetch("/chat/api/messages", { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
      .then(function (data) { showError(""); draw(data); })
      .catch(function () {
        // Server stopped? Say so, and try again a bit later.
        showError("Can't reach the server right now. Trying again…");
        clearTimeout(timer);
        timer = setTimeout(refresh, 6000);
      });
  }

  // Send one message.
  function send(text) {
    text = (text || "").trim();
    if (!text || busy) return;
    busy = true;
    sendBtn.disabled = true;
    showError("");
    // Show it straight away, with "agents are working…" under it.
    welcome.hidden = true;
    list.appendChild(customerBubble(text, new Date().toISOString()));
    list.appendChild(assistantItem({ state: "working", text: workingText(text) }));
    toBottom();
    input.value = "";
    // Send it as JSON (with the name, if the customer typed one).
    fetch("/chat/api/messages", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: text, name: nameInput.value.trim() || null })
    })
      .then(function (r) {
        // Refused (too long, too many messages): show the server's reason.
        if (!r.ok) return r.json().then(function (e) {
          throw new Error(typeof e.detail === "string" ? e.detail : "Your message could not be sent.");
        });
        return r.json();
      })
      .then(draw)
      .catch(function (err) {
        showError(err.message || "Your message could not be sent. Please try again.");
        refresh();
      })
      .then(function () { busy = false; sendBtn.disabled = false; input.focus(); });
  }

  // ---- buttons and keys ----

  // Send button (or Enter in the box).
  form.addEventListener("submit", function (e) { e.preventDefault(); send(input.value); });
  // Enter sends; Shift+Enter makes a new line.
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(input.value); }
  });
  // The box grows with the text (up to a limit set in the CSS).
  input.addEventListener("input", function () {
    input.style.height = "auto";
    input.style.height = input.scrollHeight + "px";
  });
  // Example questions: clicking one sends it.
  Array.prototype.forEach.call(document.querySelectorAll(".chip"), function (chip) {
    chip.addEventListener("click", function () { send(chip.textContent); });
  });
  // "New chat": forget this chat in this browser and start again.
  document.getElementById("new-chat").addEventListener("click", function () {
    fetch("/chat/api/new", { method: "POST", credentials: "same-origin" })
      .then(function () { draw({ messages: [], pending: false }); input.focus(); });
  });

  // Start: draw the chat so far.
  refresh();
})();
