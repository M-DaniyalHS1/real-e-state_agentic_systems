"""The monthly report: one month of business and AI numbers, for the dashboard's Report page.

What it shows, for one calendar month (e.g. November 2026):

  * Leads received       new enquiries, and how many were "hot"
  * Viewings booked      every viewing put in the calendar, and how many the AI booked
  * Deals closed         leads marked "won" that month, and the conversion rate
                         (deals per 100 new leads)
  * Follow-ups           reminders sent, and how many customers wrote back after one
  * Time saved           an ESTIMATE: what the AI did x minutes a person would need,
                         minus the minutes staff spent approving (settings below)
  * AI cost              from the cost ledger, in rupees, per lead and per useful result
  * Week by week         leads and viewings in each week of the month (for the bar chart)

Why it reuses the weekly KPI code: the weekly report (app/tools/kpi.py)
already counts leads, approvals, outcomes and cost for ANY stretch of time.
Here we simply give it a whole month, so the two reports always agree.

Time saved is an estimate, and the page says so. The minutes per job are
settings (GAT_MINUTES_SAVED_PER_REPLY and friends, in app/config.py), so an
agency can put in its own numbers.

Nothing here changes the database: it only reads.
"""
# date = a day; datetime = a day and time; timedelta = a length of time.
from datetime import date, datetime, timedelta
# Any = any type.
from typing import Any

# func gives SQL helpers like count(); select builds database questions.
from sqlalchemy import func, select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The settings (minutes saved per job, staff hour cost).
from app.config import Settings
# The tables we read.
from app.models import Appointment, ChatMessage, ExecutedAction, Lead, OutboundMessage, utcnow
# The same counting code as the weekly KPI report.
from app.tools.kpi import Period, weekly_kpis

# How many months the month picker offers (this month and the ones before it).
MONTHS_OFFERED = 6
# Month names for the page.
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December"]


def month_start(year: int, month: int) -> datetime:
    """Midnight on the 1st of the month, e.g. (2026, 11) -> 1 Nov 2026 00:00."""
    return datetime(year, month, 1)


def next_month(year: int, month: int) -> tuple[int, int]:
    """The month after, e.g. (2026, 12) -> (2027, 1)."""
    return (year + 1, 1) if month == 12 else (year, month + 1)


def months_offered(now: datetime) -> list[dict[str, str]]:
    """This month and the 5 before it, newest first, for the month picker: {"value": "2026-11", "label": "November 2026"}."""
    out, y, m = [], now.year, now.month
    for _ in range(MONTHS_OFFERED):
        out.append({"value": f"{y}-{m:02d}", "label": f"{MONTH_NAMES[m - 1]} {y}"})
        # One month back.
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out


def parse_month(text: str | None, now: datetime) -> tuple[int, int]:
    """Read "2026-11" into (2026, 11). Anything odd (or empty) means this month."""
    try:
        y, m = (int(x) for x in str(text).split("-"))
        # Only real months, and not in the future.
        if 1 <= m <= 12 and 2000 <= y and (y, m) <= (now.year, now.month):
            return y, m
    except (TypeError, ValueError):
        pass
    return now.year, now.month


def _deals_won(session: Session, period: Period) -> int:
    """Leads marked "won" during the month (each change of stage is a recorded, executed action)."""
    rows = session.execute(select(ExecutedAction.params).where(
        ExecutedAction.action_type == "crm_update",
        ExecutedAction.executed_at >= period.since, ExecutedAction.executed_at < period.until)).scalars()
    # Count the different leads whose stage was set to "won".
    return len({p.get("lead_id") for p in rows
                if isinstance(p, dict) and (p.get("fields") or {}).get("stage") == "won"})


def _replied_after_followup(session: Session, period: Period) -> int:
    """Customers who wrote to us again after a reminder sent this month (the reminder worked)."""
    # Every reminder sent this month: lead -> when the first one went.
    sent: dict[str, datetime] = {}
    for lead_id, at in session.execute(select(OutboundMessage.lead_id, OutboundMessage.sent_at).where(
            OutboundMessage.action_type == "send_followup", OutboundMessage.lead_id.is_not(None),
            OutboundMessage.sent_at >= period.since, OutboundMessage.sent_at < period.until)).all():
        sent[lead_id] = min(at, sent.get(lead_id, at))
    # Did each of them write a chat message after their reminder?
    return sum(1 for lead_id, at in sent.items() if session.execute(
        select(func.count()).select_from(ChatMessage).where(
            ChatMessage.lead_id == lead_id, ChatMessage.created_at > at)).scalar_one() > 0)


def _weeks(session: Session, period: Period) -> list[dict[str, Any]]:
    """Leads and viewings in each week of the month: days 1-7, 8-14, 15-21, 22-28, 29-end."""
    out = []
    start = period.since
    while start < period.until:
        # Each week is 7 days, but the last one stops at the end of the month.
        end = min(start + timedelta(days=7), period.until)
        # New leads that week (not deleted).
        leads = session.execute(select(func.count()).select_from(Lead).where(
            Lead.created_at >= start, Lead.created_at < end, Lead.deleted_at.is_(None))).scalar_one()
        # Viewings put in the calendar that week (not cancelled).
        views = session.execute(select(func.count()).select_from(Appointment).where(
            Appointment.created_at >= start, Appointment.created_at < end,
            Appointment.status != "cancelled")).scalar_one()
        # The label shown under the bars, e.g. "1–7 Nov".
        last_day = (end - timedelta(days=1)).day
        out.append({"label": f"{start.day}–{last_day} {MONTH_NAMES[start.month - 1][:3]}",
                    "leads": leads, "viewings": views})
        start = end
    return out


