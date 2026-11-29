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
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from statistics import median
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit import AuditLog
from app.config import Settings
from app.cost.ledger import CostLedger, totals
from app.cost.prices import to_pkr
from app.models import (Approval, AuditEvent, Callback, ExecutedAction, Lead, LedgerEntry, ModelCall,
                        OutboundMessage, Task)

# The report itself is not "work" of the AI team, so its own tasks are left out.
REPORT_TASK_TYPE = "kpi_report"

# A lead counts as answered quickly if the first message reached them within this time.
FAST_RESPONSE_MINUTES = 60


@dataclass
class Period:
    """A stretch of time, in naive UTC like every time in the database: [since, until)."""

    since: datetime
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


def lead_numbers(session: Session, period: Period) -> dict[str, Any]:
    """New leads in the period, their hot / warm / cold split, and how fast we first replied."""
    leads = list(session.execute(select(Lead).where(
        Lead.created_at >= period.since, Lead.created_at < period.until, Lead.deleted_at.is_(None))).scalars())
    tiers = Counter(lead.tier or "not scored" for lead in leads)

    # First-response time: from the enquiry arriving to the first message the
    # agency sent that person (a reply, slot offer, follow-up...).
    waits: list[float] = []
    for lead in leads:
        first = session.execute(select(func.min(OutboundMessage.sent_at)).where(
            OutboundMessage.lead_id == lead.id)).scalar_one()
        if first is not None and first >= lead.created_at:
            waits.append(_minutes(first, lead.created_at))
    return {
        "new": len(leads),
        "hot": tiers.get("hot", 0), "warm": tiers.get("warm", 0), "cold": tiers.get("cold", 0),
        "not_scored": tiers.get("not scored", 0),
        "answered": len(waits),
        "not_answered": len(leads) - len(waits),
        "median_first_response_minutes": _median(waits),
        "answered_within_1h": sum(w <= FAST_RESPONSE_MINUTES for w in waits),
    }


def approval_numbers(session: Session, task_ids: list[str]) -> dict[str, Any]:
    """What was sent to a person, and how they decided."""
    rows = list(session.execute(select(Approval).where(Approval.task_id.in_(task_ids))).scalars()) if task_ids else []
    status = Counter(a.status for a in rows)
    # How long people took to decide (only decisions made by a person).
    decided = [a for a in rows if a.decided_at is not None and a.status in ("approved", "consumed", "rejected")]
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


def safety_numbers(tasks: list[Task]) -> dict[str, Any]:
    """Actions that were stopped, and by which check. Read from each task's result."""
    by_rule: Counter[str] = Counter()
    proposed = 0
    for task in tasks:
        for action in (task.result or {}).get("actions", []):
            proposed += 1
            if action.get("status") == "denied":
                by_rule[action.get("rule") or "unknown"] += 1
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


def verified_outcomes(session: Session, tasks: list[Task]) -> dict[str, list[str]]:
    """For each task, the list of verified outcomes it produced (see the file note)."""
    out: dict[str, list[str]] = {t.id: [] for t in tasks}
    if not tasks:
        return out
    # Every action that was actually carried out.
    for task_id, action_type in session.execute(select(ExecutedAction.task_id, ExecutedAction.action_type).where(
            ExecutedAction.task_id.in_(list(out)))).all():
        out[task_id].append(action_type)
    # A scored and routed enquiry is an outcome on its own.
    for task in tasks:
        if task.type == "new_enquiry" and task.status == "completed":
            out[task.id].append("lead_qualified")
    return out


def cost_numbers(session: Session, settings: Settings, tasks: list[Task],
                 outcomes: dict[str, list[str]]) -> dict[str, Any]:
    """What the AI cost, and the cost per verified outcome, overall and per agent."""
    task_ids = [t.id for t in tasks]
    calls: list[ModelCall] = CostLedger(session, settings).calls(task_ids=task_ids) if task_ids else []
    overall = totals(calls)
    cost_by_task: dict[str, float] = defaultdict(float)
    for c in calls:
        cost_by_task[c.task_id] += c.cost_usd or 0.0

    # Outcomes, and spend on tasks that achieved nothing (yet).
    outcome_count = Counter(kind for kinds in outcomes.values() for kind in kinds)
    n_outcomes = sum(outcome_count.values())
    wasted = sum(cost_by_task[t.id] for t in tasks
                 if t.status in ("completed", "failed") and not outcomes.get(t.id))
    waiting = sum(cost_by_task[t.id] for t in tasks if t.status not in ("completed", "failed"))

    # Per agent: what it spent, what it achieved, and the ratio.
    by_agent: dict[str, dict[str, Any]] = {}
    for task in tasks:
        name = task.agent or "none"
        row = by_agent.setdefault(name, {"tasks": 0, "cost_usd": 0.0, "outcomes": 0})
        row["tasks"] += 1
        row["cost_usd"] += cost_by_task[task.id]
        row["outcomes"] += len(outcomes.get(task.id, []))
    for row in by_agent.values():
        row["cost_per_outcome_usd"] = _per_outcome(row["cost_usd"], row["outcomes"])
    by_agent = dict(sorted(by_agent.items(), key=lambda kv: (-kv[1]["cost_usd"], kv[0])))

    # The three dearest tasks, so odd spikes stand out.
    top = sorted(((cost_by_task[t.id], t) for t in tasks if cost_by_task[t.id] > 0),
                 key=lambda pair: -pair[0])[:3]

    # Check: the cost ledger and the tamper-proof audit log must agree on
    # how many model calls these tasks made.
    audit_calls = session.execute(select(func.count()).select_from(AuditEvent).where(
        AuditEvent.event_type == "model_call", AuditEvent.task_id.in_(task_ids))).scalar_one() if task_ids else 0

    cost = overall["cost_usd"]
    per = _per_outcome(cost, n_outcomes)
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


def human_time(settings: Settings, approvals: dict[str, Any], callbacks: int) -> dict[str, Any]:
    """Estimated staff minutes: approval decisions plus call-backs, at the minutes set in settings."""
    approval_minutes = approvals["decided_by_people"] * settings.review_minutes_per_approval
    callback_minutes = callbacks * settings.minutes_per_callback
    return {"approval_decisions": approvals["decided_by_people"], "callbacks": callbacks,
            "approval_minutes": approval_minutes, "callback_minutes": callback_minutes,
            "total_minutes": approval_minutes + callback_minutes}


def weekly_kpis(session: Session, settings: Settings, period: Period) -> dict[str, Any]:
    """Every number in the weekly report, for one period."""
    # Step 1: the AI team's tasks in this period (the report's own tasks left out).
    tasks = list(session.execute(select(Task).where(
        Task.created_at >= period.since, Task.created_at < period.until,
        Task.type != REPORT_TASK_TYPE).order_by(Task.created_at)).scalars())
    task_ids = [t.id for t in tasks]

    # Step 2: what those tasks achieved.
    outcomes = verified_outcomes(session, tasks)
    done = Counter(kind for kinds in outcomes.values() for kind in kinds)

    # Step 3: everything else, section by section.
    approvals = approval_numbers(session, task_ids)
    leads = lead_numbers(session, period)
    callbacks = session.execute(select(func.count()).select_from(Callback).where(
        Callback.created_at >= period.since, Callback.created_at < period.until)).scalar_one()
    refunds = session.execute(select(ExecutedAction).where(
        ExecutedAction.task_id.in_(task_ids), ExecutedAction.action_type == "issue_refund")).scalars().all() \
        if task_ids else []
    booked = done.get("book_viewing", 0)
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
