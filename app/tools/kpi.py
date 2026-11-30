"""Read-only numbers for the weekly KPI and Cost Report.

What it does: given a period (usually one week), it counts what the AI team
did and what it cost, straight from the database. Nothing here changes any
data, and no AI model is involved: every number is counted by code, so the
report can be trusted in a meeting or in the FYP write-up.

The sections it fills in:

  leads        new enquiries, hot / warm / cold, and first-response time
  viewings     viewings booked, and viewings per 100 new leads
  approvals    actions sent to a person, and what the people decided
  safety       actions blocked (by the Claim Checker, the gate, the adapters)
  human_time   an estimate of staff minutes spent on approvals and call-backs
  money        payment reminders sent and refunds paid out
  cost         what the AI cost, split by agent, model, tier and configuration,
               and the most important number: cost per verified outcome

What is a "verified outcome"? Something useful that really happened after
passing every check:
  * an action that was carried out (an ExecutedAction row): a reply sent
    after the Claim Checker, the gate and (if needed) a person said yes; a
    viewing booked; a reminder sent; a lead record updated...
  * a new enquiry that was scored and routed (Lead Qualification proposes no
    action, its result IS the outcome).
Drafts that were blocked, rejected or are still waiting do not count. So
"cost per verified outcome" = all AI spend / number of verified outcomes,
which is the brief's measure for comparing the four configurations.

Work is counted by TASK: a task belongs to the period it was created in, and
all its model calls and outcomes count there, even if a manager approved it
the next day.
"""
# Counter counts things; defaultdict gives new keys a starting value.
from collections import Counter, defaultdict
# dataclass = a simple box of named values.
from dataclasses import dataclass
# datetime = a date and time.
from datetime import datetime
# median = the middle value.
from statistics import median
# Any = any type.
from typing import Any

# func gives SQL functions (count, min, sum); select builds database questions.
from sqlalchemy import func, select
# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# The diary (to check it is intact).
from app.audit import AuditLog
# The settings.
from app.config import Settings
# Read and add up AI cost rows.
from app.cost.ledger import CostLedger, totals
# Dollars to rupees.
from app.cost.prices import to_pkr
# The tables we count from.
from app.models import (Approval, AuditEvent, Callback, ExecutedAction, Lead, LedgerEntry, ModelCall,
                        OutboundMessage, Task)

# The report itself is not "work" of the AI team, so its own tasks are left out.
REPORT_TASK_TYPE = "kpi_report"

# A lead counts as answered quickly if the first message reached them within this time.
FAST_RESPONSE_MINUTES = 60


@dataclass
class Period:
    """A stretch of time, in naive UTC like every time in the database: [since, until)."""

    # The start (included).
    since: datetime
    # The end (not included).
    until: datetime


def _minutes(later: datetime, earlier: datetime) -> float:
    """Minutes between two times."""
    return (later - earlier).total_seconds() / 60


def _median(values: list[float]) -> float | None:
    """The middle value (half are above, half below), or None for an empty list."""
    return round(median(values), 1) if values else None


def _per_outcome(cost: float, outcomes: int) -> float | None:
    """Cost divided by outcomes, or None when nothing was achieved (no dividing by zero)."""
    return cost / outcomes if outcomes else None


# --- one function per report section ----------------------------------------------