def time_saved(settings: Settings, k: dict[str, Any]) -> dict[str, Any]:
    """The time-saved estimate: minutes per job x jobs the AI did, minus staff approval time."""
    # What the AI did this month, from the KPI numbers.
    done = k["cost"]["outcomes_by_type"]
    jobs = [
        # (what, how many, minutes each)
        ("Replies written", done.get("send_reply", 0) + done.get("negotiate_price", 0),
         settings.minutes_saved_per_reply),
        ("Enquiries sorted", done.get("lead_qualified", 0), settings.minutes_saved_per_lead_scored),
        ("Viewings booked", done.get("book_viewing", 0) + done.get("offer_viewing_slots", 0),
         settings.minutes_saved_per_viewing_booked),
        ("Follow-ups written", done.get("send_followup", 0), settings.minutes_saved_per_followup),
        ("Reminders sent", done.get("send_viewing_reminder", 0) + done.get("send_payment_reminder", 0),
         settings.minutes_saved_per_reminder),
    ]
    # Minutes the AI saved, before taking off staff time.
    gross = sum(n * minutes for _, n, minutes in jobs)
    # Minutes staff spent approving and calling back (from the KPI report).
    staff = k["human_time"]["total_minutes"]
    # Never show "negative time saved": at worst, nothing was saved.
    net = max(0.0, gross - staff)
    return {
        "jobs": [{"what": what, "count": n, "minutes_each": minutes} for what, n, minutes in jobs if n],
        "gross_minutes": round(gross, 1), "staff_minutes": round(staff, 1), "net_minutes": round(net, 1),
        "net_hours": round(net / 60, 1),
        # What that time is worth to the agency (staff hour cost is a setting).
        "value_pkr": round(net / 60 * settings.staff_hour_cost_pkr),
        "staff_hour_cost_pkr": settings.staff_hour_cost_pkr,
    }


def monthly(session: Session, settings: Settings, month: str | None = None,
            now: datetime | None = None) -> dict[str, Any]:
    """Everything the monthly report page shows, for one month ("2026-11"; empty = this month)."""
    # "Now" (tests pass a fixed time; normally the real clock).
    now = now or utcnow()
    # Which month, and its first and last moment.
    y, m = parse_month(month, now)
    ny, nm = next_month(y, m)
    period = Period(since=month_start(y, m), until=month_start(ny, nm))
    # Every KPI number for the month (the same code as the weekly report).
    k = weekly_kpis(session, settings, period)
    leads, cost = k["leads"], k["cost"]
    # Viewings put in the calendar this month (by the AI or by staff), not cancelled.
    viewings = session.execute(select(func.count()).select_from(Appointment).where(
        Appointment.created_at >= period.since, Appointment.created_at < period.until,
        Appointment.status != "cancelled")).scalar_one()
    # Deals closed, and deals still being negotiated right now.
    deals = _deals_won(session, period)
    negotiating = session.execute(select(func.count()).select_from(Lead).where(
        Lead.stage == "negotiating", Lead.deleted_at.is_(None), Lead.merged_into.is_(None))).scalar_one()
    # Is this the month we are in now? (Then the page says "so far".)
    current = (y, m) == (now.year, now.month)
    return {
        "month": f"{y}-{m:02d}", "label": f"{MONTH_NAMES[m - 1]} {y}", "so_far": current,
        "months": months_offered(now), "generated_at": now.isoformat() + "Z",
        "leads": {"received": leads["new"], "hot": leads["hot"], "warm": leads["warm"], "cold": leads["cold"],
                  "answered_within_1h": leads["answered_within_1h"],
                  "median_first_reply_minutes": leads["median_first_response_minutes"]},
        "viewings": {"booked": viewings, "by_ai": k["viewings"]["booked"],
                     "per_100_leads": round(viewings * 100 / leads["new"], 1) if leads["new"] else None},
        "deals": {"won": deals, "negotiating": negotiating,
                  "conversion_pct": round(deals * 100 / leads["new"], 1) if leads["new"] else None},
        "messages": {"replies_sent": k["messages"]["replies_sent"],
                     "followups_sent": k["messages"]["follow_ups_sent"],
                     "replied_after_followup": _replied_after_followup(session, period)},
        "time": time_saved(settings, k),
        "cost": {"pkr": cost["cost_pkr"], "usd": cost["cost_usd"],
                 "per_lead_pkr": round(cost["cost_pkr"] / leads["new"], 2) if leads["new"] else None,
                 "per_outcome_pkr": cost["cost_per_verified_outcome_pkr"],
                 "outcomes": cost["verified_outcomes"], "model_calls": cost["calls"]},
        "safety": {"wrong_facts_stopped": k["safety"]["blocked_by_claim_check"],
                   "actions_blocked": k["safety"]["actions_blocked"],
                   "approved": k["approvals"]["approved"], "rejected": k["approvals"]["rejected"]},
        "weeks": _weeks(session, period),
    }
