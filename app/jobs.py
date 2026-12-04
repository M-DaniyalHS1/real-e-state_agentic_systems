"""Run the agency's routine jobs from the command line (or a scheduler such as cron).

What it does: each command below creates one task for the orchestrator,
exactly as the scheduler or a staff member would. These are "trusted"
tasks, because they start inside the agency, not from a customer. They
still go through the Claim Checker and the approval gate like everything
else: a job can only propose actions.

    python -m app.jobs reminders              viewing reminders for the next 24 hours
    python -m app.jobs stale-review           flag quiet leads, draft follow-ups
    python -m app.jobs no-reply-followups     remind customers who have not replied for 2 days
    python -m app.jobs dedupe                 propose merging duplicate leads
    python -m app.jobs collections            rent and commission reminders
    python -m app.jobs post P-002 facebook    draft a listing post
    python -m app.jobs refund INV-2026-101 45000 "Deposit returned"
    python -m app.jobs kpi-report             the weekly KPI and Cost Report (last 7 days)
    python -m app.jobs kpi-report --week-start 2026-11-23 --out report.md

Add --sqlite to try a job on a throwaway in-memory copy of the sandbox.

A suggested daily schedule (cron, Karachi time):
    0 9 * * *    python -m app.jobs reminders
    0 9 * * 1-6  python -m app.jobs collections
    0 18 * * 1   python -m app.jobs stale-review
    0 18 * * 1   python -m app.jobs dedupe
    0 8 * * 1    python -m app.jobs kpi-report --out weekly-report.md
"""
# HOW TO ADD A SIMPLE JOB: add one line to SIMPLE_JOBS below
# (command name -> task type and payload). The agent that handles that task
# type must understand the payload.
# argparse reads the command and options typed on the command line.
import argparse
# json prints the result in a readable way.
import json

# Session = an open conversation with the database.
from sqlalchemy.orm import Session

# get_engine = the real database; make_engine = any database (e.g. a throwaway one).
from app.db import get_engine, make_engine
# The orchestrator that runs tasks.
from app.orchestrator import Orchestrator
# The normal team of agents.
from app.orchestrator.orchestrator import default_agents
# Fills the database with the pretend agency.
from app.sandbox.seed import seed_engine

# Command name -> (task type, payload). Commands with arguments are built in main().
SIMPLE_JOBS = {
    # Viewing reminders, handled by the appointment agent.
    "reminders": ("viewing", {"job": "remind"}),
    # Quiet-lead review, handled by the CRM agent.
    "stale-review": ("crm", {"job": "stale_review"}),
    # Reminders for customers who stopped replying, handled by the CRM agent.
    "no-reply-followups": ("crm", {"job": "no_reply"}),
    # Duplicate-lead check, handled by the CRM agent.
    "dedupe": ("crm", {"job": "dedupe"}),
    # Rent and commission reminders, handled by the collections agent.
    "collections": ("collections", {"job": "reminders"}),
    # The weekly report, handled by the KPI agent.
    "kpi-report": ("kpi_report", {}),
}


# The main program.
def main() -> None:
    """Read the command, run the job once, print what happened to each proposed action."""
    # Describe the program.
    parser = argparse.ArgumentParser(description="Run one routine job of the AI team.")
    # The job name: one of the simple jobs, or "post", or "refund".
    parser.add_argument("job", choices=[*SIMPLE_JOBS, "post", "refund"])
    # Any extra words after the job name.
    parser.add_argument("args", nargs="*", help="post: PROPERTY_ID PLATFORM; refund: REFERENCE [AMOUNT] [REASON]")
    # Use a temporary in-memory database instead of the real one.
    parser.add_argument("--sqlite", action="store_true", help="use a throwaway in-memory sandbox")
    # Options only for the weekly report.
    parser.add_argument("--week-start", help="kpi-report: the Monday the week starts on, e.g. 2026-11-23")
    parser.add_argument("--out", help="kpi-report: also save the report to this Markdown file")
    # Read what the user typed.
    a = parser.parse_args()

    # Work out the task type and payload for the chosen job.
    if a.job in SIMPLE_JOBS:
        # Simple job: look it up in the table.
        task_type, payload = SIMPLE_JOBS[a.job]
        # Weekly report with a chosen week: pass the start date.
        if a.job == "kpi-report" and a.week_start:
            payload = {"week_start": a.week_start}
    elif a.job == "post":
        # "post" needs exactly two extra words: property id and platform.
        if len(a.args) != 2:
            parser.error("post needs PROPERTY_ID PLATFORM, e.g. post P-002 facebook")
        task_type, payload = "post", {"property_id": a.args[0], "platform": a.args[1]}
    else:  # refund
        # "refund" needs at least the ledger reference.
        if not a.args:
            parser.error("refund needs a ledger REFERENCE, e.g. refund INV-2026-101 45000")
        payload = {"job": "refund", "reference": a.args[0]}
        # Second word (optional): the amount.
        if len(a.args) > 1:
            payload["amount_pkr"] = int(a.args[1])
        # Remaining words (optional): the reason.
        if len(a.args) > 2:
            payload["reason"] = " ".join(a.args[2:])
        task_type = "collections"

    # Pick the database: temporary (with --sqlite) or the real one.
    engine = make_engine("sqlite://") if a.sqlite else get_engine()
    seed_engine(engine)  # safe to run every time: existing rows are kept
    # Open a database session.
    with Session(engine) as session:
        # trusted=True: this job starts inside the agency.
        r = Orchestrator(session, default_agents()).handle(task_type, payload, trusted=True)
        # Print the task id and status (and the error, if any).
        print(f"task {r.task_id}: {r.status}" + (f" ({r.error})" if r.error else ""))
        # Print one line per proposed action.
        for act in r.actions:
            # If the action is waiting for a human, say which roles may approve it.
            extra = f" -> waiting for {', '.join(act['roles'])}" if act["status"] == "pending" else ""
            print(f"  {act['action_type']:<22} {act['status']:<9} {act.get('rule')}{extra}")
        # The weekly report is printed as the readable report, not as raw data.
        if task_type == "kpi_report" and r.result:
            print()
            print(r.result["report_markdown"])
            # If --out was given, also save the report to a file.
            if a.out:
                with open(a.out, "w", encoding="utf-8") as f:
                    f.write(r.result["report_markdown"])
                print(f"saved to {a.out}")
            return
        # For other jobs, print the result (without the long action list).
        summary = {k: v for k, v in (r.result or {}).items() if k != "actions"}
        print(json.dumps(summary, indent=2, ensure_ascii=False, default=str))


# Run main() only when this file is started directly.
if __name__ == "__main__":
    main()
