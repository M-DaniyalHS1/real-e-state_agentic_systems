"""How the Approvals page and the sign-in page look, in the dashboard's design.

What it does: app/api/queue.py decides WHAT to show (which actions wait for
this person, who is signed in, the safety codes). This file decides HOW it
looks: one card per waiting action, written in plain English, e.g.

    Reply Writer asks for your OK
    Reply to the customer for Kamran Ali       25 min left
    "Assalam o Alaikum Kamran, P-003 is available at ..."
    [✓ Facts checked]  [! Read a customer's message]
    [ Approve ]  [ Reject ]

Safety: every word that comes from the database (a customer's message, a
name, a reason) goes through esc() before it is put into the page, so it is
shown as plain text and can never add HTML or scripts. The forms keep the
same hidden fields as before: the action's fingerprint (action_hash) and the
anti-forgery code (csrf).
"""
# json turns data into text (for the "technical details" box).
import json
# datetime = a date and time; timedelta = a length of time.
from datetime import datetime, timedelta
# Any = any type.
from typing import Any

# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# Plain-English names for agents, actions and roles, and the time format the browser understands.
from app.dashboard.data import ROLE_LABELS, action_name, agent_name, iso
# The shared frame helpers: safe text, reading templates, filling in values, brand colours.
from app.dashboard.frame import brand_values, fill, safe, template
# The tables we read, and the clock.
from app.models import Approval, Lead, Property, StaffAgent, utcnow

# Short name for the escaping helper (used on every value from the database).
esc = safe

# Each approval status in plain words, and its colour.
STATUS_WORDS: dict[str, tuple[str, str]] = {
    "pending": ("Waiting", "warn"),
    "approved": ("Approved", "ok"),
    "consumed": ("Approved and done", "ok"),
    "rejected": ("Rejected", "bad"),
    "expired": ("Timed out", "info"),
}

# Message channels in plain words.
CHANNELS = {"whatsapp": "WhatsApp", "sms": "SMS", "email": "email", "facebook": "Facebook",
            "instagram": "Instagram", "phone": "phone", "web_chat": "website chat"}

# Why an action was held, in plain words, by the rule that held it (app/approval/rules.py).
# Any other rule shows the rule's own reason.
WHY: dict[str, str] = {
    "needs_human": "This kind of action always needs a person's OK before it goes out.",
    "untrusted_hold": "The AI read a message from outside the office, which could try to trick it, "
                      "so a senior person checks first.",
}
# (Big refunds keep the rule's own words, e.g. "refund above PKR 100,000 needs an admin",
# because the amount comes from the settings.)

# Details that are the words the customer (or the public) will read: shown as a quote.
QUOTE_KEYS = ("message", "text", "commitment", "summary")


# --- small formats ---------------------------------------------------------------------

def pkr(amount: Any) -> str:
    """Rupees the Pakistani way: 45000 -> "PKR 45,000", 14500000 -> "PKR 1.45 crore"."""
    # Not a number: show it as it is.
    if not isinstance(amount, (int, float)):
        return str(amount)
    # 1 crore = 10,000,000 and 1 lakh = 100,000 (two decimals at most, no trailing zeros).
    if abs(amount) >= 10_000_000:
        return f"PKR {amount / 10_000_000:.2f}".rstrip("0").rstrip(".") + " crore"
    if abs(amount) >= 100_000:
        return f"PKR {amount / 100_000:.2f}".rstrip("0").rstrip(".") + " lakh"
    return f"PKR {amount:,.0f}"


def local_time(value: Any) -> str:
    """A time the browser turns into the reader's own clock, e.g. "Wed 2 Dec, 11:00 AM".

    common.js finds every <time data-local> and rewrites its text; until then
    (or without JavaScript) the original text is shown.
    """
    # A database time (UTC): add the "Z" so the browser knows it is UTC.
    text = iso(value) if isinstance(value, datetime) else str(value)
    return f'<time data-local datetime="{esc(text)}">{esc(text)}</time>'


