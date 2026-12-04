"""Messaging adapter: "sends" WhatsApp, SMS and email messages in the sandbox.

What it does: every message becomes a row in outbound_messages. Nothing is
really sent. The lead's "last contacted" time is updated, so the CRM agent
knows they are not stale any more.

Checks before any message goes (any failure stops it):
  * the lead exists and is still active (not deleted or merged)
  * marketing messages (send_followup) never go to someone who said STOP,
    and must still contain an unsubscribe line (PECA 2016, section 25)
  * payment reminders must match an unpaid ledger entry exactly: same
    party, same amount, same due date, and every PKR amount written in the
    message must be that amount. A reminder that says "PKR 1,50,000" when
    the ledger says PKR 150,000 is fine (same number); one that says
    PKR 175,000 is stopped.
  * viewing slot offers and reminders are written from templates in
    app/tools/calendar.py, so their wording is never the AI's.
  * email: when real email is switched on (GAT_EMAIL_PROVIDER=gmail in
    .env), an email message must have a safe address to go to and the
    Gmail settings must be complete. See email_sender.py.

  * WhatsApp: when real WhatsApp is switched on (GAT_WHATSAPP_ENABLED=true,
    normally only after the company has connected its own Meta account), a
    WhatsApp message needs a number that wrote to us in the last 24 hours,
    and the WhatsApp settings must be complete. See whatsapp_sender.py.

Real email: with GAT_EMAIL_PROVIDER=gmail, a message whose channel is
"email" is saved as before AND really sent through Gmail, as the very last
step. If Gmail refuses, the whole action is undone and refused. With the
default (sandbox), nothing leaves the computer.

Real WhatsApp: the same idea. With GAT_WHATSAPP_ENABLED=true, a message
whose channel is "whatsapp" is saved as before AND really sent through
Meta's WhatsApp Cloud API, as the very last step. If Meta refuses, the
whole action is undone and refused. With the default (off), nothing is sent.
"""
# timedelta = a length of time.
from datetime import timedelta
# Any = any type.
from typing import Any

# Env = the adapter's toolbox; AdapterError = "the outside world said no".
from app.adapters import AdapterError, Env, email_sender, whatsapp_sender
# Finds every money amount written in a text ("PKR 150,000", "1.5 lakh"...).
from app.claims.checker import money_amounts
# The tables used here.
from app.models import Lead, OutboundMessage, Property, StaffAgent
# Read-only tools for viewings, leads and money.
from app.tools import calendar, crm, ledger, listings

# The ways we can contact someone. "web_chat" = the chat window on our website (/chat):
# a reply sent there is saved like any other and shows up in the customer's chat.
CHANNELS = {"whatsapp", "sms", "email", "web_form", "portal", "phone", "web_chat"}


# Helper: the lead, only if still active.
def _active_lead(env: Env, lead_id: str) -> Lead | None:
    """The lead, if it exists and is still active."""
    lead = env.session.get(Lead, lead_id)
    return lead if lead is not None and crm.is_active(lead) else None


# Helper: the customer's first name for greetings.
def _first_name(lead: Lead) -> str:
    """'Kamran Ali' -> 'Kamran'. 'Unknown' becomes 'there' ("Assalam o Alaikum there")."""
    return lead.name.split()[0] if lead.name and lead.name != "Unknown" else "there"


# Helper: "send" a message (save it) and update the lead.
def _record(env: Env, action_type: str, channel: str, text: str, lead: Lead | None = None,
            party: str | None = None) -> dict[str, Any]:
    """Store the 'sent' message and note the contact on the lead."""
    # Build the message row.
    msg = OutboundMessage(action_type=action_type, lead_id=lead.id if lead else None, party=party,
                          channel=channel, text=text, sent_at=env.now)
    # Queue it to be saved.
    env.session.add(msg)
    # If it went to a lead...
    if lead is not None:
        # ...note when we last contacted them...
        lead.last_contact_at = env.now
        # ...they are not quiet any more...
        lead.stale = False
        # ...and a brand-new lead moves to "contacted".
        if lead.stage == "new":
            lead.stage = "contacted"
    # Save.
    env.session.flush()
    # The receipt: the message id and channel.
    result = {"message_id": msg.id, "channel": channel}
    # Real email switched on and this message goes by email? Really send it now,
    # as the LAST step, so nothing after it can fail and leave a half-done action.
    if channel == "email" and email_sender.enabled(env.settings):
        try:
            # Send it through Gmail and add the receipt (where it went, subject).
            result.update(email_sender.send(env.settings, lead.email if lead else None, action_type, text))
        except email_sender.EmailError as exc:
            # Gmail said no: refuse the action (the executor then undoes the saved row).
            raise AdapterError(str(exc)) from None
    # Real WhatsApp switched on and this message goes by WhatsApp? Really send it now,
    # also as the LAST step (the same reason as email above).
    if channel == "whatsapp" and whatsapp_sender.enabled(env.settings):
        # Check once more just before sending (time may have passed while a manager decided).
        if problem := whatsapp_sender.check(env.settings, env.session, lead.phone if lead else None, env.now):
            raise AdapterError(problem)
        try:
            # Send it through Meta and add the receipt (which number, Meta's message id).
            result.update(whatsapp_sender.send(env.settings, lead.phone if lead else None, text))
        except whatsapp_sender.WhatsAppError as exc:
            # Meta said no: refuse the action (the executor then undoes the saved row).
            raise AdapterError(str(exc)) from None
    # Report what happened.
    return result


