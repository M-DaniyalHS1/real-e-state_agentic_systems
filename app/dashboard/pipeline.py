"""Data for two dashboard pages: Leads ("who to call first") and Follow-ups.

What it does:
  * leads()      -> the Leads page: every open customer, ranked by the
                    priority score from app/tools/lead_priority.py, with the
                    reasons in plain words and how many are in each group.
  * followups()  -> the Follow-ups page: customers who stopped replying
                    (from app/tools/followups.py), when their reminder is
                    due, reminders waiting for approval, and reminders sent
                    (and whether the customer wrote back).

Both only read the database. The two buttons on these pages ("Draft
follow-ups now", "Deal won") go through the normal AI team and approval
gate, in app/api/dashboard.py.
"""
# datetime = a date and time; timedelta = a length of time.
from datetime import datetime, timedelta
# Any = any type.
from typing import Any

# func gives SQL helpers like count(); select builds database questions.
from sqlalchemy import func, select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# English / Roman Urdu names.
from app import language
# The settings.
from app.config import Settings
# The tables we read.
from app.models import ChatMessage, ExecutedAction, Lead, utcnow
# Who stopped replying, and the lead priority score.
from app.tools import followups as quiet
from app.tools import lead_priority

# How many sent reminders the Follow-ups page lists.
RECENT_REMINDERS = 8

# Channels and languages in plain words.
CHANNEL_LABELS = {"web_chat": "Website chat", "whatsapp": "WhatsApp", "sms": "SMS", "email": "Email",
                  "web_form": "Website form", "portal": "Property portal", "phone": "Phone call"}
LANGUAGE_LABELS = {language.ENGLISH: "English", language.ROMAN_URDU: "Roman Urdu"}
# Sales stages in plain words.
STAGE_LABELS = {"new": "New", "contacted": "Contacted", "viewing": "Viewing", "negotiating": "Negotiating",
                "won": "Deal won", "lost": "Lost"}


def iso(t: datetime | None) -> str | None:
    """A database time as text the browser understands (database times are UTC, so add "Z")."""
    return t.isoformat() + "Z" if t else None


def wait_text(minutes: int) -> str:
    """The follow-up wait in words: 2880 -> "2 days", 90 -> "90 minutes", 120 -> "2 hours"."""
    # Whole days.
    if minutes >= 1440 and minutes % 1440 == 0:
        days = minutes // 1440
        return f"{days} day{'s' if days != 1 else ''}"
    # Whole hours.
    if minutes >= 60 and minutes % 60 == 0:
        hours = minutes // 60
        return f"{hours} hour{'s' if hours != 1 else ''}"
    # Anything else in minutes.
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


# --- Leads page -----------------------------------------------------------------

def leads(session: Session, settings: Settings, now: datetime | None = None) -> dict[str, Any]:
    """Every open customer, highest priority first, plus how many are in each group."""
    now = now or utcnow()
    rows = lead_priority.ranked(session, settings, now)
    # Add plain-word labels the page shows.
    for r in rows:
        r["channel_label"] = CHANNEL_LABELS.get(r["channel"], r["channel"])
        r["stage_label"] = STAGE_LABELS.get(r["stage"], r["stage"])
    # How many in each group.
    counts = {key: sum(1 for r in rows if r["level"] == key) for key in lead_priority.LABELS}
    return {"generated_at": iso(now), "leads": rows, "counts": counts,
            "cutoffs": {"call_first": settings.priority_call_first, "follow_up": settings.priority_follow_up}}


# --- Follow-ups page --------------------------------------------------------------

def _sent_reminders(session: Session) -> list[dict[str, Any]]:
    """The latest reminders that really went out, and whether the customer wrote back afterwards."""
    out = []
    for done in session.execute(select(ExecutedAction).where(ExecutedAction.action_type == "send_followup")
                                .order_by(ExecutedAction.executed_at.desc()).limit(RECENT_REMINDERS)).scalars():
        p = done.params or {}
        lead = session.get(Lead, str(p.get("lead_id")))
        # Did they write a chat message after the reminder?
        replied = session.execute(select(func.count()).select_from(ChatMessage).where(
            ChatMessage.lead_id == p.get("lead_id"), ChatMessage.created_at > done.executed_at)).scalar_one() > 0
        out.append({"lead_id": p.get("lead_id"), "name": lead.name if lead else p.get("lead_id"),
                    "channel": CHANNEL_LABELS.get(p.get("channel"), p.get("channel")),
                    "message": str(p.get("message") or "")[:400], "sent_at": iso(done.executed_at),
                    "replied": replied})
    return out


def followups(session: Session, settings: Settings, now: datetime | None = None) -> dict[str, Any]:
    """Everything the Follow-ups page shows."""
    now = now or utcnow()
    people = quiet.quiet_customers(session, settings, now)
    rows = []
    for q in people:
        rows.append({
            "lead_id": q.lead.id, "name": q.lead.name, "state": q.state,
            "channel": CHANNEL_LABELS.get(q.channel, "No way to reach them") if q.channel else "No way to reach them",
            "reachable": bool(q.channel),
            "language": LANGUAGE_LABELS.get(q.language, q.language),
            "last_ours": iso(q.last_ours), "last_theirs": iso(q.last_theirs), "due_at": iso(q.due_at),
        })
    # How many in each state.
    counts = {state: sum(1 for r in rows if r["state"] == state) for state in ("waiting", "due", "drafted", "sent")}
    # Reminders sent in the last 30 days, and how many of those customers wrote back.
    sent = _sent_reminders(session)
    month_ago = now - timedelta(days=30)
    recent = [s for s in sent if s["sent_at"] and s["sent_at"] >= iso(month_ago)]
    return {
        "generated_at": iso(now),
        "settings": {"wait": wait_text(settings.followup_after_minutes),
                     "wait_minutes": settings.followup_after_minutes,
                     "auto": settings.followup_auto_enabled,
                     "check_minutes": max(1, round(settings.followup_check_interval_seconds / 60))},
        "counts": counts, "customers": rows, "sent": sent,
        "replied_recent": sum(1 for s in recent if s["replied"]), "sent_recent": len(recent),
    }