def time_left(a: Approval, now: datetime | None = None) -> tuple[str, str]:
    """Time left to decide, in words, and a colour: ("25 min left", "warn")."""
    # Time left until it expires.
    left = a.expires_at - (now or utcnow())
    if left <= timedelta(0):
        return "Timed out", "bad"
    # Whole minutes left.
    mins = int(left.total_seconds() // 60)
    words = f"{mins // 60} h {mins % 60} min left" if mins >= 60 else f"{mins} min left"
    # Under 15 minutes is urgent (red), otherwise amber.
    return words, "bad" if mins < 15 else "warn"


# --- one card per waiting action ----------------------------------------------------------

def _customer(session: Session, params: dict[str, Any]) -> str | None:
    """Who the action is for, in words: a lead's name, or the person named in a payment."""
    # A known lead? Use their saved name.
    lead_id = params.get("lead_id")
    lead = session.get(Lead, lead_id) if isinstance(lead_id, str) else None
    if lead is not None:
        return lead.name
    # A payment names its "party", e.g. "Tenant P-004".
    if isinstance(params.get("party"), str):
        return params["party"]
    return None


def _facts(session: Session, params: dict[str, Any]) -> list[tuple[str, str]]:
    """The key details of an action as (label, safe HTML) pairs, in plain words."""
    rows: list[tuple[str, str]] = []
    # The property, by its title (e.g. "3-bed flat, Bahria Town").
    prop = session.get(Property, params["property_id"]) if isinstance(params.get("property_id"), str) else None
    if prop is not None:
        rows.append(("Property", esc(prop.title)))
    # How it is sent: WhatsApp, SMS, Facebook...
    for key in ("channel", "platform"):
        if isinstance(params.get(key), str):
            rows.append(("Sent by", esc(CHANNELS.get(params[key], params[key]))))
    # Website chat: the listing cards the customer will see under the reply.
    if isinstance(params.get("listings"), list):
        cards = [f"{c.get('ref')}: {c.get('title')}, {c.get('price')}" for c in params["listings"] if isinstance(c, dict)]
        rows.append(("Listing cards", "<br>".join(esc(c) for c in cards)))
    # Money: an amount or an offer.
    for key, label in (("amount_pkr", "Amount"), ("offer_pkr", "Offer")):
        if key in params:
            rows.append((label, esc(pkr(params[key]))))
    # Dates and times, shown in the reader's own clock.
    if "start" in params:
        rows.append(("Viewing time", local_time(params["start"])))
    if isinstance(params.get("slots"), list):
        rows.append(("Times offered", ", ".join(local_time(s) for s in params["slots"])))
    if "due_date" in params:
        rows.append(("Due date", esc(params["due_date"])))
    # The staff member involved (e.g. who shows the property).
    staff = session.get(StaffAgent, params["staff_id"]) if isinstance(params.get("staff_id"), str) else None
    if staff is not None:
        rows.append(("Staff member", esc(staff.name)))
    # Other short details that matter to a manager.
    for key, label in (("reason", "Reason"), ("reference", "Invoice"), ("duplicate_id", "Duplicate contact"),
                       ("appointment_id", "Viewing")):
        if key in params:
            rows.append((label, esc(params[key])))
    # Contact changes, e.g. {"tier": "hot"} -> "tier: hot".
    if isinstance(params.get("fields"), dict):
        rows.append(("Changes", esc(", ".join(f"{k}: {v}" for k, v in params["fields"].items()))))
    return rows


def _checks(a: Approval, claim: Any) -> str:
    """The small coloured notes: facts checked or not, and whether it read a customer's message."""
    notes = []
    # The Claim Checker compared every price and fact with our data.
    if isinstance(claim, dict) and claim.get("passed"):
        checked = claim.get("checked", 0)
        text = (f"Facts checked: {checked} match your listings" if checked
                else "Facts checked: no prices or property facts in it")
        notes.append(("ok", "✓", text))
    elif claim == "skipped":
        notes.append(("warn", "!", "Facts not checked (the fact checker is switched off)"))
    # The AI read a message from outside, which could try to trick it.
    if a.untrusted:
        notes.append(("warn", "!", "Written after reading a customer's message: read it carefully"))
    return "".join(f'<span class="pill {tone}"><span aria-hidden="true">{mark}</span> {esc(text)}</span>'
                   for tone, mark, text in notes)


def card(session: Session, a: Approval, csrf: str, claim: Any = None) -> str:
    """The HTML card for one held action: what it is, the details, and the Approve / Reject buttons."""
    params = a.params or {}
    # Who it is for, and the first letter for the round badge.
    who = _customer(session, params)
    initial = (who or agent_name(a.agent))[:1].upper()
    # The headline, e.g. "Reply to the customer for Kamran Ali".
    what = action_name(a.action_type)
    headline = what[:1].upper() + what[1:] + (f" for {who}" if who else "")
    # Time left, with an amber or red colour.
    left, tone = time_left(a)
    # The words the customer or the public will read, if any.
    quote = next((params[k] for k in QUOTE_KEYS if isinstance(params.get(k), str)), None)
    quote_html = f'<blockquote class="quote">{esc(quote)}</blockquote>' if quote else ""
    # The key details as a small two-column list.
    facts = _facts(session, params)
    facts_html = ('<dl class="facts">' + "".join(f"<div><dt>{esc(k)}</dt><dd>{v}</dd></div>" for k, v in facts)
                  + "</dl>") if facts else ""
    # The coloured notes (facts checked, customer message).
    checks = _checks(a, claim)
    checks_html = f'<div class="checks">{checks}</div>' if checks else ""
    # The technical details, folded away (the exact data, the IDs and the fingerprint).
    raw = json.dumps(params, indent=2, ensure_ascii=False)
    return f"""<article class="card approval" id="{esc(a.id)}">
  <div class="approval-head">
    <span class="avatar" aria-hidden="true">{esc(initial)}</span>
    <div class="grow">
      <p class="who-label">{esc(agent_name(a.agent))} asks for your OK</p>
      <h3>{esc(headline)}</h3>
    </div>
    <span class="pill {tone}">{esc(left)}</span>
  </div>
  {quote_html}
  {facts_html}
  {checks_html}
  <p class="why"><strong>Why it waits for you:</strong> {esc(WHY.get(a.rule, a.reason))}</p>
  <details>
    <summary>Technical details</summary>
    <pre>{esc(raw)}</pre>
    <p class="muted small">Approval {esc(a.id)} · task {esc(a.task_id)} · rule {esc(a.rule)} ·
      fingerprint {esc(a.action_hash[:16])}… Your decision applies to exactly this action.</p>
  </details>
  <form class="decide" method="post" action="/queue/{esc(a.id)}">
    <input type="hidden" name="action_hash" value="{esc(a.action_hash)}">
    <input type="hidden" name="csrf" value="{esc(csrf)}">
    <label class="note"><span>Note (optional)</span>
      <input name="note" maxlength="500" placeholder="e.g. Checked the price with the owner"></label>
    <div class="buttons">
      <button class="btn primary" name="decision" value="approve">Approve</button>
      <button class="btn danger" name="decision" value="reject">Reject</button>
    </div>
  </form>
</article>"""


def empty_queue(role: str) -> str:
    """What to show when nothing is waiting."""
    return (f'<div class="card empty-card"><span class="mark ok" aria-hidden="true">✓</span>'
            f'<div><h3>All clear</h3><p class="muted">Nothing is waiting for '
            f'{esc(ROLE_LABELS.get(role, role).lower())} right now. New items appear here '
            f'when the AI needs your OK.</p></div></div>')


# --- recent decisions ------------------------------------------------------------------------

def history(session: Session, rows: list[Approval]) -> str:
    """A table of recent decisions: what, the result in colour, who decided, and when."""
    if not rows:
        return '<p class="empty">No decisions yet.</p>'
    lines = []
    for a in rows:
        # The result in words and colour.
        word, tone = STATUS_WORDS.get(a.status, (a.status, "info"))
        # Who decided (by name), or a dash if it timed out.
        staff = session.get(StaffAgent, a.decided_by) if a.decided_by else None
        who = esc(staff.name) if staff else "–"
        # The headline, e.g. "Refund for Buyer P-003".
        target = _customer(session, a.params or {})
        what = action_name(a.action_type)
        headline = what[:1].upper() + what[1:] + (f" for {target}" if target else "")
        lines.append(f'<tr><td><strong>{esc(headline)}</strong><br>'
                     f'<span class="muted small">{esc(agent_name(a.agent))}</span></td>'
                     f'<td><span class="pill {tone}">{esc(word)}</span></td><td>{who}</td>'
                     f'<td class="muted">{local_time(a.decided_at or a.created_at)}</td></tr>')
    return ('<div class="table-box"><table><thead><tr><th>What</th><th>Result</th><th>Decided by</th>'
            '<th>When</th></tr></thead><tbody>' + "".join(lines) + "</tbody></table></div>")


def flash(msg: str | None, err: str | None) -> str:
    """The green or red message at the top after a click."""
    out = ""
    if msg:
        out += f'<p class="notice ok" role="status">{esc(msg)}</p>'
    if err:
        out += f'<p class="alert" role="alert">{esc(err)}</p>'
    return out


def queue_body(cards: str, waiting: int, history_html: str, flash_html: str) -> str:
    """The whole middle of the Approvals page."""
    return f"""{flash_html}
<p class="lead-text">The AI never sends these on its own. Read each one, then press Approve or Reject.
Your choice counts only for the exact words shown.</p>
<section class="stack" aria-labelledby="waiting-title">
  <div class="section-head"><h2 id="waiting-title">Waiting for you</h2>
    <span class="muted small">{waiting} {"item" if waiting == 1 else "items"} · most urgent first</span></div>
  {cards}
</section>
<section class="card" aria-labelledby="history-title">
  <div class="card-head"><h2 id="history-title">Recent decisions</h2></div>
  {history_html}
</section>"""


# --- sign-in page ------------------------------------------------------------------------------

def login_html(settings: Any, staff: list[StaffAgent], after: str, error: str | None) -> str:
    """The sign-in page: the brand, a list of staff members, a password box."""
    # One choice per staff member, e.g. "Faisal Qureshi, Sales manager (Lahore)".
    options = "".join(f'<option value="{esc(s.id)}">{esc(s.name)}, {esc(ROLE_LABELS.get(s.role, s.role))}'
                      f' ({esc(s.city)})</option>' for s in staff)
    # The red message after a wrong password.
    err = f'<p class="alert" role="alert">{esc(error)}</p>' if error else ""
    values = {**brand_values(settings), "OPTIONS": options, "ERROR": err, "NEXT": esc(after)}
    return fill(template("login.html"), values)
