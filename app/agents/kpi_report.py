"""KPI and Cost Report agent: writes the weekly report for the agency's managers.

What it does: once a week (or whenever staff ask) it counts what the AI
team did and what it cost, and writes it up as a short report:

  * how many new leads came in, how many were hot, how fast we first replied
  * viewings booked, replies and follow-ups sent, posts published
  * how many actions waited for a person, and what people decided
  * how many actions were blocked by the safety checks
  * staff time spent on approvals and call-backs (an estimate)
  * what the AI cost: in total, per agent, per model, and per verified outcome

    {}                                       the 7 days up to now
    {"week_start": "2026-11-23"}             Monday 23 to Sunday 29 November (Karachi dates)
    {"since": "2026-11-23T00:00:00+05:00", "until": "2026-11-30T00:00:00+05:00"}

Why no AI model here: every number comes from the database through the
read-only tool app/tools/kpi.py, and the text around the numbers is a fixed
template. A model writing the report could get a number wrong, and nobody
would check it. So this agent costs nothing to run, and the brief's
"None (read-only)" for approvals holds: it proposes no actions at all.

Run it with:  python -m app.jobs kpi-report [--week-start 2026-11-23] [--out report.md]
"""
# Date/time tools.
from datetime import date, datetime, timedelta, timezone
# Any = any type; ClassVar = a value that belongs to the class.
from typing import Any, ClassVar
# ZoneInfo knows time zones such as Asia/Karachi.
from zoneinfo import ZoneInfo

# The toolbox each agent gets.
from app.agents.base import AgentContext
# The settings.
from app.config import Settings
# The read-only counting tool.
from app.tools import kpi
# Period = a start and end time.
from app.tools.kpi import Period

# A report covers 7 days.
DAYS_IN_WEEK = 7


# Helper: convert a time to UTC without a zone label.
def _to_utc_naive(value: datetime) -> datetime:
    """A time with a time zone -> naive UTC, the way the database stores times."""
    return value.astimezone(timezone.utc).replace(tzinfo=None)


# Work out which dates the report covers.
def period_from_payload(payload: dict[str, Any], settings: Settings, now: datetime) -> Period:
    """Work out the report's period from the task payload (see the file note for the forms)."""
    # The agency's time zone.
    tz = ZoneInfo(settings.agency_timezone)

    # Form 1: a week starting on a given Karachi date, at midnight.
    if week_start := payload.get("week_start"):
        # Midnight (Karachi) on the given date.
        start = datetime.combine(date.fromisoformat(str(week_start)), datetime.min.time(), tz)
        # From that midnight to 7 days later.
        return Period(_to_utc_naive(start), _to_utc_naive(start + timedelta(days=DAYS_IN_WEEK)))

    # Form 2: two exact times. A time written without a zone is taken as Karachi time.
    if payload.get("since") or payload.get("until"):
        # Helper: read one of the two times, or use a default.
        def parse(key: str, default: datetime) -> datetime:
            # The text given for this time.
            raw = payload.get(key)
            # Not given: use the default.
            if not raw:
                return default
            # Read it, and treat a time with no zone as Karachi time.
            value = datetime.fromisoformat(str(raw))
            return _to_utc_naive(value if value.tzinfo else value.replace(tzinfo=tz))
        # End: as given, or now.
        until = parse("until", now)
        # Start: as given, or 7 days before the end.
        since = parse("since", until - timedelta(days=DAYS_IN_WEEK))
        # The start must come before the end.
        if since >= until:
            raise ValueError("the report period must start before it ends")
        return Period(since, until)

    # Form 3 (default): the 7 days up to now.
    return Period(now - timedelta(days=DAYS_IN_WEEK), now)


# --- turning the numbers into a readable report -------------------------------------


# Formatting helpers: dollars, rupees, numbers, local times.
def _usd(value: float | None) -> str:
    """Dollars, with enough decimals for tiny AI costs: USD 0.004650."""
    return "n/a" if value is None else f"USD {value:,.6f}"


def _pkr(value: float | None) -> str:
    """Rupees, rounded to 2 decimals: PKR 1.30."""
    return "n/a" if value is None else f"PKR {value:,.2f}"


