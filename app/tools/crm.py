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
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Lead

# The fields the CRM agent may change with a plain update, and what each may
# hold. Anything else (name, phone, assigned agent...) is refused by the gate
# (rule 4, crm_fields_allowed). do_not_contact may only ever be switched ON:
# switching it off would re-subscribe someone who said STOP.
UPDATABLE_FIELDS = {
    "stage": {"new", "contacted", "viewing", "negotiating", "won", "lost"},
    "tier": {"hot", "warm", "cold"},
    "stale": {True, False},
    "do_not_contact": {True},
    "notes": str,           # free text, up to 1,000 characters
    "next_follow_up": "date",  # ISO date, e.g. "2026-12-10"
}
NOTES_MAX = 1000

# Words that mean "stop messaging me", in English and Roman Urdu.
OPT_OUT_WORDS = ("stop", "unsubscribe", "opt out", "opt-out", "do not contact", "don't contact",
                 "band karo", "mat bhejo")


def is_active(lead: Lead) -> bool:
    """A lead that has not been deleted or merged into another one."""
    return lead.deleted_at is None and lead.merged_into is None


def may_market_to(lead: Lead) -> bool:
    """True if a marketing (outreach) message may go to this lead."""
    return is_active(lead) and not lead.do_not_contact and bool(lead.phone or lead.email)


def wants_opt_out(message: str) -> bool:
    """True if the customer's message asks us to stop messaging them."""
    text = message.lower()
    return any(w in text for w in OPT_OUT_WORDS)


def stale_leads(session: Session, settings: Settings, now: datetime) -> list[Lead]:
    """Active leads, not won or lost, with no contact for stale_after_days.
    Oldest first, so the longest-waiting customer is followed up first."""
    cutoff = now - timedelta(days=settings.stale_after_days)
    last = func.coalesce(Lead.last_contact_at, Lead.created_at)
    return list(session.execute(
        select(Lead).where(
            Lead.deleted_at.is_(None), Lead.merged_into.is_(None),
            Lead.stage.not_in(["won", "lost"]),
            last < cutoff,
        ).order_by(last, Lead.id)
    ).scalars())


@dataclass(frozen=True)
class DuplicatePair:
    keep: str       # the older lead, which stays
    duplicate: str  # the newer lead, which would be merged into it
    match: str      # what they share, e.g. "phone +92 312 0000206"


def _digits(phone: str | None) -> str:
    """'+92 312 0000206' -> '923120000206', so spacing does not hide a match."""
    return "".join(ch for ch in phone or "" if ch.isdigit())


def find_duplicates(session: Session) -> list[DuplicatePair]:
    """Pairs of active leads that share a phone number or an email address."""
    leads = [l for l in session.execute(select(Lead).order_by(Lead.created_at, Lead.id)).scalars()
             if is_active(l)]
    pairs: list[DuplicatePair] = []
    seen: dict[str, str] = {}  # phone digits or email -> first lead ID with it
    for lead in leads:
        keys = []
        if d := _digits(lead.phone):
            keys.append(("phone", d, lead.phone))
        if lead.email:
            keys.append(("email", lead.email.lower(), lead.email))
        for kind, key, shown in keys:
            first = seen.get(f"{kind}:{key}")
            if first and first != lead.id:
                pairs.append(DuplicatePair(first, lead.id, f"{kind} {shown}"))
                break
        for kind, key, _ in keys:
            seen.setdefault(f"{kind}:{key}", lead.id)
    return pairs


def check_update_fields(fields: object) -> str | None:
    """Why a plain CRM update is not acceptable, or None if it is fine.

    Used twice: by the approval gate's rule 4 before anything is decided,
    and by the CRM adapter again just before the change is written."""
    if not isinstance(fields, dict) or not fields:
        return "fields must be a non-empty object"
    for key, value in fields.items():
        allowed = UPDATABLE_FIELDS.get(key)
        if allowed is None:
            return f"field {key!r} may not be changed by a CRM update"
        if allowed is str:
            if not isinstance(value, str) or len(value) > NOTES_MAX:
                return f"{key} must be text of at most {NOTES_MAX} characters"
        elif allowed == "date":
            try:
                date.fromisoformat(value)
            except (TypeError, ValueError):
                return f"{key} must be an ISO date such as 2026-12-10"
        elif isinstance(allowed, set):
            # bool is checked by identity so that 1 does not pass for True.
            if isinstance(value, bool) != all(isinstance(a, bool) for a in allowed) or value not in allowed:
                if key == "do_not_contact":
                    return "do_not_contact can only be switched on, never off"
                return f"{key} must be one of {sorted(map(str, allowed))}"
    return None
