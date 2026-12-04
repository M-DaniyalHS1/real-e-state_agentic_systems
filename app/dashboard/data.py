"""The numbers and the live steps that the dashboard shows.

What it does: reads the database and turns it into simple, ready-to-show
data for the two dashboard pages:

  * overview()  -> the Overview page: new enquiries, viewings, money due,
                   approvals waiting, and how the AI team is doing
                   (questions answered, wrong facts stopped, cost, ...).
  * live()      -> the Live activity page: the last few tasks, each with
                   its steps in order, e.g.
                   "Message received" -> "Handed to Reply Writer" ->
                   "Facts verified" -> "Waiting for Sales manager's OK" -> "Done".

Why: the database speaks in technical words ("claim_check_failed",
"approval_requested"). A real estate manager should read plain English
instead, so every technical word is translated here, in one place.

Nothing here changes the database: it only reads. The pages ask for this
data again every few seconds, which is what makes them "live".
"""
# Counter counts things, e.g. how many leads are hot / warm / cold.
from collections import Counter
# datetime = a date and time; timedelta = a length of time (e.g. 7 days).
from datetime import datetime, timedelta
# Any = "any kind of value" (used in type hints).
from typing import Any

# select builds database questions; func gives SQL helpers like count() and sum().
from sqlalchemy import func, select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The settings (agency name, colours, prices...).
from app.config import Settings
# The tables we read.
from app.models import (Appointment, Approval, AuditEvent, Lead, LedgerEntry, Property, StaffAgent, Task,
                        utcnow)
# The weekly KPI numbers that the KPI Report agent already calculates.
from app.tools.kpi import Period, weekly_kpis
# The lead priority score ("who to call first").
from app.tools import lead_priority

# --- plain-English names --------------------------------------------------------

# Each agent's friendly name and what it does, as a manager would say it.
AGENTS: dict[str, tuple[str, str]] = {
    "lead_qualification": ("Enquiry Assistant", "Reads new enquiries and sorts buyers"),
    "responder": ("Reply Writer", "Answers questions using your listings"),
    "appointment": ("Viewing Scheduler", "Books property visits"),
    "crm_followup": ("Follow-up Assistant", "Reminds quiet leads and cleans the contact list"),
    "content": ("Content Writer", "Writes social media posts"),
    "collections": ("Payment Assistant", "Sends rent reminders and handles refunds"),
    "voice": ("Phone Assistant", "Answers calls and books call-backs"),
    "kpi_report": ("Weekly Report", "Prepares the weekly summary"),
}

# Each kind of task in plain words.
TASK_LABELS: dict[str, str] = {
    "new_enquiry": "New enquiry", "reply": "Customer question", "viewing": "Viewing request",
    "crm": "Follow-up check", "post": "Social media post", "collections": "Payment job",
    "call": "Phone call", "kpi_report": "Weekly report",
}

# Each action the AI can take, in plain words (used in "Done: reply sent").
ACTION_LABELS: dict[str, str] = {
    "send_reply": "reply to the customer", "negotiate_price": "price discussion",
    "book_viewing": "viewing booking", "offer_viewing_slots": "free viewing times",
    "send_viewing_reminder": "viewing reminder", "voice_commitment": "promise made on a call",
    "voice_handover": "hand-over to a person", "crm_update": "contact update",
    "crm_delete": "contact deletion", "crm_merge": "merging two contacts",
    "send_followup": "follow-up message", "publish_post": "social media post",
    "send_payment_reminder": "payment reminder", "issue_refund": "refund",
}

# Staff roles in plain words.
ROLE_LABELS: dict[str, str] = {"admin": "Admin", "sales_manager": "Sales manager",
                               "property_agent": "Property agent", "accountant": "Accountant"}

# How many recent tasks the Live page shows.
LIVE_TASKS = 8
# How many customers the "Call these first" card shows.
TOP_LEADS = 3
# How many rows "Busy right now" shows.
BUSY_ROWS = 5
# How many recent diary lines we read to build them (enough for 8 tasks).
LIVE_EVENTS = 600


def agent_name(code: str | None) -> str:
    """The friendly name of an agent, e.g. "responder" -> "Reply Writer"."""
    # Unknown or missing agent: show the code itself, or "AI team".
    return AGENTS.get(code or "", (code or "AI team", ""))[0]


def action_name(code: str | None) -> str:
    """The friendly name of an action, e.g. "send_reply" -> "reply to the customer"."""
    # Unknown action: turn "some_action" into "some action".
    return ACTION_LABELS.get(code or "", (code or "action").replace("_", " "))


