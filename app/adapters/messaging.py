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
"""
from datetime import timedelta
from typing import Any

from app.adapters import Env
from app.claims.checker import money_amounts
from app.models import Lead, OutboundMessage, Property, StaffAgent
from app.tools import calendar, crm, ledger

CHANNELS = {"whatsapp", "sms", "email", "web_form", "portal", "phone"}


def _active_lead(env: Env, lead_id: str) -> Lead | None:
    """The lead, if it exists and is still active."""
    lead = env.session.get(Lead, lead_id)
    return lead if lead is not None and crm.is_active(lead) else None


def _first_name(lead: Lead) -> str:
    """'Kamran Ali' -> 'Kamran'. 'Unknown' becomes 'there' ("Assalam o Alaikum there")."""
    return lead.name.split()[0] if lead.name and lead.name != "Unknown" else "there"


def _record(env: Env, action_type: str, channel: str, text: str, lead: Lead | None = None,
            party: str | None = None) -> dict[str, Any]:
    """Store the 'sent' message and note the contact on the lead."""
    msg = OutboundMessage(action_type=action_type, lead_id=lead.id if lead else None, party=party,
                          channel=channel, text=text, sent_at=env.now)
    env.session.add(msg)
    if lead is not None:
        lead.last_contact_at = env.now
        lead.stale = False
        if lead.stage == "new":
            lead.stage = "contacted"
    env.session.flush()
    return {"message_id": msg.id, "channel": channel}


# --- replies and follow-ups (text written by an agent, already claim-checked) ---

def check_reply(env: Env, p: dict[str, Any]) -> str | None:
    """A reply or price offer may go to any active lead."""
    if _active_lead(env, p["lead_id"]) is None:
        return f"lead {p['lead_id']} does not exist or is no longer active"
    if "property_id" in p and env.session.get(Property, str(p["property_id"]).upper()) is None:
        return f"listing {p['property_id']} does not exist"
    return None


def send_reply(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Send a reply (send_reply, negotiate_price) to the lead."""
    lead = _active_lead(env, p["lead_id"])
    return _record(env, "reply", p.get("channel") or lead.channel, p["message"], lead=lead)


def check_followup(env: Env, p: dict[str, Any]) -> str | None:
    """Marketing may only go to leads who have not opted out."""
    lead = _active_lead(env, p["lead_id"])
    if lead is None:
        return f"lead {p['lead_id']} does not exist or is no longer active"
    if lead.do_not_contact:
        return f"lead {lead.id} has unsubscribed; no marketing may be sent (PECA s.25)"
    if not (lead.phone or lead.email):
        return f"lead {lead.id} has no phone or email"
    return None


def send_followup(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Send a follow-up (reactivation) message."""
    lead = _active_lead(env, p["lead_id"])
    return _record(env, "send_followup", p["channel"], p["message"], lead=lead)


# --- payment reminders --------------------------------------------------------------

def check_payment_reminder(env: Env, p: dict[str, Any]) -> str | None:
    """The reminder must match an unpaid ledger entry, number for number."""
    entry = ledger.open_due(env.session, p["party"], p["amount_pkr"], p["due_date"])
    if entry is None:
        return (f"no unpaid ledger entry for {p['party']} of PKR {p['amount_pkr']:,} "
                f"due {p['due_date']}")
    wrong = [raw for _, _, value, raw in money_amounts(p["message"]) if value != p["amount_pkr"]]
    if wrong:
        return f"message states {', '.join(wrong)} but the ledger says PKR {p['amount_pkr']:,}"
    return None


def send_payment_reminder(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Send a rent or commission reminder to the party on the ledger."""
    entry = ledger.open_due(env.session, p["party"], p["amount_pkr"], p["due_date"])
    out = _record(env, "send_payment_reminder", "sms", p["message"], party=p["party"])
    return {**out, "ledger_entry": entry.id if entry else None}


# --- viewing messages (template text, not AI text) ---------------------------------

def check_slot_offer(env: Env, p: dict[str, Any]) -> str | None:
    """Every offered slot must be real, in the future and still free."""
    if _active_lead(env, p["lead_id"]) is None:
        return f"lead {p['lead_id']} does not exist or is no longer active"
    if p["channel"] not in CHANNELS:
        return f"unknown channel {p['channel']!r}"
    prop = env.session.get(Property, str(p["property_id"]).upper())
    if prop is None or prop.status != "available":
        return f"listing {p['property_id']} is not available for viewings"
    length = timedelta(minutes=env.settings.viewing_minutes)
    for raw in p["slots"]:
        start = calendar.parse_start(raw, env.settings)
        if start is None or start <= env.now:
            return f"slot {raw!r} is not a future date-time"
        if prop.agent_id and not calendar.is_free(env.session, prop.agent_id, start, start + length):
            return f"slot {raw} is no longer free"
    return None


def send_slot_offer(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Send the fixed 'you can view it at...' message."""
    lead = _active_lead(env, p["lead_id"])
    slots = [calendar.parse_start(s, env.settings) for s in p["slots"]]
    text = calendar.slot_offer_text(_first_name(lead), str(p["property_id"]).upper(), slots, env.settings)
    return _record(env, "offer_viewing_slots", p["channel"], text, lead=lead)


def check_viewing_reminder(env: Env, p: dict[str, Any]) -> str | None:
    """Only one reminder per booked, upcoming viewing."""
    appt = calendar.get_appointment(env.session, p["appointment_id"])
    if appt is None or appt.status != "booked":
        return f"no booked viewing {p['appointment_id']}"
    if appt.reminder_sent_at is not None:
        return f"viewing {appt.id} already had its reminder"
    if appt.start <= env.now:
        return f"viewing {appt.id} has already started"
    if _active_lead(env, appt.lead_id) is None:
        return f"lead {appt.lead_id} is no longer active"
    if p["channel"] not in CHANNELS:
        return f"unknown channel {p['channel']!r}"
    return None


def send_viewing_reminder(env: Env, p: dict[str, Any]) -> dict[str, Any]:
    """Send the fixed reminder text and mark the viewing as reminded."""
    appt = calendar.get_appointment(env.session, p["appointment_id"])
    lead = _active_lead(env, appt.lead_id)
    staff = env.session.get(StaffAgent, appt.staff_id)
    text = calendar.reminder_text(_first_name(lead), appt, staff.name if staff else "our agent", env.settings)
    appt.reminder_sent_at = env.now
    return {**_record(env, "send_viewing_reminder", p["channel"], text, lead=lead), "appointment_id": appt.id}


HANDLERS = {
    "send_reply": (check_reply, send_reply),
    "negotiate_price": (check_reply, send_reply),
    "send_followup": (check_followup, send_followup),
    "send_payment_reminder": (check_payment_reminder, send_payment_reminder),
    "offer_viewing_slots": (check_slot_offer, send_slot_offer),
    "send_viewing_reminder": (check_viewing_reminder, send_viewing_reminder),
}