def _num(value: Any) -> str:
    """A number, or n/a when there is nothing to show."""
    return "n/a" if value is None else f"{value:,}" if isinstance(value, int) else str(value)


def _local(utc_iso: str, settings: Settings) -> str:
    """A stored UTC time shown in agency time, e.g. 'Mon 23 Nov 2026, 00:00'."""
    t = datetime.fromisoformat(utc_iso).replace(tzinfo=timezone.utc).astimezone(ZoneInfo(settings.agency_timezone))
    return t.strftime("%a %d %b %Y, %H:%M")


# Write the report as text. EDIT HERE to change the report's wording or layout.
def render_markdown(k: dict[str, Any], settings: Settings) -> str:
    """The weekly report as Markdown (headings, short tables), ready to paste or print."""
    # Short names for each group of numbers.
    c, leads, appr, safe, ht = k["cost"], k["leads"], k["approvals"], k["safety"], k["human_time"]
    # The report, line by line (Markdown: "#" = heading, "|" = table).
    lines = [
        "# Weekly KPI and Cost Report",
        "",
        f"Period: {_local(k['period']['since'], settings)} to {_local(k['period']['until'], settings)} "
        f"({settings.agency_timezone})",
        "",
        "## In short",
        "",
        f"- The AI team handled {k['tasks']['total']} tasks and produced {c['verified_outcomes']} verified "
        f"outcome{'' if c['verified_outcomes'] == 1 else 's'}.",
        f"- AI cost: {_usd(c['cost_usd'])} ({_pkr(c['cost_pkr'])}), which is "
        f"{_usd(c['cost_per_verified_outcome_usd'])} ({_pkr(c['cost_per_verified_outcome_pkr'])}) per verified outcome.",
        f"- {leads['new']} new leads ({leads['hot']} hot, {leads['warm']} warm, {leads['cold']} cold); "
        f"{k['viewings']['booked']} viewings booked.",
        f"- {safe['actions_blocked']} of {safe['actions_proposed']} proposed actions were blocked by the safety checks; "
        f"{appr['requested']} waited for a person.",
        f"- Estimated staff time: {ht['total_minutes']:g} minutes.",
        "",
        "## Leads and responses",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| New leads | {leads['new']} |",
        f"| Hot / warm / cold | {leads['hot']} / {leads['warm']} / {leads['cold']} |",
        f"| Leads we sent a first message to | {leads['answered']} |",
        f"| ...of which within 1 hour | {leads['answered_within_1h']} |",
        f"| Median first-response time | {_num(leads['median_first_response_minutes'])} minutes |",
        f"| Viewings booked | {k['viewings']['booked']} |",
        f"| Viewings per 100 new leads | {_num(k['viewings']['per_100_new_leads'])} |",
        f"| Replies / follow-ups / posts sent | {k['messages']['replies_sent']} / "
        f"{k['messages']['follow_ups_sent']} / {k['messages']['posts_published']} |",
        "",
        "## Approvals and safety",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Actions sent to a person | {appr['requested']} |",
        f"| Approved / rejected / expired / still waiting | {appr['approved']} / {appr['rejected']} / "
        f"{appr['expired']} / {appr['still_pending']} |",
        f"| Median time for a person to decide | {_num(appr['median_decision_minutes'])} minutes |",
        f"| Actions blocked by the Claim Checker | {safe['blocked_by_claim_check']} |",
        f"| Actions blocked as impossible (adapter check) | {safe['blocked_by_adapter_check']} |",
        f"| Actions refused by the approval gate's rules | {safe['blocked_by_gate_rules']} |",
        f"| All actions blocked | {safe['actions_blocked']} |",
        f"| Tasks that failed | {safe['failed_tasks']} |",
        f"| Audit log intact | {'yes' if safe['audit_chain_ok'] else 'NO - investigate'} |",
        "",
        "## Staff time (estimate)",
        "",
        f"{ht['approval_decisions']} approval decisions x {settings.review_minutes_per_approval:g} min + "
        f"{ht['callbacks']} call-backs x {settings.minutes_per_callback:g} min = **{ht['total_minutes']:g} minutes**.",
        "",
        "## Money",
        "",
        f"- Payment reminders sent: {k['money']['payment_reminders_sent']}",
        f"- Refunds paid: {k['money']['refunds_paid']} (PKR {k['money']['refunds_paid_pkr']:,})",
        f"- Rent and commission still due (all time): PKR {k['money']['open_dues_pkr']:,}",
        "",
        "## AI cost",
        "",
        f"{c['calls']} model calls, {c['input_tokens']:,} tokens in and {c['output_tokens']:,} tokens out.",
        "",
        "| Agent | Tasks | Cost | Verified outcomes | Cost per outcome |",
        "|---|---|---|---|---|",
    ]
    # One table row per agent.
    for name, row in c["by_agent"].items():
        lines.append(f"| {name} | {row['tasks']} | {_usd(row['cost_usd'])} | {row['outcomes']} | "
                     f"{_usd(row['cost_per_outcome_usd'])} |")
    # A second table: cost per model.
    lines += ["", "| Model | Tier | Calls | Cost |", "|---|---|---|---|"]
    # Label each model "small" or "large" ("?" if neither).
    tier_of = {}
    for name in c["by_model"]:
        tier_of[name] = "small" if name == settings.model_small else "large" if name == settings.model_large else "?"
    # One row per model.
    for name, row in c["by_model"].items():
        lines.append(f"| {name} | {tier_of[name]} | {row['calls']} | {_usd(row['cost_usd'])} |")
    # Money wasted and money still waiting for a human.
    lines += [
        "",
        f"- Spent on work that achieved nothing (blocked, rejected, failed): {_usd(c['wasted_usd'])}",
        f"- Spent on work still waiting for a person: {_usd(c['waiting_for_people_usd'])}",
    ]
    # Warn if some calls had no price.
    if c["unpriced_calls"]:
        lines.append(f"- {c['unpriced_calls']} calls used a model with no price in GAT_MODEL_PRICES "
                     "and are not in the totals.")
    # List the most expensive tasks.
    if c["top_tasks"]:
        lines.append("- Dearest tasks: " + ", ".join(
            f"{t['task_id']} ({t['type']}, {_usd(t['cost_usd'])})" for t in c["top_tasks"]))
    # Cross-check: the cost table and the audit log must count the same calls.
    lines.append(f"- Cost ledger matches the audit log: {'yes' if c['ledger_matches_audit'] else 'NO - investigate'} "
                 f"({c['audit_model_calls']} model calls in the audit log)")
    # Note that fake-AI prices are only placeholders.
    if any(m.startswith("stub") for m in c["by_model"]):
        lines += ["", "_Prices for the offline stub models are placeholders (see GAT_MODEL_PRICES); "
                      "the costs show proportions, not a real bill._"]
    # Join everything into one text.
    return "\n".join(lines) + "\n"


