"""CRM tool: look up leads for follow-up. Read only.

What it does: finds leads that have gone quiet ("stale"), possible
duplicates (two leads with the same phone or email), and says whether a
lead may receive marketing messages at all.

Why read only: the CRM and Follow-up agent may look, but changing, merging
or deleting a lead happens in app/adapters/crm.py, after the approval gate.

Example: L-0003 (Tariq) was last contacted on 2 October. With
stale_after_days = 14, by December he is stale and gets a gentle
"are you still looking?" draft, which a human must approve before it goes.
"""
# dataclass = a simple box of named values.
from dataclasses import dataclass
# date = a day; datetime = day and time; timedelta = a length of time.
from datetime import date, datetime, timedelta

# func gives SQL functions; select builds database questions.
from sqlalchemy import func, select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The settings (e.g. after how many days a lead counts as stale).
from app.config import Settings
# Lead = a customer record.
from app.models import Lead

# The fields the CRM agent may change with a plain update, and what each may
# hold. Anything else (name, phone, assigned agent...) is refused by the gate
# (rule 4, crm_fields_allowed). do_not_contact may only ever be switched ON:
# switching it off would re-subscribe someone who said STOP.
# EDIT HERE to allow the CRM agent to change another field.
UPDATABLE_FIELDS = {
    # The sales stage, one of these words.
    "stage": {"new", "contacted", "viewing", "negotiating", "won", "lost"},
    # How promising the lead is.
    "tier": {"hot", "warm", "cold"},
    # Whether the lead has gone quiet.
    "stale": {True, False},
    # "Stop messaging me": can only be set to True.
    "do_not_contact": {True},
    "notes": str,           # free text, up to 1,000 characters
    "next_follow_up": "date",  # ISO date, e.g. "2026-12-10"
}
# The longest notes allowed.
NOTES_MAX = 1000

# Words that mean "stop messaging me", in English and Roman Urdu.
# EDIT HERE to add more opt-out words.
OPT_OUT_WORDS = ("stop", "unsubscribe", "opt out", "opt-out", "do not contact", "don't contact",
                 "band karo", "mat bhejo")


# Is the lead still "live"?
def is_active(lead: Lead) -> bool:
    """A lead that has not been deleted or merged into another one."""
    # Not deleted AND not merged.
    return lead.deleted_at is None and lead.merged_into is None


# May we send this lead marketing?
def may_market_to(lead: Lead) -> bool:
    """True if a marketing (outreach) message may go to this lead."""
    # Active, has not said stop, and we have a phone or email for them.
    return is_active(lead) and not lead.do_not_contact and bool(lead.phone or lead.email)


# Did the customer ask us to stop?
def wants_opt_out(message: str) -> bool:
    """True if the customer's message asks us to stop messaging them."""
    # Compare in small letters so "STOP" and "Stop" both count.
    text = message.lower()
    # True if any opt-out word appears anywhere in the message.
    return any(w in text for w in OPT_OUT_WORDS)


# Which leads have gone quiet?
def stale_leads(session: Session, settings: Settings, now: datetime) -> list[Lead]:
    """Active leads, not won or lost, with no contact for stale_after_days.
    Oldest first, so the longest-waiting customer is followed up first."""
    # The cut-off: anything last touched before this is stale.
    cutoff = now - timedelta(days=settings.stale_after_days)
    # When we last contacted them; if never, when they first arrived.
    last = func.coalesce(Lead.last_contact_at, Lead.created_at)
    # Ask the database.
    return list(session.execute(
        select(Lead).where(
            # Not deleted, not merged.
            Lead.deleted_at.is_(None), Lead.merged_into.is_(None),
            # Still an open deal.
            Lead.stage.not_in(["won", "lost"]),
            # Quiet since before the cut-off.
            last < cutoff,
        # Quietest first.
        ).order_by(last, Lead.id)
    ).scalars())


# One pair of leads that look like the same person.
@dataclass(frozen=True)
class DuplicatePair:
    keep: str       # the older lead, which stays
    duplicate: str  # the newer lead, which would be merged into it
    match: str      # what they share, e.g. "phone +92 312 0000206"


# Helper: keep only the digits of a phone number.
def _digits(phone: str | None) -> str:
    """'+92 312 0000206' -> '923120000206', so spacing does not hide a match."""
    # Go letter by letter and keep only digits ("phone or ''" handles a missing phone).
    return "".join(ch for ch in phone or "" if ch.isdigit())


# Find leads that share a phone or email.
def find_duplicates(session: Session) -> list[DuplicatePair]:
    """Pairs of active leads that share a phone number or an email address."""
    # All active leads, oldest first (the oldest is the one we keep).
    leads = [l for l in session.execute(select(Lead).order_by(Lead.created_at, Lead.id)).scalars()
             if is_active(l)]
    # The pairs we find.
    pairs: list[DuplicatePair] = []
    seen: dict[str, str] = {}  # phone digits or email -> first lead ID with it
    # Look at each lead in turn.
    for lead in leads:
        # This lead's "keys": its phone digits and its email (small letters).
        keys = []
        if d := _digits(lead.phone):
            keys.append(("phone", d, lead.phone))
        if lead.email:
            keys.append(("email", lead.email.lower(), lead.email))
        # Has an earlier lead already used one of these keys?
        for kind, key, shown in keys:
            first = seen.get(f"{kind}:{key}")
            if first and first != lead.id:
                # Yes: record a pair (earlier = keep, this one = duplicate) and stop checking.
                pairs.append(DuplicatePair(first, lead.id, f"{kind} {shown}"))
                break
        # Remember this lead's keys (only if no earlier lead already has them).
        for kind, key, _ in keys:
            seen.setdefault(f"{kind}:{key}", lead.id)
    # Return all pairs found.
    return pairs


# Check a plain CRM update is acceptable.
def check_update_fields(fields: object) -> str | None:
    """Why a plain CRM update is not acceptable, or None if it is fine.

    Used twice: by the approval gate's rule 4 before anything is decided,
    and by the CRM adapter again just before the change is written."""
    # Must be a non-empty set of field -> value.
    if not isinstance(fields, dict) or not fields:
        return "fields must be a non-empty object"
    # Check each field.
    for key, value in fields.items():
        # What is allowed for this field?
        allowed = UPDATABLE_FIELDS.get(key)
        # Not in the allowed list at all: refuse.
        if allowed is None:
            return f"field {key!r} may not be changed by a CRM update"
        # Free-text field: must be text and not too long.
        if allowed is str:
            if not isinstance(value, str) or len(value) > NOTES_MAX:
                return f"{key} must be text of at most {NOTES_MAX} characters"
        # Date field: must be a valid date like 2026-12-10.
        elif allowed == "date":
            try:
                date.fromisoformat(value)
            except (TypeError, ValueError):
                return f"{key} must be an ISO date such as 2026-12-10"
        # Fixed-choice field: must be one of the allowed values.
        elif isinstance(allowed, set):
            # bool is checked by identity so that 1 does not pass for True.
            if isinstance(value, bool) != all(isinstance(a, bool) for a in allowed) or value not in allowed:
                # Special message for trying to switch "stop messaging me" off.
                if key == "do_not_contact":
                    return "do_not_contact can only be switched on, never off"
                return f"{key} must be one of {sorted(map(str, allowed))}"
    # Everything is fine.
    return None