def roles_text(roles: list[str] | None) -> str:
    """A list of roles in words, e.g. ["admin", "sales_manager"] -> "Admin or Sales manager"."""
    # Translate each role, then join them with "or".
    names = [ROLE_LABELS.get(r, r) for r in (roles or [])]
    return " or ".join(names) if names else "a person"


def iso(t: datetime | None) -> str | None:
    """A database time as text the browser understands. Times in the database are UTC, so add "Z"."""
    return t.isoformat() + "Z" if t else None


# --- Overview page --------------------------------------------------------------

def _week(now: datetime, weeks_back: int = 0) -> Period:
    """The 7 days ending now (weeks_back=0), or the 7 days before that (weeks_back=1)."""
    # End of the period: now, or 7 days earlier for "last week".
    until = now - timedelta(days=7 * weeks_back)
    return Period(since=until - timedelta(days=7), until=until)


def _upcoming_viewings(session: Session, now: datetime, limit: int = 5) -> list[dict[str, Any]]:
    """The next few booked viewings: when, who, which property, which staff member."""
    # Booked viewings that have not started yet, soonest first.
    rows = session.execute(select(Appointment).where(Appointment.status == "booked", Appointment.start >= now)
                           .order_by(Appointment.start).limit(limit)).scalars().all()
    out = []
    for v in rows:
        # Look up the customer, the property and the staff member for each viewing.
        lead, prop, staff = (session.get(Lead, v.lead_id), session.get(Property, v.property_id),
                             session.get(StaffAgent, v.staff_id))
        out.append({"start": iso(v.start),
                    "client": lead.name if lead else v.lead_id,
                    "place": prop.title if prop else v.property_id,
                    "agent": staff.name if staff else v.staff_id})
    return out


def _pending_approvals(session: Session, now: datetime) -> list[Approval]:
    """Every approval still waiting for a person (and not yet timed out)."""
    return list(session.execute(select(Approval).where(Approval.status == "pending", Approval.expires_at > now)
                                .order_by(Approval.created_at)).scalars())


def _agent_rows(session: Session, tasks_by_agent: dict[str, int], pending: list[Approval]) -> list[dict[str, Any]]:
    """One row per AI assistant: its name, its job, its tasks this week and its status."""
    # Agents that have something waiting for a person.
    waiting = Counter(a.agent for a in pending)
    # Agents that are working on a task right now.
    running = {a for (a,) in session.execute(select(Task.agent).where(Task.status == "running")).all()}
    rows = []
    for code, (name, job) in AGENTS.items():
        # Pick the status a manager cares about most.
        if waiting.get(code):
            status, tone = f"{waiting[code]} waiting for your OK", "warn"
        elif code in running:
            status, tone = "Working now", "ok"
        else:
            status, tone = "Ready", "muted"
        rows.append({"code": code, "name": name, "job": job, "tasks": tasks_by_agent.get(code, 0),
                     "status": status, "tone": tone})
    return rows