# Helper: is there a problem with sending by email (or WhatsApp) right now?
def _email_problem(env: Env, channel: str, lead: Lead) -> str | None:
    """With real email or real WhatsApp on, check the message can really go (asked before anyone approves)."""
    # Real WhatsApp on and this goes by WhatsApp: settings complete? wrote to us in the last 24 hours?
    if channel == "whatsapp" and whatsapp_sender.enabled(env.settings):
        return whatsapp_sender.check(env.settings, env.session, lead.phone, env.now)
    # Only matters for email, and only when real email is on.
    if channel != "email" or not email_sender.enabled(env.settings):
        return None
    # Ask the email sender: settings complete? safe address?
    return email_sender.check(env.settings, lead.email)


# --- replies and follow-ups (text written by an agent, already claim-checked) ---

# Can a reply go out?
def check_reply(env: Env, p: dict[str, Any]) -> str | None:
    """A reply or price offer may go to any active lead."""
    lead = _active_lead(env, p["lead_id"])
    # The lead must be active.
    if lead is None:
        return f"lead {p['lead_id']} does not exist or is no longer active"
    # If a listing is mentioned (price offers), it must exist.
    if "property_id" in p and env.session.get(Property, str(p["property_id"]).upper()) is None:
        return f"listing {p['property_id']} does not exist"
    # Website chat listing cards: each must match the listing exactly as it is now
    # (still available, same price and details), so a card can never show an old price.
    for shown in p.get("listings") or []:
        facts = listings.get_listing(env.session, str(shown.get("ref")))
        if facts is None or not facts.available or listings.card(facts) != shown:
            return f"listing card {shown.get('ref')} no longer matches the listing"
    # By real email: there must be somewhere safe to send it.
    return _email_problem(env, p.get("channel") or lead.channel, lead)


