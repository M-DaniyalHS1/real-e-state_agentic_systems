"""Follow-up tool: which customers stopped replying, and is a reminder due? Read only.

What it does: for every open lead that we have already sent a message to,
it compares two times:

    the last message WE sent them        (outbound_messages table)
    the last message THEY sent us        (chat_messages table, or their first enquiry)

If we spoke last and they have been quiet for followup_after_minutes
(2 days by default), a friendly reminder is "due". The CRM and Follow-up
agent then drafts it, and it waits in Approvals for a person's OK.

Example: on Monday 10:00 we answered Kamran's question about DHA Phase 6.
Kamran never wrote back. On Wednesday 10:00 his reminder is due. Once it
is sent, he gets no second reminder unless he writes again (no nagging).

Why read only: this file only looks. Sending happens in
app/adapters/messaging.py, after the approval gate.

Each customer gets one of these states (shown on the dashboard's Follow-ups page):

    "waiting"   quiet, but not long enough yet (we show when the reminder is due)
    "due"       quiet long enough: a reminder should be drafted now
    "drafted"   a reminder is written and waits in Approvals
    "sent"      the reminder went out; now it is the customer's turn
"""
# dataclass = a simple box of named values.
from dataclasses import dataclass
# datetime = a date and time; timedelta = a length of time (e.g. 2 days).
from datetime import datetime, timedelta

# func gives SQL helpers like max(); select builds database questions.
from sqlalchemy import func, select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# English / Roman Urdu detection.
from app import language
# The settings (how long to wait before a reminder).
from app.config import Settings
# The tables we read.
from app.models import Appointment, Approval, ChatMessage, Lead, OutboundMessage
# "Is this lead still active?" (not deleted, not merged).
from app.tools.crm import is_active

# The action name of a follow-up message (as saved in outbound_messages and approvals).
FOLLOWUP = "send_followup"


@dataclass
class QuietCustomer:
    """One customer who has not replied to our last message."""

    lead: Lead                 # the customer's record
    state: str                 # "waiting", "due", "drafted" or "sent" (see the file note)
    last_ours: datetime        # when we last sent them something
    last_theirs: datetime      # when they last wrote to us
    due_at: datetime           # when a reminder is (or was) due
    channel: str | None        # how a reminder would reach them ("web_chat", "whatsapp", "sms", "email")
    language: str              # the language they write in: "english" or "roman_urdu"


def channel_for(lead: Lead) -> str | None:
    """How a reminder can reach this customer, or None if we have no way to reach them."""
    # They chat with us on the website: the reminder appears in their chat window.
    if lead.channel == "web_chat":
        return "web_chat"
    # They came on WhatsApp and we have the number: WhatsApp.
    if lead.channel == "whatsapp" and lead.phone:
        return "whatsapp"
    # Any other phone number: a text message (SMS).
    if lead.phone:
        return "sms"
    # Only an email address: email.
    if lead.email:
        return "email"
    # No way to reach them.
    return None


def language_of(session: Session, lead: Lead) -> str:
    """The language this customer writes in: from their latest chat message, else their first enquiry."""
    # Their newest chat message (website chat or WhatsApp), if any.
    latest = session.execute(select(ChatMessage.language).where(ChatMessage.lead_id == lead.id)
                             .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc()).limit(1)).scalar()
    # Use it if it is one of the languages we know.
    if latest in language.LANGUAGES:
        return latest
    # Otherwise read the language of their first enquiry.
    return language.detect(lead.message)


def last_customer_message(session: Session, lead: Lead) -> datetime:
    """When the customer last wrote to us: their newest chat message, or their first enquiry."""
    # The newest chat message from this customer (None if they never used the chat).
    newest = session.execute(select(func.max(ChatMessage.created_at))
                             .where(ChatMessage.lead_id == lead.id)).scalar()
    # The later of the two times.
    return max(newest, lead.created_at) if newest else lead.created_at


def _pending_followup_leads(session: Session, now: datetime) -> set[str]:
    """The leads that already have a reminder waiting in Approvals (so we never draft a second one)."""
    # Every follow-up approval still waiting for a person.
    rows = session.execute(select(Approval.params).where(
        Approval.action_type == FOLLOWUP, Approval.status.in_(["pending", "approved"]),
        Approval.expires_at > now)).scalars()
    # Keep just the lead ids.
    return {str(p.get("lead_id")) for p in rows if isinstance(p, dict)}


def _has_viewing_booked(session: Session, lead_id: str, now: datetime) -> bool:
    """True if the customer has a viewing coming up (then they are not "quiet", they are coming)."""
    return session.execute(select(func.count()).select_from(Appointment).where(
        Appointment.lead_id == lead_id, Appointment.status == "booked", Appointment.start >= now)).scalar_one() > 0


def quiet_customers(session: Session, settings: Settings, now: datetime) -> list[QuietCustomer]:
    """Every open customer who has not answered our last message, longest-quiet first."""
    # How long to wait before a reminder (2 days by default).
    wait = timedelta(minutes=settings.followup_after_minutes)
    # Leads that already have a reminder waiting for approval.
    drafted = _pending_followup_leads(session, now)
    # For every lead we ever messaged: the time of our latest message.
    latest_sent = dict(session.execute(
        select(OutboundMessage.lead_id, func.max(OutboundMessage.sent_at))
        .where(OutboundMessage.lead_id.is_not(None)).group_by(OutboundMessage.lead_id)).all())
    out: list[QuietCustomer] = []
    for lead_id, last_ours in latest_sent.items():
        # Look up the customer.
        lead = session.get(Lead, lead_id)
        # Skip deleted or merged records, closed deals, and people who said STOP.
        if lead is None or not is_active(lead) or lead.stage in ("won", "lost") or lead.do_not_contact:
            continue
        # When they last wrote to us.
        last_theirs = last_customer_message(session, lead)
        # They wrote after our last message: the ball is in OUR court, not theirs.
        if last_theirs >= last_ours:
            continue
        # A viewing is booked: they are coming, no reminder needed.
        if _has_viewing_booked(session, lead.id, now):
            continue
        # What our latest message was (a reply, or already a reminder?).
        last_kind = session.execute(select(OutboundMessage.action_type).where(
            OutboundMessage.lead_id == lead.id, OutboundMessage.sent_at == last_ours)
            .order_by(OutboundMessage.id.desc()).limit(1)).scalar()
        # Pick the state (see the file note at the top).
        if last_kind == FOLLOWUP:
            state = "sent"          # reminder already sent: wait for them, do not nag
        elif lead.id in drafted:
            state = "drafted"       # reminder written, waiting in Approvals
        elif now - last_ours >= wait:
            state = "due"           # quiet long enough: draft a reminder now
        else:
            state = "waiting"       # quiet, but not long enough yet
        out.append(QuietCustomer(lead=lead, state=state, last_ours=last_ours, last_theirs=last_theirs,
                                 due_at=last_ours + wait, channel=channel_for(lead),
                                 language=language_of(session, lead)))
    # Longest-quiet first, so the customer who has waited longest is handled first.
    out.sort(key=lambda q: (q.last_ours, q.lead.id))
    return out


def due(session: Session, settings: Settings, now: datetime) -> list[QuietCustomer]:
    """Only the customers whose reminder should be drafted now (and who we can reach)."""
    return [q for q in quiet_customers(session, settings, now) if q.state == "due" and q.channel]
