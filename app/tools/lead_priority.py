"""Lead priority: which customers are serious buyers, so staff call them first. Read only.

What it does: gives every open lead a priority score out of 100, made of
four simple parts, each explained in plain words on the dashboard:

    Budget is clear      up to 30   they named a budget (+15), and listings fit it (+15, or +8 city-wide)
    Knows what they want up to 20   type of property, area, buy or rent, how soon (from the enquiry)
    Viewing              up to 30   a viewing is booked (+30), or they asked for one (+20)
    Engagement           up to 20   how many messages they sent (+4 each, up to +12)
                                    and how recently (+8 in the last 2 days, +4 in the last week)

Then:  65 or more = "Call first",  40 to 64 = "Follow up soon",  below 40 = "Low priority".
(The cut-offs are settings: GAT_PRIORITY_CALL_FIRST and GAT_PRIORITY_FOLLOW_UP.)

Example: Ahmed wrote 4 chat messages today, said "budget 3 crore" (two DHA
listings fit) and asked to see P-003. Budget 30 + needs 14 + viewing 20 +
engagement 20 = 84, "Call first".

How this differs from the hot / warm / cold label: that label is given ONCE,
when the first enquiry arrives. This priority is worked out again every time
the page loads, so it rises when a customer books a viewing or keeps
chatting, and falls when they go quiet.

Why plain code and no AI: the same customer always gets the same score, and
every point can be explained to the agency (and in the FYP report).
"""
# datetime = a date and time; timedelta = a length of time.
from datetime import datetime, timedelta
# Any = any type.
from typing import Any

# select builds database questions.
from sqlalchemy import select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The word-list reader and the enquiry score from the Lead Qualification agent (plain code, no AI).
from app.agents.lead_qualification import rule_based_extract, score_lead
# The settings (the cut-offs).
from app.config import Settings
# The tables we read.
from app.models import Appointment, ChatMessage, Lead, StaffAgent, Task
# Listing counts; "is this lead still active?".
from app.tools import listings
from app.tools.crm import is_active

# The three labels, the colour each gets on the page, and what staff should do.
# EDIT HERE to change the wording.
LABELS = {
    "call_first": ("Call first", "warn", "Call today"),
    "follow_up": ("Follow up soon", "ok", "Call or message this week"),
    "low": ("Low priority", "info", "Send new listings now and then"),
}


def _texts(session: Session, lead: Lead) -> list[str]:
    """Everything the customer wrote to us: the first enquiry plus every chat message."""
    # Chat (and WhatsApp) messages, oldest first.
    chat = list(session.execute(select(ChatMessage.text).where(ChatMessage.lead_id == lead.id)
                                .order_by(ChatMessage.created_at, ChatMessage.id)).scalars())
    # The first chat message is usually the enquiry itself, so do not count it twice.
    return chat if chat and chat[0] == lead.message else [lead.message or "", *chat]


def _fields(session: Session, lead: Lead, texts: list[str], known: list[listings.AreaRef]) -> dict[str, Any]:
    """What the customer wants (area, type, budget...), from the qualification plus later messages.

    The Lead Qualification agent read only the FIRST message. Customers often
    give their budget later ("budget 2 crore hai"), so later messages fill gaps.
    """
    # Facts the Lead Qualification agent already found, if it ran.
    saved = dict(((lead.qualification or {}).get("fields")) or {})
    # The same plain-code reader over everything they wrote (newest wording wins for each fact).
    latest: dict[str, Any] = {}
    for text in texts:
        for key, value in rule_based_extract(text, known).items():
            if value:
                latest[key] = value
    # Start from the saved facts, then fill anything missing from the later messages.
    merged = {**latest, **{k: v for k, v in saved.items() if v}}
    # A budget given later replaces an older, missing one.
    if latest.get("budget_max_pkr") and not saved.get("budget_max_pkr"):
        merged["budget_max_pkr"] = latest["budget_max_pkr"]
    return merged


def _inventory(session: Session, f: dict[str, Any]) -> dict[str, int]:
    """How many available listings fit: in their area, in their area within budget, in their city within budget."""
    # The same filters the Lead Qualification agent uses.
    filters = {"listing_type": f.get("listing_type"), "property_type": f.get("property_type")}
    budget, area, city = f.get("budget_max_pkr"), f.get("area"), f.get("city")
    return {
        "in_area": listings.count_matching(session, area=area, **filters) if area else 0,
        "in_area_within_budget": (listings.count_matching(session, area=area, max_price=budget, **filters)
                                  if area and budget else 0),
        "in_city_within_budget": (listings.count_matching(session, city=city, max_price=budget, **filters)
                                  if city and budget else 0),
    }


def _money(pkr: int) -> str:
    """Rupees the Pakistani way: 30,000,000 -> "PKR 3 crore", 6,000,000 -> "PKR 60 lakh"."""
    # 1 crore = 10,000,000; 1 lakh = 100,000.
    if pkr >= 10_000_000:
        return f"PKR {pkr / 10_000_000:g} crore"
    if pkr >= 100_000:
        return f"PKR {pkr / 100_000:g} lakh"
    return f"PKR {pkr:,}"