def overview(session: Session, settings: Settings, now: datetime | None = None) -> dict[str, Any]:
    """Everything the Overview page shows, for the last 7 days."""
    # "Now" (tests pass a fixed time; normally the real clock).
    now = now or utcnow()
    # This week's numbers, from the same code the weekly KPI report uses.
    kpi = weekly_kpis(session, settings, _week(now))
    # Last week's new-lead count, to say "12 more than last week".
    last_week_new = weekly_kpis(session, settings, _week(now, 1))["leads"]["new"]
    # Approvals waiting right now.
    pending = _pending_approvals(session, now)
    # Money still owed to the agency (rent, commission...), and by how many people.
    due_total, due_count = session.execute(select(func.coalesce(func.sum(LedgerEntry.amount_pkr), 0),
                                                  func.count()).where(LedgerEntry.status == "due")).one()
    # Viewings booked in the next days.
    upcoming = _upcoming_viewings(session, now)
    # Tasks per agent this week (for the assistants table).
    tasks_by_agent = {code: row["tasks"] for code, row in kpi["cost"]["by_agent"].items()}
    # The KPI sections we use below.
    leads, approvals, safety, cost = kpi["leads"], kpi["approvals"], kpi["safety"], kpi["cost"]
    return {
        # When these numbers were made (the page shows "updated 10:41").
        "generated_at": iso(now),
        "business": {
            # New enquiries this week, and the change against last week.
            "new_leads": leads["new"], "new_leads_change": leads["new"] - last_week_new,
            # Hot / warm / cold split (and not scored yet).
            "hot": leads["hot"], "warm": leads["warm"], "cold": leads["cold"], "not_scored": leads["not_scored"],
            # How fast the first reply went out (median minutes).
            "median_first_reply_minutes": leads["median_first_response_minutes"],
            # Viewings booked by the AI this week, and the next few in the calendar.
            "viewings_booked": kpi["viewings"]["booked"], "upcoming_viewings": upcoming,
            # Money owed to the agency right now.
            "dues_pkr": int(due_total), "dues_count": int(due_count),
            # Things waiting for a person right now, and the oldest one's time.
            "pending_approvals": len(pending),
            "oldest_pending_at": iso(pending[0].created_at) if pending else None,
        },
        "ai": {
            # Every job the AI team did this week.
            "tasks": kpi["tasks"]["total"], "failed_tasks": safety["failed_tasks"],
            # Messages that actually went out.
            "replies_sent": kpi["messages"]["replies_sent"], "follow_ups_sent": kpi["messages"]["follow_ups_sent"],
            # Wrong facts the Claim Checker stopped before they reached a customer.
            "wrong_facts_stopped": safety["blocked_by_claim_check"],
            # Every action stopped by any safety check.
            "actions_blocked": safety["actions_blocked"],
            # Actions sent to a person first, and how people decided.
            "sent_to_people": approvals["requested"], "approved": approvals["approved"],
            "rejected": approvals["rejected"], "timed_out": approvals["expired"],
            # What the AI cost this week, in rupees, and per useful result.
            "cost_pkr": cost["cost_pkr"], "cost_per_outcome_pkr": cost["cost_per_verified_outcome_pkr"],
            "verified_outcomes": cost["verified_outcomes"],
            # True when the audit diary is complete and untouched.
            "audit_ok": safety["audit_chain_ok"],
        },
        # One row per AI assistant.
        "agents": _agent_rows(session, tasks_by_agent, pending),
        # The few customers most worth calling first (the full list is on the Leads page).
        "call_first": lead_priority.ranked(session, settings, now)[:TOP_LEADS],
    }


# --- Live activity page -----------------------------------------------------------

def _step(e: AuditEvent) -> dict[str, Any] | None:
    """Turn one diary line into one step a manager understands, or None to hide it.

    Each step has: who did it, a short title, a detail line, and a tone
    ("ok" green, "warn" amber, "bad" red, "info" neutral) for its colour.
    """
    # The diary line's details (always a dict, even if empty).
    p = e.payload or {}
    # The event type decides the wording.
    kind = e.event_type
    if kind == "task_received":
        # Public input (website, WhatsApp...) comes from a customer; the rest from the agency's own scheduler.
        who = "Customer" if p.get("untrusted") else "Your office"
        return {"who": who, "title": f"{TASK_LABELS.get(p.get('type'), 'New task')} received",
                "detail": "", "tone": "info"}
    if kind == "agent_selected":
        return {"who": "AI Manager", "title": f"Handed to {agent_name(p.get('agent'))}",
                "detail": AGENTS.get(p.get("agent") or "", ("", ""))[1], "tone": "info"}
    if kind == "agent_completed":
        return {"who": agent_name(p.get("agent")), "title": "Work finished", "detail": "", "tone": "info"}
    if kind == "claim_check_passed":
        # How many facts (prices, sizes, availability...) were compared with the records.
        checked = p.get("checked", 0)
        detail = (f"{checked} fact(s) match your listings and records." if checked
                  else "No prices or property facts to check.")
        return {"who": "Fact check", "title": "Facts verified", "detail": detail, "tone": "ok"}
    if kind == "claim_check_failed":
        return {"who": "Fact check", "title": "Wrong fact caught",
                "detail": str(p.get("summary") or "A fact did not match your records."), "tone": "bad"}
    if kind == "claim_check_skipped":
        return {"who": "Fact check", "title": "Fact check is switched off", "detail": "", "tone": "warn"}
    if kind == "gate_evaluated":
        # The safety rules' answer: allow, hold (ask a person) or deny.
        outcome = p.get("outcome")
        title = {"allow": "Safe to go ahead", "hold": "Needs a person's OK",
                 "deny": "Not allowed"}.get(outcome, "Safety rules checked")
        tone = {"allow": "ok", "hold": "warn", "deny": "bad"}.get(outcome, "info")
        return {"who": "Safety rules", "title": title, "detail": str(p.get("reason") or ""), "tone": tone}
    if kind == "approval_requested":
        return {"who": "You", "title": f"Waiting for {roles_text(p.get('roles'))}",
                "detail": f"The {action_name(p.get('action_type'))} waits in Approvals.", "tone": "warn"}
    if kind == "approval_decided":
        # "approved" or "rejected", and who decided.
        yes = p.get("decision") == "approved"
        return {"who": ROLE_LABELS.get(p.get("role"), "Staff"),
                "title": "Approved" if yes else "Rejected",
                "detail": str(p.get("note") or ""), "tone": "ok" if yes else "bad"}
    if kind == "approval_expired":
        return {"who": "Safety rules", "title": "Nobody decided in time",
                "detail": "The action was cancelled, nothing was sent.", "tone": "warn"}
    if kind == "action_executed":
        return {"who": "Done", "title": f"Done: {action_name(p.get('action_type'))}",
                "detail": "Saved in the history.", "tone": "ok"}
    if kind == "action_denied":
        return {"who": "Safety rules", "title": f"Stopped: {action_name(p.get('action_type'))}",
                "detail": str(p.get("reason") or ""), "tone": "bad"}
    if kind in ("execution_refused", "adapter_check_failed"):
        return {"who": "Sending", "title": "Could not send",
                "detail": str(p.get("reason") or p.get("error") or ""), "tone": "bad"}
    if kind == "task_completed":
        return {"who": "AI Manager", "title": "Finished", "detail": "", "tone": "ok"}
    if kind in ("task_failed", "agent_failed", "no_agent_found"):
        return {"who": "AI Manager", "title": "Something went wrong",
                "detail": str(p.get("error") or ""), "tone": "bad"}
    # Everything else (model calls, internal notes...) is hidden from the page.
    return None