# Section: leads.
def lead_numbers(session: Session, period: Period) -> dict[str, Any]:
    """New leads in the period, their hot / warm / cold split, and how fast we first replied."""
    # New leads created in the period (not deleted).
    leads = list(session.execute(select(Lead).where(
        Lead.created_at >= period.since, Lead.created_at < period.until, Lead.deleted_at.is_(None))).scalars())
    # How many hot / warm / cold (or not yet scored).
    tiers = Counter(lead.tier or "not scored" for lead in leads)

    # First-response time: from the enquiry arriving to the first message the
    # agency sent that person (a reply, slot offer, follow-up...).
    # Minutes each lead waited for our first message.
    waits: list[float] = []
    # For each new lead...
    for lead in leads:
        # ...the time of the first message we sent them...
        first = session.execute(select(func.min(OutboundMessage.sent_at)).where(
            OutboundMessage.lead_id == lead.id)).scalar_one()
        # ...if there was one, record the wait.
        if first is not None and first >= lead.created_at:
            waits.append(_minutes(first, lead.created_at))
    # The numbers for this section.
    return {
        "new": len(leads),
        "hot": tiers.get("hot", 0), "warm": tiers.get("warm", 0), "cold": tiers.get("cold", 0),
        "not_scored": tiers.get("not scored", 0),
        "answered": len(waits),
        "not_answered": len(leads) - len(waits),
        "median_first_response_minutes": _median(waits),
        "answered_within_1h": sum(w <= FAST_RESPONSE_MINUTES for w in waits),
    }


# Section: approvals.
def approval_numbers(session: Session, task_ids: list[str]) -> dict[str, Any]:
    """What was sent to a person, and how they decided."""
    # All approvals belonging to the period's tasks.
    rows = list(session.execute(select(Approval).where(Approval.task_id.in_(task_ids))).scalars()) if task_ids else []
    # Count them by status.
    status = Counter(a.status for a in rows)
    # How long people took to decide (only decisions made by a person).
    # Only those a person actually decided.
    decided = [a for a in rows if a.decided_at is not None and a.status in ("approved", "consumed", "rejected")]
    # The numbers for this section.
    return {
        "requested": len(rows),
        # "consumed" means approved and then carried out, so it counts as approved.
        "approved": status.get("approved", 0) + status.get("consumed", 0),
        "rejected": status.get("rejected", 0),
        "expired": status.get("expired", 0),
        "still_pending": status.get("pending", 0),
        "decided_by_people": len(decided),
        "median_decision_minutes": _median([_minutes(a.decided_at, a.created_at) for a in decided]),
    }


# Section: safety.
def safety_numbers(tasks: list[Task]) -> dict[str, Any]:
    """Actions that were stopped, and by which check. Read from each task's result."""
    # How many actions each rule blocked.
    by_rule: Counter[str] = Counter()
    # How many actions were proposed in total.
    proposed = 0
    # Look at every action of every task...
    for task in tasks:
        # ...(stored in the task's result)...
        for action in (task.result or {}).get("actions", []):
            # ...count it...
            proposed += 1
            # ...and if it was blocked, count it under its rule.
            if action.get("status") == "denied":
                by_rule[action.get("rule") or "unknown"] += 1
    # The numbers for this section.
    return {
        "actions_proposed": proposed,
        "actions_blocked": sum(by_rule.values()),
        "blocked_by_claim_check": by_rule.get("claim_check", 0),
        "blocked_by_adapter_check": by_rule.get("adapter_check", 0),
        # Everything else was refused by one of the approval gate's own rules.
        "blocked_by_gate_rules": sum(n for rule, n in by_rule.items() if rule not in ("claim_check", "adapter_check")),
        "blocked_by_rule": dict(sorted(by_rule.items())),
        "failed_tasks": sum(t.status == "failed" for t in tasks),
    }


# Which useful things each task really achieved.
def verified_outcomes(session: Session, tasks: list[Task]) -> dict[str, list[str]]:
    """For each task, the list of verified outcomes it produced (see the file note)."""
    # Start every task with an empty list.
    out: dict[str, list[str]] = {t.id: [] for t in tasks}
    # No tasks: nothing to count.
    if not tasks:
        return out
    # Every action that was actually carried out.
    # Add each carried-out action to its task's list.
    for task_id, action_type in session.execute(select(ExecutedAction.task_id, ExecutedAction.action_type).where(
            ExecutedAction.task_id.in_(list(out)))).all():
        out[task_id].append(action_type)
    # A scored and routed enquiry is an outcome on its own.
    # Add "lead_qualified" for each completed new enquiry.
    for task in tasks:
        if task.type == "new_enquiry" and task.status == "completed":
            out[task.id].append("lead_qualified")
    return out