def _wants(f: dict[str, Any]) -> str:
    """What they are looking for in a few words, e.g. "House to buy · DHA Phase 6"."""
    # "House", "Apartment"... or "Property".
    kind = (f.get("property_type") or "property").capitalize()
    # " to buy" / " to rent".
    goal = {"sale": " to buy", "rent": " to rent"}.get(f.get("listing_type") or "", "")
    # The area, else the city.
    where = f.get("area") or f.get("city")
    return f"{kind}{goal}" + (f" · {where}" if where else "")


def score(session: Session, settings: Settings, lead: Lead, now: datetime, *,
          known: list[listings.AreaRef], viewing_asked: set[str]) -> dict[str, Any]:
    """The priority of ONE lead: the total, the four parts, and the reasons in plain words."""
    # Everything they wrote, and what they want.
    texts = _texts(session, lead)
    f = _fields(session, lead, texts, known)
    # The enquiry score (intent / budget / area), using the same rules as Lead Qualification.
    fit = score_lead(f, has_contact=bool(lead.phone or lead.email), inventory=_inventory(session, f))
    reasons: list[str] = []

    # 1. Budget is clear (up to 30): straight from the enquiry score's budget part.
    budget = fit["budget"]
    if f.get("budget_max_pkr"):
        reasons.append(f"Budget up to {_money(int(f['budget_max_pkr']))}")
        if budget >= 30:
            reasons.append("Our listings fit the budget")
        elif budget > 15:
            reasons.append("Listings in the city fit the budget")
    else:
        reasons.append("No budget given yet")

    # 2. Knows what they want (up to 20): intent and area parts (out of 70) scaled down to 20.
    needs = round((fit["intent"] + fit["area"]) * 20 / 70)

    # 3. Viewing (up to 30): booked beats asked.
    booked = session.execute(select(Appointment).where(
        Appointment.lead_id == lead.id, Appointment.status.in_(["booked", "done"]))
        .order_by(Appointment.start.desc()).limit(1)).scalar()
    if booked is not None:
        viewing = 30
        reasons.append("Viewing booked" if booked.status == "booked" else "Has visited a property")
    elif lead.id in viewing_asked:
        viewing = 20
        reasons.append("Asked for a viewing")
    else:
        viewing = 0

    # 4. Engagement (up to 20): how many messages, and how recently.
    count = len([t for t in texts if t.strip()]) or 1
    last = max([lead.created_at, *session.execute(select(ChatMessage.created_at)
                                                  .where(ChatMessage.lead_id == lead.id)).scalars()])
    quiet = now - last
    engagement = min(12, 4 * count) + (8 if quiet <= timedelta(days=2) else 4 if quiet <= timedelta(days=7) else 0)
    reasons.append(f"{count} message{'s' if count != 1 else ''} from them")

    # The total, and its label.
    total = min(100, budget + needs + viewing + engagement)
    key = ("call_first" if total >= settings.priority_call_first
           else "follow_up" if total >= settings.priority_follow_up else "low")
    label, tone, next_step = LABELS[key]
    # Who looks after this customer.
    staff = session.get(StaffAgent, lead.assigned_agent_id) if lead.assigned_agent_id else None
    return {
        "id": lead.id, "name": lead.name, "phone": lead.phone, "channel": lead.channel,
        "stage": lead.stage, "tier": lead.tier, "wants": _wants(f),
        "score": total, "label": label, "tone": tone, "level": key, "next_step": next_step,
        "parts": {"budget": budget, "needs": needs, "viewing": viewing, "engagement": engagement},
        "reasons": reasons, "messages": count,
        "last_active_at": last.isoformat() + "Z",
        "agent": staff.name if staff else None,
        "do_not_contact": lead.do_not_contact,
    }


def ranked(session: Session, settings: Settings, now: datetime) -> list[dict[str, Any]]:
    """Every open lead with its priority, highest first (ties: most recently active first)."""
    # Every area the agency covers (read once, used for every lead).
    known = listings.known_areas(session)
    # Leads who asked for a viewing at some point (a "viewing" task mentions their lead id).
    viewing_asked = {str((t or {}).get("lead_id")) for t in session.execute(
        select(Task.payload).where(Task.type == "viewing")).scalars() if isinstance(t, dict)}
    # Open leads only: not deleted or merged, deal not won or lost yet.
    leads = [l for l in session.execute(select(Lead).order_by(Lead.id)).scalars()
             if is_active(l) and l.stage not in ("won", "lost")]
    rows = [score(session, settings, l, now, known=known, viewing_asked=viewing_asked) for l in leads]
    # Highest score first; for equal scores, the most recently active first.
    # (Sort by "most recent" first, then by score: Python keeps the first order among equal scores.)
    rows.sort(key=lambda r: r["last_active_at"], reverse=True)
    rows.sort(key=lambda r: -r["score"])
    return rows
