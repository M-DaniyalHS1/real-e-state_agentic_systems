"""Automatic follow-ups: a background timer that drafts reminders for customers who went quiet.

What it does: every few minutes (GAT_FOLLOWUP_CHECK_INTERVAL_SECONDS, 5 by
default) it asks app/tools/followups.py "is anyone due a reminder?". Only if
someone is, it starts one task for the CRM and Follow-up agent
({"job": "no_reply"}), which drafts the reminders. Each reminder then waits
in Approvals for a person's OK, so nothing is sent on its own.

Why only when someone is due: an empty check every 5 minutes would fill the
Live activity page and the reports with useless tasks.

The same draft_now() is used by the dashboard's "Draft follow-ups now"
button, and by the command line:

    python -m app.jobs no-reply-followups

Switch the timer off with GAT_FOLLOWUP_AUTO_ENABLED=false.
"""
# asyncio lets the web app run this timer in the background while serving pages.
import asyncio
# logging writes messages to the server window.
import logging
# datetime = a date and time.
from datetime import datetime
# Any = any type.
from typing import Any

# Engine = the database "engine" that opens connections.
from sqlalchemy import Engine
# Session = one open conversation with the database.
from sqlalchemy.orm import Session

# The settings.
from app.config import Settings
# The current time (naive UTC, like every time in the database).
from app.models import utcnow
# The AI Manager and the normal team of agents.
from app.orchestrator import Orchestrator
from app.orchestrator.orchestrator import default_agents
# "Who is due a reminder?" (read only).
from app.tools import followups

# A logger named after this file.
log = logging.getLogger(__name__)


def draft_now(session: Session, settings: Settings, now: datetime | None = None) -> dict[str, Any]:
    """Draft reminders for everyone who is due one. Returns what happened, in simple numbers.

    Example answer: {"due": 2, "drafted": 2, "task_id": "T-..."}; or
    {"due": 0, "drafted": 0, "task_id": None} when nobody is due (no task is started).
    """
    # "Now" (tests pass a fixed time; normally the real clock).
    now = now or utcnow()
    # Who is due a reminder right now?
    due = followups.due(session, settings, now)
    # Nobody: do nothing (and start no task).
    if not due:
        return {"due": 0, "drafted": 0, "task_id": None}
    # Somebody: one trusted task for the Follow-up Assistant (it starts inside the agency, not from a customer).
    result = Orchestrator(session, default_agents(), settings, now=lambda: now).handle(
        "crm", {"job": "no_reply"}, trusted=True)
    # How many reminders now wait in Approvals.
    drafted = sum(1 for a in result.actions if a.get("action_type") == "send_followup"
                  and a.get("status") == "pending")
    return {"due": len(due), "drafted": drafted, "task_id": result.task_id}


def run_once(engine: Engine, settings: Settings) -> dict[str, Any]:
    """One check, with its own database session."""
    with Session(engine, expire_on_commit=False) as session:
        return draft_now(session, settings)


async def run_forever(engine: Engine, settings: Settings) -> None:
    """Check every few minutes, forever (the web app starts this in the background)."""
    while True:
        try:
            # Do one check in a separate thread so the website does not freeze meanwhile.
            done = await asyncio.to_thread(run_once, engine, settings)
            # If reminders were drafted, note it in the server window.
            if done["drafted"]:
                log.info("drafted %s follow-up reminder(s), waiting in Approvals", done["drafted"])
        except Exception:  # keep the timer alive; the next check tries again
            log.exception("automatic follow-up check failed")
        # Wait before the next check.
        await asyncio.sleep(settings.followup_check_interval_seconds)