def _task_status(task: Task | None) -> tuple[str, str]:
    """A task's status in words, and its colour: e.g. ("Waiting for you", "warn")."""
    status = task.status if task else "received"
    return {"received": ("Starting", "info"), "running": ("Working", "info"),
            "awaiting_approval": ("Waiting for you", "warn"), "completed": ("Done", "ok"),
            "failed": ("Failed", "bad")}.get(status, (status, "info"))


def _who_from(session: Session, task: Task | None) -> str:
    """Who the task is about: the customer's name if we know it, else the kind of task."""
    # The task's input details.
    payload = (task.payload if task else None) or {}
    # A known lead? Use their saved name.
    lead = session.get(Lead, payload["lead_id"]) if isinstance(payload.get("lead_id"), str) else None
    if lead is not None:
        return lead.name
    # A name typed in the request?
    if isinstance(payload.get("name"), str) and payload["name"].strip():
        return payload["name"].strip()[:60]
    # Otherwise, just the kind of task.
    return TASK_LABELS.get(task.type, "Task") if task else "Task"


def live(session: Session, limit: int = LIVE_TASKS) -> dict[str, Any]:
    """The newest tasks, each with its steps in order, for the Live activity page."""
    # The newest diary lines (newest first), only those that belong to a task.
    events = session.execute(select(AuditEvent).where(AuditEvent.task_id.is_not(None))
                             .order_by(AuditEvent.seq.desc()).limit(LIVE_EVENTS)).scalars().all()
    # Group the lines by task, keeping the order in which tasks were last active.
    by_task: dict[str, list[AuditEvent]] = {}
    for e in events:
        by_task.setdefault(e.task_id, []).append(e)
    tasks = []
    # The most recently active tasks first.
    for task_id in list(by_task)[:limit]:
        # This task's lines, oldest first, turned into steps (hidden ones dropped).
        lines = sorted(by_task[task_id], key=lambda e: e.seq)
        steps = []
        for e in lines:
            step = _step(e)
            if step is not None:
                steps.append({**step, "at": iso(e.created_at), "seq": e.seq})
        # The task itself (for its status and customer).
        task = session.get(Task, task_id)
        status, tone = _task_status(task)
        # What the customer wrote, if any (shown as plain text, never as HTML).
        message = ((task.payload or {}).get("message") if task else None) or ""
        tasks.append({"id": task_id, "kind": TASK_LABELS.get(task.type, task.type) if task else "Task",
                      "who": _who_from(session, task), "agent": agent_name(task.agent if task else None),
                      "message": str(message)[:300], "status": status, "tone": tone,
                      "started_at": iso(task.created_at) if task else None,
                      "last_seq": lines[-1].seq, "steps": steps})
    # "Busy right now": agents with a task that is running or waiting for a person.
    # ("Customer question for Kamran Ali", or just "Payment job" when there is no customer name.)
    busy = [{"agent": t["agent"], "doing": t["kind"] if t["who"] == t["kind"] else f"{t['kind']} for {t['who']}",
             "tone": t["tone"]}
            for t in tasks if t["status"] in ("Working", "Waiting for you", "Starting")][:BUSY_ROWS]
    # The newest diary number: the page uses it to notice new activity.
    latest = events[0].seq if events else 0
    return {"latest_seq": latest, "tasks": tasks, "busy": busy}