# Section: AI cost.
def cost_numbers(session: Session, settings: Settings, tasks: list[Task],
                 outcomes: dict[str, list[str]]) -> dict[str, Any]:
    """What the AI cost, and the cost per verified outcome, overall and per agent."""
    # The ids of the period's tasks.
    task_ids = [t.id for t in tasks]
    # Every AI call those tasks made.
    calls: list[ModelCall] = CostLedger(session, settings).calls(task_ids=task_ids) if task_ids else []
    # Overall totals (calls, tokens, dollars).
    overall = totals(calls)
    # Dollars per task.
    cost_by_task: dict[str, float] = defaultdict(float)
    for c in calls:
        cost_by_task[c.task_id] += c.cost_usd or 0.0

    # Outcomes, and spend on tasks that achieved nothing (yet).
    # Count outcomes by kind, and in total.
    outcome_count = Counter(kind for kinds in outcomes.values() for kind in kinds)
    n_outcomes = sum(outcome_count.values())
    # Money spent on finished tasks that achieved nothing.
    wasted = sum(cost_by_task[t.id] for t in tasks
                 if t.status in ("completed", "failed") and not outcomes.get(t.id))
    # Money spent on tasks still waiting for a person.
    waiting = sum(cost_by_task[t.id] for t in tasks if t.status not in ("completed", "failed"))

    # Per agent: what it spent, what it achieved, and the ratio.
    # Per agent: tasks, cost and outcomes.
    by_agent: dict[str, dict[str, Any]] = {}
    for task in tasks:
        name = task.agent or "none"
        row = by_agent.setdefault(name, {"tasks": 0, "cost_usd": 0.0, "outcomes": 0})
        row["tasks"] += 1
        row["cost_usd"] += cost_by_task[task.id]
        row["outcomes"] += len(outcomes.get(task.id, []))
    # Cost per outcome for each agent.
    for row in by_agent.values():
        row["cost_per_outcome_usd"] = _per_outcome(row["cost_usd"], row["outcomes"])
    # Dearest agent first.
    by_agent = dict(sorted(by_agent.items(), key=lambda kv: (-kv[1]["cost_usd"], kv[0])))

    # The three dearest tasks, so odd spikes stand out.
    # The three most expensive tasks.
    top = sorted(((cost_by_task[t.id], t) for t in tasks if cost_by_task[t.id] > 0),
                 key=lambda pair: -pair[0])[:3]

    # Check: the cost ledger and the tamper-proof audit log must agree on
    # how many model calls these tasks made.
    # How many model calls the diary recorded for these tasks.
    audit_calls = session.execute(select(func.count()).select_from(AuditEvent).where(
        AuditEvent.event_type == "model_call", AuditEvent.task_id.in_(task_ids))).scalar_one() if task_ids else 0

    # Total cost, and cost per verified outcome.
    cost = overall["cost_usd"]
    per = _per_outcome(cost, n_outcomes)
    # All cost numbers, including splits by tier, model, purpose and set-up.
    return {
        **overall,
        "cost_pkr": to_pkr(settings, cost),
        "verified_outcomes": n_outcomes,
        "outcomes_by_type": dict(sorted(outcome_count.items())),
        "cost_per_verified_outcome_usd": per,
        "cost_per_verified_outcome_pkr": None if per is None else to_pkr(settings, per),
        "wasted_usd": wasted,
        "waiting_for_people_usd": waiting,
        "by_agent": by_agent,
        "by_tier": totals(calls, by="tier"),
        "by_model": totals(calls, by="model"),
        "by_purpose": totals(calls, by="purpose"),
        "by_config": totals(calls, by="config"),
        "top_tasks": [{"task_id": t.id, "type": t.type, "agent": t.agent, "status": t.status, "cost_usd": c}
                      for c, t in top],
        "ledger_matches_audit": audit_calls == len(calls),
        "audit_model_calls": audit_calls,
    }