# The agent itself.
class KpiReportAgent:
    """Counts the week's work and cost, and writes the report. Read-only; proposes nothing."""

    # Its name, the task type it takes, and: it needs no approval (it only reads).
    name: ClassVar[str] = "kpi_report"
    handles: ClassVar[frozenset[str]] = frozenset({kpi.REPORT_TASK_TYPE})
    needs_approval: ClassVar[bool] = False

    def run(self, ctx: AgentContext) -> dict[str, Any]:
        """Step 1: which period. Step 2: count everything. Step 3: write it up."""
        # Step 1: the dates.
        period = period_from_payload(ctx.task.payload, ctx.settings, ctx.now())
        # Step 2: count everything (from the database, not from an AI).
        numbers = kpi.weekly_kpis(ctx.session, ctx.settings, period)
        # Log the counting.
        ctx.log(self.name, "tool_call", {
            "tool": "kpi.weekly_kpis", "since": numbers["period"]["since"], "until": numbers["period"]["until"],
            "tasks": numbers["tasks"]["total"], "cost_usd": numbers["cost"]["cost_usd"],
            "verified_outcomes": numbers["cost"]["verified_outcomes"]})
        # Step 3: write it up.
        report = render_markdown(numbers, ctx.settings)
        # Log it and return the numbers and the text.
        ctx.log(self.name, "report_written", {"characters": len(report)})
        return {"outcome": "report_written", "kpis": numbers, "report_markdown": report}