# Send the reply.
def send_reply(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Send a reply (send_reply, negotiate_price) to the lead."""
    lead = _active_lead(env, p["lead_id"])
    # Use the channel given, or the lead's usual one.
    return _record(env, "reply", p.get("channel") or lead.channel, p["message"], lead=lead)


# Can a marketing follow-up go out?
def check_followup(env: Env, p: dict[str, Any]) -> str | None:
    """Marketing may only go to leads who have not opted out."""
    lead = _active_lead(env, p["lead_id"])
    # Must be active.
    if lead is None:
        return f"lead {p['lead_id']} does not exist or is no longer active"
    # Must not have said STOP (the law requires this).
    if lead.do_not_contact:
        return f"lead {lead.id} has unsubscribed; no marketing may be sent (PECA s.25)"
    # Must have a phone or email to send to. (A website-chat reminder needs neither:
    # it appears in the customer's own chat window the next time they open it.)
    if p["channel"] != "web_chat" and not (lead.phone or lead.email):
        return f"lead {lead.id} has no phone or email"
    # By real email: there must be somewhere safe to send it.
    return _email_problem(env, p["channel"], lead)


# Send the follow-up.
def send_followup(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Send a follow-up (reactivation) message."""
    lead = _active_lead(env, p["lead_id"])
    return _record(env, "send_followup", p["channel"], p["message"], lead=lead)


# --- payment reminders --------------------------------------------------------------

# Does the reminder match the money book exactly?
def check_payment_reminder(env: Env, p: dict[str, Any]) -> str | None:
    """The reminder must match an unpaid ledger entry, number for number."""
    # Find the exact unpaid bill (same person, amount and due date).
    entry = ledger.open_due(env.session, p["party"], p["amount_pkr"], p["due_date"])
    # No such bill: refuse.
    if entry is None:
        return (f"no unpaid ledger entry for {p['party']} of PKR {p['amount_pkr']:,} "
                f"due {p['due_date']}")
    # Find any amount written in the message that differs from the bill.
    wrong = [raw for _, _, value, raw in money_amounts(p["message"]) if value != p["amount_pkr"]]
    # Any wrong amount: refuse.
    if wrong:
        return f"message states {', '.join(wrong)} but the ledger says PKR {p['amount_pkr']:,}"
    return None


# Send the reminder (by SMS).
def send_payment_reminder(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Send a rent or commission reminder to the party on the ledger."""
    # The matching bill (to report its id).
    entry = ledger.open_due(env.session, p["party"], p["amount_pkr"], p["due_date"])
    # Save the message.
    out = _record(env, "send_payment_reminder", "sms", p["message"], party=p["party"])
    # Report the message plus which bill it was about.
    return {**out, "ledger_entry": entry.id if entry else None}


# --- viewing messages (template text, not AI text) ---------------------------------

# Can these viewing times be offered?
def check_slot_offer(env: Env, p: dict[str, Any]) -> str | None:
    """Every offered slot must be real, in the future and still free."""
    lead = _active_lead(env, p["lead_id"])
    # The lead must be active.
    if lead is None:
        return f"lead {p['lead_id']} does not exist or is no longer active"
    # By real email: there must be somewhere safe to send it.
    if problem := _email_problem(env, p["channel"], lead):
        return problem
    # The channel must be one we know.
    if p["channel"] not in CHANNELS:
        return f"unknown channel {p['channel']!r}"
    # The listing must exist and be available.
    prop = env.session.get(Property, str(p["property_id"]).upper())
    if prop is None or prop.status != "available":
        return f"listing {p['property_id']} is not available for viewings"
    # How long a viewing lasts.
    length = timedelta(minutes=env.settings.viewing_minutes)
    # Check every offered time.
    for raw in p["slots"]:
        start = calendar.parse_start(raw, env.settings)
        # Must be a real time in the future.
        if start is None or start <= env.now:
            return f"slot {raw!r} is not a future date-time"
        # The listing's agent must still be free then.
        if prop.agent_id and not calendar.is_free(env.session, prop.agent_id, start, start + length):
            return f"slot {raw} is no longer free"
    return None


# Send the offer, using the fixed template.
def send_slot_offer(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Send the fixed 'you can view it at...' message."""
    lead = _active_lead(env, p["lead_id"])
    # Turn each slot text into a time.
    slots = [calendar.parse_start(s, env.settings) for s in p["slots"]]
    # Build the message from the template (no AI words).
    text = calendar.slot_offer_text(_first_name(lead), str(p["property_id"]).upper(), slots, env.settings)
    return _record(env, "offer_viewing_slots", p["channel"], text, lead=lead)


# Can a viewing reminder go out?
def check_viewing_reminder(env: Env, p: dict[str, Any]) -> str | None:
    """Only one reminder per booked, upcoming viewing."""
    appt = calendar.get_appointment(env.session, p["appointment_id"])
    # The viewing must exist and be booked.
    if appt is None or appt.status != "booked":
        return f"no booked viewing {p['appointment_id']}"
    # Only one reminder per viewing.
    if appt.reminder_sent_at is not None:
        return f"viewing {appt.id} already had its reminder"
    # Too late to remind.
    if appt.start <= env.now:
        return f"viewing {appt.id} has already started"
    lead = _active_lead(env, appt.lead_id)
    # The lead must be active.
    if lead is None:
        return f"lead {appt.lead_id} is no longer active"
    # Known channel.
    if p["channel"] not in CHANNELS:
        return f"unknown channel {p['channel']!r}"
    # By real email: there must be somewhere safe to send it.
    return _email_problem(env, p["channel"], lead)


# Send the reminder, using the fixed template.
def send_viewing_reminder(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Send the fixed reminder text and mark the viewing as reminded."""
    appt = calendar.get_appointment(env.session, p["appointment_id"])
    lead = _active_lead(env, appt.lead_id)
    # The staff member showing it (for "with Usman").
    staff = env.session.get(StaffAgent, appt.staff_id)
    # Build the message from the template.
    text = calendar.reminder_text(_first_name(lead), appt, staff.name if staff else "our agent", env.settings)
    # Note that the reminder was sent, so it is not sent twice.
    appt.reminder_sent_at = env.now
    # Save the message and report it with the viewing id.
    return {**_record(env, "send_viewing_reminder", p["channel"], text, lead=lead), "appointment_id": appt.id}


# Action name -> (check function, do-it function).
HANDLERS = {
    "send_reply": (check_reply, send_reply),
    # A price offer is sent exactly like a reply.
    "negotiate_price": (check_reply, send_reply),
    "send_followup": (check_followup, send_followup),
    "send_payment_reminder": (check_payment_reminder, send_payment_reminder),
    "offer_viewing_slots": (check_slot_offer, send_slot_offer),
    "send_viewing_reminder": (check_viewing_reminder, send_viewing_reminder),
}