# Section: staff time (an estimate).
def human_time(settings: Settings, approvals: dict[str, Any], callbacks: int) -> dict[str, Any]:
    """Estimated staff minutes: approval decisions plus call-backs, at the minutes set in settings."""
    # Decisions x minutes per decision (from settings).
    approval_minutes = approvals["decided_by_people"] * settings.review_minutes_per_approval
    # Call-backs x minutes per call-back (from settings).
    callback_minutes = callbacks * settings.minutes_per_callback
    return {"approval_decisions": approvals["decided_by_people"], "callbacks": callbacks,
            "approval_minutes": approval_minutes, "callback_minutes": callback_minutes,
            "total_minutes": approval_minutes + callback_minutes}


# Every number of the report, in one dictionary. The report agent calls this.
def weekly_kpis(session: Session, settings: Settings, period: Period) -> dict[str, Any]:
    """Every number in the weekly report, for one period."""
    # Step 1: the AI team's tasks in this period (the report's own tasks left out).
    tasks = list(session.execute(select(Task).where(
        Task.created_at >= period.since, Task.created_at < period.until,
        Task.type != REPORT_TASK_TYPE).order_by(Task.created_at)).scalars())
    # Their ids.
    task_ids = [t.id for t in tasks]

    # Step 2: what those tasks achieved.
    outcomes = verified_outcomes(session, tasks)
    done = Counter(kind for kinds in outcomes.values() for kind in kinds)

    # Step 3: everything else, section by section.
    # Approvals and leads sections.
    approvals = approval_numbers(session, task_ids)
    leads = lead_numbers(session, period)
    # Call-backs created in the period.
    callbacks = session.execute(select(func.count()).select_from(Callback).where(
        Callback.created_at >= period.since, Callback.created_at < period.until)).scalar_one()
    # Refunds actually paid by these tasks.
    refunds = session.execute(select(ExecutedAction).where(
        ExecutedAction.task_id.in_(task_ids), ExecutedAction.action_type == "issue_refund")).scalars().all() \
        if task_ids else []
    # Viewings booked.
    booked = done.get("book_viewing", 0)
    # Put every section together.
    return {
        "period": {"since": period.since.isoformat(), "until": period.until.isoformat()},
        "tasks": {"total": len(tasks), "by_type": dict(sorted(Counter(t.type for t in tasks).items())),
                  "by_status": dict(sorted(Counter(t.status for t in tasks).items()))},
        "leads": leads,
        "viewings": {"booked": booked, "slot_offers_sent": done.get("offer_viewing_slots", 0),
                     "reminders_sent": done.get("send_viewing_reminder", 0),
                     "per_100_new_leads": round(booked * 100 / leads["new"], 1) if leads["new"] else None},
        "messages": {"replies_sent": done.get("send_reply", 0), "follow_ups_sent": done.get("send_followup", 0),
                     "posts_published": done.get("publish_post", 0)},
        "approvals": approvals,
        "safety": {**safety_numbers(tasks), "audit_chain_ok": AuditLog(session).verify().ok},
        "human_time": human_time(settings, approvals, callbacks),
        "money": {"payment_reminders_sent": done.get("send_payment_reminder", 0),
                  "refunds_paid": len(refunds),
                  "refunds_paid_pkr": sum(int(r.params.get("amount_pkr", 0)) for r in refunds),
                  "open_dues_pkr": int(session.execute(select(func.coalesce(func.sum(LedgerEntry.amount_pkr), 0))
                                                       .where(LedgerEntry.status == "due")).scalar_one())},
        "cost": cost_numbers(session, settings, tasks, outcomes),
    }
